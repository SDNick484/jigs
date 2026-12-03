#!/usr/bin/env python3
"""Open a pull request against the default branch, which is read and never typed.

Usage: open_pr.py OWNER/REPO --head BRANCH --title TITLE --body-file PATH

There is no option for the base, on purpose. A pull request whose base is another pull
request's branch merges into that branch and stops there, and GitHub still shows it as merged.
Typing the base by hand is how that happens: a branch that was started from another branch
looks as if its pull request belongs on that branch. This asks the repository for its default
branch and uses that, also for a stacked branch. Stacking is what a branch contains, never
where its pull request points.

If BRANCH already has an open pull request, none is opened: that one is reported, and moved to
the default branch if it points anywhere else. Either way the base is read back from GitHub
before the line is printed.

Prints one line:

  OPENED   #N  BRANCH against DEFAULT  URL
  EXISTS   #N  BRANCH against DEFAULT  URL   (with "was against X" when it had to be moved)
  REFUSED  the reason, and nothing was opened or changed beyond what the line says

Exit code: 0 OPENED or EXISTS, 1 REFUSED, 64 usage.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

Gh = Callable[..., Any]
OPTIONS = ("--head", "--title", "--body-file")


def gh(*args: str) -> Any:
    out = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else {}


def said(err: subprocess.CalledProcessError) -> str:
    return ((err.stderr or "").strip().splitlines()[-1:] or ["no reason given"])[0]


def parse(argv: list[str]) -> tuple[str, dict[str, str]] | None:
    """(repo, options), or None when the arguments are not exactly the ones in Usage."""
    if len(argv) != 7 or "/" not in argv[0]:
        return None
    opts = dict(zip(argv[1::2], argv[2::2]))
    if set(opts) != set(OPTIONS) or not all(opts.values()):
        return None
    return argv[0], opts


def open_pr(api: Gh, repo: str, head: str, title: str, body_file: str) -> tuple[str, str]:
    default = api(f"repos/{repo}")["default_branch"]
    if head == default:
        return "REFUSED", f"{head} is the default branch: there is nothing to open a pull request from"
    owner = repo.split("/")[0]
    existing = api(f"repos/{repo}/pulls?state=open&head={owner}:{head}")
    moved = ""
    if existing:
        pr, word = existing[0], "EXISTS"
        if pr["base"]["ref"] != default:
            moved = f"  (was against {pr['base']['ref']}: read its CI and description again)"
            try:
                pr = api("-X", "PATCH", f"repos/{repo}/pulls/{pr['number']}", "-f", f"base={default}")
            except subprocess.CalledProcessError as err:
                return "REFUSED", (f"#{pr['number']} is open against {pr['base']['ref']}, and GitHub would not "
                                   f"move it to {default}: {said(err)}")
    else:
        word = "OPENED"
        try:
            pr = api(f"repos/{repo}/pulls", "-f", f"head={head}", "-f", f"base={default}",
                     "-f", f"title={title}", "-F", f"body=@{body_file}")
        except subprocess.CalledProcessError as err:
            return "REFUSED", f"GitHub would not open it: {said(err)}"
    # What GitHub holds now, not what was sent.
    now = api(f"repos/{repo}/pulls/{pr['number']}")
    if now["base"]["ref"] != default:
        return "REFUSED", f"#{now['number']} is against {now['base']['ref']}, not {default}. Tell the owner."
    return word, f"#{now['number']}  {head} against {default}  {now.get('html_url', '')}{moved}"


def main(argv: list[str], api: Gh = gh) -> int:
    parsed = parse(argv)
    if parsed is None:
        print(__doc__)
        if "--base" in argv:
            print("There is no --base: the base is always the repository's default branch.")
        return 64
    repo, opts = parsed
    if not Path(opts["--body-file"]).is_file():
        print(f"REFUSED  no description at {opts['--body-file']}")
        return 1
    word, detail = open_pr(api, repo, opts["--head"], opts["--title"], opts["--body-file"])
    print(f"{word:<8} {detail}")
    return 1 if word == "REFUSED" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
