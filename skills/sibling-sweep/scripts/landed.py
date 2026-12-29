#!/usr/bin/env python3
"""Say where each pull request ended up, instead of trusting "merged".

Usage: landed.py OWNER/REPO [--opened] PR [PR ...]

A pull request can be merged without its commits reaching the default branch: when its base
was another pull request's branch, the merge goes into that branch and stops there. GitHub
shows it as merged either way. This reads each one and prints a verdict per line:

  LANDED          merged, and its merge commit is on the default branch
  NOT_ON_DEFAULT  merged into another branch; the default branch does not have it
  WRONG_BASE      still open, and opened against a branch that is not the default branch:
                  merging it as it stands will not reach the default branch
  OPEN            still open, against the default branch
  CLOSED          closed without merging

With --opened, for the pull requests a run opened, before it reports them: OPEN is the
expected answer, and a WRONG_BASE one is moved to the default branch there and then:

  RETARGETED      was open against another branch; its base is now the default branch.
                  Its checks ran against the old base and its description may still name
                  it: read CI again and correct the description before reporting

If GitHub refuses the move, the line stays WRONG_BASE with the reason. Only pass --opened
for pull requests this run opened: it changes them.

Exit code: 0 when every pull request named is LANDED (with --opened: LANDED, OPEN or
RETARGETED), 1 otherwise, 64 usage.
"""
from __future__ import annotations

import json
import subprocess
import sys
from typing import Any, Callable

Gh = Callable[..., Any]


def gh(*args: str) -> Any:
    out = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else {}


def verdict(api: Gh, repo: str, default: str, number: str) -> tuple[str, str]:
    pr = api(f"repos/{repo}/pulls/{number}")
    base = pr["base"]["ref"]
    if pr.get("merged"):
        # "behind" or "identical": the default branch contains the merge commit. This also
        # holds when the pull request was merged into a branch that later reached the
        # default branch, which is landed too.
        cmp_ = api(f"repos/{repo}/compare/{default}...{pr['merge_commit_sha']}")
        if cmp_.get("status") in ("behind", "identical"):
            return "LANDED", f"on {default}"
        return "NOT_ON_DEFAULT", f"merged into {base}; {default} does not have it"
    if pr["state"] == "open":
        if base != default:
            return "WRONG_BASE", f"opened against {base}, not {default}"
        return "OPEN", f"against {default}"
    return "CLOSED", "closed without merging"


def retarget(api: Gh, repo: str, default: str, number: str) -> tuple[str, str]:
    """Move an open pull request onto the default branch, and read back that it is there."""
    was = api(f"repos/{repo}/pulls/{number}")["base"]["ref"]
    try:
        api("-X", "PATCH", f"repos/{repo}/pulls/{number}", "-f", f"base={default}")
    except subprocess.CalledProcessError as err:
        said = (err.stderr or "").strip().splitlines()[-1:] or ["no reason given"]
        return "WRONG_BASE", f"opened against {was}, and GitHub would not move it to {default}: {said[0]}"
    word, detail = verdict(api, repo, default, number)
    if word != "OPEN":
        return word, detail
    return "RETARGETED", f"was against {was}, now against {default}: read its CI and description again"


def main(argv: list[str], api: Gh = gh) -> int:
    opened = "--opened" in argv
    argv = [a for a in argv if a != "--opened"]
    if len(argv) < 2 or "/" not in argv[0] or not all(a.isdigit() for a in argv[1:]):
        print(__doc__)
        return 64
    repo, numbers = argv[0], argv[1:]
    default = api(f"repos/{repo}")["default_branch"]
    fine = {"LANDED", "OPEN", "RETARGETED"} if opened else {"LANDED"}
    all_fine = True
    for n in numbers:
        word, detail = verdict(api, repo, default, n)
        if opened and word == "WRONG_BASE":
            word, detail = retarget(api, repo, default, n)
        all_fine = all_fine and word in fine
        print(f"{word:<15} #{n}  {detail}")
    return 0 if all_fine else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
