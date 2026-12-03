"""landed.py against canned GitHub API answers (no network, no gh)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "landed.py"
spec = importlib.util.spec_from_file_location("landed", SCRIPT)
landed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(landed)

REPO = "owner/repo"


def pr(base: str = "main", state: str = "closed", merged: bool = True, sha: str = "m1") -> dict:
    return {"state": state, "merged": merged, "base": {"ref": base}, "merge_commit_sha": sha if merged else None}


class FakeApi:
    """`prs` maps number to a pull request; `on_default` is the set of merge commits main has."""

    def __init__(self, prs: dict, on_default: set[str], refuse: str | None = None):
        self.prs, self.on_default, self.refuse = prs, on_default, refuse
        self.patches: list[tuple[str, ...]] = []

    def __call__(self, *args: str):
        if args[0] == "-X":
            self.patches.append(args)
            if self.refuse:
                raise subprocess.CalledProcessError(1, "gh", stderr=self.refuse)
            number, base = args[2].rsplit("/", 1)[1], args[4].split("=", 1)[1]
            self.prs[number] = {**self.prs[number], "base": {"ref": base}}
            return self.prs[number]
        path = args[0]
        if path == f"repos/{REPO}":
            return {"default_branch": "main"}
        if "/pulls/" in path:
            return self.prs[path.rsplit("/", 1)[1]]
        sha = path.rsplit("...", 1)[1]
        return {"status": "behind" if sha in self.on_default else "ahead"}


def run(api: FakeApi, *args: str) -> tuple[int, list[str]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = landed.main([REPO, *args], api=api)
    return code, [line.split()[0] for line in out.getvalue().splitlines()]


class Landed(unittest.TestCase):
    def test_merged_into_the_default_branch_is_landed(self):
        self.assertEqual(run(FakeApi({"28": pr()}, {"m1"}), "28"), (0, ["LANDED"]))

    def test_merged_into_another_pull_requests_branch_is_not_landed(self):
        api = FakeApi({"28": pr(sha="m1"), "29": pr(base="claude/first", sha="m2")}, {"m1"})
        self.assertEqual(run(api, "28", "29"), (1, ["LANDED", "NOT_ON_DEFAULT"]))

    def test_merged_into_a_branch_that_later_reached_default_is_landed(self):
        api = FakeApi({"29": pr(base="claude/first", sha="m2")}, {"m2"})
        self.assertEqual(run(api, "29"), (0, ["LANDED"]))

    def test_open_against_another_branch_is_flagged_before_anyone_merges_it(self):
        api = FakeApi({"30": pr(base="claude/first", state="open", merged=False)}, set())
        self.assertEqual(run(api, "30"), (1, ["WRONG_BASE"]))

    def test_open_and_closed_are_not_landed(self):
        api = FakeApi({"31": pr(state="open", merged=False), "32": pr(merged=False)}, set())
        self.assertEqual(run(api, "31", "32"), (1, ["OPEN", "CLOSED"]))

    def test_without_opened_a_wrong_base_is_reported_and_never_changed(self):
        api = FakeApi({"30": pr(base="claude/first", state="open", merged=False)}, set())
        run(api, "30")
        self.assertEqual(api.patches, [])

    def test_opened_retargets_a_wrong_base_and_reads_it_back(self):
        api = FakeApi({"30": pr(base="claude/first", state="open", merged=False)}, set())
        self.assertEqual(run(api, "--opened", "30"), (0, ["RETARGETED"]))
        self.assertEqual(api.patches, [("-X", "PATCH", f"repos/{REPO}/pulls/30", "-f", "base=main")])
        self.assertEqual(api.prs["30"]["base"]["ref"], "main")

    def test_opened_counts_open_against_default_as_fine_and_changes_nothing(self):
        api = FakeApi({"31": pr(state="open", merged=False), "28": pr()}, {"m1"})
        self.assertEqual(run(api, "31", "--opened", "28"), (0, ["OPEN", "LANDED"]))
        self.assertEqual(api.patches, [])

    def test_opened_still_fails_on_what_it_cannot_put_right(self):
        api = FakeApi({"29": pr(base="claude/first", sha="m2"), "32": pr(merged=False)}, set())
        self.assertEqual(run(api, "--opened", "29", "32"), (1, ["NOT_ON_DEFAULT", "CLOSED"]))
        self.assertEqual(api.patches, [])

    def test_opened_keeps_wrong_base_when_github_refuses_the_move(self):
        api = FakeApi({"30": pr(base="claude/first", state="open", merged=False)}, set(),
                      refuse="gh: Validation Failed (HTTP 422)")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = landed.main([REPO, "--opened", "30"], api=api)
        self.assertEqual(code, 1)
        self.assertTrue(out.getvalue().startswith("WRONG_BASE"))
        self.assertIn("HTTP 422", out.getvalue())

    def test_a_stack_opened_base_on_base_is_all_moved_in_one_call(self):
        # Five pull requests, the first against main and each of the others against the branch below.
        prs = {"46": pr(state="open", merged=False)}
        prs.update({str(n): pr(base=f"claude/b{n - 1}", state="open", merged=False) for n in range(47, 51)})
        api = FakeApi(prs, set())
        self.assertEqual(run(api, "--opened", *sorted(prs)), (0, ["OPEN"] + ["RETARGETED"] * 4))
        self.assertTrue(all(p["base"]["ref"] == "main" for p in api.prs.values()))

    def test_usage(self):
        for argv in ([], [REPO], ["repo", "1"], [REPO, "abc"], [REPO, "--opened"], [REPO, "--retarget", "1"]):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(landed.main(argv, api=FakeApi({}, set())), 64)


if __name__ == "__main__":
    unittest.main()
