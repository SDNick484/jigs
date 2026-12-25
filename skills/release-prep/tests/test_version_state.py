"""version_state.py against small git repositories built in a temporary directory (no network, no gh)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("version_state", SCRIPTS / "version_state.py")
version_state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(version_state)

ENV = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]

PYPROJECT = '[project]\nname = "demo"\nversion = "{v}"\n'
DYNAMIC = ('[project]\nname = "demo"\ndynamic = ["version"]\n'
           '[tool.setuptools.dynamic]\nversion = { attr = "demo.__version__" }\n')
CHANGELOG = "# Changelog\n\n## [Unreleased]\n{unreleased}\n## [{v}] - 2026-01-01\n\n### Added\n\n- first\n"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *ENV, *args], check=True, capture_output=True, text=True).stdout


def make_repo(root: Path, name: str = "demo") -> Path:
    repo = root / name
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    return repo


def commit(repo: Path, files: dict[str, str], message: str = "change") -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def released(repo: Path, v: str = "1.2.0", unreleased: str = "") -> None:
    """A repository whose files all say v and whose tag says v."""
    commit(repo, {"pyproject.toml": PYPROJECT.format(v=v),
                  "src/demo/__init__.py": f'__version__ = "{v}"\n',
                  "CHANGELOG.md": CHANGELOG.format(v=v, unreleased=unreleased)}, f"Release {v}")
    git(repo, "tag", f"v{v}")


def green(slug: str, branch: str) -> tuple[str, str, str]:
    return "GREEN", "", "ref:main head abc1234  checks=3 failed=0 pending=0 requeue=0"


def state(repo: Path, ci=green, **kw) -> dict:
    return version_state.build(repo, slug="owner/demo", ci=ci, **kw)


def run(*argv: str, ci=green) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = version_state.main(list(argv), ci=ci)
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.root)


class Agreement(Base):
    def test_versions_agree_with_commits_since_the_tag(self):
        released(self.repo)
        commit(self.repo, {"a.txt": "1"}, "Add a")
        commit(self.repo, {"b.txt": "2"}, "Add b")
        r = state(self.repo)
        self.assertEqual(r["state"], "READY")
        self.assertTrue(r["agree"])
        self.assertEqual(r["version"], "1.2.0")
        self.assertEqual({p["kind"] for p in r["places"]}, {"package metadata", "module constant", "changelog"})
        self.assertEqual((r["tag"], r["relation"]), ("v1.2.0", "same"))
        self.assertEqual([c.split(" ", 1)[1] for c in r["commits"]], ["Add b", "Add a"])
        self.assertEqual(r["stop"], [])

    def test_versions_disagree(self):
        released(self.repo)
        commit(self.repo, {"src/demo/__init__.py": '__version__ = "1.1.0"\n'}, "Stale constant")
        r = state(self.repo)
        self.assertEqual(r["state"], "BLOCKED")
        self.assertFalse(r["agree"])
        self.assertTrue(any("src/demo/__init__.py says 1.1.0" in s and "pyproject.toml [project] says 1.2.0" in s
                            for s in r["stop"]))

    def test_dynamic_version_is_read_from_the_constant_and_noted(self):
        commit(self.repo, {"pyproject.toml": DYNAMIC, "src/demo/__init__.py": '__version__ = "0.3.0"\n'})
        r = state(self.repo)
        self.assertEqual([p["where"] for p in r["places"]], ["src/demo/__init__.py"])
        self.assertTrue(any("dynamic, read from demo.__version__" in n for n in r["notes"]))

    def test_manifests_are_places_and_a_stale_one_disagrees(self):
        commit(self.repo, {
            ".claude-plugin/plugin.json": json.dumps({"name": "x", "version": "2.0.0"}),
            ".claude-plugin/marketplace.json": json.dumps({"plugins": [{"name": "x", "version": "1.9.0"}]}),
            "package.json": json.dumps({"name": "x", "version": "2.0.0"}),
        })
        r = state(self.repo)
        self.assertEqual(r["state"], "BLOCKED")
        self.assertEqual(sorted(p["where"] for p in r["places"]),
                         [".claude-plugin/marketplace.json plugins[0]", ".claude-plugin/plugin.json", "package.json"])

    def test_a_manifest_without_a_version_is_not_a_place(self):
        commit(self.repo, {".claude-plugin/plugin.json": json.dumps({"name": "x"})})
        self.assertEqual(state(self.repo)["places"], [])

    def test_the_changelog_heading_is_a_place(self):
        released(self.repo)
        commit(self.repo, {"CHANGELOG.md": CHANGELOG.format(v="1.1.0", unreleased="")}, "Wrong heading")
        r = state(self.repo)
        self.assertEqual(r["state"], "BLOCKED")
        self.assertTrue(any("CHANGELOG.md newest heading says 1.1.0" in s for s in r["stop"]))

    def test_tests_and_vendored_files_are_not_places(self):
        released(self.repo)
        commit(self.repo, {"tests/__init__.py": '__version__ = "9.9.9"\n', "docs/package.json": '{"version": "9.9.9"}'})
        self.assertTrue(state(self.repo)["agree"])


class Tags(Base):
    def test_no_tag_yet(self):
        commit(self.repo, {"pyproject.toml": PYPROJECT.format(v="0.1.0")})
        commit(self.repo, {"a.txt": "1"})
        r = state(self.repo)
        self.assertEqual(r["state"], "READY")
        self.assertIsNone(r["tag"])
        self.assertEqual(len(r["commits"]), 2)
        self.assertTrue(any("no version tag" in n for n in r["notes"]))

    def test_the_tag_is_the_head(self):
        released(self.repo)
        self.assertEqual(state(self.repo)["state"], "NOTHING_TO_RELEASE")

    def test_versions_already_ahead_of_the_tag_are_prepared(self):
        released(self.repo)
        commit(self.repo, {"pyproject.toml": PYPROJECT.format(v="1.3.0"),
                           "src/demo/__init__.py": '__version__ = "1.3.0"\n',
                           "CHANGELOG.md": CHANGELOG.format(v="1.3.0", unreleased="")}, "Release 1.3.0")
        r = state(self.repo)
        self.assertEqual(r["state"], "PREPARED")
        self.assertEqual(r["relation"], "ahead")
        self.assertFalse(r["unreleased_empty_with_commits"])
        self.assertIn("merge, then tag", version_state.render(r))

    def test_a_tag_ahead_of_the_files_blocks(self):
        released(self.repo)
        git(self.repo, "tag", "v1.2.1")
        r = state(self.repo)
        self.assertEqual(r["state"], "BLOCKED")
        self.assertEqual(r["relation"], "behind")
        self.assertTrue(any("v1.2.1 is ahead" in s for s in r["stop"]))

    def test_the_newest_tag_wins_by_number_not_by_name(self):
        released(self.repo, "1.9.0")
        commit(self.repo, {"a.txt": "1"})
        git(self.repo, "tag", "v1.10.0")
        git(self.repo, "tag", "not-a-version")
        self.assertEqual(state(self.repo)["tag"], "v1.10.0")

    def test_a_release_candidate_is_older_than_its_release(self):
        key = version_state.version_key
        self.assertLess(key("1.0.0rc1"), key("1.0.0"))
        self.assertEqual(key("1.0"), key("1.0.0"))
        self.assertLess(key("1.9.0"), key("1.10.0"))

    def test_a_tag_on_another_branch_is_not_counted(self):
        released(self.repo)
        git(self.repo, "switch", "-q", "-c", "side")
        commit(self.repo, {"a.txt": "1"})
        git(self.repo, "tag", "v3.0.0")
        git(self.repo, "switch", "-q", "main")
        self.assertEqual(state(self.repo)["tag"], "v1.2.0")


class Changelog(Base):
    def test_empty_unreleased_with_commits(self):
        released(self.repo)
        commit(self.repo, {"a.txt": "1"})
        r = state(self.repo)
        self.assertTrue(r["unreleased_empty_with_commits"])
        self.assertIn("EMPTY with 1 commits", version_state.render(r))
        self.assertEqual(r["state"], "READY")

    def test_empty_unreleased_without_commits(self):
        released(self.repo)
        self.assertFalse(state(self.repo)["unreleased_empty_with_commits"])

    def test_unreleased_with_entries(self):
        released(self.repo, unreleased="\n### Added\n\n- a thing\n")
        commit(self.repo, {"a.txt": "1"})
        r = state(self.repo)
        self.assertFalse(r["unreleased_empty_with_commits"])
        self.assertFalse(r["changelog"]["unreleased_empty"])

    def test_headings_alone_are_not_entries(self):
        released(self.repo, unreleased="\n### Added\n\n### Fixed\n")
        commit(self.repo, {"a.txt": "1"})
        self.assertTrue(state(self.repo)["unreleased_empty_with_commits"])

    def test_no_changelog_is_a_note_not_a_stop(self):
        commit(self.repo, {"pyproject.toml": PYPROJECT.format(v="0.1.0")})
        git(self.repo, "tag", "v0.1.0")
        commit(self.repo, {"a.txt": "1"})
        r = state(self.repo)
        self.assertEqual(r["state"], "READY")
        self.assertIsNone(r["changelog"])
        self.assertTrue(any("no changelog" in n for n in r["notes"]))

    def test_a_breaking_marker_is_a_hint(self):
        released(self.repo, unreleased="\n- **Behaviour change:** callers must now sign in\n")
        commit(self.repo, {"a.txt": "1"})
        self.assertTrue(state(self.repo)["breaking_hint"])


class NoVersions(Base):
    def test_a_repo_with_no_version_and_no_tag_is_left_alone(self):
        commit(self.repo, {"README.md": "hello\n", "skills/a/SKILL.md": "x\n"})
        calls = []
        r = state(self.repo, ci=lambda *a: calls.append(a) or ("GREEN", "", ""))
        self.assertEqual(r["state"], "NO_VERSIONS")
        self.assertEqual(calls, [], "nothing to release, so GitHub is not asked")
        self.assertEqual(r["stop"], [])
        self.assertIn("leave it alone", version_state.render(r))

    def test_its_rules_line_is_shown(self):
        commit(self.repo, {"CLAUDE.md": "# Rules\n\nThe manifests carry no `version`, so an install follows the commits on `main`.\n"})
        r = state(self.repo)
        self.assertEqual(r["state"], "NO_VERSIONS")
        self.assertEqual(len(r["rules_no_versions"]), 1)
        self.assertTrue(r["rules_no_versions"][0].startswith("CLAUDE.md:3:"))

    def test_a_rules_line_about_something_else_is_not_a_hit(self):
        commit(self.repo, {"CLAUDE.md": "Run the tests before every commit.\nThe version is in pyproject.toml.\n"})
        self.assertEqual(state(self.repo)["rules_no_versions"], [])

    def test_exit_code(self):
        commit(self.repo, {"README.md": "hello\n"})
        code, out, _ = run(str(self.repo), "--no-ci")
        self.assertEqual(code, 4)
        self.assertTrue(out.startswith("NO_VERSIONS"))


class Ci(Base):
    def setUp(self):
        super().setUp()
        released(self.repo)
        commit(self.repo, {"a.txt": "1"})

    def test_a_red_default_branch_blocks(self):
        r = state(self.repo, ci=lambda *a: ("FAILED", "abc1234", "FAILED  ref:main"))
        self.assertEqual(r["state"], "BLOCKED")
        self.assertEqual(r["stop"], ["the default branch's CI is FAILED"])

    def test_pending_blocks(self):
        self.assertEqual(state(self.repo, ci=lambda *a: ("PENDING", "", ""))["state"], "BLOCKED")

    def test_unknown_blocks_and_says_to_read_it_by_hand(self):
        r = state(self.repo, ci=lambda *a: ("UNKNOWN", "", "gh: not signed in"))
        self.assertEqual(r["state"], "BLOCKED")
        self.assertIn("read it by hand", r["stop"][0])
        self.assertIn("gh: not signed in", r["stop"][0])

    def test_no_github_remote_is_unknown(self):
        r = version_state.build(self.repo, slug=None, ci=green)
        self.assertEqual(r["ci"]["verdict"], "UNKNOWN")
        self.assertEqual(r["state"], "BLOCKED")

    def test_no_ci_option_skips_it(self):
        code, out, _ = run(str(self.repo), "--no-ci")
        self.assertEqual(code, 0)
        self.assertIn("CI  SKIPPED", out)

    def test_the_slug_comes_from_the_origin_remote(self):
        git(self.repo, "remote", "add", "origin", "git@github.com:owner/demo.git")
        seen = []
        run(str(self.repo), ci=lambda slug, branch: seen.append((slug, branch)) or green(slug, branch))
        self.assertEqual(seen, [("owner/demo", "main")])

    def test_a_ci_answer_for_another_commit_is_noted(self):
        r = state(self.repo, ci=lambda *a: ("GREEN", "deadbee", "GREEN"))
        self.assertTrue(any("CI was read at deadbee" in n for n in r["notes"]))

    def test_parse_ci_reads_a_verdict_line(self):
        out = "GREEN  ref:main head 1234567  checks=5 failed=0 pending=0 requeue=0\n"
        self.assertEqual(version_state.parse_ci(out, ""),
                         ("GREEN", "1234567", "ref:main head 1234567  checks=5 failed=0 pending=0 requeue=0"))
        self.assertEqual(version_state.parse_ci("NO_CI  ref:main head 1234567\n", "")[0], "NO_CI")

    def test_parse_ci_never_turns_a_crash_into_a_verdict(self):
        err = "Traceback (most recent call last):\n  ...\nsubprocess.CalledProcessError: gh: Bad credentials (HTTP 401)\n"
        verdict, head, why = version_state.parse_ci("", err)
        self.assertEqual((verdict, head), ("UNKNOWN", ""))
        self.assertIn("Bad credentials", why)
        self.assertEqual(version_state.parse_ci("", "")[0], "UNKNOWN")

    def test_run_ci_without_gh_is_unknown(self):
        from unittest import mock
        done = subprocess.CompletedProcess([], 1, "", "FileNotFoundError: [Errno 2] No such file or directory: 'gh'\n")
        with mock.patch.object(version_state.subprocess, "run", return_value=done):
            self.assertEqual(version_state.run_ci("owner/demo", "main")[0], "UNKNOWN")
        with mock.patch.object(version_state.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("x", 90)):
            self.assertEqual(version_state.run_ci("owner/demo", "main")[0], "UNKNOWN")

    def test_the_ci_script_beside_it_is_the_one_the_other_skills_carry(self):
        mine = SCRIPTS / "ci_state.py"
        other = SCRIPTS.parents[2] / "issue-queue" / "scripts" / "ci_state.py"
        if other.exists():
            self.assertEqual(mine.read_bytes(), other.read_bytes())


class Origin(Base):
    """The default branch is origin/<name> when the checkout has it, not whatever is checked out."""

    def test_commits_are_counted_on_origin_main_and_the_branch_is_noted(self):
        released(self.repo)
        clone = self.root / "clone"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(clone)], check=True)
        commit(clone, {"local.txt": "1"}, "Local only")
        git(clone, "switch", "-q", "-c", "feature")
        commit(clone, {"f.txt": "1"}, "On a feature branch")
        r = state(clone)
        self.assertEqual(r["ref"], "origin/main")
        self.assertEqual(r["commits"], [])
        self.assertEqual(r["state"], "NOTHING_TO_RELEASE")
        self.assertTrue(any("not at origin/main" in n for n in r["notes"]))

    def test_ref_reads_the_files_there(self):
        released(self.repo)
        clone = self.root / "clone"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(clone)], check=True)
        git(clone, "switch", "-q", "-c", "feature")
        commit(clone, {"src/demo/__init__.py": '__version__ = "9.0.0"\n'})
        self.assertEqual(state(clone)["state"], "BLOCKED")
        r = state(clone, ref="origin/main")
        self.assertTrue(r["agree"])
        self.assertEqual(r["version"], "1.2.0")

    def test_the_local_branch_is_used_without_an_origin_and_the_note_says_so(self):
        released(self.repo)
        self.assertTrue(any("no origin/main" in n for n in state(self.repo)["notes"]))

    def cloned(self, branch: str, commits: int = 27) -> Path:
        """A clone whose default branch has this name, with a tracked link `x` to a file outside it."""
        released(self.repo)
        (self.repo / "x").symlink_to(self.root / "outside.txt")
        (self.root / "outside.txt").write_text("keep me")
        for n in range(commits):
            commit(self.repo, {"n.txt": str(n)}, f"Change {n}")
        git(self.repo, "update-ref", f"refs/heads/{branch}", "HEAD")
        git(self.repo, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        clone = self.root / "clone"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(clone)], check=True)
        return clone

    def test_a_commit_message_that_is_not_utf8_is_read_and_printable(self):
        released(self.repo)
        # `git commit` repairs such a message; a commit written as an object keeps it.
        commit(self.repo, {"n.txt": "1"}, "Fix PLACE thing")
        in_repo = ["git", "-C", str(self.repo)]
        raw = subprocess.run([*in_repo, "cat-file", "commit", "HEAD"], check=True, capture_output=True).stdout
        made = subprocess.run([*in_repo, "hash-object", "-t", "commit", "-w", "--stdin"], check=True,
                              capture_output=True, input=raw.replace(b"PLACE", b"\xff")).stdout.decode().strip()
        git(self.repo, "update-ref", "HEAD", made)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = version_state.main([str(self.repo), "--no-ci"])
        self.assertIn("Fix ? thing", out.getvalue())
        self.assertEqual(code, 0)

    def test_a_version_in_a_directory_whose_name_is_not_ascii_is_found(self):
        released(self.repo)
        commit(self.repo, {"paqu\u00e9/pyproject.toml": '[project]\nname = "other"\nversion = "3.0.0"\n'})
        for ref in (None, "main"):
            self.assertEqual(state(self.repo, ref=ref)["state"], "BLOCKED")

    @unittest.skipUnless(sys.platform == "linux", "needs a byte-string file name")
    def test_a_default_branch_that_is_not_utf8_is_still_read(self):
        clone = self.cloned(os.fsdecode(b"rel\xff"), 2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            version_state.main([str(clone), "--no-ci", "--json"])
        r = json.loads(out.getvalue())
        self.assertEqual((r["ref"], len(r["commits"])), ("origin/rel?", 2))

    def test_a_default_branch_with_a_slash_is_read_by_its_whole_name(self):
        asked = []
        r = state(self.cloned("release/next", 2), ci=lambda slug, b: (asked.append(b), green(slug, b))[1])
        self.assertEqual((r["branch"], r["ref"], asked), ("release/next", "origin/release/next", ["release/next"]))
        self.assertEqual((r["tag"], len(r["commits"]), r["state"]), ("v1.2.0", 2, "READY"))

    def test_a_default_branch_named_like_a_git_option_writes_no_file(self):
        clone = self.cloned("a/--output=x")
        r = state(clone)
        self.assertEqual(len(r["commits"]), 27)
        self.assertIn("(git log v1.2.0..origin/a/--output=x)", version_state.render(r))
        self.assertEqual((self.root / "outside.txt").read_text(), "keep me")

    def test_a_local_branch_that_starts_with_a_dash_is_shown_by_its_full_ref(self):
        released(self.repo)
        git(self.repo, "update-ref", "refs/heads/--output=x", "HEAD")
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/--output=x")
        git(self.repo, "update-ref", "-d", "refs/heads/main")
        r = state(self.repo)
        self.assertEqual((r["branch"], r["ref"], r["tag"]), ("--output=x", "refs/heads/--output=x", "v1.2.0"))
        self.assertFalse((self.repo / "x").exists())

    def test_a_branch_name_with_shell_syntax_is_quoted_in_the_printed_command(self):
        text = version_state.render(state(self.cloned("a;touch${IFS}y")))
        self.assertIn("(git log 'v1.2.0..origin/a;touch${IFS}y')", text)

    def test_a_tag_name_with_shell_syntax_is_quoted_in_the_printed_command(self):
        clone = self.cloned("main")
        git(clone, "tag", "v1.3.0;touch${IFS}y", "v1.2.0")
        self.assertIn("(git log 'v1.3.0;touch${IFS}y..origin/main')", version_state.render(state(clone)))

    def test_a_tag_with_the_short_name_of_the_ref_makes_it_shown_whole(self):
        clone = self.cloned("main", 2)
        git(clone, "tag", "origin/main", "v1.2.0")
        r = state(clone)
        self.assertEqual((r["ref"], len(r["commits"])), ("refs/remotes/origin/main", 2))

    def test_an_origin_head_that_points_at_another_remote_is_no_answer(self):
        clone = self.cloned("main", 2)
        git(clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/upstream/main")
        self.assertEqual(state(clone)["ref"], "origin/main")

    def test_a_tracked_file_named_like_the_ref_hides_no_commits(self):
        released(self.repo)
        commit(self.repo, {"v1.2.0..refs/heads/main": "x"})
        self.assertEqual(len(state(self.repo)["commits"]), 1)


class ReadOnly(Base):
    def test_nothing_in_the_checkout_changes(self):
        released(self.repo)
        commit(self.repo, {"a.txt": "1"})
        (self.repo / "untracked.txt").write_text("x")
        index = self.repo / ".git" / "index"

        def snapshot():
            stat = index.stat()
            return (index.read_bytes(), stat.st_mtime_ns, (self.repo / ".git" / "refs").stat().st_mtime_ns)

        git(self.repo, "status", "--porcelain")  # settle racy index entries before measuring
        time.sleep(0.05)
        git(self.repo, "status", "--porcelain")
        before = snapshot()
        run(str(self.repo), "--no-ci")
        run(str(self.repo), "--no-ci", "--json")
        self.assertEqual(before, snapshot(), "the index and refs were written")
        self.assertEqual(git(self.repo, "tag").split(), ["v1.2.0"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "?? untracked.txt\n")

    def test_it_runs_from_a_subdirectory(self):
        released(self.repo)
        (self.repo / "src").mkdir(exist_ok=True)
        code, out, _ = run(str(self.repo / "src"), "--no-ci")
        self.assertEqual(code, 3)
        self.assertTrue(out.startswith("NOTHING_TO_RELEASE"))


class CommandLine(Base):
    def test_not_a_checkout(self):
        code, _, err = run(str(self.root), "--no-ci")
        self.assertEqual(code, 5)
        self.assertIn("not inside a git checkout", err)

    def test_usage(self):
        self.assertEqual(run("--bogus")[0], 64)
        self.assertEqual(run("a", "b")[0], 64)
        self.assertEqual(run("--ref")[0], 64)

    def test_json_output(self):
        released(self.repo)
        commit(self.repo, {"a.txt": "1"})
        code, out, _ = run(str(self.repo), "--json", "--repo", "owner/demo")
        data = json.loads(out)
        self.assertEqual((code, data["state"], data["version"], data["ci"]["verdict"]), (0, "READY", "1.2.0", "GREEN"))

    def test_exit_codes_follow_the_state(self):
        released(self.repo)
        self.assertEqual(run(str(self.repo), "--no-ci")[0], 3)
        commit(self.repo, {"a.txt": "1"})
        self.assertEqual(run(str(self.repo), "--no-ci")[0], 0)
        self.assertEqual(run(str(self.repo), ci=lambda *a: ("FAILED", "", ""))[0], 1)

    def test_a_missing_default_branch_name_does_not_crash(self):
        # A repository with no commits at all.
        code, out, _ = run(str(self.repo), "--no-ci")
        self.assertEqual(code, 4)


if __name__ == "__main__":
    unittest.main()
