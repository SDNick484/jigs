"""cleanup_merged.py against temporary git repositories and canned GitHub API answers.

Nothing here touches the real repository: every repository lives in a temporary directory, with
its own hooks folder (empty), user.name and user.email. No network and no gh.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "cleanup_merged.py"
spec = importlib.util.spec_from_file_location("cleanup_merged", SCRIPT)
cm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cm)

REPO = "owner/repo"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


def pr(number: int, head_sha: str, state: str = "closed", merged_as: str | None = None) -> dict:
    return {"number": number, "state": state, "head": {"sha": head_sha},
            "merged_at": "2026-11-20T10:00:00Z" if merged_as else None, "merge_commit_sha": merged_as}


class FakeApi:
    """`prs` maps a branch to its pull requests; `on_default` is the set of commits main has."""

    def __init__(self, prs: dict[str, list[dict]], on_default: set[str] | None = None):
        self.prs, self.on_default = prs, on_default or set()
        self.asked: list[str] = []

    def __call__(self, path: str):
        self.asked.append(path)
        if path == f"repos/{REPO}":
            return {"default_branch": "main"}
        if path.startswith(f"repos/{REPO}/pulls?head="):
            head = path.split("head=", 1)[1].split("&", 1)[0]
            return self.prs.get(head.split(":", 1)[1], [])
        sha = path.rsplit("...", 1)[1]
        if sha in self.on_default:
            return {"status": "behind"}
        raise subprocess.CalledProcessError(1, ["gh"])  # a commit GitHub does not have


class Clone(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.hooks = base / "no-hooks"
        self.hooks.mkdir()
        self.root = base / "clone"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        self.configure(self.root)
        git(self.root, "remote", "add", "origin", "https://github.com/owner/repo.git")
        (self.root / "README").write_text("start\n")
        git(self.root, "add", "README")
        git(self.root, "commit", "-q", "-m", "start")
        self.main_sha = git(self.root, "rev-parse", "HEAD")
        exclude = Path(git(self.root, "rev-parse", "--path-format=absolute", "--git-path", "info/exclude"))
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text(".worktrees/\n.queue/\n")

    def configure(self, where: Path):
        git(where, "config", "core.hooksPath", str(self.hooks))
        git(where, "config", "user.name", "Test")
        git(where, "config", "user.email", "test@example.com")
        git(where, "config", "commit.gpgsign", "false")

    def worktree(self, branch: str, commit: bool = True, outside: bool = False) -> Path:
        parent = self.root.parent / "elsewhere" if outside else self.root / ".worktrees"
        parent.mkdir(exist_ok=True)
        path = parent / branch.replace("/", "-")
        git(self.root, "worktree", "add", "-q", "-b", branch, str(path), "main")
        if commit:
            (path / f"{path.name}.txt").write_text("work\n")
            git(path, "add", ".")
            git(path, "commit", "-q", "-m", f"work on {branch}")
        return path

    def sha(self, path: Path) -> str:
        return git(path, "rev-parse", "HEAD")

    def run_main(self, api: FakeApi, *extra: str) -> tuple[int, dict[str, str], str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cm.main([str(self.root), *extra], api=api)
        verdicts = {}
        for line in out.getvalue().splitlines():
            parts = line.split()
            if parts and parts[0] in ("REMOVE", "KEEP_DIRTY", "KEEP_UNMERGED", "KEEP_OPEN"):
                verdicts[parts[1]] = parts[0]
        return code, verdicts, out.getvalue()

    def branches(self) -> list[str]:
        return git(self.root, "branch", "--format=%(refname:short)").split()


class Verdicts(Clone):
    def test_squash_merged_and_clean_is_remove(self):
        # The branch's own commit is not on main (a squash made a different one): the verdict
        # must come from the pull request, not from `git branch --merged`.
        path = self.worktree("claude/done")
        api = FakeApi({"claude/done": [pr(5, self.sha(path), merged_as="squash1")]}, {"squash1"})
        _, verdicts, _ = self.run_main(api)
        self.assertEqual(verdicts, {"claude/done": "REMOVE"})
        self.assertNotIn("claude/done", git(self.root, "branch", "--merged", "main"))

    def test_untracked_or_modified_files_are_dirty(self):
        untracked, modified = self.worktree("claude/untracked"), self.worktree("claude/modified")
        (untracked / "notes.txt").write_text("not committed\n")
        (modified / "claude-modified.txt").write_text("changed\n")
        api = FakeApi({b: [pr(5, self.sha(p), merged_as="m1")]
                       for b, p in (("claude/untracked", untracked), ("claude/modified", modified))}, {"m1"})
        _, verdicts, _ = self.run_main(api)
        self.assertEqual(verdicts, {"claude/untracked": "KEEP_DIRTY", "claude/modified": "KEEP_DIRTY"})

    def test_the_scratch_folder_does_not_make_a_worktree_dirty(self):
        path = self.worktree("claude/scratch")
        (path / ".queue").mkdir()
        (path / ".queue" / "PR_BODY.md").write_text("Closes #1\n")
        api = FakeApi({"claude/scratch": [pr(5, self.sha(path), merged_as="m1")]}, {"m1"})
        self.assertEqual(self.run_main(api)[1], {"claude/scratch": "REMOVE"})

    def test_scratch_folder_does_not_hide_other_untracked_files(self):
        path = self.worktree("claude/both")
        (path / ".queue").mkdir()
        (path / ".queue" / "ISSUE.md").write_text("x\n")
        (path / "real.txt").write_text("x\n")
        api = FakeApi({"claude/both": [pr(5, self.sha(path), merged_as="m1")]}, {"m1"})
        self.assertEqual(self.run_main(api)[1], {"claude/both": "KEEP_DIRTY"})

    def test_no_pull_request_is_unmerged(self):
        self.worktree("claude/lonely")
        self.assertEqual(self.run_main(FakeApi({}))[1], {"claude/lonely": "KEEP_UNMERGED"})

    def test_closed_without_merging_is_unmerged(self):
        path = self.worktree("claude/closed")
        api = FakeApi({"claude/closed": [pr(5, self.sha(path))]})
        self.assertEqual(self.run_main(api)[1], {"claude/closed": "KEEP_UNMERGED"})

    def test_commits_after_the_merge_are_unmerged(self):
        path = self.worktree("claude/more")
        merged_head = self.sha(path)
        (path / "later.txt").write_text("after the merge\n")
        git(path, "add", ".")
        git(path, "commit", "-q", "-m", "after the merge")
        api = FakeApi({"claude/more": [pr(5, merged_head, merged_as="m1")]}, {"m1"})
        _, verdicts, out = self.run_main(api)
        self.assertEqual(verdicts, {"claude/more": "KEEP_UNMERGED"})
        self.assertIn("commits after PR #5", out)

    def test_merged_into_another_branch_is_unmerged(self):
        path = self.worktree("claude/stacked")
        api = FakeApi({"claude/stacked": [pr(5, self.sha(path), merged_as="inner")]}, set())
        _, verdicts, out = self.run_main(api)
        self.assertEqual(verdicts, {"claude/stacked": "KEEP_UNMERGED"})
        self.assertIn("does not have it", out)

    def test_open_pull_request_is_open_even_with_an_older_merged_one(self):
        path = self.worktree("claude/again")
        api = FakeApi({"claude/again": [pr(5, self.sha(path), merged_as="m1"),
                                        pr(9, self.sha(path), state="open")]}, {"m1"})
        self.assertEqual(self.run_main(api)[1], {"claude/again": "KEEP_OPEN"})

    def test_detached_head_is_kept(self):
        path = self.root / ".worktrees" / "detached"
        git(self.root, "worktree", "add", "-q", "--detach", str(path), "main")
        _, verdicts, out = self.run_main(FakeApi({}))
        self.assertEqual(verdicts, {"(detached)": "KEEP_UNMERGED"})

    def test_empty(self):
        code, verdicts, out = self.run_main(FakeApi({}))
        self.assertEqual((code, verdicts), (0, {}))
        self.assertIn("no worktrees", out)

    def test_runs_from_inside_a_worktree(self):
        path = self.worktree("claude/inside")
        api = FakeApi({"claude/inside": [pr(5, self.sha(path), merged_as="m1")]}, {"m1"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cm.main([str(path)], api=api), 0)
        self.assertIn("REMOVE", out.getvalue())


class Apply(Clone):
    def test_dry_run_changes_nothing(self):
        path = self.worktree("claude/done")
        api = FakeApi({"claude/done": [pr(5, self.sha(path), merged_as="m1")]}, {"m1"})
        code, verdicts, out = self.run_main(api)
        self.assertEqual((code, verdicts), (0, {"claude/done": "REMOVE"}))
        self.assertTrue(path.is_dir())
        self.assertIn("claude/done", self.branches())
        self.assertIn("dry run", out)

    def test_apply_removes_only_the_remove_rows(self):
        done = self.worktree("claude/done")
        dirty = self.worktree("claude/dirty")
        (dirty / "scratch.txt").write_text("unsaved\n")
        unmerged = self.worktree("claude/unmerged")
        opened = self.worktree("claude/open")
        api = FakeApi({
            "claude/done": [pr(1, self.sha(done), merged_as="m1")],
            "claude/dirty": [pr(2, self.sha(dirty), merged_as="m2")],
            "claude/open": [pr(4, self.sha(opened), state="open")],
        }, {"m1", "m2"})
        code, verdicts, out = self.run_main(api, "--apply")
        self.assertEqual(code, 0)
        self.assertEqual(verdicts, {"claude/done": "REMOVE", "claude/dirty": "KEEP_DIRTY",
                                    "claude/unmerged": "KEEP_UNMERGED", "claude/open": "KEEP_OPEN"})
        self.assertFalse(done.exists())
        for kept in (dirty, unmerged, opened):
            self.assertTrue(kept.is_dir(), kept)
        self.assertEqual((dirty / "scratch.txt").read_text(), "unsaved\n")
        self.assertEqual(sorted(self.branches()), ["claude/dirty", "claude/open", "claude/unmerged", "main"])
        self.assertNotIn("claude-done", git(self.root, "worktree", "list"))
        self.assertIn("removed 1 of 1", out)

    def test_apply_with_nothing_to_remove(self):
        self.worktree("claude/lonely")
        code, _, out = self.run_main(FakeApi({}), "--apply")
        self.assertEqual(code, 0)
        self.assertIn("removed 0 of 0", out)
        self.assertIn("claude/lonely", self.branches())

    def test_a_dirty_worktree_is_never_removed_even_if_asked_directly(self):
        path = self.worktree("claude/dirty")
        (path / "scratch.txt").write_text("unsaved\n")
        row = cm.Row(path, "claude/dirty", self.sha(path), verdict="REMOVE")
        # Not reachable through main(), but the safety must not depend on the verdict alone:
        # git refuses, and the script does not retry with --force.
        with self.assertRaises(RuntimeError):
            cm.remove(self.root, row, "main")
        self.assertTrue((path / "scratch.txt").is_file())
        self.assertIn("claude/dirty", self.branches())

    def test_a_failed_removal_is_reported_and_the_rest_go_on(self):
        stuck, fine = self.worktree("claude/stuck"), self.worktree("claude/fine")
        git(self.root, "worktree", "lock", str(stuck))
        api = FakeApi({"claude/stuck": [pr(1, self.sha(stuck), merged_as="m1")],
                       "claude/fine": [pr(2, self.sha(fine), merged_as="m1")]}, {"m1"})
        code, _, out = self.run_main(api, "--apply")
        self.assertEqual(code, 1)
        self.assertIn("FAILED  claude/stuck", out)
        self.assertTrue(stuck.is_dir())
        self.assertFalse(fine.exists())
        self.assertIn("claude/stuck", self.branches())

    def test_a_directory_that_is_already_gone_is_pruned_and_its_branch_deleted(self):
        path = self.worktree("claude/gone")
        api = FakeApi({"claude/gone": [pr(1, self.sha(path), merged_as="m1")]}, {"m1"})
        subprocess.run(["rm", "-rf", str(path)], check=True)
        code, verdicts, _ = self.run_main(api, "--apply")
        self.assertEqual((code, verdicts), (0, {"claude/gone": "REMOVE"}))
        self.assertNotIn("claude/gone", self.branches())
        self.assertNotIn("claude-gone", git(self.root, "worktree", "list"))

    def test_the_default_branch_is_never_deleted(self):
        path = self.worktree("claude/x")
        row = cm.Row(path, "main", self.sha(path), verdict="REMOVE")
        with self.assertRaises(cm.Refused):
            cm.remove(self.root, row, "main")
        self.assertTrue(path.is_dir())


class OutsideWorktrees(Clone):
    def test_a_worktree_outside_the_folder_is_not_listed_or_judged(self):
        outside = self.worktree("claude/outside", outside=True)
        inside = self.worktree("claude/inside")
        api = FakeApi({"claude/outside": [pr(1, self.sha(outside), merged_as="m1")],
                       "claude/inside": [pr(2, self.sha(inside), merged_as="m1")]}, {"m1"})
        code, verdicts, _ = self.run_main(api, "--apply")
        self.assertEqual(verdicts, {"claude/inside": "REMOVE"})
        self.assertTrue(outside.is_dir())
        self.assertIn("claude/outside", self.branches())
        self.assertFalse(any("claude/outside" in q for q in api.asked))

    def test_remove_refuses_a_path_outside_the_folder(self):
        outside = self.worktree("claude/outside", outside=True)
        row = cm.Row(outside, "claude/outside", self.sha(outside), verdict="REMOVE")
        with self.assertRaises(cm.Refused):
            cm.remove(self.root, row, "main")
        self.assertTrue(outside.is_dir())
        self.assertIn("claude/outside", self.branches())

    def test_remove_refuses_the_main_checkout_and_the_folder_itself(self):
        (self.root / ".worktrees").mkdir(exist_ok=True)
        for path in (self.root, self.root / ".worktrees", self.root / ".worktrees" / ".." / "elsewhere"):
            row = cm.Row(path, "claude/x", self.main_sha, verdict="REMOVE")
            with self.assertRaises(cm.Refused):
                cm.remove(self.root, row, "main")
        self.assertTrue((self.root / ".git").exists())

    def test_remove_refuses_a_symlink_that_leads_out(self):
        target = self.worktree("claude/outside", outside=True)
        (self.root / ".worktrees").mkdir(exist_ok=True)
        link = self.root / ".worktrees" / "link"
        os.symlink(target, link)
        row = cm.Row(link, "claude/outside", self.sha(target), verdict="REMOVE")
        with self.assertRaises(cm.Refused):
            cm.remove(self.root, row, "main")
        self.assertTrue(target.is_dir())

    def test_remove_refuses_a_row_that_is_not_remove(self):
        path = self.worktree("claude/kept")
        row = cm.Row(path, "claude/kept", self.sha(path), verdict="KEEP_UNMERGED")
        with self.assertRaises(cm.Refused):
            cm.remove(self.root, row, "main")
        self.assertTrue(path.is_dir())


class Helpers(unittest.TestCase):
    def test_repo_from_remote(self):
        for url in ("https://github.com/owner/repo.git", "https://github.com/owner/repo",
                    "git@github.com:owner/repo.git", "http://proxy@127.0.0.1:8080/git/owner/repo"):
            self.assertEqual(cm.repo_from_remote(url), REPO, url)

    def test_usage(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cm.main(["--nope"], api=FakeApi({})), 64)

    def test_a_clone_with_no_origin_is_an_error_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            git(repo, "init", "-q", "-b", "main")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(cm.main([str(repo)], api=FakeApi({})), 2)


if __name__ == "__main__":
    unittest.main()
