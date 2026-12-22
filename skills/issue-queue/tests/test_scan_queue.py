"""scan_queue.py: decoding paginated API output, and the patterns the plan relies on."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_queue.py"
spec = importlib.util.spec_from_file_location("scan_queue", SCRIPT)
scan_queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scan_queue)


class ParsePages(unittest.TestCase):
    def test_single_object(self):
        self.assertEqual(scan_queue.parse_pages('{"number": 3}\n'), {"number": 3})

    def test_single_page(self):
        self.assertEqual(scan_queue.parse_pages('[{"n": 1}, {"n": 2}]'), [{"n": 1}, {"n": 2}])

    def test_pages_back_to_back_and_newline_separated(self):
        self.assertEqual(scan_queue.parse_pages('[{"n": 1}][{"n": 2}]\n[{"n": 3}]'), [{"n": 1}, {"n": 2}, {"n": 3}])

    def test_empty_pages(self):
        self.assertEqual(scan_queue.parse_pages("[][]"), [])

    def test_a_body_containing_the_page_separator_is_left_alone(self):
        # The old join replaced "][" everywhere, which turned this body into "- [x,docs](...)".
        body = "- [x][docs](https://example.com) and a[0][1]\n]\n[ on two lines"
        pages = json.dumps([{"body": body}]) + json.dumps([{"body": "second"}])
        self.assertEqual(scan_queue.parse_pages(pages), [{"body": body}, {"body": "second"}])

    def test_mixed_documents_are_refused(self):
        with self.assertRaises(ValueError):
            scan_queue.parse_pages('[1]{"a": 2}')


class Patterns(unittest.TestCase):
    def test_owner_gate_needs_more_than_the_word_owner(self):
        self.assertIsNone(scan_queue.OWNER_GATE.search("the owner's devices run older firmware"))
        self.assertIsNotNone(scan_queue.OWNER_GATE.search("It needs the owner present for the physical steps"))
        self.assertIsNotNone(scan_queue.OWNER_GATE.search("Before starting, check with the owner"))

    def test_issue_refs_skip_paths_and_words(self):
        self.assertEqual(scan_queue.ISSUE_REF.findall("after #31, see other/repo#16 and abc#7"), ["31"])

    def test_header_lines(self):
        body = "**Suggested model:** Sonnet. small\n**Runs after:** #31 (why)\n**Needs the owner:** no\n"
        self.assertEqual(scan_queue.HEADER["runs_after"].search(body).group(1).strip(), "#31 (why)")
        self.assertEqual(scan_queue.HEADER["needs_owner"].search(body).group(1).strip(), "no")

    def test_tier_is_read_from_a_tier_word_or_from_any_harness_model_name(self):
        cases = {
            "heavy. new subsystem": "heavy",
            "standard. well bounded": "standard",
            "fast. a one-line edit a test proves": "fast",
            "Opus. tricky concurrency": "heavy",
            "Sonnet 5.5. checklist work": "standard",
            "Haiku. small edit": "fast",
            "Gemini Pro (`pro`). new subsystem": "heavy",
            "Gemini Flash. bounded": "standard",
            "Gemini Flash-Lite (`flash_lite`). scaffold": "fast",
            "gpt-5.4 (high). refusals": "heavy",
            "gpt-5.4 (medium). bounded": "standard",
            "gpt-5.4-mini (low). scaffold": "fast",
        }
        for line, tier in cases.items():
            self.assertEqual(scan_queue.tier_of(line), tier, line)

    def test_tier_uses_the_first_model_named_and_ignores_the_reason(self):
        self.assertEqual(scan_queue.tier_of("Sonnet or Opus. bounded, but a fast path is touched"), "standard")
        self.assertEqual(scan_queue.tier_of("standard. the heavy lifting is already merged"), "standard")

    def test_tier_is_none_when_nothing_is_recognised(self):
        self.assertIsNone(scan_queue.tier_of("whatever is cheapest"))
        self.assertIsNone(scan_queue.tier_of(None))

    def test_doc_words_match_agent_rules_files_across_harnesses(self):
        body = "Updates README, CHANGELOG, CLAUDE.md, AGENTS.md, and GEMINI.md."
        self.assertEqual(
            set(scan_queue.DOC_WORDS.findall(body)),
            {"README", "CHANGELOG", "CLAUDE.md", "AGENTS.md", "GEMINI.md"},
        )


class FakeGh:
    """Answers scan_queue.gh(path). `tree` is the set of paths on the default branch, or None
    for a repository with no commits."""

    def __init__(self, issues, tree=frozenset(), pulls=(), repo=None):
        self.issues, self.tree, self.pulls = issues, tree, list(pulls)
        self.repo = {"default_branch": "main", **(repo or {})}

    def absent(self, code: int):
        return subprocess.CalledProcessError(1, "gh", stderr=f"gh: Not Found (HTTP {code})")

    def __call__(self, path: str):
        if path == "repos/owner/repo":
            return self.repo
        if path == "repos/owner/repo/branches/main":
            if self.tree is None:
                raise self.absent(404)
            return {"name": "main"}
        if "/contents/" in path:
            if path.split("/contents/")[1].split("?")[0] not in self.tree:
                raise self.absent(404)
            return {"type": "file"}
        if "/issues?" in path:
            return self.issues
        if "/pulls?" in path:
            return self.pulls
        raise self.absent(404)


def prompt(number: int, body: str, association: str | None = "OWNER", login: str = "owner") -> dict:
    issue = {"number": number, "title": f"Prompt: task {number}", "body": body, "state": "open", "labels": [],
             "user": {"login": login}}
    return issue if association is None else {**issue, "author_association": association}


def scan(fake: FakeGh, *flags: str) -> str:
    out = io.StringIO()
    with mock.patch.object(scan_queue, "gh", fake), mock.patch.object(sys, "argv", ["scan_queue.py", "owner/repo", *flags]):
        with contextlib.redirect_stdout(out):
            scan_queue.main()
    return out.getvalue()


PLAN = "docs/plans/core.md"
BODY = f"Implement Task 2 of `{PLAN}`. Creates `guards.py` and `tests/test_guards.py`; adds a README row."


class DefaultBranch(unittest.TestCase):
    def test_empty_repository_is_reported_and_every_cited_doc_is_missing(self):
        out = scan(FakeGh([prompt(2, BODY)], tree=None))
        self.assertIn("default branch: none", out)
        self.assertIn(f"cited but not on main: {PLAN}", out)

    def test_a_cited_plan_that_is_not_on_the_branch_is_flagged(self):
        out = scan(FakeGh([prompt(2, BODY)], tree={"README.md"}))
        self.assertIn("default branch: main", out)
        self.assertIn(f"cited but not on main: {PLAN}", out)

    def test_a_seeded_repository_is_quiet(self):
        out = scan(FakeGh([prompt(2, BODY)], tree={PLAN}))
        self.assertNotIn("cited but not on", out)

    def test_files_the_issue_will_create_are_not_treated_as_cited_documents(self):
        data = json.loads(scan(FakeGh([prompt(2, BODY)], tree={PLAN}), "--json"))
        self.assertEqual(data["default_branch"], {"name": "main", "exists": True})
        self.assertEqual(data["prompts"][0]["docs_not_on_default_branch"], [])
        self.assertIn("guards.py", data["prompts"][0]["files"])

    def test_a_failure_that_is_not_an_answer_is_raised(self):
        def broken(path: str):
            if path == "repos/owner/repo":
                return {"default_branch": "main"}
            raise subprocess.CalledProcessError(1, "gh", stderr="gh: connection refused")
        with self.assertRaises(subprocess.CalledProcessError):
            scan(broken)

    def test_builds_on_header_is_read(self):
        body = "**Runs after:** none\n**Builds on:** #1 (uses its schema)\n**Needs the owner:** no"
        self.assertEqual(scan_queue.HEADER["builds_on"].search(body).group(1).strip(), "#1 (uses its schema)")


class Authors(unittest.TestCase):
    """Anyone can open an issue on a public repository; only a collaborator's is a prompt to run."""

    OUTSIDE = "**Needs the owner:** no\nText from outside, edits `other.py`."

    def test_only_people_who_can_push_are_in_the_queue(self):
        kinds = ["OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE", None]
        fake = FakeGh([prompt(n, BODY, kind) for n, kind in enumerate(kinds, 1)], tree={PLAN})
        data = json.loads(scan(fake, "--json"))
        self.assertEqual([r["number"] for r in data["prompts"]], [1, 2, 3])
        self.assertEqual([o["number"] for o in data["prompts_from_outside"]], [4, 5, 6, 7])

    def test_an_outside_prompt_is_named_and_its_text_is_not_printed(self):
        fake = FakeGh([prompt(1, BODY), prompt(2, self.OUTSIDE, "NONE", "someone")], tree={PLAN})
        out = scan(fake)
        self.assertIn("owner/repo: 1 open prompt issue(s)", out)
        self.assertIn("#2 has a Prompt: title but its author, someone, is not a collaborator", out)
        self.assertNotIn("Text from outside", out)
        self.assertNotIn("other.py", out)

    def test_nothing_is_printed_when_every_author_is_trusted(self):
        self.assertNotIn("not a collaborator", scan(FakeGh([prompt(1, BODY)], tree={PLAN})))


