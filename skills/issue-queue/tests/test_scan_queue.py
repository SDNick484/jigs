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

    def test_a_number_too_long_to_be_an_issue_is_no_reference(self):
        # int() raises on more than 4,300 digits, which let any pull request body stop the scan.
        long = "9" * 5000
        self.assertEqual(scan_queue.CLOSES.findall(f"Closes #{long}, fixes #12"), ["12"])
        self.assertEqual(scan_queue.ISSUE_REF.findall(f"after #{long} and #31"), ["31"])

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


def gh_error(code: int) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(1, "gh", stderr=f"gh: Not Found (HTTP {code})")


class FakeGh:
    """Answers scan_queue.gh(path). `tree` is the set of paths on the default branch, or None
    for a repository with no commits. `permissions` is what the permission endpoint answers per
    login; an exception in it is raised, and a login that is not in it gets a 404."""

    def __init__(self, issues, tree=frozenset(), pulls=(), repo=None, permissions=None):
        self.issues, self.tree, self.pulls = issues, tree, list(pulls)
        self.repo = {"default_branch": "main", **(repo or {})}
        self.permissions, self.permission_lookups = permissions or {}, []

    def absent(self, code: int):
        return gh_error(code)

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
        if path.startswith("repos/owner/repo/collaborators/") and path.endswith("/permission"):
            login = path.split("/")[4]
            self.permission_lookups.append(login)
            answer = self.permissions.get(login, self.absent(404))
            if isinstance(answer, Exception):
                raise answer
            return answer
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


class CheckLine(unittest.TestCase):
    """`Check:` says how a step at the end is settled. A tracker ignores a line it cannot read whole,
    so a word it does not know is worth a warning while the issue is still being written."""

    END = "**Runs after:** none\n**Needs the owner:** at the end: say whether the columns match\n"

    def test_every_word(self):
        words, unknown = scan_queue.check_words("deployed; up; managed; tag v1.2.0; look /board?place=desk; at phone")
        self.assertEqual(words, ["deployed", "up", "managed", "tag v1.2.0", "look /board?place=desk", "at phone"])
        self.assertEqual(unknown, [])

    def test_spelling_that_does_not_matter(self):
        # GitHub's editor ends lines with \\r\\n, and `.` in a pattern takes the \\r along.
        for end in ("", "\r"):
            self.assertEqual(scan_queue.check_words(" Deployed ;  `look   /Board`; At Phone; deployed. ; up" + end),
                             (["deployed", "look /Board", "at phone", "up"], []))

    def test_words_it_does_not_know(self):
        for word in ("deploy", "deployed now", "tag", "tag v1 v2", "tag ../x", "look", "look board",
                     "look https://app.example.com/board", "at", "at the phone", "at 3", "up?"):
            self.assertEqual(scan_queue.check_words(f"deployed; {word}"), (["deployed"], [word]), word)

    def test_no_line_and_a_template_are_nothing(self):
        for line in (None, "", " ; ", "<deployed; look /path; at phone>"):
            self.assertEqual(scan_queue.check_words(line), ([], []), line)

    def test_the_header_does_not_reach_into_the_next_line(self):
        self.assertIsNone(scan_queue.HEADER["check"].search("**Check:**\n\n## Goal"))

    def problems(self, body: str) -> tuple[list[str], str]:
        fake = FakeGh([prompt(2, body)])
        return json.loads(scan(fake, "--json"))["prompts"][0]["check_problems"], scan(fake)

    def test_a_good_line_is_printed_and_quiet(self):
        problems, out = self.problems(self.END + "**Check:** deployed; look /board; at phone")
        self.assertEqual(problems, [])
        self.assertIn("check: deployed; look /board; at phone", out)
        self.assertNotIn("!! Check", out)

    def test_a_word_it_does_not_know_is_flagged(self):
        problems, out = self.problems(self.END + "**Check:** deploy; look /board")
        self.assertEqual(len(problems), 1)
        self.assertIn('!! Check: "deploy" is not one of the words', out)

    def test_a_step_nobody_will_look_at_is_noted(self):
        note = "closes without the owner"
        self.assertIn(note, self.problems(self.END + "**Check:** deployed; up")[1])
        for check in ("deployed; look /board", "deployed; at phone", "deploy", "deployed; deploy"):
            self.assertNotIn(note, self.problems(self.END + f"**Check:** {check}")[1], check)

    def test_a_line_with_no_step_at_the_end_is_flagged(self):
        for owner in ("no", "before starting: choose a host"):
            problems, _ = self.problems(f"**Runs after:** none\n**Needs the owner:** {owner}\n**Check:** deployed")
            self.assertEqual(len(problems), 1, owner)
            self.assertIn("at the end", problems[0])

    def test_an_issue_without_the_line_is_as_before(self):
        problems, out = self.problems(self.END)
        self.assertEqual(problems, [])
        self.assertNotIn("!! Check", out)


