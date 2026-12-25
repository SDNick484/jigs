"""open_pr.py against canned GitHub API answers (no network, no gh)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "open_pr.py"
spec = importlib.util.spec_from_file_location("open_pr", SCRIPT)
open_pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(open_pr)

REPO = "owner/repo"
HEAD = "claude/app-second"


class FakeApi:
    """`existing` is an open pull request the head branch already has, if any."""

    def __init__(self, *, default="main", existing=None, refuse=None, lands_on=None, me="owner"):
        self.me = me
        self.default, self.refuse, self.lands_on = default, refuse, lands_on
        self.prs = {existing["number"]: existing} if existing else {}
        self.writes: list[tuple[str, ...]] = []

    def __call__(self, *args: str):
        fields = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("repos/"))
        if args[0] == "-X":  # PATCH: retarget
            self.writes.append(args)
            if self.refuse:
                raise subprocess.CalledProcessError(1, "gh", stderr=self.refuse)
            number = int(args[2].rsplit("/", 1)[1])
            self.prs[number] = {**self.prs[number], "base": {"ref": fields["base"]}}
            return self.prs[number]
        path = args[0]
        if path == "user":
            if self.me is None:
                raise subprocess.CalledProcessError(1, "gh", stderr="gh: Resource not accessible (HTTP 403)")
            return {"login": self.me}
        if path == f"repos/{REPO}":
            return {"default_branch": self.default, "full_name": REPO}
        if path.startswith(f"repos/{REPO}/pulls?"):
            asked = path.split("#")[0].split("head=owner:")[1]  # as a URL is read
            return [p for p in self.prs.values() if unquote(asked) == p["head"]["ref"]]
        if path == f"repos/{REPO}/pulls":  # POST: create
            self.writes.append(args)
            if self.refuse:
                raise subprocess.CalledProcessError(1, "gh", stderr=self.refuse)
            self.prs[7] = made(7, self.lands_on or fields["base"], fields["head"])
            return self.prs[7]
        return self.prs[int(path.rsplit("/", 1)[1])]


def made(number: int, base: str, head: str = HEAD, author: str = "owner", repo: str = REPO,
         body: str = "Closes #2.") -> dict:
    return {"number": number, "base": {"ref": base}, "head": {"ref": head, "repo": {"full_name": repo}},
            "user": {"login": author}, "body": body,
            "html_url": f"https://github.example/{REPO}/pull/{number}"}


class OpenPr(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.body = str(Path(tmp.name) / "PR_BODY.md")
        Path(self.body).write_text("Closes #2.\n")

    def run_it(self, api: FakeApi, *extra: str, head: str = HEAD) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = open_pr.main([REPO, "--head", head, "--title", "Second", "--body-file", self.body, *extra], api=api)
        return code, out.getvalue()

    def test_the_base_sent_is_the_default_branch_the_repository_reports(self):
        for default in ("main", "trunk"):
            api = FakeApi(default=default)
            code, out = self.run_it(api)
            self.assertEqual(code, 0)
            self.assertTrue(out.startswith("OPENED"), out)
            self.assertIn(f"{HEAD} against {default}", out)
            self.assertEqual(api.writes, [(f"repos/{REPO}/pulls", "-f", f"head={HEAD}", "-f", f"base={default}",
                                           "-f", "title=Second", "-F", f"body=@{self.body}")])

    def test_a_base_cannot_be_given(self):
        for extra in (("--base", "claude/app-first"), ("--base=claude/app-first",)):
            api = FakeApi()
            code, out = self.run_it(api, *extra)
            self.assertEqual(code, 64)
            self.assertEqual(api.writes, [])
        code, out = self.run_it(FakeApi(), "--base", "claude/app-first")
        self.assertIn("There is no --base", out)

    def test_an_open_pull_request_on_the_right_base_is_reported_not_opened_twice(self):
        api = FakeApi(existing=made(5, "main"))
        code, out = self.run_it(api)
        self.assertEqual((code, out.split()[:2]), (0, ["EXISTS", "#5"]))
        self.assertEqual(api.writes, [])

    def test_an_open_pull_request_on_another_branch_is_moved_to_the_default_branch(self):
        api = FakeApi(existing=made(5, "claude/app-first"))
        code, out = self.run_it(api)
        self.assertEqual((code, out.split()[:2]), (0, ["EXISTS", "#5"]))
        self.assertIn("was against claude/app-first", out)
        self.assertEqual(api.writes, [("-X", "PATCH", f"repos/{REPO}/pulls/5", "-f", "base=main")])
        self.assertEqual(api.prs[5]["base"]["ref"], "main")

    def test_a_pull_request_someone_else_opened_is_not_adopted_and_not_moved(self):
        for base in ("main", "claude/app-first"):
            api = FakeApi(existing=made(5, base, author="watcher", body="Closes #40, closes #41"))
            code, out = self.run_it(api)
            self.assertEqual((code, api.writes), (1, []))
            self.assertIn("#5 is already open from this branch, by watcher, not by owner", out)

    def test_our_own_is_found_beside_someone_elses(self):
        api = FakeApi(existing=made(5, "claude/app-first", author="watcher"))
        api.prs[6] = made(6, "main")
        self.assertEqual(self.run_it(api)[1].split()[:2], ["EXISTS", "#6"])

    def test_the_one_that_needs_no_move_is_taken_first(self):
        api = FakeApi(existing=made(5, "claude/app-first"))
        api.prs[6] = made(6, "main")
        self.assertEqual((self.run_it(api)[1].split()[:2], api.writes), (["EXISTS", "#6"], []))

    def test_a_branch_name_cannot_be_cut_short(self):
        api = FakeApi(existing=made(5, "other", head="fix"))
        code, out = self.run_it(api, head="fix#12")
        self.assertEqual((code, out.split()[:2], api.prs[5]["base"]["ref"]), (0, ["OPENED", "#7"], "other"))
        self.assertEqual(self.run_it(FakeApi(existing=made(5, "main", head="fix#12")), head="fix#12")[1].split()[0], "EXISTS")

    def test_an_account_github_does_not_name_adopts_nothing(self):
        api = FakeApi(existing=made(5, "main"), me=None)
        code, out = self.run_it(api)
        self.assertEqual((code, api.writes), (1, []))
        self.assertIn("ledger", out)
        self.assertEqual(self.run_it(FakeApi(me=None))[0], 0)  # opening one needs no name

    def test_a_branch_of_the_same_name_in_a_fork_is_not_this_branch(self):
        code, out = self.run_it(FakeApi(existing=made(5, "main", author="watcher", repo="owner/fork")))
        self.assertEqual((code, out.split()[:2]), (0, ["OPENED", "#7"]))

    def test_a_description_that_is_not_the_body_file_is_reported(self):
        self.assertNotIn("differs", self.run_it(FakeApi(existing=made(5, "main", body="Closes #2.\r\n")))[1])
        code, out = self.run_it(FakeApi(existing=made(5, "main", body="Closes #2, closes #40.")))
        self.assertEqual(code, 0)
        self.assertIn("its description differs from the body file", out)

    def test_refused_when_github_will_not_move_it(self):
        api = FakeApi(existing=made(5, "claude/app-first"), refuse="gh: Validation Failed (HTTP 422)")
        code, out = self.run_it(api)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("REFUSED"), out)
        self.assertIn("claude/app-first", out)

    def test_refused_when_github_will_not_open_it(self):
        code, out = self.run_it(FakeApi(refuse="gh: No commits between main and claude/app-second (HTTP 422)"))
        self.assertEqual(code, 1)
        self.assertIn("No commits between", out)

    def test_refused_when_what_github_holds_is_not_the_default_branch(self):
        code, out = self.run_it(FakeApi(lands_on="claude/app-first"))
        self.assertEqual(code, 1)
        self.assertIn("is against claude/app-first, not main", out)

    def test_refused_for_the_default_branch_itself_and_for_a_missing_description(self):
        api = FakeApi()
        self.assertEqual(self.run_it(api, head="main")[0], 1)
        Path(self.body).unlink()
        code, out = self.run_it(api)
        self.assertEqual((code, api.writes), (1, []))
        self.assertIn("no description", out)

    def test_usage(self):
        for argv in ([], [REPO], [REPO, "--head", HEAD], ["repo", "--head", HEAD, "--title", "t", "--body-file", "b"],
                     [REPO, "--head", HEAD, "--title", "", "--body-file", "b"],
                     [REPO, "--head", HEAD, "--head", HEAD, "--body-file", "b"]):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(open_pr.main(argv, api=FakeApi()), 64)


if __name__ == "__main__":
    unittest.main()
