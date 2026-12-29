#!/usr/bin/env python3
"""Answer one question about one step, from GitHub or a running service. It closes nothing.

Usage: evidence.py contains OWNER/REPO PR (--running SHA | --health URL [--key PATH] | --body FILE [--key PATH])
       evidence.py tag OWNER/REPO NAME
       evidence.py required OWNER/REPO CHECK [CHECK ...] [--branch NAME]
       evidence.py alerts OWNER/REPO
       evidence.py identity OWNER/REPO NUMBER --since DATE

  contains   the commit a service runs includes pull request PR. The commit comes from --running, from the
             service's health URL, or from a health answer saved to a file ('-' is stdin) when only the host
             can reach it. Read the way deploy_state.py reads it (the same file deploy-check carries).
  tag        that tag exists.
  required   the branch (the default one unless --branch) refuses a merge until every CHECK has passed,
             by a ruleset or by classic branch protection.
  alerts     Dependabot alerts are on.
  identity   issue or pull request NUMBER is old enough to be the one a step recorded on DATE points at. A
             repository that was deleted and started again hands the same numbers to other things.

Prints one line, then detail:
  MET      the answer is yes, with what shows it
  NOT_MET  the answer is no, with what shows it
  UNKNOWN  nobody could tell: no network, no access, a commit GitHub does not know. Never read it as a no,
           and never as a yes.

MET proves only the sentence printed after it. Whether that sentence covers the whole step is the
reader's call, and usually the hard part (references/evidence.md).

Text from GitHub or a service is printed only where it is a name this was asked about, a number, a date, or
an error, and with control characters removed. Reads only (GET). Exit code: 0 MET, 1 NOT_MET, 2 UNKNOWN,
64 usage. Standard library only, plus `gh`.
"""

from __future__ import annotations

import argparse
import http.client
import re
import sys
import urllib.error
import urllib.parse
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import deploy_state  # noqa: E402  (a copy of deploy-check's, byte for byte: one way to read a running commit)

GitHubError = deploy_state.GitHubError
plain = deploy_state.plain

EXIT = {"MET": 0, "NOT_MET": 1, "UNKNOWN": 2}
USAGE = 64
# What git allows in a tag or branch name and a URL path takes as it is. No "..", so a name stays in its place.
REF = re.compile(r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._+/-]{0,199}")
NUMBER = re.compile(r"[1-9]\d{0,9}")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")

Api = Callable[[str], Any]
Health = Callable[[str], "tuple[str | None, str]"]
Answer = tuple[str, str]


def contains(api: Api, repo: str, number: int, running: str, source: str) -> Answer:
    """Whether `running` has the pull request's merge commit in its history."""
    pr = api(f"repos/{repo}/pulls/{number}")
    if not pr.get("merged_at"):
        return "NOT_MET", f"{repo} #{number} is not merged"
    merge = str(pr["merge_commit_sha"])
    try:
        status = api(f"repos/{repo}/compare/{merge}...{running}").get("status")
    except GitHubError as e:
        if not e.absent:
            raise
        return "UNKNOWN", f"GitHub does not know the running commit {running[:7]} in {repo} ({source})"
    what = f"{repo} #{number}, merged as {merge[:7]}"
    if status in ("identical", "ahead"):
        return "MET", f"the running commit {running[:7]} includes {what} ({source})"
    if status in ("behind", "diverged"):
        return "NOT_MET", f"the running commit {running[:7]} does not include {what} ({source})"
    return "UNKNOWN", f"GitHub did not say how {running[:7]} and {merge[:7]} are related"


def tag(api: Api, repo: str, name: str) -> Answer:
    try:
        api(f"repos/{repo}/git/ref/tags/{name}")
    except GitHubError as e:
        if not e.absent:
            raise
        api(f"repos/{repo}")  # a repository this account cannot see answers 404 to everything
        return "NOT_MET", f"{repo} has no tag {name}"
    return "MET", f"{repo} has the tag {name}"


def required(api: Api, repo: str, checks: list[str], branch: str | None) -> Answer:
    branch = branch or str(api(f"repos/{repo}")["default_branch"])
    have: set[str] = set()
    for rule in api(f"repos/{repo}/rules/branches/{branch}"):  # active rulesets only
        if rule.get("type") == "required_status_checks":
            have |= {str(c.get("context")) for c in rule["parameters"]["required_status_checks"]}
    classic = (api(f"repos/{repo}/branches/{branch}").get("protection") or {}).get("required_status_checks") or {}
    have |= {str(c) for c in classic.get("contexts") or []}
    missing = [c for c in checks if c not in have]
    if missing:
        return "NOT_MET", f"{repo} {branch} does not require: {', '.join(missing)}"
    return "MET", f"{repo} {branch} requires {', '.join(checks)}"