class Authors(unittest.TestCase):
    """Anyone can open an issue on a public repository; only one from someone who can push is a
    prompt to run. A member or a collaborator may have read access only."""

    OUTSIDE = "**Needs the owner:** no\nText from outside, edits `other.py`."

    def test_only_people_who_can_push_are_in_the_queue(self):
        kinds = ["OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE", None]
        fake = FakeGh([prompt(n, BODY, kind, f"author-{n}") for n, kind in enumerate(kinds, 1)], tree={PLAN},
                      permissions={"author-2": {"permission": "write"}, "author-3": {"permission": "admin"}})
        data = json.loads(scan(fake, "--json"))
        self.assertEqual([r["number"] for r in data["prompts"]], [1, 2, 3])
        self.assertEqual([o["number"] for o in data["prompts_from_outside"]], [4, 5, 6, 7])
        # The owner needs no lookup, and an outsider gets none.
        self.assertEqual(fake.permission_lookups, ["author-2", "author-3"])

    def test_a_member_or_collaborator_who_cannot_push_is_left_out(self):
        refused = {
            "read": {"permission": "read", "role_name": "read"},
            "triage": {"permission": "read", "role_name": "triage"},
            "none": {"permission": "none"},
            "no permission in the answer": {},
            "an empty answer": [],
            "not found": gh_error(404),
            "not allowed to ask": gh_error(403),
        }
        for kind in ("MEMBER", "COLLABORATOR"):
            for name, answer in refused.items():
                with self.subTest(association=kind, answer=name):
                    fake = FakeGh([prompt(1, BODY), prompt(2, self.OUTSIDE, kind, "someone")], tree={PLAN},
                                  permissions={"someone": answer})
                    data = json.loads(scan(fake, "--json"))
                    self.assertEqual([r["number"] for r in data["prompts"]], [1])
                    self.assertEqual(data["prompts_from_outside"], [{"number": 2, "author": "someone"}])
                    out = scan(fake)
                    self.assertIn("#2 has a Prompt: title but its author, someone, is not known to have push access", out)
                    self.assertNotIn("Text from outside", out)
                    self.assertNotIn("other.py", out)

    def test_an_author_the_api_does_not_name_is_left_out(self):
        issue = {**prompt(1, BODY, "MEMBER"), "user": None}
        data = json.loads(scan(FakeGh([issue], tree={PLAN}), "--json"))
        self.assertEqual(data["prompts"], [])
        self.assertEqual(data["prompts_from_outside"], [{"number": 1, "author": "unknown"}])

    def test_the_permission_is_asked_once_per_author(self):
        fake = FakeGh([prompt(n, BODY, "MEMBER", "someone") for n in (1, 2, 3)], tree={PLAN},
                      permissions={"someone": {"permission": "write", "role_name": "maintain"}})
        data = json.loads(scan(fake, "--json"))
        self.assertEqual([r["number"] for r in data["prompts"]], [1, 2, 3])
        self.assertEqual(fake.permission_lookups, ["someone"])

    def test_an_outside_prompt_is_named_and_its_text_is_not_printed(self):
        fake = FakeGh([prompt(1, BODY), prompt(2, self.OUTSIDE, "NONE", "someone")], tree={PLAN})
        out = scan(fake)
        self.assertIn("owner/repo: 1 open prompt issue(s)", out)
        self.assertIn("#2 has a Prompt: title but its author, someone, is not known to have push access", out)
        self.assertNotIn("Text from outside", out)
        self.assertNotIn("other.py", out)

    def test_nothing_is_printed_when_every_author_is_trusted(self):
        self.assertNotIn("push access", scan(FakeGh([prompt(1, BODY)], tree={PLAN})))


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


def pull(number: int, body: str, association: str | None = "OWNER", head: str | None = "owner/repo",
         kind: str = "User") -> dict:
    """An open pull request. `head` is the repository its branch is in, None when that is gone."""
    pr = {"number": number, "body": body, "user": {"login": f"author-{number}", "type": kind},
          "head": {"ref": "work", "repo": head and {"full_name": head}},
          "base": {"ref": "main", "repo": {"full_name": "owner/repo"}}}
    return pr if association is None else {**pr, "author_association": association}


