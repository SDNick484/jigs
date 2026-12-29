#!/usr/bin/env python3
"""Merge one pull request for the owner, only when everything that makes it safe is true.

Usage: merge_pr.py OWNER/REPO PR --head BRANCH [--at SHA] [--method LIST] [--apply]

For a run where the owner chose, at the start, to have green pull requests merged for them.
Without --apply it changes nothing and says what it would do. It refuses, and leaves the pull
request to the owner, unless all of these hold, checked in this order:

  - the pull request is open, is not a draft, and its head branch is BRANCH (the branch the
    run's ledger has for it: the run merges what it opened and nothing else)
  - that branch is in OWNER/REPO itself and not in a fork: anyone can fork the repository and
    open a pull request from a branch with the same name
  - it is opened against the default branch (anything else merges into another branch and
    stops there)
  - GitHub does not report a conflict with the default branch
  - ci_state.py says GREEN for its head commit. Not PENDING, not REQUEUE, and not NO_CI: with
    no CI there is nothing but an agent's word, and the owner merges on that, not the run
  - GitHub says the default branch's rules are met (a required review, a required check, a
    branch that has to be up to date). This is asked, and not left for GitHub to refuse: the
    owner's token can often bypass those rules, and then GitHub merges without a word

Then it merges with a merge commit, naming the head commit it read CI for, so GitHub refuses if
the branch moved in between. A merge commit and never a squash: a squash rewrites what the
branches stacked above it sit on. If GitHub refuses (branch protection, a required review, a
merge method the repository does not allow), that is the answer: it never retries another way
and never uses an administrator override. Last, it checks the merge is on the default branch.

Two options, for pull requests nothing is stacked on (a sweep over many repositories):

  --method LIST  the merge methods to consider, in order, such as squash,merge,rebase. It reads
                 which ones the repository's settings allow and uses the first allowed one. It
                 refuses when none is, or when GitHub does not say (it tells only an account that
                 can push). A ruleset can allow fewer than the settings do, and is not read here.
  --at SHA       the full head commit recorded earlier: it refuses when the head is another one

Prints one line: MERGED, WOULD_MERGE or REFUSED, with the reason.
Exit code: 0 MERGED or WOULD_MERGE, 1 REFUSED, 64 usage.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_state  # noqa: E402  (the copy beside this file)
import landed  # noqa: E402

Gh = Callable[..., Any]

# The mergeable_state values that say the base branch's rules are met. "unstable" is a check that is
# not required and did not pass: ci_state judges that one. Any other value is not a yes.
RULES_MET = {"clean", "has_hooks", "unstable"}
# --method's names -> the repository setting that allows each, and what to call it.
METHODS = {
    "merge": ("allow_merge_commit", "merge commit"),
    "squash": ("allow_squash_merge", "squash"),
    "rebase": ("allow_rebase_merge", "rebase"),
}
STATE_READS, STATE_WAIT = 10, 3  # how often to ask again while it is "unknown", and the seconds between


def refusal(api: Gh, repo: str, number: str, head: str, sleep: Callable[[float], None],
            at: str | None = None) -> tuple[str | None, str]:
    """(why not, head sha). The reason is None when the pull request may be merged."""
    pr = api(f"repos/{repo}/pulls/{number}")
    # GitHub works mergeable_state out in the background, again after every push and every merge.
    for _ in range(STATE_READS):
        if pr["state"] != "open" or pr.get("mergeable_state") != "unknown":
            break
        sleep(STATE_WAIT)
        pr = api(f"repos/{repo}/pulls/{number}")
    sha = pr["head"]["sha"]
    default = api(f"repos/{repo}")["default_branch"]
    if pr.get("merged"):
        return "already merged", sha
    if pr["state"] != "open":
        return "closed", sha
    if pr.get("draft"):
        return "a draft", sha
    if pr["head"]["ref"] != head:
        return f"its head branch is {pr['head']['ref']}, not {head}: not the branch this run has for it", sha
    # The name alone does not say whose branch it is. The head repository is null once a fork is deleted.
    home, source = pr["base"]["repo"]["full_name"], pr["head"]["repo"]
    if not source or source["full_name"] != home:
        where = source["full_name"] if source else "a repository that no longer exists"
        return f"its head branch is in {where}, not {home}: not a branch this run pushed", sha
    if at and sha != at:
        return f"its head moved from {at[:7]} to {sha[:7]} since it was recorded", sha
    if pr["base"]["ref"] != default:
        return f"opened against {pr['base']['ref']}, not {default}", sha
    if pr.get("mergeable") is False:
        return f"conflicts with {default}", sha
    verdict = ci_state.evaluate(api, repo, sha)[0]
    if verdict != "GREEN":
        return f"CI is {verdict} on {sha[:7]}", sha
    state = pr.get("mergeable_state")
    if state not in RULES_MET:
        return f"GitHub does not say the rules of {default} are met (mergeable_state is {state})", sha
    return None, sha


def choose(api: Gh, repo: str, order: list[str]) -> tuple[str | None, str]:
    """(the first method in `order` the repository allows, why there is none)."""
    try:
        settings = api(f"repos/{repo}")
    except subprocess.CalledProcessError:
        return None, "the merge methods the repository allows could not be read"
    for method in order:
        allowed = settings.get(METHODS[method][0])
        if allowed is True:
            return method, ""
        if allowed is not False:
            return None, f"GitHub does not say whether the repository allows {method}"
    return None, f"the repository allows none of: {', '.join(order)}"


def take(argv: list[str], name: str) -> tuple[str | None, list[str]]:
    """(the value after option `name`, the arguments without the two). None when it is not given;
    "" when its value is missing."""
    if name not in argv:
        return None, argv
    i = argv.index(name)
    value = argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("--") else ""
    return value, argv[:i] + argv[i + (2 if value else 1):]


def main(argv: list[str], api: Gh = ci_state.gh, sleep: Callable[[float], None] = time.sleep) -> int:
    methods, argv = take(argv, "--method")
    at, argv = take(argv, "--at")
    order = methods.split(",") if methods is not None else []
    if (any(m not in METHODS for m in order) or at is not None and not re.fullmatch(r"[0-9a-f]{40}", at)
            or any(a.startswith(("--method", "--at")) for a in argv)):  # --method=squash is not passed over
        print(__doc__)
        return 64
    args = [a for a in argv if not a.startswith("--")]
    if "--head" not in argv or len(args) != 3 or "/" not in args[0] or not args[1].isdigit():
        print(__doc__)
        return 64
    repo, number, head = args  # --head's value is the third plain argument
    if argv[argv.index("--head") + 1 : argv.index("--head") + 2] != [head]:
        print(__doc__)
        return 64

    why, sha = refusal(api, repo, number, head, sleep, at)
    method: str | None = "merge"
    if order and not why:
        method, why = choose(api, repo, order)
    if why or not method:
        print(f"REFUSED      #{number}  {why}. The owner merges this one.")
        return 1
    if "--apply" not in argv:
        print(f"WOULD_MERGE  #{number}  {head} at {sha[:7]}, {METHODS[method][1]} (run again with --apply)")
        return 0
    try:
        api("-X", "PUT", f"repos/{repo}/pulls/{number}/merge", "-f", f"merge_method={method}", "-f", f"sha={sha}")
    except subprocess.CalledProcessError as err:
        said = (err.stderr or "").strip().splitlines()[-1:] or ["no reason given"]
        print(f"REFUSED      #{number}  GitHub would not merge it: {said[0]}. The owner merges this one.")
        return 1
    word, detail = landed.verdict(api, repo, api(f"repos/{repo}")["default_branch"], number)
    if word != "LANDED":
        print(f"REFUSED      #{number}  merged but {word}: {detail}. Stop merging and tell the owner.")
        return 1
    print(f"MERGED       #{number}  {head} at {sha[:7]}, {METHODS[method][1] + ', ' if order else ''}{detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