def alerts(api: Api, repo: str) -> Answer:
    try:
        api(f"repos/{repo}/dependabot/alerts?per_page=1")
    except GitHubError as e:
        # The same status answers "off" and "you may not look"; only the words tell them apart.
        if "disabled" in str(e).lower():
            return "NOT_MET", f"Dependabot alerts are off in {repo}"
        raise
    return "MET", f"Dependabot alerts are on in {repo}"


def end_of(since: str) -> datetime | None:
    """The last instant `since` can mean: itself, or for a bare day the end of that day anywhere on Earth."""
    try:
        when = datetime.fromisoformat(since)
    except ValueError:
        return None
    when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    return when + timedelta(hours=36) if DAY.fullmatch(since) else when


def identity(api: Api, repo: str, number: int, since: datetime) -> Answer:
    created = datetime.fromisoformat(str(api(f"repos/{repo}/issues/{number}")["created_at"]))
    when = f"{repo} #{number} was opened {created.date().isoformat()}"
    if created > since:
        return "NOT_MET", f"{when}, after the step was recorded: a different issue has that number now"
    return "MET", f"{when}, before the step was recorded"


def from_health(url: str, key: str | None = None) -> tuple[str | None, str]:
    """(the commit a health URL reports, or None; why there is none)."""
    try:
        resp = deploy_state.fetch(url, 10.0)
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        return None, deploy_state.unreachable_reason(e, 10.0)
    if not 200 <= resp.status < 300:
        return None, deploy_state.status_reason(resp)
    return deploy_state.commit_from_body(resp.body, key)


def running_commit(opts: argparse.Namespace, health: Callable[..., tuple[str | None, str]]) -> tuple[str | None, str]:
    """(the running commit, or None; where it was read, or why it could not be)."""
    if opts.running:
        return opts.running, "as given"
    if opts.body:
        try:
            body = sys.stdin.read() if opts.body == "-" else Path(opts.body).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return None, f"cannot read {opts.body}: {type(e).__name__}"
        commit, why = deploy_state.commit_from_body(body, opts.key)
        return commit, "from the saved answer" if commit else why
    commit, why = health(opts.health, opts.key) if opts.key else health(opts.health)
    host = deploy_state.host_of(deploy_state.split_url(opts.health))
    return commit, f"from {host}" if commit else f"{host}: {why}"


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="evidence.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="question", required=True)
    p = sub.add_parser("contains")
    p.add_argument("repo")
    p.add_argument("number")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--running", type=str.lower)
    source.add_argument("--health")
    source.add_argument("--body")
    p.add_argument("--key")
    p = sub.add_parser("tag")
    p.add_argument("repo")
    p.add_argument("name")
    p = sub.add_parser("required")
    p.add_argument("repo")
    p.add_argument("checks", nargs="+")
    p.add_argument("--branch")
    sub.add_parser("alerts").add_argument("repo")
    p = sub.add_parser("identity")
    p.add_argument("repo")
    p.add_argument("number")
    p.add_argument("--since", required=True)
    return ap


def usable(opts: argparse.Namespace) -> bool:
    """Whether every argument is what it should be, so that none of them can choose another API path."""
    got = vars(opts)
    return bool(
        deploy_state.REPO.fullmatch(opts.repo)
        and ".." not in opts.repo
        and (got.get("number") is None or NUMBER.fullmatch(opts.number))
        and (got.get("name") is None or REF.fullmatch(opts.name))
        and (got.get("branch") is None or REF.fullmatch(opts.branch))
        and (got.get("running") is None or deploy_state.HEX.fullmatch(opts.running))
        and (got.get("health") is None or opts.health.startswith(("http://", "https://")))
        and (got.get("since") is None or end_of(opts.since) is not None)
    )


def main(argv: list[str] | None = None, *, api: Api = deploy_state.gh,
         health: Callable[..., tuple[str | None, str]] = from_health) -> int:
    try:
        opts = parser().parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as e:
        return 0 if e.code == 0 else USAGE
    if not usable(opts):
        print(__doc__, file=sys.stderr)
        return USAGE
    try:
        if opts.question == "contains":
            running, source = running_commit(opts, health)
            verdict, said = (("UNKNOWN", f"no running commit: {source}") if running is None
                             else contains(api, opts.repo, int(opts.number), running, source))
        elif opts.question == "tag":
            verdict, said = tag(api, opts.repo, opts.name)
        elif opts.question == "required":
            verdict, said = required(api, opts.repo, opts.checks, opts.branch)
        elif opts.question == "alerts":
            verdict, said = alerts(api, opts.repo)
        else:
            since = end_of(opts.since)
            assert since is not None  # usable() checked
            verdict, said = identity(api, opts.repo, int(opts.number), since)
    except (GitHubError, KeyError, TypeError, ValueError, AttributeError) as e:
        verdict, said = "UNKNOWN", f"could not read {opts.repo} from GitHub: {type(e).__name__}: {e}"
    print(f"{verdict}  {plain(said, 400)}")
    return EXIT[verdict]


if __name__ == "__main__":
    sys.exit(main())
