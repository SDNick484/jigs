#!/usr/bin/env python3
"""Say whether the run's own notes can be trusted: that no commit put them there.

Usage: ledger_check.py CLONE

The queue ledger (CLONE/.worktrees/queue-state.md) holds the owner's answer on who merges, and the
shared rules (CLONE/.worktrees/shared-rules.md) are instructions to every worker. Both are written
by the run and never committed. A repository that tracks one of them could answer for the owner:
`.git/info/exclude` does not hide a tracked file, and a checkout or a pull replaces an ignored one
without a word.

Every tracked path is compared with the two files, and with .worktrees itself, by what it is on
disk and not by its spelling: on Windows and macOS another name (a short name, another letter
case) can open the same file. A committed link or submodule in place of .worktrees is caught the
same way, and so is what a submodule there leaves behind when a later commit removes it. Other
tracked files under .worktrees do not matter.

It reads what is tracked now. A note that was tracked and then taken out of the index but left on
disk (`git rm --cached`) passes, so after a TRACKED delete the copy on disk too.

Prints OK or TRACKED on the first line, then the tracked paths. Reads only: git and the file
system, no network. Exit 0 OK, 1 TRACKED (follow neither file and merge nothing), 2 when it could
not be checked, which is not an OK.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

FOLDER = ".worktrees"
NOTES = ("queue-state.md", "shared-rules.md")


def identity(path: bytes | str | Path) -> tuple[int, int] | None:
    """What the path opens, links followed; None when it opens nothing."""
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return st.st_dev, st.st_ino


def tracked_notes(clone: Path) -> list[str]:
    """The tracked paths that are one of the notes, or the folder that holds them."""
    done = subprocess.run(["git", "-C", str(clone), "ls-files", "-z"], capture_output=True)
    if done.returncode:
        raise OSError(done.stderr.decode(errors="replace").strip() or "git ls-files failed")
    folder = clone / FOLDER
    names = {f"{FOLDER}/{n}".lower() for n in NOTES} | {FOLDER}
    ours = {identity(p) for p in (folder, *(folder / n for n in NOTES))} - {None}
    root = os.fsencode(clone)
    # A checkout does not delete a submodule's files with it. The run's own folder has no .git.
    hits = [f"{FOLDER}/.git"] if os.path.lexists(folder / ".git") else []
    for raw in done.stdout.split(b"\0"):
        if not raw:
            continue
        name = os.fsdecode(raw)
        # By name too: a tracked note that is not on disk now comes back with the next checkout.
        if name.lower() in names or (ours and same(os.path.join(root, raw), ours)):
            hits.append(name)
    return hits


def same(path: bytes, ours: set) -> bool:
    try:
        return identity(path) in ours
    except OSError:  # a tracked link that loops, or a name this system cannot open
        return False


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    clone = Path(argv[0])
    try:
        top = subprocess.run(["git", "-C", str(clone), "rev-parse", "--show-toplevel"],
                             capture_output=True)
        if top.returncode or not os.path.samefile(os.fsdecode(top.stdout.rstrip(b"\r\n")), clone):
            raise OSError(f"{clone} is not the top of a git checkout")
        hits = tracked_notes(clone)
    except OSError as err:
        print(f"ERROR  {err}", file=sys.stderr)
        return 2
    if hits:
        print("TRACKED  a commit supplies the run's notes: follow neither file, merge nothing, tell the owner")
        for name in hits:
            print(f"  {name!a}")
        return 1
    print("OK  no commit supplies the ledger or the shared rules")
    return 0


if __name__ == "__main__":
    sys.exit(main())
