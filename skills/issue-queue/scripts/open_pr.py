#!/usr/bin/env python3
"""Open a pull request against the default branch, which is read and never typed.

Usage: open_pr.py OWNER/REPO --head BRANCH --title TITLE --body-file PATH

There is no option for the base, on purpose. A pull request whose base is another pull
request's branch merges into that branch and stops there, and GitHub still shows it as merged.
Typing the base by hand is how that happens: a branch that was started from another branch
looks as if its pull request belongs on that branch. This asks the repository for its default
branch and uses that, also for a stacked branch. Stacking is what a branch contains, never
where its pull request points.

If BRANCH already has an open pull request from the account `gh` is signed in as, none is opened:
that one is reported, and moved to the default branch if it points anywhere else. One that someone
else opened is not this run's: its description is theirs, and says what the merge closes. It is
refused and left as it is. Either way the base is read back from GitHub before the line is printed.

Prints one line:

  OPENED   #N  BRANCH against DEFAULT  URL
  EXISTS   #N  BRANCH against DEFAULT  URL   (with "was against X" when it had to be moved, and
           "description differs" when it is not what PATH holds)
  REFUSED  the reason, and nothing was opened or changed beyond what the line says

Exit code: 0 OPENED or EXISTS, 1 REFUSED, 64 usage.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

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


def login_of(pr: dict[str, Any]) -> str:
    return (pr.get("user") or {}).get("login") or "an unknown account"


def not_ours(api: Gh, prs: list[dict[str, Any]], default: str) -> str | None:
    """Why none of these open pull requests is this account's, or None when the first one is.
    Sorts `prs` so that this account's come first, and
    of those the one that needs no move."""
    try:
        me = api("user").get("login")
    except subprocess.CalledProcessError:
        me = None  # an app's token has no user
    prs.sort(key=lambda pr: (login_of(pr) != me, pr["base"]["ref"] != default))
    pr = prs[0]
    if me and login_of(pr) == me:
        return None
    found = f"#{pr['number']} is already open from this branch, by {login_of(pr)}"
    if me:
        return f"{found}, not by {me}. It is not this run's: tell the owner."
    return (f"{found}, and GitHub did not say which account this is. Use it only if the ledger has its "
            "number; else tell the owner.")


def same_text(a: str, b: str) -> bool:
    """Equal but for line ends and space at the end, which GitHub may change."""
    return [ln.rstrip() for ln in a.strip().splitlines()] == [ln.rstrip() for ln in b.strip().splitlines()]


def open_pr(api: Gh, repo: str, head: str, title: str, body_file: str) -> tuple[str, str]:
    info = api(f"repos/{repo}")
    default, home = info["default_branch"], info["full_name"]
    if head == default:
        return "REFUSED", f"{head} is the default branch: there is nothing to open a pull request from"
    # Quoted: in a URL, "fix#12" would otherwise ask for "fix". What comes back is compared with
    # what was asked, and the owner's fork can have a branch of this name too.
    existing = [pr for pr in api(f"repos/{repo}/pulls?state=open&head={home.split('/')[0]}:{quote(head, safe='/')}")
                if pr["head"]["ref"] == head and (pr["head"].get("repo") or {}).get("full_name") == home]
    moved = ""
    if existing:
        refusal = not_ours(api, existing, default)
        if refusal:
            return "REFUSED", refusal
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
    if word == "EXISTS" and not same_text(now.get("body") or "", Path(body_file).read_text(encoding="utf-8")):
        moved += "  (its description differs from the body file: read it)"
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
