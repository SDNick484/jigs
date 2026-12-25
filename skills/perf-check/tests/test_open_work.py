"""open_work.py: which open pull requests and issues count as from inside, and what is printed of the others.

`gh` is replaced in every test: nothing here reaches GitHub."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "open_work.py"
spec = importlib.util.spec_from_file_location("open_work", SCRIPT)
open_work = importlib.util.module_from_spec(spec)
spec.loader.exec_module(open_work)

HERE = {"repo": {"full_name": "owner/repo"}}


def issue(number: int, title: str = "Prompt: index the search", association: str | None = "OWNER",
          login: str = "alex") -> dict:
    item = {"number": number, "title": title, "body": "body text", "user": {"login": login}}
    return item if association is None else {**item, "author_association": association}


def pull(number: int, title: str = "Speed up the gallery", association: str | None = "OWNER", login: str = "alex",
         head_repo: dict | None = HERE["repo"], ref: str = "gallery") -> dict:
    return {**issue(number, title, association, login), "head": {"ref": ref, "repo": head_repo}, "base": HERE}


class OpenWork(unittest.TestCase):
    def run_it(self, pulls: list[dict] = (), issues: list[dict] = ()) -> list[str]:
        """The lines after the first. Each list is answered as two pages, back to back, as `gh --paginate` does."""
        def answer(cmd: list[str], **_: object) -> subprocess.CompletedProcess:
            self.assertEqual(cmd[:3], ["gh", "api", "--paginate"])
            items = list(pulls if "/pulls?" in cmd[3] else issues)
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(items[:1]) + json.dumps(items[1:]))

        out = io.StringIO()
        with mock.patch.object(open_work.subprocess, "run", answer), contextlib.redirect_stdout(out):
            self.assertEqual(open_work.main(["owner/repo"]), 0)
        return out.getvalue().splitlines()[1:]

    def test_an_insider_with_a_branch_here_is_listed_in_full(self) -> None:
        for association in ("OWNER", "MEMBER", "COLLABORATOR"):
            with self.subTest(association=association):
                self.assertEqual(self.run_it([pull(1, association=association)], [issue(2, association=association)]),
                                 ["inside   PR #1 [gallery] Speed up the gallery",
                                  "inside   issue #2 Prompt: index the search"])

    def test_nobody_else_is_and_none_of_their_text_is_printed(self) -> None:
        for association in ("CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE", None):
            with self.subTest(association=association):
                lines = self.run_it([pull(1, "TEXT", association, "someone", {"full_name": "someone/repo"}, "TEXT")],
                                    [issue(2, "Prompt: TEXT", association, "someone")])
                self.assertEqual(lines, ["outside  PR #1 by someone: the author is not a collaborator",
                                         "outside  issue #2 by someone: the author is not a collaborator"])

    def test_a_branch_in_another_repository_is_outside_whoever_opened_it(self) -> None:
        for head_repo in ({"full_name": "someone/repo"}, None):  # None: the fork was deleted
            with self.subTest(head_repo=head_repo):
                self.assertEqual(self.run_it([pull(1, "TEXT", "MEMBER", "sam", head_repo, "TEXT")]),
                                 ["outside  PR #1 by sam: the branch is not in this repository"])

    def test_only_prompt_issues_and_no_pull_request_twice(self) -> None:
        listed_as_issue = {**issue(1, "Prompt: a pull request"), "pull_request": {}}
        self.assertEqual(self.run_it([], [listed_as_issue, issue(2, "A bug"), issue(3, "prompt: lower case")]),
                         ["inside   issue #3 prompt: lower case"])

    def test_a_list_that_could_not_be_read_is_not_an_empty_one(self) -> None:
        failures = (subprocess.CalledProcessError(1, "gh", stderr="gh: Not Found (HTTP 404)"), FileNotFoundError("gh"))
        for failure in failures:
            out, err = io.StringIO(), io.StringIO()
            with self.subTest(failure=failure), mock.patch.object(open_work.subprocess, "run", side_effect=failure):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(open_work.main(["owner/repo"]), 1)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("error:", err.getvalue())

    def test_usage(self) -> None:
        for args in ([], ["repo"], ["owner/repo/issues"], ["owner/repo", "extra"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(open_work.main(args), 64)


if __name__ == "__main__":
    unittest.main()
