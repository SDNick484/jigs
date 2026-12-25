"""prepush_check.py: what a worker's branch changed, against what it was allowed and expected to."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prepush_check.py"
spec = importlib.util.spec_from_file_location("prepush_check", SCRIPT)
prepush_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepush_check)

GOOD_BODY = "Closes #12\n\n## Decisions\n- none\n\n## Deviations\nnone\n\n## Unverified\nnothing\n"


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, check=True, capture_output=True,
    )


class Repo(unittest.TestCase):
    """A repository with one commit on `main`, and a branch `work` checked out on top of it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        git(self.root, "init", "-q", "-b", "main")
        self.write("README.md", "# x\n")
        self.write("shared/remote.py", "A = 1\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "first")
        git(self.root, "checkout", "-q", "-b", "work")
        (self.root / ".git" / "info" / "exclude").write_text(".queue/\n")

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, files: dict[str, str]) -> None:
        for rel, text in files.items():
            self.write(rel, text)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "work")

    def run_check(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = prepush_check.main([str(self.root), "--base", "main", "--issue", "12", *args])
        return code, out.getvalue()

    def test_a_branch_inside_its_scope_with_a_complete_body_passes(self):
        self.commit({"app.py": "x = 1\n", "CHANGELOG.md": "- x\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--forbid", "shared/*", "--require", "CHANGELOG.md")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("OK"), out)
        self.assertIn("app.py", out)

    def test_a_base_that_looks_like_a_git_option_writes_no_file(self):
        with self.assertRaises(RuntimeError):
            prepush_check.check(str(self.root), "--output=pwn", 7, [], [], [], self.root / "none")
        self.assertEqual(list(self.root.glob("pwn*")), [])

    def test_a_forbidden_file_fails_and_is_named(self):
        self.commit({"shared/remote.py": "A = 2\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--forbid", "shared/*")
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out.splitlines()[0])
        self.assertIn("shared/remote.py", out)

    def test_a_file_moved_away_is_a_change_to_it(self):
        git(self.root, "checkout", "-q", "main")
        self.commit({"shared.lock": "one line that is long enough to be found again\n" * 5, "deploy/install.sh": "echo installs it\n" * 9})
        git(self.root, "checkout", "-q", "-B", "work")
        git(self.root, "mv", "shared.lock", "other.txt")
        git(self.root, "mv", "deploy/install.sh", "setup.sh")
        git(self.root, "commit", "-qm", "move")
        code, out = self.run_check("--forbid", "shared.lock", "--installer", "deploy/*")
        self.assertEqual(code, 1, out)
        self.assertIn("shared or generated file: shared.lock", out)
        self.assertIn("touches the installer (deploy/install.sh)", out)
        self.assertIn("changed: other.txt", out)

    def test_a_name_that_git_would_quote_is_matched_and_stays_on_its_line(self):
        self.commit({"docs/caf\u00e9.md": "x", "docs/a\n  fail: b.md": "x"})
        code, out = self.run_check("--forbid", "docs/caf\u00e9.md")
        self.assertEqual(code, 1, out)
        self.assertIn("docs/caf\u00e9.md", out)
        self.assertNotIn("\n  fail: b.md", out)

    def test_a_file_that_belongs_to_another_lane_fails(self):
        self.commit({"app.py": "x = 1\n", "routes.py": "r = 1\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--other-lane", "routes.py")
        self.assertEqual(code, 1)
        self.assertIn("another lane", out)
        self.assertIn("routes.py", out)

    def test_a_required_file_missing_from_the_diff_fails(self):
        self.commit({"app.py": "x = 1\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--require", "CHANGELOG.md", "--require", "tests/*")
        self.assertEqual(code, 1)
        self.assertIn("CHANGELOG.md", out)
        self.assertIn("tests/*", out)

    def test_a_required_glob_is_met_by_any_matching_file(self):
        self.commit({"app.py": "x = 1\n", "tests/test_app.py": "pass\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--require", "tests/*")
        self.assertEqual(code, 0, out)

    def test_no_commit_on_the_branch_fails(self):
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("no commits", out)

    def test_uncommitted_work_fails(self):
        self.commit({"app.py": "x = 1\n"})
        self.write("app.py", "x = 2\n")
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("uncommitted", out)

    def test_the_body_must_exist_and_open_with_closes_for_this_issue(self):
        self.commit({"app.py": "x = 1\n"})
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("PR_BODY.md", out)
        self.write(".queue/PR_BODY.md", GOOD_BODY.replace("#12", "#13"))
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("Closes #12", out)
        self.write(".queue/PR_BODY.md", GOOD_BODY.replace("#12", "#123"))
        self.assertEqual(self.run_check()[0], 1)

    def test_a_body_that_never_mentions_deviations_is_flagged_to_read_not_failed(self):
        self.commit({"app.py": "x = 1\n"})
        self.write(".queue/PR_BODY.md", "Closes #12\n\nAdded x. Decisions: none. Unverified: none.\n")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertIn("read:", out)
        self.assertIn("deviat", out)

    def test_the_base_is_the_fork_point_so_later_commits_on_main_are_not_counted(self):
        self.commit({"app.py": "x = 1\n"})
        git(self.root, "checkout", "-q", "main")
        self.write("other.py", "o = 1\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "later on main")
        git(self.root, "checkout", "-q", "work")
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--other-lane", "other.py")
        self.assertEqual(code, 0, out)

    def test_a_changed_installer_is_flagged_to_rehearse_not_failed(self):
        self.commit({"app.py": "x = 1\n", "deploy/install.sh": "#!/bin/sh\n", "deploy/app.initd": "# service\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--installer", "deploy/*")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("OK"), out)
        line = next(ln for ln in out.splitlines() if "rehearse" in ln)
        self.assertTrue(line.strip().startswith("read:"), line)
        self.assertIn("deploy/install.sh", line)
        self.assertIn("deploy/app.initd", line)
        self.assertNotIn("app.py", line)

    def test_no_installer_line_when_the_diff_misses_every_installer_pattern(self):
        self.commit({"app.py": "x = 1\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--installer", "deploy/*", "--installer", "install.sh")
        self.assertEqual(code, 0, out)
        self.assertNotIn("rehearse", out)

    def test_no_installer_line_without_the_option_even_if_an_installer_changed(self):
        self.commit({"install.sh": "#!/bin/sh\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertNotIn("rehearse", out)

    def test_the_installer_line_does_not_hide_a_failure_or_change_its_exit_code(self):
        self.commit({"install.sh": "#!/bin/sh\n"})
        self.write(".queue/PR_BODY.md", GOOD_BODY)
        code, out = self.run_check("--installer", "install.sh", "--require", "CHANGELOG.md")
        self.assertEqual(code, 1)
        self.assertIn("rehearse", out)
        self.assertIn("CHANGELOG.md", out)


if __name__ == "__main__":
    unittest.main()
