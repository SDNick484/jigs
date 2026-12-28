"""evidence.py against made-up GitHub answers. No network and no gh."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "evidence.py"
spec = importlib.util.spec_from_file_location("evidence", SCRIPT)
evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence)

MERGE, RUNNING = "a" * 40, "b" * 40
MERGED = {"number": 7, "state": "closed", "merged_at": "2026-12-20T10:00:00Z", "merge_commit_sha": MERGE,
          "base": {"ref": "main"}}


class Answers:
    """Answers by path. A value that is an exception is raised; a path not listed is a 404."""

    def __init__(self, **by_path: Any) -> None:
        self.by_path = {k.replace("__", "/"): v for k, v in by_path.items()}
        self.calls: list[str] = []

    def set(self, path: str, value: Any) -> "Answers":
        self.by_path[path] = value
        return self

    def __call__(self, path: str) -> Any:
        self.calls.append(path)
        value = self.by_path.get(path, evidence.GitHubError("Not Found (HTTP 404)", absent=True))
        if isinstance(value, Exception):
            raise value
        return value


def run(*argv: str, api: Any = None, health: Any = None) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = evidence.main(list(argv), api=api or Answers(), health=health or (lambda url: (None, "not asked")))
    return code, out.getvalue()


def pulls(pr: dict[str, Any], status: str | Exception = "ahead") -> Answers:
    answer = status if isinstance(status, Exception) else {"status": status}
    return Answers().set("repos/example/app/pulls/7", pr).set(
        f"repos/example/app/compare/{MERGE}...{RUNNING}", answer)


class Contains(unittest.TestCase):
    def ask(self, api: Answers) -> tuple[int, str]:
        return run("contains", "example/app", "7", "--running", RUNNING, api=api)

    def test_the_running_commit_has_the_merge(self):
        for status in ("ahead", "identical"):
            code, out = self.ask(pulls(MERGED, status))
            self.assertEqual((code, out.split()[0]), (0, "MET"))
            self.assertIn("aaaaaaa", out)

    def test_the_merge_is_not_in_the_running_commit(self):
        for status in ("behind", "diverged"):
            code, out = self.ask(pulls(MERGED, status))
            self.assertEqual((code, out.split()[0]), (1, "NOT_MET"))

    def test_an_open_pull_request_is_not_met_without_a_compare(self):
        api = pulls({**MERGED, "state": "open", "merged_at": None, "merge_commit_sha": MERGE})
        code, out = self.ask(api)
        self.assertEqual(code, 1)
        self.assertIn("not merged", out)
        self.assertEqual(len(api.calls), 1)

    def test_a_commit_github_does_not_know_is_unknown_not_a_no(self):
        code, out = self.ask(pulls(MERGED, evidence.GitHubError("Not Found (HTTP 404)", absent=True)))
        self.assertEqual((code, out.split()[0]), (2, "UNKNOWN"))

    def test_a_network_failure_is_unknown(self):
        api = Answers().set("repos/example/app/pulls/7", evidence.GitHubError("could not connect"))
        code, out = self.ask(api)
        self.assertEqual((code, out.split()[0]), (2, "UNKNOWN"))

    def test_the_running_commit_can_come_from_a_health_url(self):
        code, out = run("contains", "example/app", "7", "--health", "https://app.example.com/healthz",
                        api=pulls(MERGED), health=lambda url: (RUNNING, ""))
        self.assertEqual(code, 0)
        self.assertIn("app.example.com", out)

    def test_a_health_url_that_reports_nothing_is_unknown(self):
        code, out = run("contains", "example/app", "7", "--health", "https://app.example.com/healthz",
                        api=pulls(MERGED), health=lambda url: (None, "HTTP 403"))
        self.assertEqual(code, 2)
        self.assertIn("HTTP 403", out)

    def test_usage(self):
        for argv in (("contains", "example/app", "7"), ("contains", "app", "7", "--running", RUNNING),
                     ("contains", "example/app", "x", "--running", RUNNING),
                     ("contains", "example/app", "7", "--running", "main"), ("nonsense",), ()):
            self.assertEqual(run(*argv)[0], 64, argv)


class Tag(unittest.TestCase):
    def test_present_and_absent(self):
        api = Answers().set("repos/example/app/git/ref/tags/v1.2.0", {"ref": "refs/tags/v1.2.0"}).set(
            "repos/example/app", {"default_branch": "main"})
        self.assertEqual(run("tag", "example/app", "v1.2.0", api=api)[0], 0)
        code, out = run("tag", "example/app", "v9.9.9", api=api)
        self.assertEqual((code, out.split()[0]), (1, "NOT_MET"))

    def test_a_repository_that_cannot_be_read_is_unknown(self):
        self.assertEqual(run("tag", "example/gone", "v1.2.0")[0], 2)

    def test_a_tag_name_cannot_choose_another_path(self):
        for name in ("../../user", "v1 2", "-x", "v1?x=1"):
            self.assertEqual(run("tag", "example/app", name)[0], 64, name)


RULES = [{"type": "deletion"}, {"type": "required_status_checks", "parameters": {
    "required_status_checks": [{"context": "test"}, {"context": "lint"}]}}]


class Required(unittest.TestCase):
    def api(self, rules: Any, protection: Any = None) -> Answers:
        branch = {"protection": {"required_status_checks": {"contexts": protection or []}}}
        return (Answers().set("repos/example/app", {"default_branch": "main"})
                .set("repos/example/app/rules/branches/main", rules)
                .set("repos/example/app/branches/main", branch))

    def test_every_named_check_is_required(self):
        code, out = run("required", "example/app", "test", "lint", api=self.api(RULES))
        self.assertEqual((code, out.split()[0]), (0, "MET"))

    def test_classic_protection_counts_too(self):
        self.assertEqual(run("required", "example/app", "build", api=self.api([], ["build"]))[0], 0)

    def test_the_missing_ones_are_named(self):
        code, out = run("required", "example/app", "test", "container", api=self.api(RULES))
        self.assertEqual(code, 1)
        self.assertIn("container", out)

    def test_rules_that_cannot_be_read_are_unknown(self):
        self.assertEqual(run("required", "example/app", "test",
                             api=self.api(evidence.GitHubError("HTTP 500")))[0], 2)


class Alerts(unittest.TestCase):
    PATH = "repos/example/app/dependabot/alerts?per_page=1"

    def test_on_off_and_not_allowed(self):
        self.assertEqual(run("alerts", "example/app", api=Answers().set(self.PATH, []))[0], 0)
        off = evidence.GitHubError("Dependabot alerts are disabled for this repository. (HTTP 403)")
        self.assertEqual(run("alerts", "example/app", api=Answers().set(self.PATH, off))[0], 1)
        no = evidence.GitHubError("Resource not accessible by integration (HTTP 403)")
        self.assertEqual(run("alerts", "example/app", api=Answers().set(self.PATH, no))[0], 2)


class Identity(unittest.TestCase):
    """A repository that was started again reuses its issue numbers for other things."""

    def api(self, created: str) -> Answers:
        return Answers().set("repos/example/app/issues/7", {"number": 7, "created_at": created, "title": "A title"})

    def ask(self, created: str, since: str) -> tuple[int, str]:
        return run("identity", "example/app", "7", "--since", since, api=self.api(created))

    def test_an_issue_older_than_the_step(self):
        self.assertEqual(self.ask("2026-12-01T00:00:00Z", "2026-12-03T19:51:56Z")[0], 0)

    def test_an_issue_younger_than_the_step_is_another_one(self):
        code, out = self.ask("2026-12-09T04:14:52Z", "2026-12-03T19:51:56Z")
        self.assertEqual((code, out.split()[0]), (1, "NOT_MET"))
        self.assertIn("different issue", out)

    def test_a_bare_date_means_the_whole_day(self):
        self.assertEqual(self.ask("2026-12-03T23:00:00Z", "2026-12-03")[0], 0)

    def test_offsets_are_compared_as_instants(self):
        self.assertEqual(self.ask("2026-12-04T03:00:00Z", "2026-12-03T20:00:00-08:00")[0], 0)

    def test_the_title_is_not_printed(self):
        self.assertNotIn("A title", self.ask("2026-12-09T04:14:52Z", "2026-12-03")[1])

    def test_a_missing_issue_is_unknown(self):
        self.assertEqual(run("identity", "example/app", "8", "--since", "2026-12-03")[0], 2)


if __name__ == "__main__":
    unittest.main()
