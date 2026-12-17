#!/usr/bin/env python3
"""Check three lines of the go-live checklist from outside, the same way every time.

Usage: golive_check.py HEALTH_URL [--expect SHA] [--repo OWNER/REPO] [--header NAME=ENV_VAR ...]
                       [--key PATH] [--timeout SECONDS]

HEALTH_URL is the app's health URL on its public route (https://app.example.com/healthz). Prints
one line for each of the checklist's lines 1, 5 and 7, each PASS, MISSING, REFUSED or DOWN:

  1  health before sign-in   GET HEALTH_URL with no credentials. PASS when it answers 2xx and the
                             body reports a commit and a repo (and --repo, if given, is that repo).
  5  public route            the route answers, and a client with no browser is let through: with
                             no credentials, or with the --header credentials the owner passed.
  7  running commit          the commit the health answer reports is --expect. Without --expect
                             it is MISSING: nothing was compared.

REFUSED (HTTP 401 or 403, or a redirect to a sign-in page) and DOWN (HTTP 5xx, or no answer at all)
are kept apart because their fixes differ: a refusal is an access policy or a credential, an outage
is the service or the proxy in front of it. MISSING is anything else that is not there: no health
path (404), no commit or repo in the answer, no route for the hostname, the wrong commit.

The commit is read exactly as deploy_state.py reads it (the copy beside this file): the field --key
names, otherwise the first of its COMMIT_KEYS. The repo is read from a `repo` or `repository` field
holding OWNER/REPO or a URL ending in it.

Read only. Only GET is sent. Redirects are never followed: a redirect to another host is reported
as REFUSED (behind sign-in), never chased to the sign-in page. Nothing is sent but an Accept and a
User-Agent header unless the owner passes --header NAME=ENV_VAR, which sends header NAME with the
value of environment variable ENV_VAR (so the secret is not on the command line), only to
HEALTH_URL's own host, only over https (or plain http to a loopback address), and never printed.
No response body or header value is printed: only status codes, the host (and, on the same host,
the path) a redirect points at, and the commit and repo once they have been checked to be one.

Exit code: 0 all three PASS, 1 the worst is MISSING, 2 the worst is REFUSED, 3 the worst is DOWN,
64 usage. Standard library only.
"""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import ipaddress
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

# deploy_state.py is the same file deploy-check carries; loaded by path so that only this copy is used.
_spec = importlib.util.spec_from_file_location("golive_deploy_state", Path(__file__).resolve().parent / "deploy_state.py")
deploy_state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy_state)

Response = deploy_state.Response
WORDS = ("PASS", "MISSING", "REFUSED", "DOWN")
EXIT = {"PASS": 0, "MISSING": 1, "REFUSED": 2, "DOWN": 3}
USAGE = 64
REPO_KEYS = ("repo", "repository")
REPO_URL = re.compile(r"(?:https?://|git@)[^/:]+[/:]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?")
HEADER_NAME = re.compile(r"[A-Za-z0-9-]+")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A same-host redirect whose path says this is a sign-in step.
SIGN_IN = re.compile(r"(?:^|/)(?:log-?in|sign-?in|auth(?:orize)?|sso|oauth2?|sessions?)(?=/|\.|$)", re.I)
LABEL = {1: "health before sign-in", 5: "public route", 7: "running commit"}

Fetch = Callable[[str, float, dict[str, str]], Response]


def fetch(url: str, timeout: float, headers: dict[str, str]) -> Response:
    """GET url with these headers, never following a redirect. Any HTTP status is returned."""
    opener = urllib.request.build_opener(deploy_state._NoRedirect)
    req = urllib.request.Request(url, method="GET", headers={
        "Accept": "application/json", "User-Agent": "golive-check", **headers})
    try:
        with opener.open(req, timeout=timeout) as r:
            return Response(r.status, r.read(1 << 20).decode("utf-8", "replace"), dict(r.headers.items()))
    except urllib.error.HTTPError as e:
        with e:
            body = e.read(1 << 16).decode("utf-8", "replace") if e.fp else ""
            return Response(e.code, body, dict(e.headers.items()) if e.headers else {})


class Answer:
    """What one GET came back with: a response, or the reason there was none."""

    def __init__(self, resp: Response | None = None, error: BaseException | None = None) -> None:
        self.resp, self.error = resp, error


def ask(get: Fetch, url: str, timeout: float, headers: dict[str, str]) -> Answer:
    try:
        return Answer(resp=get(url, timeout, headers))
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        return Answer(error=e)