class PullRequestBases(unittest.TestCase):
    """A pull request opened against another one's branch never reaches the default branch."""

    PULLS = [
        {"number": 28, "body": "Closes #2", "base": {"ref": "main"}},
        {"number": 29, "body": "Closes #3", "base": {"ref": "claude/first"}},
    ]

    def test_an_open_pr_against_another_branch_is_flagged(self):
        out = scan(FakeGh([prompt(2, BODY)], tree={PLAN}, pulls=self.PULLS))
        self.assertIn("PR #29 is opened against claude/first, not main", out)
        self.assertNotIn("PR #28 is opened against", out)

    def test_json_lists_them(self):
        data = json.loads(scan(FakeGh([prompt(2, BODY)], tree={PLAN}, pulls=self.PULLS), "--json"))
        self.assertEqual(data["prs_off_default_branch"], [{"number": 29, "base": "claude/first"}])

    def test_nothing_is_printed_when_every_pr_targets_the_default_branch(self):
        out = scan(FakeGh([prompt(2, BODY)], tree={PLAN}, pulls=self.PULLS[:1]))
        self.assertNotIn("is opened against", out)


class DeleteBranchesOnMerge(unittest.TestCase):
    """The setting the plan suggests when a run stacks: with it on, GitHub moves a pull request off a
    branch that was deleted on merge. GitHub shows it only to a token that can administer the repository."""

    def test_each_answer_is_printed(self):
        for setting, line in ((True, "delete branches on merge: on\n"),
                              (False, "delete branches on merge: off. If this run stacks, suggest"),
                              (None, "delete branches on merge: unknown")):
            with self.subTest(setting=setting):
                repo = {} if setting is None else {"delete_branch_on_merge": setting}
                self.assertIn(line, scan(FakeGh([prompt(2, BODY)], tree={PLAN}, repo=repo)))

    def test_it_is_printed_for_an_empty_repository_too(self):
        out = scan(FakeGh([prompt(2, BODY)], tree=None, repo={"delete_branch_on_merge": False}))
        self.assertIn("delete branches on merge: off", out)

    def test_json_carries_it(self):
        data = json.loads(scan(FakeGh([prompt(2, BODY)], tree={PLAN}, repo={"delete_branch_on_merge": False}),
                               "--json"))
        self.assertIs(data["delete_branch_on_merge"], False)


