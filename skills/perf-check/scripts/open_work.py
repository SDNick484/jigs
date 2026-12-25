#!/usr/bin/env python3
"""List an app's open pull requests and `Prompt:` issues, and say which of them come from outside.

Usage: open_work.py OWNER/REPO

Anyone can open an issue or a pull request on a public repository. Its text would reach an agent that has a shell, and
its branch would run as whoever starts it. So an item is `inside` only when its author is the owner, a member, or a
collaborator and, for a pull request, its branch is in the repository itself, where only people who can push put one.
Every other item is `outside`, and printed by number and author only: no title, no branch name.

Exit code: 0 listed, 1 GitHub could not be read (nothing is known then, which is not "none open"), 64 usage.
Standard library only, plus `gh`.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from typing import Any

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# GitHub's `author_association` for the people who can already change the repository.
TRUSTED_AUTHORS = {"OWNER", "MEMBER", "COLLABORATOR"}


def gh(path: str) -> list[dict[str, Any]]:
    """Every item of a list. With --paginate, `gh` writes one JSON array per page, back to back."""
    rest = subprocess.run(["gh", "api", "--paginate", path], check=True, capture_output=True, text=True).stdout.strip()
    decoder, items = json.JSONDecoder(), []
    while rest:
        page, end = decoder.raw_decode(rest)
        items.extend(page)
        rest = rest[end:].lstrip()
    return items


def why_outside(item: dict[str, Any]) -> str | None:
    """None for an item from inside. Anything missing counts as outside: that is seen and corrected, and running a
    stranger's branch is not."""
    if item.get("author_association") not in TRUSTED_AUTHORS:
        return "the author is not a collaborator"
    if "head" in item:
        # The head has no repository at all when the fork was deleted.
        head, base = ((item[side].get("repo") or {}).get("full_name") for side in ("head", "base"))
        if not head or head != base:
            return "the branch is not in this repository"
    return None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or not REPO.fullmatch(args[0]):
        print(__doc__, file=sys.stderr)
        return 64
    repo = args[0]
    try:
        pulls = gh(f"repos/{repo}/pulls?state=open&per_page=100")
        issues = [i for i in gh(f"repos/{repo}/issues?state=open&per_page=100")
                  if "pull_request" not in i and i["title"].lower().startswith("prompt:")]
    except FileNotFoundError:
        print("error: gh is not installed", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as err:
        print(f"error: GitHub could not be read: {(err.stderr or '').strip() or f'gh exited {err.returncode}'}",
              file=sys.stderr)
        return 1

    print(f"{repo}: {len(pulls)} open pull request(s), {len(issues)} open Prompt: issue(s)")
    for kind, items in (("PR", pulls), ("issue", issues)):
        for item in sorted(items, key=lambda i: i["number"]):
            why = why_outside(item)
            if why:
                author = (item.get("user") or {}).get("login") or "unknown"
                print(f"outside  {kind} #{item['number']} by {author}: {why}")
            else:
                branch = f" [{item['head']['ref']}]" if kind == "PR" else ""
                print(f"inside   {kind} #{item['number']}{branch} {item['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
