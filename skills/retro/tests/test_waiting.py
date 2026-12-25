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


class Edited(Recorded):
    """The recorded answers with some items changed, permissions by login, and comments."""

    def __init__(self, change=None, permissions=None, comments=(), **kw):
        super().__init__(**kw)
        self.change, self.permissions, self.comments = change or {}, permissions or {}, list(comments)

    def __call__(self, *args: str):
        path = args[-1]
        if path.endswith("/permission"):
            self.calls.append(args)
            got = self.permissions.get(path.split("/")[-2])
            if got is None:
                raise subprocess.CalledProcessError(1, ["gh"], stderr="gh: Not Found (HTTP 404)\n")
            return {"permission": got}
        if "/comments" in path:
            self.calls.append(args)
            return self.comments
        got = super().__call__(*args)
        if "/pulls?" in path or "/issues?" in path:
            for item in got:
                item.update(self.change.get(item["number"], {}))
        return got


def author(association, login="someone", **kw):
    return {"author_association": association, "user": {"login": login, "type": "User"}, **kw}


class WhoseText(unittest.TestCase):
    """Only text by someone with push access is shown, and it is shown as a quotation."""

    def test_a_strangers_gate_is_not_the_owners_and_its_text_is_nowhere(self):
        got = as_json("example/app")
        self.assertNotIn(15, [r["number"] for r in got["waiting"]])
        row = [r for r in got["not_counted"] if r["number"] == 15][0]
        self.assertEqual((row["author"], row["title"]), ("stranger", None))
        for out in (run("example/app")[1], run("example/app", "--json")[1]):
            self.assertIn("stranger", out)
            self.assertNotIn("evil.example", out)

    def test_a_strangers_pull_request_still_counts_without_its_title(self):
        api = Edited({1: author("NONE", "stranger", title="evil"), 2: author("CONTRIBUTOR", "stranger", title="evil"),
                      3: author(None, "stranger", title="evil")})
        code, out = run("example/app", api=api)
        self.assertTrue(out.startswith("WAITING  3 pull request(s)"), out)
        self.assertIn("PR     example/app#1  11d  desk  (title not shown: its author, stranger,", out)
        self.assertIn("example/app#2  7d  FAILED  (title not shown", out)
        self.assertIn("example/app#3  4d  draft  (title not shown", out)
        self.assertNotIn("evil", out)

    def test_a_pull_request_that_waits_for_approval_waits_on_the_owner(self):
        held = {"id": 1, "workflow_id": 1, "event": "pull_request", "name": "Tests", "status": "completed",
                "conclusion": "action_required"}

        class Held(Recorded):
            def __call__(self, *args: str):
                got = super().__call__(*args)
                return {"workflow_runs": [held]} if "/actions/runs?" in args[-1] else got

        out = run("example/app", api=Held())[1]
        self.assertIn("PR     example/app#1  ", out)
        self.assertIn("!! not green: its CI waits for your approval to run", out)
        # One that also failed a check is still its author's to move.
        self.assertIn("NOT COUNTED  example/app#2  7d  FAILED", out)

    def test_a_member_needs_push_access_and_is_asked_about_once(self):
        change = {10: author("MEMBER", "reader"), 12: author("COLLABORATOR", "writer"),
                  13: author("MEMBER", "reader"), 1: author("MEMBER", "unknowable")}
        api = Edited(change, {"reader": "read", "writer": "write"})
        got = as_json("example/app", api=api)
        self.assertEqual([r["number"] for r in got["waiting"] if r["kind"] == "ISSUE"], [12])
        self.assertIsNone([r for r in got["waiting"] if r["number"] == 1][0]["title"])
        self.assertEqual(len([c for c in api.calls if "/reader/permission" in c[-1]]), 1)

    def test_a_bot_is_shown_only_from_a_branch_of_the_repository(self):
        self.assertIn('"Bump the python group with 2 updates"', run("example/app")[1])
        fork = {"head": {"sha": SHAS["bot"], "repo": {"full_name": "stranger/app"}}}
        self.assertNotIn("Bump the python", run("example/app", api=Edited({5: fork}))[1])

    def test_shown_text_cannot_start_a_line_or_leave_its_quotes(self):
        title = 'x"\nISSUE  a/b#1\u2028PR\x1b[2J\u202e end'
        out = run("example/app", api=Edited({10: {"title": title}}))[1]
        self.assertIn('"x\\" ISSUE a/b#1 PR [2J end"', out)
        self.assertEqual(len(out.splitlines()), len(run("example/app")[1].splitlines()))


class Catalog(unittest.TestCase):
    CLOSED = {"state": "closed", "state_reason": "not_planned"}

    def test_states_and_only_prompt_issues(self):
        api = Edited({11: {"state": "closed", "state_reason": "completed"}, 12: self.CLOSED},
                     comments=[author("OWNER", "owner", body="Too narrow"), author("NONE", "stranger", body="evil")])
        code, out = run("--catalog", "example/app", api=api)
        self.assertEqual(code, 0)
        self.assertEqual([ln.split("  ")[:2] for ln in out.splitlines()[1:]],
                         [["REJECTED", "example/app#12"], ["DONE", "example/app#11"], ["OPEN", "example/app#10"]])
        self.assertIn('reason: "Too narrow"', out)
        self.assertNotIn("evil", out)

    def test_a_strangers_prompt_is_neither_queued_nor_rejected(self):
        for change in ({}, self.CLOSED):
            api = Edited({12: author("NONE", "stranger", title="Prompt: evil", **change)})
            out = run("--catalog", "example/app", api=api)[1]
            self.assertIn("NOT COUNTED  example/app#12  (title not shown: its author, stranger,", out)
            self.assertNotIn("evil", out)
            self.assertFalse([c for c in api.calls if "/comments" in c[-1]])

    def test_a_duplicate_is_not_finished_work(self):
        api = Edited({12: {"state": "closed", "state_reason": "duplicate"}})
        self.assertIn("DUPLICATE  example/app#12", run("--catalog", "example/app", api=api)[1])

    def test_a_rejection_only_a_stranger_explained_has_no_reason(self):
        api = Edited({12: self.CLOSED}, comments=[author("NONE", "stranger", body="evil")])
        self.assertIn("no reason from anyone with push access", run("--catalog", "example/app", api=api)[1])

    def test_unreadable_and_usage(self):
        self.assertEqual(run("--catalog", "example/gone", api=Recorded(missing={"example/gone"}))[0], 5)
        self.assertEqual(run("--catalog")[0], 64)
        self.assertEqual(run("--catalog", "a/b", "c/d")[0], 64)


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
        self.assertTrue(first.startswith("WAITING  3 pull request(s), 3 issue gate(s)"), first)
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
