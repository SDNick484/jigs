#!/usr/bin/env python3
"""List the worktrees of a run with one verdict each, and remove the ones that are provably done.

Usage: cleanup_merged.py [CLONE] [--repo OWNER/REPO] [--apply]

  CLONE    any checkout of the repository (default: the current directory). Only worktrees
           under <main checkout>/.worktrees/ are looked at; every other worktree is ignored.
  --repo   OWNER/REPO on GitHub; default: read from the `origin` remote
  --apply  remove the REMOVE rows. Without it nothing changes: the table is printed and that is all.

One verdict per worktree, decided in this order:

  KEEP_OPEN      a pull request from its branch is open
  KEEP_DIRTY     modified or untracked files outside .queue/ (the worker's scratch folder)
  REMOVE         a pull request from its branch is merged and landed on the default branch, the
                 branch has nothing past what was merged, and the worktree is clean
  KEEP_UNMERGED  anything else: commits no merged pull request has, or no pull request at all

A squash-merged branch is not an ancestor of the default branch, so `git branch --merged` cannot
tell it from unfinished work. The verdict comes from the pull request: merged, its merge commit
on the default branch (the check landed.py makes), and the local branch tip either the pull
request's last commit or already on the default branch.

--apply, for each REMOVE row: `git worktree remove` (never --force: git itself refuses a worktree
with changes), then `git branch -D` (-D because a squash-merged branch is not "fully merged" to
git), and at the end `git worktree prune`. It never deletes a remote branch and never touches a
path outside .worktrees/. A row that cannot be removed is reported and left alone.

Exit code: 0, or 1 when --apply could not remove a row it meant to, 2 on a git or API error,
64 usage. Needs git and an authenticated `gh`.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

Gh = Callable[[str], Any]

WORKTREES = ".worktrees"
SCRATCH = ".queue"


def gh(path: str) -> Any:
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else {}


def git(cwd: Path | str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if check and done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip() or done.stdout.strip()}")
    return done


class Row:
    """One worktree under .worktrees/ and, once judged, what to do with it."""

    def __init__(self, path: Path, branch: str | None, head: str, verdict: str = "", why: str = ""):
        self.path, self.branch, self.head, self.verdict, self.why = path, branch, head, verdict, why


def repo_from_remote(url: str) -> str | None:
    """OWNER/REPO from the last two parts of a remote URL (https, ssh, or a hosted proxy)."""
    m = re.search(r"([^/:]+)/([^/:]+?)(?:\.git)?/?$", url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def worktrees(clone: Path | str) -> tuple[Path, list[Row]]:
    """The main checkout, and the worktrees under its .worktrees/ (nothing else)."""
    text = git(clone, "worktree", "list", "--porcelain").stdout
    blocks = [b for b in text.split("\n\n") if b.strip()]
    entries = []
    for block in blocks:
        fields = dict(line.split(" ", 1) if " " in line else (line, "") for line in block.splitlines())
        entries.append(fields)
    root = Path(entries[0]["worktree"]).resolve()
    rows = []
    for fields in entries[1:]:
        path = Path(fields["worktree"])
        if not inside_worktrees(root, path):
            continue
        ref = fields.get("branch", "")
        branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else None
        rows.append(Row(path, branch, fields.get("HEAD", "")))
    return root, rows


def inside_worktrees(root: Path, path: Path) -> bool:
    """True for a path strictly below <root>/.worktrees/, symlinks resolved."""
    base = (root / WORKTREES).resolve()
    resolved = path.resolve()
    return resolved != base and resolved.is_relative_to(base)


def dirty_files(path: Path) -> list[str]:
    """Changed or untracked files, leaving out the scratch folder the run itself writes to."""
    if not path.is_dir():
        return []
    out = git(path, "status", "--porcelain", "--untracked-files=all").stdout
    names = [line[3:] for line in out.splitlines()]
    return [n for n in names if n != SCRATCH and not n.startswith(SCRATCH + "/")]


def on_default(api: Gh, repo: str, default: str, sha: str) -> bool:
    try:
        status = api(f"repos/{repo}/compare/{default}...{sha}").get("status")
    except subprocess.CalledProcessError:
        return False  # a commit the remote has never seen is not on the default branch
    return status in ("behind", "identical")


def judge(api: Gh, repo: str, default: str, row: Row) -> tuple[str, str]:
    if row.branch is None:
        return "KEEP_UNMERGED", "detached HEAD: no branch to match to a pull request"
    owner = repo.split("/")[0]
    prs = api(f"repos/{repo}/pulls?head={quote(f'{owner}:{row.branch}', safe='/:')}&state=all&per_page=100")
    opened = [p for p in prs if p.get("state") == "open"]
    if opened:
        return "KEEP_OPEN", f"PR #{opened[0]['number']} is open"
    files = dirty_files(row.path)
    if files:
        more = f" and {len(files) - 1} more" if len(files) > 1 else ""
        return "KEEP_DIRTY", f"{files[0]}{more}"
    merged = [p for p in prs if p.get("merged_at")]
    if not merged:
        return "KEEP_UNMERGED", "no merged pull request from this branch"
    for pr in sorted(merged, key=lambda p: p["merged_at"], reverse=True):
        if not on_default(api, repo, default, pr["merge_commit_sha"]):
            continue
        if row.head == pr["head"]["sha"] or on_default(api, repo, default, row.head):
            return "REMOVE", f"PR #{pr['number']} merged and on {default}"
        return "KEEP_UNMERGED", f"commits after PR #{pr['number']} merged: its last commit is not {row.head[:7]}"
    return "KEEP_UNMERGED", f"PR #{merged[0]['number']} is merged but {default} does not have it"


class Refused(Exception):
    pass


def remove(root: Path, row: Row, default: str) -> None:
    """Remove one worktree and its local branch. Raises Refused or RuntimeError; never forces."""
    if row.verdict != "REMOVE":
        raise Refused(f"{row.path}: verdict is {row.verdict}, not REMOVE")
    if not inside_worktrees(root, row.path):
        raise Refused(f"{row.path}: not under {root / WORKTREES}")
    if row.branch is None or row.branch == default:
        raise Refused(f"{row.path}: will not delete branch {row.branch!r}")
    if row.path.exists():
        git(root, "worktree", "remove", str(row.path))
    else:
        git(root, "worktree", "prune")  # the directory is gone; this releases the branch
    git(root, "branch", "-D", row.branch)


def table(rows: list[Row]) -> list[str]:
    lines = []
    for r in rows:
        lines.append(f"{r.verdict:<14} {r.branch or '(detached)'}  {r.path}  {r.why}")
    return lines


def main(argv: list[str], api: Gh = gh) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], add_help=True)
    parser.add_argument("clone", nargs="?", default=".")
    parser.add_argument("--repo")
    parser.add_argument("--apply", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as err:
        return 0 if err.code == 0 else 64
    try:
        root, rows = worktrees(args.clone)
        repo = args.repo or repo_from_remote(git(root, "remote", "get-url", "origin").stdout)
        if not repo or "/" not in repo:
            print("cannot tell which GitHub repository this is: pass --repo OWNER/REPO", file=sys.stderr)
            return 64
        default = api(f"repos/{repo}")["default_branch"]
        for row in rows:
            row.verdict, row.why = judge(api, repo, default, row)
    except (RuntimeError, subprocess.CalledProcessError, KeyError) as err:
        print(f"ERROR {err}", file=sys.stderr)
        return 2

    if not rows:
        print(f"no worktrees under {root / WORKTREES}")
        return 0
    print("\n".join(table(rows)))
    counts = {v: sum(r.verdict == v for r in rows) for v in ("REMOVE", "KEEP_DIRTY", "KEEP_UNMERGED", "KEEP_OPEN")}
    print("  ".join(f"{n} {v}" for v, n in counts.items()))
    if not args.apply:
        if counts["REMOVE"]:
            print("dry run: nothing changed. Run again with --apply to remove the REMOVE rows.")
        return 0

    removed, failed = 0, 0
    for row in rows:
        if row.verdict != "REMOVE":
            continue
        try:
            remove(root, row, default)
        except (Refused, RuntimeError) as err:
            failed += 1
            print(f"FAILED  {row.branch}: {err}")
            continue
        removed += 1
        print(f"removed {row.branch}  {row.path}")
    git(root, "worktree", "prune")
    print(f"removed {removed} of {counts['REMOVE']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
