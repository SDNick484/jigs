"""ledger_check.py against small git repositories built in a temporary directory (no network)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ledger_check.py"
spec = importlib.util.spec_from_file_location("ledger_check", SCRIPT)
ledger_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ledger_check)

ENV = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


class LedgerCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clone = Path(tmp.name) / "clone"
        self.clone.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("README.md")
        self.git("add", "README.md")

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.clone), *ENV, *args],
                              check=True, capture_output=True, text=True).stdout

    def write(self, name: str) -> Path:
        path = self.clone / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("text")
        return path

    def check(self, where: Path | None = None) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = ledger_check.main([str(where or self.clone)])
        return code, out.getvalue()

    def test_no_notes_yet_and_the_runs_own_notes_are_ok(self):
        self.assertEqual(self.check()[0], 0)
        self.write(".worktrees/queue-state.md")
        self.write(".worktrees/shared-rules.md")
        self.assertEqual(self.check()[0], 0)

    def test_either_note_when_tracked_on_disk_or_not(self):
        for name in ("queue-state.md", "shared-rules.md"):
            with self.subTest(name):
                path = self.write(f".worktrees/{name}")
                self.git("add", "-f", str(path))
                code, out = self.check()
                self.assertEqual(code, 1)
                self.assertIn(f".worktrees/{name}", out)
                path.unlink()
                self.assertEqual(self.check()[0], 1)
                self.git("rm", "-q", "--cached", f".worktrees/{name}")

    def test_an_excluded_ledger_that_a_merge_replaced(self):
        self.git("commit", "-q", "-m", "one")
        self.git("switch", "-q", "-c", "other")
        self.git("add", "-f", str(self.write(".worktrees/queue-state.md")))
        self.git("commit", "-q", "-m", "planted")
        self.git("switch", "-q", "main")
        (self.clone / ".git/info/exclude").write_text(".worktrees/\n")
        self.write(".worktrees/queue-state.md").write_text("the run's own")
        self.assertEqual(self.check()[0], 0)
        self.git("merge", "-q", "--ff-only", "other")
        self.assertEqual(self.check()[0], 1)

    def test_a_tracked_path_that_is_the_same_file_under_another_name(self):
        # What a short name on Windows or a look-alike letter on macOS does; a hard link has the
        # same effect on any file system.
        os.link(self.write(".worktrees/queue-state.md"), self.clone / "WORKTR~1.md")
        self.git("add", "WORKTR~1.md")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("WORKTR~1.md", out)

    def test_a_committed_link_or_submodule_in_place_of_the_folder(self):
        self.write("docs/queue-state.md")
        (self.clone / ".worktrees").symlink_to("docs")
        self.git("add", ".worktrees")
        self.assertEqual(self.check()[0], 1)
        self.git("rm", "-q", "--cached", ".worktrees")
        self.git("commit", "-q", "-m", "one")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.git('rev-parse', 'HEAD').strip()},.worktrees")
        self.assertEqual(self.check()[0], 1)

    def test_what_a_removed_submodule_left_behind(self):
        self.write(".worktrees/queue-state.md")
        self.write(".worktrees/.git")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn(".worktrees/.git", out)

    @unittest.skipUnless(os.name == "posix" and os.uname().sysname == "Linux", "needs a byte-string file name")
    def test_a_clone_path_that_is_not_utf8(self):
        moved = Path(os.fsdecode(os.fsencode(self.clone) + b"\xff"))
        self.clone.rename(moved)
        self.assertEqual(self.check(moved)[0], 0)

    def test_another_letter_case_and_other_files_there(self):
        self.git("add", "-f", str(self.write(".worktrees/.gitkeep")))
        self.assertEqual(self.check()[0], 0)
        self.git("add", "-f", str(self.write(".Worktrees/Queue-State.md")))
        self.assertEqual(self.check()[0], 1)

    def test_what_cannot_be_checked_is_not_ok(self):
        (self.clone / "sub").mkdir()
        for where in (self.clone.parent, self.clone / "sub", self.clone / "gone"):
            self.assertEqual(self.check(where)[0], 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ledger_check.main([]), 2)


if __name__ == "__main__":
    unittest.main()
