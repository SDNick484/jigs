"""merge_pr.py against canned GitHub API answers (no network, no gh)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "merge_pr.py"
spec = importlib.util.spec_from_file_location("merge_pr", SCRIPT)
merge_pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(merge_pr)

REPO = "owner/repo"
SHA = "a" * 40
HERE = {"full_name": REPO}


class FakeApi:
    def __init__(self, *, pr=None, conclusion="success", status="completed", refuse=None, lands=True, workflows=1,
                 states=(), allows=None):
        self.pr = {"state": "open", "merged": False, "draft": False, "mergeable": True, "mergeable_state": "clean",
                   "head": {"ref": "claude/app-x", "sha": SHA, "repo": HERE},
                   "base": {"ref": "main", "repo": HERE}, **(pr or {})}
        self.conclusion, self.status, self.refuse, self.lands, self.workflows = conclusion, status, refuse, lands, workflows
        self.states = list(states)  # mergeable_state on each read of the pull request; the last one stays
        self.allows = allows  # the merge methods the repository's settings allow; None: GitHub does not say
        self.puts: list[tuple[str, ...]] = []
        self.waits: list[float] = []

    def __call__(self, *args: str):
        if args[0] == "-X":
            self.puts.append(args)
            if self.refuse:
                raise subprocess.CalledProcessError(1, "gh", stderr=self.refuse)
            self.pr = {**self.pr, "state": "closed", "merged": True, "merge_commit_sha": "m1"}
            return {"merged": True}
        path = args[0]
        if path == f"repos/{REPO}":
            settings = {"default_branch": "main"}
            if self.allows is not None:
                settings |= {setting: method in self.allows for method, (setting, _) in merge_pr.METHODS.items()}
            return settings
        if "/pulls/" in path:
            if self.states:
                self.pr = {**self.pr, "mergeable_state": self.states.pop(0)}
            return self.pr
        if "/check-runs" in path:
            if self.conclusion is None and self.status == "none":
                return {"check_runs": []}
            return {"check_runs": [{"id": 1, "name": "test", "status": self.status, "conclusion": self.conclusion}]}
        if "/status" in path:
            return {"statuses": []}
        if "/actions/runs" in path:
            return {"workflow_runs": []}
        if "/actions/workflows" in path:
            return {"total_count": self.workflows}
        if "/compare/" in path:
            return {"status": "behind" if self.lands else "ahead"}
        raise AssertionError(path)


def run(api: FakeApi, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = merge_pr.main([REPO, "7", "--head", "claude/app-x", *argv], api=api, sleep=api.waits.append)
    return code, out.getvalue().strip()


class MergePr(unittest.TestCase):
    def test_without_apply_nothing_is_merged(self):
        api = FakeApi()
        code, out = run(api)
        self.assertEqual((code, out.split()[0], api.puts), (0, "WOULD_MERGE", []))

    def test_green_is_merged_with_a_merge_commit_at_the_commit_ci_was_read_for(self):
        api = FakeApi()
        code, out = run(api, "--apply")
        self.assertEqual((code, out.split()[0]), (0, "MERGED"))
        self.assertEqual(api.puts, [("-X", "PUT", f"repos/{REPO}/pulls/7/merge", "-f", "merge_method=merge", "-f", f"sha={SHA}")])

    def refused(self, needle: str, **kwargs):
        api = FakeApi(**kwargs)
        code, out = run(api, "--apply")
        self.assertEqual((code, out.split()[0]), (1, "REFUSED"), out)
        self.assertIn(needle, out)
        return api

    def test_refusals_that_never_reach_the_merge_call(self):
        cases = [
            ("CI is PENDING", {"status": "in_progress", "conclusion": None}),
            ("CI is FAILED", {"conclusion": "failure"}),
            ("CI is NO_CI", {"status": "none", "conclusion": None, "workflows": 0}),
            ("a draft", {"pr": {"draft": True}}),
            ("already merged", {"pr": {"merged": True, "state": "closed"}}),
            ("closed", {"pr": {"state": "closed"}}),
            ("not main", {"pr": {"base": {"ref": "claude/app-below", "repo": HERE}}}),
            ("conflicts with main", {"pr": {"mergeable": False}}),
            ("not the branch this run has", {"pr": {"head": {"ref": "someone/else", "sha": SHA, "repo": HERE}}}),
            ("is in outsider/repo, not owner/repo",
             {"pr": {"head": {"ref": "claude/app-x", "sha": SHA, "repo": {"full_name": "outsider/repo"}}}}),
            ("no longer exists", {"pr": {"head": {"ref": "claude/app-x", "sha": SHA, "repo": None}}}),
            # CI is green in these: a review is missing, or a required check that never reported.
            ("mergeable_state is blocked", {"pr": {"mergeable_state": "blocked"}}),
            ("mergeable_state is behind", {"pr": {"mergeable_state": "behind"}}),
            ("mergeable_state is unknown", {"pr": {"mergeable_state": "unknown"}}),
            ("mergeable_state is None", {"pr": {"mergeable_state": None}}),
            ("mergeable_state is blocked", {"states": ["unknown", "blocked"]}),
        ]
        for needle, kwargs in cases:
            with self.subTest(needle):
                self.assertEqual(self.refused(needle, **kwargs).puts, [])

    def test_a_state_github_is_still_working_out_is_read_again(self):
        api = FakeApi(states=["unknown", "unknown", "clean"])
        code, out = run(api, "--apply")
        self.assertEqual((code, out.split()[0], len(api.waits)), (0, "MERGED", 2))

    def test_a_state_that_stays_unknown_is_not_waited_for_forever(self):
        api = self.refused("mergeable_state is unknown", pr={"mergeable_state": "unknown"})
        self.assertEqual((api.puts, len(api.waits)), ([], merge_pr.STATE_READS))

    def test_a_check_that_is_not_required_and_a_hook_do_not_block(self):
        for state in ("unstable", "has_hooks"):
            with self.subTest(state):
                self.assertEqual(run(FakeApi(pr={"mergeable_state": state}), "--apply")[0], 0)

    def test_github_saying_no_is_final_and_is_tried_once(self):
        api = self.refused("required", refuse="gh: At least 1 approving review is required (HTTP 405)")
        self.assertEqual(len(api.puts), 1)

    def test_a_merge_that_did_not_reach_the_default_branch_stops_the_run(self):
        self.refused("Stop merging", lands=False)

    def test_the_method_option_uses_the_first_one_the_repository_allows(self):
        for allows, order, used in (
            ({"squash", "merge", "rebase"}, "squash,merge,rebase", "squash"),
            ({"merge", "rebase"}, "squash,merge,rebase", "merge"),
            ({"rebase"}, "squash,merge,rebase", "rebase"),
            ({"squash", "rebase"}, "rebase,squash", "rebase"),
        ):
            with self.subTest(allows=allows, order=order):
                api = FakeApi(allows=allows)
                code, out = run(api, "--method", order, "--apply")
                self.assertEqual((code, out.split()[0]), (0, "MERGED"), out)
                self.assertEqual([put[4] for put in api.puts], [f"merge_method={used}"])
                self.assertIn(merge_pr.METHODS[used][1], out)

    def test_without_the_option_a_merge_commit_is_asked_for_whatever_the_settings_say(self):
        for allows in ({"squash"}, {"squash", "merge", "rebase"}, None):
            with self.subTest(allows=allows):
                api = FakeApi(allows=allows)
                self.assertEqual(run(api, "--apply"), (0, "MERGED       #7  claude/app-x at aaaaaaa, on main"))
                self.assertEqual(api.puts[0][4], "merge_method=merge")
        self.assertIn("merge commit (run again", run(FakeApi())[1])

    def test_no_allowed_method_or_no_answer_about_it_is_refused(self):
        for needle, allows in (("allows none of: squash, merge", {"rebase"}), ("does not say whether", None)):
            for argv in ((), ("--apply",)):
                with self.subTest(needle=needle, argv=argv):
                    api = FakeApi(allows=allows)
                    code, out = run(api, "--method", "squash,merge", *argv)
                    self.assertEqual((code, out.split()[0], api.puts), (1, "REFUSED", []), out)
                    self.assertIn(needle, out)

    def test_settings_that_cannot_be_read_are_a_refusal(self):
        def broken(*args):
            raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")

        self.assertEqual(merge_pr.choose(broken, REPO, ["squash"])[0], None)
        self.assertIn("could not be read", merge_pr.choose(broken, REPO, ["squash"])[1])

    def test_the_method_option_skips_none_of_the_other_checks(self):
        api = FakeApi(conclusion="failure", allows={"squash"})
        code, out = run(api, "--method", "squash", "--apply")
        self.assertEqual((code, api.puts), (1, []))
        self.assertIn("CI is FAILED", out)

    def test_a_head_that_moved_since_it_was_recorded_is_refused(self):
        api = FakeApi()
        code, out = run(api, "--at", "b" * 40, "--apply")
        self.assertEqual((code, out.split()[0], api.puts), (1, "REFUSED", []))
        self.assertIn("moved from bbbbbbb to aaaaaaa", out)
        self.assertEqual(run(FakeApi(), "--at", SHA, "--apply")[0], 0)

    def test_an_option_that_is_not_understood_merges_nothing(self):
        for argv in (("--method", "fast-forward"), ("--method", "squash,"), ("--method",), ("--method=squash",),
                     ("--at", "aaaaaaa"), ("--at",), (f"--at={SHA}",)):
            with self.subTest(argv=argv):
                api = FakeApi(allows={"squash", "merge"})
                self.assertEqual((run(api, *argv, "--apply")[0], api.puts), (64, []))

    def test_usage(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(merge_pr.main([REPO, "7"]), 64)
            self.assertEqual(merge_pr.main([REPO, "7", "claude/app-x"]), 64)
            self.assertEqual(merge_pr.main([REPO, "x", "--head", "b"]), 64)


if __name__ == "__main__":
    unittest.main()
