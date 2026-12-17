"""waiting.py against recorded GitHub API answers (tests/fixtures, with OWNER/REPO placeholders).

No network and no gh: the answers are files, and the placeholder is replaced by the repository
name each test gives.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
SCRIPT = HERE.parent / "scripts" / "waiting.py"
spec = importlib.util.spec_from_file_location("waiting", SCRIPT)
waiting = importlib.util.module_from_spec(spec)
spec.loader.exec_module(waiting)

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
SHAS = json.loads((FIXTURES / "shas.json").read_text())
CHECKS = {SHAS["green"]: "checks-green", SHAS["red"]: "checks-red",
          SHAS["draft"]: "checks-draft", SHAS["offbase"]: "checks-offbase", SHAS["bot"]: "checks-bot"}


def recorded(name: str, repo: str):
    return json.loads((FIXTURES / name).read_text().replace("OWNER/REPO", repo))


class Recorded:
    """Answers the paths waiting.py and ci_state.py ask for from the fixture files."""

    def __init__(self, missing=(), pulls="pulls.json", issues="issues.json"):
        self.missing, self.pulls, self.issues = set(missing), pulls, issues
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str):
        self.calls.append(args)
        path = args[-1]
        repo = "/".join(path.split("?")[0].split("/")[1:3])
        if repo in self.missing:
            raise subprocess.CalledProcessError(1, ["gh"], stderr="gh: Not Found (HTTP 404)\n")
        if path == f"repos/{repo}":
            return recorded("repo.json", repo)
        if "/pulls?" in path:
            return recorded(self.pulls, repo)
        if "/issues?" in path:
            return recorded(self.issues, repo)
        for sha, name in CHECKS.items():
            if f"/commits/{sha}/check-runs" in path:
                return recorded(name + ".json", repo)["check-runs"]
            if f"/commits/{sha}/status" in path:
                return recorded(name + ".json", repo)["status"]
            if path.startswith(f"repos/{repo}/actions/runs?head_sha={sha}"):
                return recorded(name + ".json", repo)["actions/runs"]
        raise AssertionError(f"unexpected API path {path}")


def run(*argv: str, api=None) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = waiting.main(list(argv), api=api or Recorded(), now=NOW)
    return code, out.getvalue() + err.getvalue()


def as_json(*argv: str, api=None) -> dict:
    code, out = run(*argv, "--json", api=api)
    return json.loads(out)


class PullRequests(unittest.TestCase):
    def test_green_pr_is_waiting_with_its_age(self):
        got = as_json("example/app")
        prs = {r["number"]: r for r in got["waiting"] if r["kind"] == "PR"}
        self.assertEqual(prs[1]["age_days"], 11)
        self.assertEqual(prs[1]["size"], "desk")

    def test_red_pr_is_not_counted_and_says_why(self):
        got = as_json("example/app")
        self.assertNotIn(2, [r["number"] for r in got["waiting"] if r["kind"] == "PR"])
        red = [r for r in got["not_counted"] if r["number"] == 2]
        self.assertEqual(red[0]["reason"], "FAILED")

    def test_draft_is_not_counted_and_its_ci_is_not_read(self):
        api = Recorded()
        got = as_json("example/app", api=api)
        draft = [r for r in got["not_counted"] if r["number"] == 3]
        self.assertEqual(draft[0]["reason"], "draft")
        self.assertFalse([c for c in api.calls if SHAS["draft"] in c[-1]])

    def test_pr_against_another_branch_is_waiting_with_a_warning(self):
        got = as_json("example/app")
        row = [r for r in got["waiting"] if r["kind"] == "PR" and r["number"] == 4][0]
        self.assertIn("not main", row["note"])


    def test_bot_pr_is_marked(self):
        got = as_json("example/app")
        bots = {r["number"]: r["bot"] for r in got["waiting"] if r["kind"] == "PR"}
        self.assertEqual(bots, {1: False, 4: False, 5: True})
        self.assertIn("PR     example/app#5  3d  desk (bot)", run("example/app")[1])


class Issues(unittest.TestCase):
    def issues(self):
        return {r["number"]: r for r in as_json("example/app")["waiting"] if r["kind"] == "ISSUE"}

    def test_issue_with_a_gate_is_waiting(self):
        got = self.issues()
        self.assertIn(10, got)
        self.assertIn("steps 4 to 6", got[10]["gate"])
        self.assertFalse(got[10]["hint"])
        self.assertEqual(got[10]["age_days"], 14)

    def test_gate_that_needs_a_place_is_sized_away(self):
        got = self.issues()
        self.assertEqual(got[10]["size"], "away")
        self.assertEqual(got[12]["size"], "desk")

    def test_issue_without_a_gate_is_not_listed(self):
        got = self.issues()
        self.assertNotIn(11, got)  # "Needs the owner: no"
        self.assertNotIn(14, got)  # no header and no owner words

    def test_prose_only_gate_is_marked_as_a_hint(self):
        got = self.issues()
        self.assertTrue(got[13]["hint"])

    def test_pull_request_in_the_issues_list_is_not_an_issue(self):
        self.assertNotIn(1, self.issues())


class Output(unittest.TestCase):
    def test_oldest_first_across_repositories_and_kinds(self):
        got = as_json("example/app", "example/lib")["waiting"]
        ages = [r["age_days"] for r in got]
        self.assertEqual(ages, sorted(ages, reverse=True))
        self.assertEqual({r["repo"] for r in got}, {"example/app", "example/lib"})

    def test_text_has_one_line_per_item_and_a_summary(self):
        code, out = run("example/app")
        self.assertEqual(code, 0)
        first = out.splitlines()[0]
        self.assertTrue(first.startswith("WAITING  3 green pull request(s), 3 issue gate(s)"), first)
        self.assertIn("ISSUE  example/app#10  14d  away", out)
        self.assertIn("NOT COUNTED  example/app#2  7d  FAILED", out)
        self.assertIn("NOT COUNTED  example/app#3  4d  draft", out)

    def test_unreadable_repository_is_named_and_sets_the_exit_code(self):
        code, out = run("example/app", "example/gone", api=Recorded(missing={"example/gone"}))
        self.assertEqual(code, 5)
        self.assertIn("UNREADABLE  example/gone: gh: Not Found (HTTP 404)", out)
        self.assertIn("1 of 2 repositories read", out)

    def test_no_repository_is_a_usage_error(self):
        code, out = run()
        self.assertEqual(code, 64)
        self.assertIn("Usage", out)

    def test_only_reads(self):
        api = Recorded()
        run("example/app", api=api)
        self.assertFalse([c for c in api.calls if "-X" in c or "POST" in c])


if __name__ == "__main__":
    unittest.main()
