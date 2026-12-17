"""The run guard (hooks/guard.py) against real throwaway git repositories. No network: `gh` is never reached."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "hooks" / "guard.py"
spec = importlib.util.spec_from_file_location("guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=ENV)


class Case(unittest.TestCase):
    """`self.clone` is a checkout on `main` that knows origin's default branch is `main`."""

    remote: dict[str, str] = {"owner/repo": "main"}  # what GitHub would answer, per repository

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clone = Path(tmp.name).resolve() / "clone"
        self.clone.mkdir()
        git(self.clone, "init", "-q", "-b", "main")
        git(self.clone, "commit", "-q", "--allow-empty", "-m", "first")
        git(self.clone, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.clone, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        # Anything the guard has to ask GitHub is a test that forgot to set the clone up.
        patcher = mock.patch.object(guard, "default_branch", wraps=self.local_default)
        patcher.start()
        self.addCleanup(patcher.stop)

    def local_default(self, cwd: str, slug: str | None = None) -> str | None:
        if slug is not None:
            return self.remote.get(slug)
        ref = guard.run(["git", "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], cwd)
        return ref.split("/", 1)[1] if ref else None

    def start_run(self, branch: str = "claude/app-first") -> Path:
        """A worker's worktree with its .queue/ folder: what a run leaves on disk."""
        tree = self.clone / ".worktrees" / branch.replace("/", "-")
        git(self.clone, "worktree", "add", "-q", "-b", branch, str(tree))
        (tree / ".queue").mkdir()
        return tree

    def check(self, command: str, cwd: Path | None = None):
        return guard.check(command, str(cwd or self.clone))

    def assertAllowed(self, command: str, cwd: Path | None = None) -> None:
        self.assertIsNone(self.check(command, cwd), command)

    def assertDenied(self, command: str, cwd: Path | None = None, saying: str = "") -> None:
        verdict = self.check(command, cwd)
        self.assertIsNotNone(verdict, f"allowed: {command}")
        self.assertEqual(verdict[0], "deny", command)
        self.assertIn(saying, verdict[1])

    def assertAsked(self, command: str, cwd: Path | None = None, saying: str = "") -> None:
        verdict = self.check(command, cwd)
        self.assertIsNotNone(verdict, f"allowed: {command}")
        self.assertEqual(verdict[0], "ask", command)
        self.assertIn(saying, verdict[1])


class OutsideARun(Case):
    def test_ordinary_work_is_left_alone(self) -> None:
        for command in (
            "git commit -m 'on main, and no run'",
            "git commit --no-verify -m x",
            "git push origin main",
            "git push --tags",
            "gh pr merge 5 --merge",
            "gh pr create --title t --body b",
            "gh pr create --base main --title t --body b",
            "gh api repos/owner/repo/pulls -X POST -f title=t -f head=b -f base=main -f body=x",
            "gh api repos/{owner}/{repo}/pulls -X POST -f title=t -f head=b -f base=main",
            "gh api repos/owner/repo/pulls",
            "gh api repos/owner/repo/pulls -X GET -f state=open -f base=other",
            "gh release create v1.0.0",
            "ls && echo git push --tags",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)

    def test_a_typed_base_that_is_not_the_default_branch_is_put_to_the_owner(self) -> None:
        for command in (
            "gh pr create --base claude/app-first --title t --body b",
            "gh pr create -B claude/app-first --fill",
            "gh pr create --base=claude/app-first --fill",
            "gh pr create -R owner/repo --base claude/app-first --fill",
            "gh api repos/owner/repo/pulls -X POST -f title=t -f head=b -f base=claude/app-first",
            "gh api repos/owner/repo/pulls -f title=t -f head=b -f base=claude/app-first",
            "gh api /repos/{owner}/{repo}/pulls --method=POST -f head=b -F base=claude/app-first",
            "gh api -XPOST repos/owner/repo/pulls -f head=b -f base=claude/app-first",
            "cd /tmp && cd - ; gh pr create --base claude/app-first --fill",
        ):
            with self.subTest(command=command):
                self.assertAsked(command, saying="'claude/app-first'")

    def test_the_ask_says_what_to_do_instead(self) -> None:
        verdict = self.check("gh pr create --base claude/app-first --fill")
        self.assertIn("Use 'main' instead: a branch that starts from another branch does not need that"
                      " branch as its base", verdict[1])
        verdict = self.check("gh pr create -R owner/unknown --base main --fill")
        self.assertIn("Use 'the default branch' instead", verdict[1])

    def test_moving_a_base_off_the_default_branch_is_put_to_the_owner(self) -> None:
        # 2026-12-12: the stack's last pull request was moved by PATCH, and the guard passed it.
        for command in (
            "gh api -X PATCH repos/owner/repo/pulls/7 -f base=claude/app-first",
            "gh api repos/owner/repo/pulls/7 -X PATCH -f base=claude/app-first",
            "gh api --method PATCH /repos/{owner}/{repo}/pulls/7 -F base=claude/app-first",
            "gh api -XPATCH repos/owner/repo/pulls/7 --raw-field base=claude/app-first",
            "gh api --method=patch repos/owner/repo/pulls/7 --field base=claude/app-first -f title=t",
            "gh pr edit 7 --base claude/app-first",
            "gh pr edit 7 -B claude/app-first",
            "gh pr edit --base=claude/app-first",
            "gh pr edit -R owner/repo 7 --title t --base claude/app-first",
            "git status && gh pr edit 7 --add-label x -B claude/app-first",
        ):
            with self.subTest(command=command):
                self.assertAsked(command, saying="would be moved to 'claude/app-first'")

    def test_moving_a_base_to_the_default_branch_or_editing_something_else_passes(self) -> None:
        for command in (
            "gh api -X PATCH repos/owner/repo/pulls/7 -f base=main",
            "gh api -X PATCH repos/{owner}/{repo}/pulls/7 -f base=main",
            "gh api -X PATCH repos/owner/repo/pulls/7 -f title=t -f body=b",
            "gh api repos/owner/repo/pulls/7",
            "gh api repos/owner/repo/pulls/7 -X GET -f base=other",
            "gh pr edit 7 --base main",
            "gh pr edit 7 -B main --title t",
            "gh pr edit 7 --title 'base claude/app-first' --body '-B x'",
            "gh pr edit 7 --add-label x",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)

    def test_the_default_branch_is_read_per_repository(self) -> None:
        self.remote = {"owner/repo": "main", "owner/other": "trunk"}
        self.assertAllowed("gh pr create -R owner/other --base trunk --fill")
        self.assertAsked("gh pr create -R owner/other --base main --fill", saying="'trunk'")

    def test_an_unreadable_default_branch_is_put_to_the_owner_too(self) -> None:
        self.assertAsked("gh pr create -R owner/unknown --base main --fill", saying="could not be read")

    def test_a_message_that_mentions_a_command_is_not_the_command(self) -> None:
        self.start_run()
        self.assertAllowed("gh issue comment 3 --body 'do not git push --tags or gh pr merge by hand'")
        self.assertAllowed("git log --grep='--no-verify'")


class InARun(Case):
    def setUp(self) -> None:
        super().setUp()
        self.tree = self.start_run()

    def test_a_pull_request_is_not_opened_by_hand(self) -> None:
        for command in (
            "gh pr create --title t --body b",
            "gh pr create --base main --fill",
            "gh api repos/owner/repo/pulls -X POST -f title=t -f head=b -f base=main",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="open_pr.py")
        self.assertAllowed("python3 scripts/open_pr.py owner/repo --head b --title t --body-file .queue/PR_BODY.md",
                           self.tree)

    def test_the_run_is_seen_from_the_main_checkout_and_from_any_worktree(self) -> None:
        other = self.clone / ".worktrees" / "second"
        git(self.clone, "worktree", "add", "-q", "-b", "claude/app-second", str(other))  # no .queue/ of its own
        for cwd in (self.clone, self.tree, other):
            with self.subTest(cwd=cwd.name):
                self.assertDenied("gh pr create --fill", cwd)

    def test_a_pull_request_is_not_merged_by_hand(self) -> None:
        self.assertDenied("gh pr merge 5 --merge", self.tree, saying="merge_pr.py")
        self.assertDenied("gh api -X PUT repos/owner/repo/pulls/5/merge", self.tree, saying="merge_pr.py")
        self.assertAllowed("gh api repos/owner/repo/pulls/5/merge", self.tree)  # asks whether it is merged
        self.assertAllowed("python3 scripts/merge_pr.py owner/repo 5 --head b --apply", self.tree)

    def test_hooks_are_not_gone_around(self) -> None:
        for command in (
            "git commit --no-verify -m x",
            "git commit -n -m x",
            "git commit -anm x",
            "git push --no-verify -u origin claude/app-first",
            "git -c core.hooksPath=/dev/null commit -m x",
            "git -c CORE.HOOKSPATH= commit -m x",
            "git config core.hooksPath /dev/null",
            "git config --unset core.hooksPath",
            "git config set core.hooksPath /dev/null",
            "SKIP=x git commit --no-verify -m x",
            "bash -c 'git commit --no-verify -m x'",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="hooks")

    def test_what_only_looks_like_going_around_hooks_passes(self) -> None:
        for command in (
            "git commit -m 'never use --no-verify'",
            "git commit -am 'n'",
            "git commit -m -n",
            "git commit -F .queue/MSG",
            "git config --get core.hooksPath",
            "git config core.hooksPath",
            "git config get core.hooksPath",
            "git push -n origin claude/app-first",
            'git commit -m "$(cat <<\'EOF\'\nA title\n\ngit commit --no-verify is refused\nEOF\n)"',
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, self.tree)

    def test_no_commit_on_the_default_branch(self) -> None:
        self.assertDenied("git commit -m x", self.clone, saying="'main' is the default branch")
        self.assertDenied(f"cd {self.clone} && git commit -m x", self.tree)
        self.assertDenied(f"git -C {self.clone} commit -m x", self.tree)
        self.assertDenied("git add -A\ngit commit -m x", self.clone)
        self.assertAllowed("git commit -m x", self.tree)
        self.assertAllowed(f"cd {self.tree} && git commit -m x", self.clone)

    def test_the_seeding_commit_in_a_repository_with_no_commits_is_allowed(self) -> None:
        empty = self.clone.parent / "empty"
        empty.mkdir()
        git(empty, "init", "-q", "-b", "main")
        (empty / ".queue").mkdir()
        self.assertAllowed("git commit -m 'Seed the repository'", empty)

    def test_no_push_to_the_default_branch(self) -> None:
        for command in (
            "git push origin main",
            "git push origin HEAD:main",
            "git push origin claude/app-first:refs/heads/main",
            "git push --force origin +claude/app-first:main",
            "git push --all origin",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="default branch")
        self.assertDenied("git push", self.clone, saying="'main'")
        self.assertDenied("git push origin HEAD", self.clone, saying="'main'")

    def test_a_worker_pushes_its_own_branch_and_may_force_it(self) -> None:
        for command in (
            "git push -u origin claude/app-first",
            "git push",
            "git push origin HEAD",
            "git push --force-with-lease origin claude/app-first",
            "git push -o ci.skip origin claude/app-first",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, self.tree)

    def test_no_tag_is_pushed_and_no_release_created(self) -> None:
        git(self.clone, "tag", "v1.0.0")
        for command in (
            "git push --tags",
            "git push origin --follow-tags claude/app-first",
            "git push origin v1.0.0",
            "git push origin tag v1.0.0",
            "git push origin refs/tags/v1.0.0",
            "gh release create v1.0.0 --generate-notes",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="tag")
        self.assertAllowed("git tag -l", self.tree)

    def test_a_fallback_name_stands_in_when_the_clone_does_not_know_the_default(self) -> None:
        git(self.clone, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
        self.assertDenied("git commit -m x", self.clone)
        self.assertAllowed("git commit -m x", self.tree)


class Probe(Case):
    """The guard's half of issue-queue's check that the hook is registered (scripts/guard_probe.py)."""

    PROBE = ROOT / "skills" / "issue-queue" / "scripts" / "guard_probe.py"

    def test_the_probe_is_stopped_with_the_answer(self) -> None:
        for command in (
            f"python3 {self.PROBE}",
            f"{self.clone}/.venv/bin/python -I {self.PROBE}",
            "python3 /elsewhere/plugins/issue-queue/skills/issue-queue/scripts/guard_probe.py",
            f"cd /tmp && python3 {self.PROBE}",
            f"bash -c 'python3 {self.PROBE}'",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, saying="jigs guard: PRESENT")

    def test_it_is_answered_in_a_run_too_and_names_the_guard_that_answered(self) -> None:
        verdict = self.check(f"python3 {self.PROBE}", self.start_run())
        self.assertEqual(verdict[0], "deny")
        self.assertIn(str(SCRIPT), verdict[1])

    def test_only_running_the_probe_is_the_probe(self) -> None:
        for command in (
            f"cat {self.PROBE}",
            "python3 -m unittest skills/issue-queue/tests/test_guard_probe.py",
            "git log -- skills/issue-queue/scripts/guard_probe.py",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)

    def test_the_probe_the_guard_answers_is_the_one_the_skill_ships(self) -> None:
        self.assertEqual(guard.PROBE, self.PROBE.name)
        self.assertTrue(self.PROBE.is_file())


class Hook(Case):
    """The script as Claude Code runs it: JSON in on stdin, a decision (or nothing) out on stdout."""

    def hook(self, command: str, cwd: Path, env: dict[str, str] | None = None, tool: str = "Bash") -> dict | None:
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(cwd),
                 "tool_input": {"command": command}}
        done = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(event), text=True,
                              capture_output=True, env={**ENV, **(env or {})})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def test_a_refusal_is_the_decision_claude_code_reads(self) -> None:
        tree = self.start_run()
        out = self.hook("git commit --no-verify -m x", tree)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("hooks", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_nothing_is_printed_when_no_rule_applies(self) -> None:
        tree = self.start_run()
        self.assertIsNone(self.hook("git status", tree))
        self.assertIsNone(self.hook("git commit -m x", tree))
        self.assertIsNone(self.hook("git commit --no-verify -m x", tree, tool="Read"))

    def test_the_owner_can_turn_it_off(self) -> None:
        tree = self.start_run()
        self.assertIsNone(self.hook("git commit --no-verify -m x", tree, env={"JIGS_GUARD": "off"}))

    def test_the_probe_reaches_the_session_as_a_refusal_and_runs_when_the_guard_is_off(self) -> None:
        command = f"python3 {Probe.PROBE}"
        out = self.hook(command, self.clone)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertTrue(out["hookSpecificOutput"]["permissionDecisionReason"].startswith("jigs guard: PRESENT"))
        self.assertIsNone(self.hook(command, self.clone, env={"JIGS_GUARD": "off"}))
        # With the guard off the probe does run, and says so itself.
        done = subprocess.run([sys.executable, str(Probe.PROBE)], capture_output=True, text=True,
                              env={**ENV, "JIGS_GUARD": "off", "CLAUDECODE": "1"})
        self.assertTrue(done.stdout.startswith("OFF"), done.stdout)

    def test_a_guard_that_cannot_decide_lets_the_call_through(self) -> None:
        for stdin in ("", "not json", "[]", '{"tool_name": "Bash", "tool_input": null}'):
            with self.subTest(stdin=stdin):
                done = subprocess.run([sys.executable, str(SCRIPT)], input=stdin, text=True,
                                      capture_output=True, env=ENV)
                self.assertEqual((done.returncode, done.stdout), (0, ""))
        with mock.patch.object(guard, "check", side_effect=RuntimeError("boom")), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(
                    {"tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": str(self.clone)}))), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(guard.main(), 0)
        self.assertEqual(out.getvalue(), "")

    def test_the_manifest_runs_this_script_before_every_shell_command(self) -> None:
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        (entry,) = hooks["PreToolUse"]
        self.assertEqual(entry["matcher"], "Bash")
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/guard.py", entry["hooks"][0]["command"])


if __name__ == "__main__":
    unittest.main()