class PullRequestStanding(unittest.TestCase):
    """Whether an issue is being worked, and whether another may start from that work, are two
    questions: a worktree made from a pull request's branch installs and runs what is in it."""

    FORK = "someone/repo"
    NEXT = "**Runs after:** none\n**Builds on:** #12\n**Needs the owner:** no"

    def scan(self, *pulls: dict) -> tuple[dict, str]:
        fake = FakeGh([prompt(12, BODY), prompt(13, self.NEXT)], tree={PLAN}, pulls=pulls)
        return json.loads(scan(fake, "--json")), scan(fake)

    def assert_in_progress_not_a_base(self, pr: dict, why: str):
        data, out = self.scan(pr)
        self.assertEqual(data["prompts"][0]["open_pr"], [40])
        self.assertEqual(data["prompts"][0]["open_pr_never_a_base"], [40])
        self.assertEqual(data["prs_never_a_base"], [{"number": 40, "closes": [12], "in_progress": True, "why": why}])
        self.assertIn(f"PR #40 (closes #12) is never a base: {why}. Do not start work from its branch. "
                      "It counts as work in progress.", out)
        self.assertIn("already has open PR(s): [40]; never a base: [40]", out)

    def assert_not_counted(self, pr: dict):
        data, out = self.scan(pr)
        why = "its author, author-40, is not a collaborator"
        self.assertEqual(data["prompts"][0]["open_pr"], [])
        self.assertEqual(data["prompts"][0]["open_pr_never_a_base"], [])
        self.assertEqual(data["prs_never_a_base"], [{"number": 40, "closes": [12], "in_progress": False, "why": why}])
        self.assertIn(f"PR #40 (closes #12) is never a base: {why}. Do not start work from its branch. "
                      "Not counted as work in progress.", out)
        self.assertNotIn("already has open PR(s)", out)

    def test_a_branch_here_from_someone_who_can_push_is_in_progress_and_a_base(self):
        for kind in ("OWNER", "MEMBER", "COLLABORATOR"):
            with self.subTest(association=kind):
                data, out = self.scan(pull(40, "Closes #12", kind))
                self.assertEqual(data["prompts"][0]["open_pr"], [40])
                self.assertEqual(data["prompts"][0]["open_pr_never_a_base"], [])
                self.assertEqual(data["prs_never_a_base"], [])
                self.assertIn("already has open PR(s): [40]\n", out)
                self.assertNotIn("never a base", out)

    def test_a_pr_from_a_fork_is_never_a_base(self):
        for kind in ("OWNER", "MEMBER", "COLLABORATOR"):
            with self.subTest(association=kind):
                self.assert_in_progress_not_a_base(
                    pull(40, "Closes #12", kind, self.FORK), "its branch is not in this repository")
        for kind in ("CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE", None):
            with self.subTest(association=kind):
                self.assert_not_counted(pull(40, "Closes #12", kind, self.FORK))

    def test_a_pr_whose_fork_was_deleted_is_read_as_a_fork(self):
        self.assert_in_progress_not_a_base(
            pull(40, "Closes #12", "COLLABORATOR", None), "its branch is not in this repository")
        self.assert_not_counted(pull(40, "Closes #12", "NONE", None))

    def test_a_bots_branch_here_is_in_progress_and_never_a_base(self):
        for kind in ("CONTRIBUTOR", "NONE", None):
            with self.subTest(association=kind):
                self.assert_in_progress_not_a_base(pull(40, "Fixes #12", kind, kind="Bot"), "a bot opened it")

    def test_a_bots_pr_from_a_fork_is_an_outsiders(self):
        self.assert_not_counted(pull(40, "Fixes #12", "NONE", self.FORK, kind="Bot"))

    def test_an_outsiders_pr_does_not_hide_or_replace_the_real_one(self):
        data, _ = self.scan(pull(40, "Closes #12"), pull(41, "Closes #12", "NONE", self.FORK))
        self.assertEqual(data["prompts"][0]["open_pr"], [40])
        self.assertEqual(data["prompts"][0]["open_pr_never_a_base"], [])
        self.assertEqual([p["number"] for p in data["prs_never_a_base"]], [41])

    def test_a_pr_that_closes_nothing_is_listed_only_when_a_prompt_names_it(self):
        fork = pull(40, "A small fix", "NONE", self.FORK)
        self.assertEqual(self.scan(fork)[0]["prs_never_a_base"], [])
        out = scan(FakeGh([prompt(13, self.NEXT.replace("#12", "#40"))], pulls=[fork]))
        self.assertIn("PR #40 is never a base: its author, author-40, is not a collaborator", out)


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