class Overlaps(unittest.TestCase):
    """A plan-built queue names its source directory and base commit in every issue."""

    def queue(self, n: int = 26) -> FakeGh:
        bodies = [f"Work in `src` from `abc1234`. Edits `mod_{i}.py`." for i in range(n)]
        if n > 9:
            bodies[3] += " Rests on `H-SCAN`."
            bodies[9] += " Checks `H-SCAN`; also edits `mod_3.py`."
        return FakeGh([prompt(i + 1, b) for i, b in enumerate(bodies)])

    def test_names_in_most_issues_are_listed_once_and_left_out_of_the_pairs(self):
        out = scan(self.queue()).split("Overlaps between issues")[1]
        self.assertIn("src (26 of 26)", out)
        self.assertIn("abc1234 (26 of 26)", out)
        pairs = [ln for ln in out.splitlines() if " & " in ln]
        self.assertEqual(pairs, ["  #4 & #10  files: mod_3.py; identifiers: H-SCAN"])

    def test_json_carries_the_same_split(self):
        data = json.loads(scan(self.queue(), "--json"))
        self.assertEqual(data["in_most_issues"]["identifiers"], {"abc1234": 26, "src": 26})
        self.assertEqual([o["issues"] for o in data["overlaps"]], [[4, 10]])

    def test_a_small_queue_keeps_every_shared_name_in_its_pairs(self):
        out = scan(self.queue(3))
        self.assertNotIn("in most issues", out)
        self.assertEqual(sum(" & " in ln for ln in out.splitlines()), 3)

    def test_a_file_most_issues_edit_is_listed_with_its_count(self):
        fake = FakeGh([prompt(i, "Adds a row to `README.md`." if i < 4 else "Edits `x.py`.") for i in range(1, 6)])
        out = scan(fake)
        self.assertIn("README.md (3 of 5)", out)


if __name__ == "__main__":
    unittest.main()