def _no_dns(err: BaseException | None) -> bool:
    reason = err.reason if isinstance(err, urllib.error.URLError) else err
    return isinstance(reason, socket.gaierror)


def redirect(url: str, resp: Response) -> tuple[str, str]:
    """(word, reason) for a 3xx. Prints the target's host, and on the same host its path, never a query."""
    loc = resp.headers.get("Location") or resp.headers.get("location") or ""
    target = urllib.parse.urlsplit(urllib.parse.urljoin(url, loc))
    here = urllib.parse.urlsplit(url)
    if not loc:
        return "MISSING", f"HTTP {resp.status} redirect with no target"
    if target.hostname != here.hostname:
        return "REFUSED", (f"HTTP {resp.status} redirect to {target.hostname or 'an unnamed host'}: "
                           "behind sign-in, so a client with no browser is not let through")
    port = f":{target.port}" if target.port else ""
    where = (f"{target.scheme}://{target.hostname}{port}{target.path}" if target.scheme != here.scheme
             else target.path or "/")
    if SIGN_IN.search(target.path):
        return "REFUSED", f"HTTP {resp.status} redirect to {where}: the app's own sign-in"
    return "MISSING", f"HTTP {resp.status} redirect to {where}: check the URL that answers itself"


def status_word(url: str, ans: Answer, timeout: float) -> tuple[str, str]:
    """(word, reason) for an answer that is not 2xx."""
    if ans.resp is None:
        return "DOWN", f"no answer: {deploy_state.unreachable_reason(ans.error, timeout)}"
    s = ans.resp.status
    if 300 <= s < 400:
        return redirect(url, ans.resp)
    if s in (401, 403):
        return "REFUSED", f"HTTP {s}: an access policy or the app refused a client with no browser"
    if s >= 500:
        return "DOWN", deploy_state.status_reason(ans.resp)
    return "MISSING", deploy_state.status_reason(ans.resp)


