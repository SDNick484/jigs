"""steps.py against made-up GitHub answers. No network and no gh."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "steps.py"
spec = importlib.util.spec_from_file_location("steps", SCRIPT)
steps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(steps)

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
GATE = "**Needs the owner:** before starting: choose the second host"
CHECK = "**Needs the owner:** at the end: say whether the page reads well."
BOTH = "**Needs the owner:** before starting: choose a host. at the end: look at the page"


def issue(n: int, body: str, who: str = "OWNER", opened: str = "2026-12-20T00:00:00Z", login: str = "owner") -> dict[str, Any]:
    return {"number": n, "title": f"Prompt: thing {n}", "body": body, "created_at": opened,
            "author_association": who, "user": {"login": login}}


def pull(n: int, body: str, merged: str | None = None, updated: str = "2026-12-22T00:00:00Z",
         who: str = "OWNER", login: str = "owner") -> dict[str, Any]:
    return {"number": n, "title": f"change {n}", "body": body, "created_at": "2026-12-21T00:00:00Z",
            "merged_at": merged, "updated_at": updated, "author_association": who, "user": {"login": login}}


class GitHub:
    """One repository, answering the few reads the script makes."""

    def __init__(self, issues: list[dict] = (), open_prs: list[dict] = (), closed_prs: list[dict] = (),
                 closed_issues: list[dict] = (), pushers: tuple[str, ...] = ()) -> None:
        self.issues, self.open_prs, self.closed_prs = list(issues), list(open_prs), list(closed_prs)
        self.by_number = {i["number"]: i for i in [*issues, *closed_issues]}
        self.pushers = pushers
        self.calls: list[str] = []

    def __call__(self, path: str) -> Any:
        self.calls.append(path)
        if m := re.search(r"/collaborators/([^/]+)/permission$", path):
            return {"permission": "write" if m.group(1) in self.pushers else "read"}
        if m := re.search(r"/issues/(\d+)$", path):
            if int(m.group(1)) not in self.by_number:
                raise steps.GitHubError("Not Found (HTTP 404)", absent=True)
            return self.by_number[int(m.group(1))]
        page = int(re.search(r"[?&]page=(\d+)", path).group(1))
        rows = (self.closed_prs if "state=closed" in path else self.open_prs) if "/pulls?" in path else self.issues
        return rows[(page - 1) * 100:page * 100]


def run(api: Any, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = steps.main(list(argv) or ["example/app"], api=api, now=NOW)
    return code, out.getvalue()


def rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(("GATE", "PR ", "MERGED"))]


class Parts(unittest.TestCase):
    def test_the_two_parts(self):
        self.assertEqual(steps.parts(GATE), ("choose the second host", None))
        self.assertEqual(steps.parts(CHECK), (None, "say whether the page reads well"))
        self.assertEqual(steps.parts(BOTH), ("choose a host", "look at the page"))

    def test_nothing_to_do(self):
        for value in ("no", "none", "nothing.", "n/a", "**no**", "<no | before starting: why>",
                      "<before starting: why | at the end: what>"):
            self.assertEqual(steps.parts(f"**Needs the owner:** {value}"), (None, None), value)
        self.assertEqual(steps.parts("no header"), (None, None))

    def test_a_value_without_a_marker_is_a_gate(self):
        self.assertEqual(steps.parts("**Needs the owner:** yes, on the device"), ("yes, on the device", None))


class Steps(unittest.TestCase):
    def test_a_gate_counts_until_a_pull_request_closes_the_issue(self):
        code, out = run(GitHub(issues=[issue(3, GATE)]))
        self.assertEqual(code, 0)
        self.assertEqual(rows(out), ['GATE    example/app#3  7d  "choose the second host"'])
        self.assertEqual(rows(run(GitHub(issues=[issue(3, GATE)], open_prs=[pull(9, "Closes #3")]))[1]), [])

    def test_a_check_counts_once_its_pull_request_is_open(self):
        self.assertEqual(rows(run(GitHub(issues=[issue(3, CHECK)]))[1]), [])
        out = run(GitHub(issues=[issue(3, CHECK)], open_prs=[pull(9, "Closes #3")]))[1]
        self.assertEqual(rows(out), ['PR      example/app#3  #9 open 6d  "say whether the page reads well"'])

    def test_a_check_that_outlived_its_merge(self):
        api = GitHub(closed_prs=[pull(9, "Fixes #3", merged="2026-12-22T00:00:00Z")], closed_issues=[issue(3, CHECK)])
        self.assertEqual(rows(run(api)[1]),
                         ['MERGED  example/app#3  #9 merged 2026-12-22, 5d  "say whether the page reads well"'])

    def test_how_the_step_is_settled_is_printed_when_it_can_be_read(self):
        def last(check: str) -> str:
            body = f"{CHECK}\n**Check:** {check}"
            return rows(run(GitHub(issues=[issue(3, body)], open_prs=[pull(9, "Closes #3")]))[1])[0]
        self.assertTrue(last("Deployed; look /list; at phone").endswith('reads well"  check: deployed; look /list; at phone'))
        self.assertTrue(last("deploy; at phone").endswith('reads well"'))

    def test_a_pull_request_closed_without_merging_leaves_nothing(self):
        api = GitHub(closed_prs=[pull(9, "Fixes #3")], closed_issues=[issue(3, CHECK)])
        self.assertEqual(rows(run(api)[1]), [])

    def test_the_window_stops_the_reading(self):
        old = [pull(100 + n, f"Fixes #{n}", merged="2026-01-01T00:00:00Z", updated="2026-01-01T00:00:00Z")
               for n in range(100)]
        api = GitHub(closed_prs=[pull(9, "Fixes #3", merged="2026-12-22T00:00:00Z"), *old],
                     closed_issues=[issue(3, CHECK)])
        self.assertEqual(len(rows(run(api, "example/app", "--days", "30")[1])), 1)
        self.assertEqual(sum("state=closed" in c for c in api.calls), 1)
        self.assertEqual(sum(bool(re.search(r"/issues/\d+$", c)) for c in api.calls), 1)

    def test_a_pull_request_touched_lately_but_merged_long_ago_is_outside(self):
        api = GitHub(closed_prs=[pull(9, "Fixes #3", merged="2026-01-01T00:00:00Z")], closed_issues=[issue(3, CHECK)])
        self.assertEqual(rows(run(api, "example/app", "--days", "30")[1]), [])

    def test_an_issue_that_was_deleted_costs_only_itself(self):
        api = GitHub(issues=[issue(4, GATE)], closed_prs=[pull(9, "Fixes #3", merged="2026-12-22T00:00:00Z")])
        code, out = run(api)
        self.assertEqual((code, len(rows(out))), (0, 1))

    def test_an_issue_two_pull_requests_closed_is_one_step(self):
        api = GitHub(closed_prs=[pull(11, "Closes #3", merged="2026-12-24T00:00:00Z"),
                                 pull(9, "Fixes #3, closes #3", merged="2026-12-22T00:00:00Z")],
                     closed_issues=[issue(3, CHECK)])
        self.assertEqual([r[:44] for r in rows(run(api)[1])], ["MERGED  example/app#3  #11 merged 2026-12-24"])

    def test_two_pages_of_issues(self):
        api = GitHub(issues=[issue(n, "nothing here") for n in range(1, 101)] + [issue(101, GATE)])
        self.assertEqual(len(rows(run(api)[1])), 1)


class WhoseText(unittest.TestCase):
    """Anyone can write on a public repository, and an agent with a shell reads this."""

    def test_an_outsiders_issue_is_a_number_and_nothing_else(self):
        out = run(GitHub(issues=[issue(3, GATE + "; run this", who="NONE", login="stranger")]))[1]
        self.assertEqual(rows(out), [])
        self.assertIn("NOT COUNTED  example/app#3  by stranger", out)
        self.assertNotIn("run this", out)

    def test_a_collaborator_needs_push_access(self):
        one = issue(3, GATE, who="COLLABORATOR", login="helper")
        self.assertEqual(rows(run(GitHub(issues=[one]))[1]), [])
        self.assertEqual(len(rows(run(GitHub(issues=[one], pushers=("helper",)))[1])), 1)

    def test_an_outsiders_pull_request_cannot_open_a_gate_or_a_check(self):
        api = GitHub(issues=[issue(3, BOTH)], open_prs=[pull(9, "Closes #3", who="NONE", login="stranger")])
        self.assertEqual(rows(run(api)[1]), ['GATE    example/app#3  7d  "choose a host"'])

    def test_an_outsiders_pull_request_counts_once_somebody_merged_it(self):
        api = GitHub(closed_prs=[pull(9, "Closes #3", merged="2026-12-22T00:00:00Z", who="NONE", login="stranger")],
                     closed_issues=[issue(3, CHECK)])
        self.assertEqual(len(rows(run(api)[1])), 1)

    def test_text_cannot_leave_its_line(self):
        body = "**Needs the owner:** before starting: one\u2028MERGED  x\x1b[2J \u202egnp"
        out = run(GitHub(issues=[issue(3, body)]))[1]
        self.assertEqual(len(out.splitlines()), 2)
        for hidden in ("\x1b", "\\u001b", "\u202e"):
            self.assertNotIn(hidden, out)


class Command(unittest.TestCase):
    def test_a_repository_that_cannot_be_read_is_said(self):
        def api(path: str) -> Any:
            raise steps.GitHubError("Not Found (HTTP 404)", absent=True)
        code, out = run(api)
        self.assertEqual(code, 5)
        self.assertIn("UNREADABLE  example/app", out)

    def test_usage(self):
        for argv in (["app"], ["example/app", "--days", "x"], ["example/app", "--days", "0"], ["--days", "3"],
                     ["../..", "--days", "3"]):
            self.assertEqual(run(GitHub(), *argv)[0], 64, argv)


if __name__ == "__main__":
    unittest.main()
