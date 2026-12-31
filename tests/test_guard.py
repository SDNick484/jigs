"""The run guard (hooks/guard.py) against real throwaway git repositories. No network: `gh` is never reached."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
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


class InASweep(Case):
    """sibling-sweep keeps a `.sweep/` folder beside its checkouts. Only its merges are covered."""

    MERGES = (
        "gh pr merge 5 --squash",
        "gh pr merge 5 --auto --squash",
        "gh pr merge -R owner/repo 5 --admin",
        "gh api -X PUT repos/owner/repo/pulls/5/merge -f merge_method=squash",
        "gh api repos/owner/repo/merges -f base=main -f head=x",
        "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { x } }'",
    )

    def setUp(self) -> None:
        super().setUp()
        self.root = self.clone.parent  # the folder that holds every checkout
        (self.root / ".sweep").mkdir()

    def test_a_pull_request_is_not_merged_by_hand(self) -> None:
        (self.clone / "src").mkdir()
        for command in self.MERGES:
            for cwd in (self.root, self.clone, self.clone / "src"):
                with self.subTest(command=command, cwd=cwd.name):
                    self.assertDenied(command, cwd, saying="sibling-sweep/scripts/merge_pr.py")

    def test_the_script_the_refusal_names_is_there_and_may_run(self) -> None:
        self.assertTrue((ROOT / "skills" / "sibling-sweep" / "scripts" / "merge_pr.py").is_file())
        self.assertAllowed("python3 scripts/merge_pr.py owner/repo 5 --head b --method squash,merge --apply", self.root)

    def test_nothing_else_is_refused_in_a_sweep(self) -> None:
        for command in (
            "gh pr create --title t --body b", "gh api repos/owner/repo/pulls/5/merge", "gh pr view 5",
            "git push -u origin the-change", "gh api repos/owner/repo/merges -f base=the-change -f head=main",
            "gh api -X PUT repos/owner/repo/contents/a.md -f content=x",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, self.clone)

    def test_a_merge_outside_the_sweeps_folder_is_let_through(self) -> None:
        (self.root / ".sweep").rmdir()
        for command in self.MERGES:
            with self.subTest(command=command):
                self.assertAllowed(command, self.clone)

    def test_a_queue_run_inside_it_keeps_its_own_answer(self) -> None:
        self.assertDenied("gh pr merge 5", self.start_run(), saying="issue-queue/scripts/merge_pr.py")


class Reading(Case):
    """The same commands, written the other ways a shell accepts."""

    def setUp(self) -> None:
        super().setUp()
        self.tree = self.start_run()
        git(self.clone, "tag", "v1.0.0")

    def test_a_command_in_any_position_is_read(self) -> None:
        bad = "git push origin main"
        for command in (
            f"bash -lc '{bad}'", f"sh -ec '{bad}'", f"bash -o pipefail -euxc '{bad}'", f"bash --norc -c '{bad}' x",
            f"/bin/bash -c \"bash -lc '{bad}'\"", f"eval '{bad}'", f"bash <<'EOF'\n{bad}\nEOF", f"bash <<< '{bad}'",
            f"for i in 1 2 3; do {bad} && break; sleep 5; done", f"until {bad}; do sleep 1; done",
            f"if true; then {bad}; fi", f"if ! {bad}; then echo no; fi", f"{{ {bad}; }}", f"({bad})",
            f"f() {{ {bad}; }}; f", f"case x in x) {bad};; esac", f"echo $({bad})", f'echo "a $({bad}) b"', f"echo `{bad}`",
            f"diff <({bad}) x", f"echo $(({bad}) ; true)", f"echo $((1 + 2)) && {bad}", f"timeout 60 {bad}", f"timeout -k 5 -s KILL 1m {bad}", f"time -p {bad}",
            f"env -i A=b {bad}", f"env -u X {bad}", f"sudo -u someone {bad}", f"nice -n 5 {bad}", f"stdbuf -oL {bad}",
            f"nohup setsid {bad} &", f"A=1 B='x y' {bad}", f"true|{bad}", f"true;{bad}", f"true&&{bad}",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="default branch")

    def test_line_ends_quotes_and_comments_do_not_hide_the_next_command(self) -> None:
        bad = "git push origin main"
        for before in (
            'git add -A\ngit commit -m "Title\n\nBody; it\'s long"', "# Let's publish the fix", "true # don't",
            "cat > x <<EOF\nit's (a \"note\nEOF", "cat <<-'E F'\n\tdon't\n\tE F", "echo \\\n  hello", "echo $'it\\'s'",
            "echo ${x:-(} $(( (1+2) * 3 ))", "echo a#b", "case x in\n a|b) ls ;;\nesac",
        ):
            with self.subTest(before=before):
                self.assertDenied(f"{before}\n{bad}", self.tree, saying="default branch")
        # Not a whole command line: every line is still looked at.
        self.assertDenied(f"echo 'open\n{bad}", self.tree)

    def test_a_command_that_is_only_text_is_not_run(self) -> None:
        for command in (
            "cat <<'EOF'\ngit push origin main\nEOF", "git commit -m \"$(cat <<'EOF'\nIt's\ngit push origin main\nEOF\n)\"",
            "# git push origin main", "ls # git push origin main", "echo 'x\ngit push origin main\n'",
            "echo git push origin main", "for w in git push origin main; do echo $w; done",
            "bash script.sh git push origin main", "command -v git", "grep -c 'git push origin main' x",
            "cat <<EOF > notes.md\nbash -c 'git push origin main'\nEOF",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, self.tree)

    def test_a_redirection_is_not_an_argument(self) -> None:
        for command in ("git push 2>&1 | tail -3", "git push origin 2>&1", "git push origin > log", "git push 2>/dev/null",
                        "git push &> log", "git push origin >& log", "git push < /dev/null", "2>&1 git push", "git push # now"):
            with self.subTest(command=command):
                self.assertDenied(command, self.clone, saying="'main'")
                self.assertAllowed(command, self.tree)

    def test_the_folder_is_followed(self) -> None:
        away = str(self.clone.parent)
        for command in (
            f"cd {away} && ls && cd - && git push origin main", f"cd -P {self.clone}; git push origin main",
            f"(cd {away} && ls); git push origin main", f"echo $(cd {away}; ls) && git push origin main",
            f"pushd {away}; popd; git push origin main", f"pushd {away}; pushd; git push origin main",
            f"cd {away}; cd -- {self.clone}; git push origin main", "cd ./no/such && git push origin main",
            f"cd {away} && env -C {self.clone} git push origin main",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.clone)
        self.assertAllowed(f"cd {away} && git push origin main", self.clone)
        self.assertAllowed(f"(cd {away} && git push origin main)", self.clone)
        # A worktree this line makes is on its own branch.
        self.assertAllowed("git worktree add -b b .worktrees/b && cd .worktrees/b && git commit -m x", self.clone)

    def test_a_push_target_in_any_spelling(self) -> None:
        for spec in ("heads/main", "x:heads/main", ":", "+:", "'refs/heads/*:refs/heads/*'", "'refs/*:refs/*'", "'*:*'",
                     "'refs/heads/m*'", ":main", "b main"):
            with self.subTest(spec=spec):
                self.assertDenied(f"git push origin {spec}", self.tree, saying="default branch")
        for spec in ("tags/v1.0.0", "x:tags/v2", "'refs/tags/*'", "--tag"):
            with self.subTest(spec=spec):
                self.assertDenied(f"git push origin {spec}", self.tree, saying="tag")
        for spec in ('"$(git branch --show-current)"', "$(git rev-parse --abbrev-ref HEAD)"):
            with self.subTest(spec=spec):
                self.assertDenied(f"git push origin {spec}", self.clone, saying="'main'")
                self.assertAllowed(f"git push -u origin {spec}", self.tree)
        for spec in ("'refs/heads/claude/*:refs/heads/claude/*'", '"$branch"', "heads/claude/app-first",
                     "claude/app-first '^refs/heads/main'"):
            with self.subTest(spec=spec):
                self.assertAllowed(f"git push origin {spec}", self.clone)

    def test_the_short_option_of_am_and_a_shortened_long_one(self) -> None:
        for command in ("git am -n fix.patch", "git am -3n fix.patch", "git am --no-verify x", "git commit --no-verif -m x"):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="hooks")
        for command in ("git am -3 fix.patch", "git am -p1 x", "git commit -uno -m x", "git commit -Skeyn -m x",
                        "git merge -n x", "git cherry-pick -n x", "git rebase -n main"):
            with self.subTest(command=command):
                self.assertAllowed(command, self.tree)

    def test_gh_with_the_repository_first_and_with_its_aliases(self) -> None:
        for command, saying in (
            ("gh pr -R owner/repo merge 12 --merge", "merge_pr.py"), ("gh pr --repo=owner/repo merge 12", "merge_pr.py"),
            ("gh pr new --fill", "open_pr.py"), ("gh -R owner/repo pr create --fill", "open_pr.py"),
            ("gh release new v1", "tag"), ("gh release -R owner/repo create v1", "tag"),
            ("gh release edit v1 --draft=false", "tag"),
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying=saying)
        self.assertAllowed("gh release list", self.tree)
        self.assertAllowed("gh pr -R owner/repo view 12", self.tree)

    def test_other_api_calls_that_merge_or_write_the_default_branch(self) -> None:
        for command, saying in (
            ("gh api repos/owner/repo/merges -f base=main -f head=x", "merge_pr.py"),
            ("gh api -X PUT https://api.github.com/repos/owner/repo/pulls/5/merge", "merge_pr.py"),
            ("gh api graphql -f query='mutation { mergePullRequest(input: {}) { x } }'", "merge_pr.py"),
            ("gh api graphql -f query='mutation { createPullRequest(input: {}) { x } }'", "open_pr.py"),
            ("gh api -X PATCH repos/owner/repo/git/refs/heads/main -f sha=x", "default branch"),
            ("gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/main -f sha=x", "default branch"),
            ("gh api -X DELETE repos/owner/repo/git/refs/heads/main", "default branch"),
            ("gh api -X PUT repos/owner/repo/contents/a.md -f message=x -f content=x", "default branch"),
            ("gh api repos/owner/repo/merge-upstream -f branch=main", "default branch"),
            ("gh api repos/owner/repo/git/refs -f ref=refs/tags/v1 -f sha=x", "tag"),
            ("gh api repos/owner/repo/releases -f tag_name=v1", "tag"),
            ("gh api -X PATCH repos/owner/repo/releases/7 -F draft=false", "tag"),
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying=saying)
                self.assertAllowed(command, self.clone.parent)
        for command in (
            "gh api repos/owner/repo/releases", "gh api repos/owner/repo/git/refs/heads/main",
            "gh api repos/owner/repo/git/refs -f ref=refs/heads/claude/x -f sha=x",
            "gh api -X PUT repos/owner/repo/contents/a.md -f branch=claude/x -f content=x",
            "gh api -X DELETE repos/owner/repo/git/refs/heads/claude/app-first",
            "gh api repos/owner/repo/issues/3/comments -f body='mergePullRequest'",
            "gh api -X POST repos/owner/repo/actions/jobs/9/rerun",
            "gh api graphql -f query='query { viewer { login } }'",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, self.tree)

    def test_what_the_text_does_not_say_is_let_through(self) -> None:
        for command in (
            'git push origin "claude/${d##*/}"', 'git push origin "${b%%/*}"', "git push origin 'refs/notes/*'",
            "git push --force-with-lease origin $(git branch --list 'claude/*')",
            "git push origin \"$(git for-each-ref --format='%(refname:short)' 'refs/heads/claude/*')\"",
            'git push origin "$(git rev-parse --abbrev-ref HEAD):claude/y"',
            'git -C "$WT" push -u origin "$(git -C "$WT" branch --show-current)"',
            "for w in .worktrees/*; do git -C $w push -u origin HEAD; done", 'cd "$WT" && git commit -m y',
            'for w in .worktrees/*; do (cd "$w" && git push); done', 'cd "$WT/sub" && cd x && git commit -m y',
            "gh api graphql -f query='query { repository(owner:\"o\",name:\"r\") { ref(qualifiedName:\"refs/tags/v1\") { id } } }'",
            "gh api -X PUT repos/owner/repo/contents/a.md --input body.json", "gh api repos/owner/repo/merges --input b.json",
            "gh api -X DELETE repos/owner/repo/releases/assets/3", "gh api -X PATCH repos/owner/repo/releases/7 -f body=x",
            "gh pr create --help", "gh pr merge --help",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, self.clone)
        for command in ('cd "$WT" && git push origin main', 'git -C "$WT" commit --no-verify -m x',
                        'git push origin "$(git branch --show-current):main"', "git push origin $x:refs/heads/main",
                        'cd "$WT"; cd ' + str(self.clone) + "; git commit -m x"):
            with self.subTest(command=command):
                self.assertDenied(command, self.clone)

    def test_a_case_pattern_does_not_end_a_subshell(self) -> None:
        self.assertAllowed("(cd .worktrees/claude-app-first; case $x in a) ls;; (b) ls;; esac; git commit -m x)", self.clone)
        self.assertDenied("(cd .worktrees/claude-app-first; case $x in a) ls;; esac); git commit -m x", self.clone)

    def test_a_here_document_that_is_run(self) -> None:
        bad = "git push origin main"
        for command in (
            f"cat <<EOF | bash\n{bad}\nEOF", f"bash -s -- a <<EOF\n{bad}\nEOF", f"cat <<EOF\n$({bad})\nEOF", f"echo '{bad}' | sh",
            f"(( x = 1 << 4 ))\n{bad}", f"for ((i=0; i<3; i++)); do {bad}; done", f'echo "${{x:-$({bad})}}"',
            f"env -S '{bad}'", f"flock /tmp/l {bad}", f"trap '{bad}' EXIT",
        ):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="default branch")
        for command in (f'gh issue create --title t --body "$(cat <<EOF\n{bad}\nEOF)"', f"cat <<'EOF'\n$({bad})\nEOF",
                        f"cat <<EOF | tee x\n{bad}\nEOF", f"echo '{bad}' | grep push"):
            with self.subTest(command=command):
                self.assertAllowed(command, self.tree)

    def test_a_question_does_not_hide_a_refusal(self) -> None:
        self.assertDenied("gh pr edit 5 --base other && git push origin main", self.tree, saying="default branch")
        self.assertAsked("gh pr edit 5 --base other && git push", self.tree)

    def test_a_tag_and_a_branch_of_the_same_line_are_known(self) -> None:
        for command in ("git tag -a v2 -m x\ngit push origin v2", "git tag v2.0.0 && git push origin v2.0.0",
                        'git tag "$V" && (git push origin "$V")'):
            with self.subTest(command=command):
                self.assertDenied(command, self.tree, saying="tag")
        self.assertAllowed("git tag -l v2 && git push origin v2", self.tree)
        self.assertAllowed("git checkout -b claude/y && git commit -m x", self.clone)
        self.assertAllowed("git switch -c claude/y && git push -u origin HEAD", self.clone)
        self.assertDenied("git switch main && git commit -m x", self.tree)
        self.assertDenied("git checkout main && git merge claude/x && git push", self.tree)
        self.assertDenied("git checkout README.md && git commit -m x", self.clone)

    def test_what_a_line_switched_holds_in_the_whole_checkout_and_nowhere_else(self) -> None:
        (self.clone / "src").mkdir(exist_ok=True)
        (self.tree / "src").mkdir(exist_ok=True)
        self.assertAllowed("git checkout -b claude/y && cd src && git commit -m x", self.clone)
        self.assertAllowed("git -C . checkout -b claude/y && git -C . commit -m x", self.clone)
        self.assertDenied("git switch main && cd src && git commit -m x", self.tree)
        self.assertDenied(f"git -C {self.tree} switch claude/y && git commit -m x", self.clone)
        self.assertAllowed('git checkout "$b" && git push --force-with-lease', self.clone)
        self.assertAllowed('trap "git switch main" EXIT; git commit -m x', self.tree)

    def test_the_folder_we_are_in_by_another_name(self) -> None:
        for command in ('cd "$(git rev-parse --show-toplevel)" && git commit -m x', 'cd "$PWD" && git commit -m x',
                        "cd $(pwd) && git push", 'git -C "${PWD}" push', "cd `git rev-parse --show-toplevel`; git push"):
            with self.subTest(command=command):
                self.assertDenied(command, self.clone)

    def test_listing_tags_makes_none(self) -> None:
        branch = "claude/app-first"
        for option in ("--merged", "--no-merged", "--no-contains", "--sort=v:refname --merged"):
            self.assertAllowed(f"git tag {option} {branch}; git push origin {branch}", self.tree)

    def test_a_base_in_a_repository_the_line_does_not_name_is_not_judged(self) -> None:
        for command in ("for r in a b; do gh api repos/$r/pulls -f head=b -f base=other; done",
                        'gh api "repos/$REPO/pulls/5" -X PATCH -f base=other'):
            with self.subTest(command=command):
                self.assertAllowed(command, self.clone.parent)
        self.assertDenied('gh api "repos/$REPO/pulls" -f head=b -f base=main', self.tree, saying="open_pr.py")
        self.assertAllowed('gh api -X PUT repos/o/r/contents/a "${args[@]}"', self.tree)

    def test_combined_letters_and_a_repository_in_a_variable(self) -> None:
        self.assertAsked("gh pr create -fB other", self.clone.parent)
        self.assertDenied("gh api -iX PUT repos/owner/repo/pulls/5/merge", self.tree, saying="merge_pr.py")
        self.assertDenied('gh api -X PUT "repos/$REPO/pulls/5/merge"', self.tree, saying="merge_pr.py")
        self.assertDenied('gh api "repos/$REPO/releases" -f tag_name=v1', self.tree, saying="tag")
        self.assertDenied("git config --file .git/config core.hooksPath /dev/null", self.tree, saying="hooks")

    def test_an_api_call_outside_a_run_asks_github_nothing(self) -> None:
        guard.default_branch.reset_mock()
        self.assertAllowed("gh api -X PUT repos/o/r/contents/a -f content=x", self.clone.parent)
        self.assertAllowed("gh api -X PATCH repos/o/r/git/refs/heads/b -f sha=x", self.clone.parent)
        guard.default_branch.assert_not_called()

    def test_a_long_command_is_read_quickly(self) -> None:
        body = "\n".join(f"line {n} it's \"quoted\" (x)" for n in range(20000))
        started = time.monotonic()
        self.assertDenied(f"cat > x <<'EOF'\n{body}\nEOF\ngit push origin main", self.tree)
        self.assertIsNone(self.check("echo " + "$(" * 3000))
        self.assertIsNone(self.check("echo " + "$((1 " * 24000))
        self.assertLess(time.monotonic() - started, 5)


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



class Antigravity(Case):
    """The script as Antigravity runs it: `toolCall` in, a flat decision (or `{}`) out."""

    def raw(self, event: object, env: dict[str, str] | None = None) -> str:
        done = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(event), text=True,
                              capture_output=True, env={**ENV, **(env or {})})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def hook(self, command: str, cwd: Path, arg_cwd: Path | None = None, env: dict[str, str] | None = None,
             tool: str = "run_command") -> dict:
        args = {"CommandLine": command, "WaitMsBeforeAsync": 500}
        if arg_cwd:
            args["Cwd"] = str(arg_cwd)
        event = {"hookEventName": "PreToolUse", "cwd": str(cwd), "toolCall": {"name": tool, "args": args}}
        return json.loads(self.raw(event, env))

    def test_a_refusal_has_the_two_keys_antigravity_reads_and_no_other(self) -> None:
        out = self.hook("git commit --no-verify -m x", self.start_run())
        self.assertEqual(set(out), {"decision", "reason"})
        self.assertEqual(out["decision"], "deny")
        self.assertTrue(out["reason"].startswith("jigs guard: --no-verify"), out["reason"])

    def test_the_documented_top_level_folder_is_enough(self) -> None:
        tree = self.start_run()
        self.assertEqual(self.hook("git push origin main", tree)["decision"], "deny")
        self.assertEqual(self.hook("git push origin main", self.clone)["decision"], "deny")

    def test_the_commands_own_folder_wins_over_the_top_level_one(self) -> None:
        tree = self.start_run()
        outside = self.clone.parent
        command = "git commit --no-verify -m x"
        self.assertEqual(self.hook(command, outside), {})
        self.assertEqual(self.hook(command, outside, arg_cwd=tree)["decision"], "deny")
        self.assertEqual(self.hook(command, tree, arg_cwd=outside), {})

    def test_with_no_folder_given_it_is_the_one_the_hook_runs_in(self) -> None:
        tree = self.start_run()
        event = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git commit --no-verify -m x"}}, "cwd": ""}
        done = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(event), text=True,
                              capture_output=True, env=ENV, cwd=tree)
        self.assertEqual(json.loads(done.stdout)["decision"], "deny")

    def test_a_base_that_is_not_the_default_branch_always_asks(self) -> None:
        # `ask` would be skipped after "Always Allow"; `force_ask` is not.
        out = self.hook("gh pr create --base claude/app-first --fill", self.clone)
        self.assertEqual(set(out), {"decision", "reason"})
        self.assertEqual(out["decision"], "force_ask")
        self.assertIn("'claude/app-first'", out["reason"])

    def test_what_no_rule_covers_passes_through(self) -> None:
        tree = self.start_run()
        for command in ("git status", "git commit -m x", "ls"):
            with self.subTest(command=command):
                self.assertEqual(self.hook(command, tree), {})

    def test_another_tool_passes_through(self) -> None:
        tree = self.start_run()
        for tool in ("view_file", "write_to_file", "Bash"):
            with self.subTest(tool=tool):
                self.assertEqual(self.hook("git commit --no-verify -m x", tree, tool=tool), {})

    def test_the_probe_is_stopped_with_the_answer(self) -> None:
        out = self.hook(f"python3 {Probe.PROBE}", self.clone)
        self.assertEqual(out["decision"], "deny")
        self.assertTrue(out["reason"].startswith("jigs guard: PRESENT"), out["reason"])

    def test_the_owner_can_turn_it_off(self) -> None:
        tree = self.start_run()
        for command in ("git commit --no-verify -m x", f"python3 {Probe.PROBE}"):
            with self.subTest(command=command):
                self.assertEqual(self.hook(command, tree, env={"JIGS_GUARD": "off"}), {})

    def test_a_guard_that_cannot_decide_lets_the_call_through(self) -> None:
        tree = self.start_run()
        for call in (None, [], "run_command", {}, {"name": "run_command"}, {"name": "run_command", "args": None},
                     {"name": "run_command", "args": {"CommandLine": 7}}):
            with self.subTest(call=call):
                self.assertEqual(self.raw({"toolCall": call, "cwd": str(tree)}), "{}")
        event = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git push"}}, "cwd": str(self.clone)}
        with mock.patch.object(guard, "check", side_effect=RuntimeError("boom")), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(event))), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(guard.main(), 0)
        self.assertEqual(out.getvalue().strip(), "{}")


if __name__ == "__main__":
    unittest.main()