def repo_from_body(body: str) -> str | None:
    """OWNER/REPO from a `repo` or `repository` field, shallowest first; None when there is none."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    level = [data] if isinstance(data, dict) else []
    while level:
        for key in REPO_KEYS:
            for d in level:
                for k, v in d.items():
                    if k.lower() != key:
                        continue
                    if isinstance(v, dict):
                        v = v.get("url") or v.get("full_name") or v.get("name")
                    if not isinstance(v, str):
                        continue
                    v = v.strip()
                    if deploy_state.REPO.fullmatch(v):
                        return v
                    if m := REPO_URL.fullmatch(v):
                        return m.group(1)
        level = [v for d in level for v in d.values() if isinstance(v, dict)]
    return None


def line_one(url: str, ans: Answer, opts: argparse.Namespace) -> tuple[str, str]:
    if ans.resp is None or not 200 <= ans.resp.status < 300:
        word, why = status_word(url, ans, opts.timeout)
        return word, why
    commit, why = deploy_state.commit_from_body(ans.resp.body, opts.key)
    repo = repo_from_body(ans.resp.body)
    gaps = []
    if not commit:
        gaps.append(f"no commit ({why})")
    if not repo:
        gaps.append("no repo (a `repo` field holding OWNER/REPO)")
    elif opts.repo and repo.lower() != opts.repo.lower():
        gaps.append(f"reports repo {repo}, not {opts.repo}: the route may lead to another app")
    if gaps:
        return "MISSING", f"HTTP {ans.resp.status} before sign-in, but " + "; ".join(gaps)
    return "PASS", f"answers before sign-in with commit {commit[:7]}, repo {repo}"


def line_five(url: str, ans: Answer, root: Answer | None, creds: list[str], opts: argparse.Namespace) -> tuple[str, str]:
    how = f"with the {', '.join(creds)} header{'s' if len(creds) > 1 else ''}" if creds else "with no credentials"
    if ans.resp is None:
        if _no_dns(ans.error):
            return "MISSING", "the hostname does not resolve: no route or DNS record for it"
        return status_word(url, ans, opts.timeout)
    s = ans.resp.status
    if 200 <= s < 300:
        return "PASS", f"the route reaches the app and lets a client with no browser through, {how}"
    if s == 404 and root is not None:
        if root.resp is not None and root.resp.status != 404:
            return "PASS", (f"the hostname is routed (its root answered HTTP {root.resp.status}), {how}; "
                            "the health path is not there (line 1)")
        if root.resp is None:
            word, why = status_word(url, root, opts.timeout)
            return word, f"the health path is a 404 and the root gave {why}"
        return "MISSING", ("the health path and the root are both 404: no route for this hostname "
                           "(the proxy's catch-all), or an app with neither path")
    word, why = status_word(url, ans, opts.timeout)
    return word, f"{why} ({how})"


def line_seven(url: str, answers: list[Answer], opts: argparse.Namespace) -> tuple[str, str]:
    ok = [a for a in answers if a.resp is not None and 200 <= a.resp.status < 300]
    if not ok:
        return status_word(url, answers[-1], opts.timeout)
    running = None
    for a in ok:
        running, why = deploy_state.commit_from_body(a.resp.body, opts.key)
        if running:
            break
    if not running:
        return "MISSING", f"the health answer reports no commit to compare ({why})"
    if not opts.expect:
        return "MISSING", f"running {running[:7]}, compared with nothing: give --expect with the merged commit"
    if deploy_state.same(running, opts.expect):
        return "PASS", f"running {running[:7]}, the expected commit"
    return "MISSING", f"running {running[:7]}, expected {opts.expect[:7]}"


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def credentials(specs: list[str], url: str) -> tuple[dict[str, str], str]:
    """({header: value}, error). Values come from the environment and are never printed."""
    if not specs:
        return {}, ""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and not _loopback(parts.hostname):
        return {}, "credentials are sent only over https, or plain http to a loopback address"
    out = {}
    for spec in specs:
        name, sep, var = spec.partition("=")
        if not sep or not HEADER_NAME.fullmatch(name) or not ENV_NAME.fullmatch(var):
            return {}, f"--header takes NAME=ENV_VAR, not {spec.partition('=')[0]}=..."
        if not os.environ.get(var):
            return {}, f"environment variable {var} (for header {name}) is not set"
        out[name] = os.environ[var]
    return out, ""


def main(argv: list[str] | None = None, *, fetch: Fetch = fetch) -> int:
    ap = argparse.ArgumentParser(prog="golive_check.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", metavar="HEALTH_URL")
    ap.add_argument("--expect", metavar="SHA", help="the merged commit the app should be running")
    ap.add_argument("--repo", metavar="OWNER/REPO", help="the repo the health answer should name")
    ap.add_argument("--header", action="append", default=[], metavar="NAME=ENV_VAR",
                    help="send header NAME with the value of environment variable ENV_VAR (line 5 and 7 only)")
    ap.add_argument("--key", help="dotted path of the commit field in the JSON body")
    ap.add_argument("--timeout", type=float, default=10.0)
    try:
        opts = ap.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as e:
        return 0 if e.code == 0 else USAGE
    if opts.expect:
        opts.expect = opts.expect.strip().lower()
    problem = ""
    parts = urllib.parse.urlsplit(opts.url)
    if not opts.url.startswith(("http://", "https://")) or not parts.hostname:
        problem = "HEALTH_URL must be an http or https URL"
    elif parts.username is not None or parts.password is not None:
        problem = "HEALTH_URL carries a user name or password: pass credentials with --header"
    elif opts.expect is not None and not deploy_state.HEX.fullmatch(opts.expect):
        problem = "--expect takes a commit hash (7 to 40 hex digits)"
    elif opts.repo and not deploy_state.REPO.fullmatch(opts.repo):
        problem = "--repo takes OWNER/REPO"
    elif opts.timeout <= 0:
        problem = "--timeout must be more than 0"
    headers, cred_problem = credentials(opts.header, opts.url)
    problem = problem or cred_problem
    if problem:
        print(f"usage: {problem}", file=sys.stderr)
        return USAGE

    url = opts.url
    anon = ask(fetch, url, opts.timeout, {})
    answers = [anon]
    route = anon
    if headers:
        route = ask(fetch, url, opts.timeout, headers)
        answers.append(route)
    root = None
    if route.resp is not None and route.resp.status == 404:
        root = ask(fetch, f"{parts.scheme}://{parts.netloc}/", opts.timeout, headers)

    results = {
        1: line_one(url, anon, opts),
        5: line_five(url, route, root, list(headers), opts),
        7: line_seven(url, answers, opts),
    }
    for n, (word, why) in results.items():
        print(f"{n} {word:<8} {LABEL[n]}: {why}")
    print(f"  {parts._replace(query='', fragment='').geturl()}")
    return max(EXIT[w] for w, _ in results.values())


if __name__ == "__main__":
    sys.exit(main())
