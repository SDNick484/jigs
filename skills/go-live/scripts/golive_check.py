#!/usr/bin/env python3
r"""Check three lines of the go-live checklist from outside, the same way every time.

Usage: golive_check.py HEALTH_URL [--expect SHA] [--repo OWNER/REPO] [--header NAME=ENV_VAR ...]
                       [--loopback-answer FILE|-] [--key PATH] [--timeout SECONDS]

HEALTH_URL is the app's health URL on its public route (https://app.example.com/healthz, or under a
prefix on a hostname other services share: https://app.example.com/svc-1/healthz). Prints one line
for each of the checklist's lines 1, 5 and 7, each PASS, MISSING, REFUSED or DOWN:

  1  health before sign-in   GET HEALTH_URL with no credentials. PASS when it answers 2xx and the
                             body reports a commit and a repo (and --repo, if given, is that repo).
                             Where that is REFUSED, --loopback-answer can supply the answer read on
                             the host instead (below); the line then ends "(read on the host, pasted)".
  5  public route            the route answers, and a client with no browser is let through: with
                             no credentials, or with the --header credentials the owner passed.
  7  running commit          the commit the health answer reports is --expect. Without --expect
                             it is MISSING: nothing was compared. A 503 whose body reports the
                             --expect commit and the repo is PASS, "degraded (HTTP 503)": the
                             deploy is there, the app says one of its dependencies is not.

REFUSED (HTTP 401 or 403, or a redirect to a sign-in page) and DOWN (HTTP 5xx, or no answer at all)
are kept apart because their fixes differ: a refusal is an access policy or a credential, an outage
is the service or the proxy in front of it. MISSING is anything else that is not there: no health
path (404), no commit or repo in the answer, no route for the hostname, the wrong commit.

A shared hostname. When HEALTH_URL has a path prefix (a path of two or more segments, such as
/svc-1/healthz) and the route's answer is REFUSED or a 404, one more GET goes to a control path on
the same hostname that no service can own: CONTROL_PREFIX plus the rest of the path after the first
segment. It carries exactly the headers the route request carried, and no query. If the control is
refused the same way (same status, and the same host in a redirect), the access layer answers
before any route, so the refusal does not show whether the route exists: line 5 says so, and stays
REFUSED. If the control is a 404 where the prefix is refused, the route exists and its policy turns
the client away. A 404 on both is MISSING (no route for the prefix, or an app with no such path), and
a 404 on the health path only is a routed prefix (line 1 then says what is missing). Without a
prefix the old test stays: the health path against the root of the hostname.

A pasted answer. --loopback-answer FILE (`-` for stdin) is the output of one command the owner ran
on the host against the health path on loopback, `curl -sS -w '\nHTTP_STATUS %{http_code}\n' URL`:
the body, then a line HTTP_STATUS and the status. It is read by the same code as a live answer
(same commit and repo keys, same --repo and --expect comparison) and counts only where line 1 read
from outside is REFUSED: a MISSING or DOWN from outside is never overridden, and a PASS from
outside needs no paste. Line 7 reads it too, where nothing from outside answered. This script
cannot check the other condition for accepting a paste, that the deploy tool and the tracker read
health on the host or with a service credential: the skill's step 0 does. The file is only read:
nothing is ever sent to a loopback address.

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
# The control request's first path segment. No service can own it: it says what it is, and a real
# service would have to be named this on purpose.
CONTROL_PREFIX = "/golive-control-no-such-service/"
# The last line of the pasted answer: the status curl's -w printed after the body.
PASTE_STATUS = re.compile(r"^[ \t]*HTTP_STATUS[ \t]+(\d{3})[ \t]*$", re.M)
PASTED = "(read on the host, pasted)"

Fetch = Callable[[str, float, dict[str, str]], Response]


def fetch(url: str, timeout: float, headers: dict[str, str]) -> Response:
    """GET url with these headers, never following a redirect. Any HTTP status is returned."""
    # A loopback address is this machine: through the proxy of the environment, the request would leave it.
    direct = [urllib.request.ProxyHandler({})] if _loopback(urllib.parse.urlsplit(url).hostname) else []
    opener = urllib.request.build_opener(deploy_state._NoRedirect, *direct)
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

    def __init__(self, resp: Response | None = None, error: BaseException | None = None,
                 pasted: bool = False) -> None:
        self.resp, self.error, self.pasted = resp, error, pasted


def ask(get: Fetch, url: str, timeout: float, headers: dict[str, str]) -> Answer:
    try:
        return Answer(resp=get(url, timeout, headers))
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        return Answer(error=e)


def _no_dns(err: BaseException | None) -> bool:
    reason = err.reason if isinstance(err, urllib.error.URLError) else err
    return isinstance(reason, socket.gaierror)


def split_prefix(path: str) -> tuple[str, str] | None:
    """(prefix, rest) for a path of two or more segments (`/svc-1/healthz`: `svc-1`, `healthz`); None
    for one segment, or a prefix with nothing after it, where the whole path may be the health path."""
    first, sep, rest = path.lstrip("/").partition("/")
    return (first, rest) if first and sep and rest else None


def control_url(parts: urllib.parse.SplitResult, rest: str) -> str:
    return f"{parts.scheme}://{parts.netloc}{CONTROL_PREFIX}{rest}"


def refusal(url: str, ans: Answer, timeout: float) -> tuple[int, str | None] | None:
    """What a refusal looks like, to compare two of them: (status, the host a redirect points at).
    None when the answer is not a refusal."""
    if ans.resp is None or status_word(url, ans, timeout)[0] != "REFUSED":
        return None
    loc = ans.resp.headers.get("Location") or ans.resp.headers.get("location") or ""
    host = deploy_state.host_of(deploy_state.split_url(loc, url)) if 300 <= ans.resp.status < 400 else None
    return ans.resp.status, host


def parse_paste(text: str) -> tuple[Answer | None, str]:
    """(the pasted answer, why not). The status is the last HTTP_STATUS line; the body is what is above it."""
    found = list(PASTE_STATUS.finditer(text))
    if not found:
        return None, "the paste has no HTTP_STATUS line: it must be the whole output of the command in the owner's block"
    return Answer(resp=Response(int(found[-1].group(1)), text[:found[-1].start()], {}), pasted=True), ""


def redirect(url: str, resp: Response) -> tuple[str, str]:
    """(word, reason) for a 3xx. Prints the target's host, and on the same host its path, never a query."""
    loc = resp.headers.get("Location") or resp.headers.get("location") or ""
    target = deploy_state.split_url(loc, url)
    here = urllib.parse.urlsplit(url)
    if not loc:
        return "MISSING", f"HTTP {resp.status} redirect with no target"
    if target is None or target.hostname != here.hostname:
        return "REFUSED", (f"HTTP {resp.status} redirect to {deploy_state.host_of(target)}: "
                           "behind sign-in, so a client with no browser is not let through")
    port = f":{target.port}" if target.port else ""
    path = deploy_state.plain(urllib.parse.quote(target.path or "/", safe="/%:@~+,;="), 120)  # no spaces: not prose
    where = f"{target.scheme}://{target.hostname}{port}{path}" if target.scheme != here.scheme else path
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


def line_one(url: str, ans: Answer, opts: argparse.Namespace, where: str = "before sign-in") -> tuple[str, str]:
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
        return "MISSING", f"HTTP {ans.resp.status} {where}, but " + "; ".join(gaps)
    return "PASS", f"answers {where} with commit {commit[:7]}, repo {repo}"


def line_one_pasted(url: str, outside: tuple[str, str], pasted: Answer | None, problem: str,
                    opts: argparse.Namespace) -> tuple[str, str]:
    """Line 1 from the answer read on the host, where the reading from outside was a refusal."""
    if pasted is None:
        return "MISSING", f"{outside[1]}; on the host, {problem} {PASTED}"
    word, why = line_one(url, pasted, opts, where="on the host")
    return word, f"from outside, {outside[1]}; on the host, {why} {PASTED}"


def _control_note(url: str, ans: Answer, control: Answer, opts: argparse.Namespace) -> str:
    """How a refused route answer compares with the control request's, in words."""
    if control.resp is None:
        return f"; the control path (one no service can own) got no answer: {deploy_state.unreachable_reason(control.error, opts.timeout)}"
    if refusal(url, ans, opts.timeout) == refusal(url, control, opts.timeout):
        return ("; a path no service can own is refused the same way, so the access layer answers before any route "
                "and this refusal does not show whether the route exists")
    if control.resp.status == 404:
        return ("; a path no service can own is a 404 where this prefix is refused, so the route exists "
                "and its policy turns this client away")
    return f"; a path no service can own answered HTTP {control.resp.status}, not the same refusal: the refusal is specific to this prefix"


def line_five(url: str, ans: Answer, root: Answer | None, control: Answer | None, creds: list[str],
              opts: argparse.Namespace) -> tuple[str, str]:
    how = f"with the {', '.join(creds)} header{'s' if len(creds) > 1 else ''}" if creds else "with no credentials"
    if ans.resp is None:
        if _no_dns(ans.error):
            return "MISSING", "the hostname does not resolve: no route or DNS record for it"
        return status_word(url, ans, opts.timeout)
    s = ans.resp.status
    if 200 <= s < 300:
        return "PASS", f"the route reaches the app and lets a client with no browser through, {how}"
    if s == 404 and control is not None:
        # A shared hostname: its root belongs to no one service, so the control path is the comparison.
        if control.resp is None:
            word, why = status_word(url, control, opts.timeout)
            return word, f"the health path is a 404 and the control path (one no service can own) gave {why}"
        if control.resp.status == 404:
            return "MISSING", ("the health path and a path no service can own are both 404: no route for this prefix "
                               f"(the proxy's catch-all), or an app with no such path ({how})")
        return "PASS", (f"the prefix is routed (a path no service can own answered HTTP {control.resp.status}, "
                        f"the health path 404), {how}; the health path is not there (line 1)")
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
    if word == "REFUSED" and control is not None:
        why += _control_note(url, ans, control, opts)
    return word, f"{why} ({how})"


def degraded(a: Answer, opts: argparse.Namespace) -> str | None:
    """The commit of a 503 that is a deployed, degraded app: its body parses, the commit is --expect,
    and it names the repo (--repo, if given). None for any other 503."""
    if a.resp is None or a.resp.status != 503 or not opts.expect:
        return None
    commit, _ = deploy_state.commit_from_body(a.resp.body, opts.key)
    repo = repo_from_body(a.resp.body)
    if commit and repo and deploy_state.same(commit, opts.expect) and (not opts.repo or repo.lower() == opts.repo.lower()):
        return commit
    return None


def line_seven(url: str, answers: list[Answer], opts: argparse.Namespace, pasted: Answer | None = None) -> tuple[str, str]:
    pool = answers + ([pasted] if pasted is not None else [])
    ok = [a for a in pool if a.resp is not None and 200 <= a.resp.status < 300]
    if not ok:
        for a in pool:
            if commit := degraded(a, opts):
                return "PASS", (f"running {commit[:7]}, the expected commit, degraded (HTTP 503): "
                                f"deployed, but the app reports it is not fully up{' ' + PASTED if a.pasted else ''}")
        return status_word(url, answers[-1], opts.timeout)
    running, why, src = None, "", ok[0]
    for a in ok:
        running, why = deploy_state.commit_from_body(a.resp.body, opts.key)
        if running:
            src = a
            break
    tail = f" {PASTED}" if src.pasted else ""
    if not running:
        return "MISSING", f"the health answer reports no commit to compare ({why}){tail}"
    if not opts.expect:
        return "MISSING", f"running {running[:7]}, compared with nothing: give --expect with the merged commit{tail}"
    if deploy_state.same(running, opts.expect):
        return "PASS", f"running {running[:7]}, the expected commit{tail}"
    return "MISSING", f"running {running[:7]}, expected {opts.expect[:7]}{tail}"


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
            return {}, "--header takes NAME=ENV_VAR, the name of an environment variable and not a value"  # not echoed
        if not os.environ.get(var):
            return {}, f"the environment variable named for header {name} is not set"  # its name may be the secret itself
        if not re.fullmatch(r"[\t\x20-\x7e\xa0-\xff]+", os.environ[var]):
            return {}, (f"environment variable {var} (for header {name}) holds a line break or another character "
                        "that a header cannot carry")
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
    ap.add_argument("--loopback-answer", metavar="FILE", help="the output of the owner's loopback command, read from FILE "
                    "or stdin (-): used for lines 1 and 7 only where line 1 is REFUSED from outside; never connects")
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
    paste_text = None
    if not problem and opts.loopback_answer:
        try:
            if opts.loopback_answer == "-":
                paste_text = sys.stdin.read(1 << 20)
            else:
                with open(opts.loopback_answer, encoding="utf-8", errors="replace") as f:
                    paste_text = f.read(1 << 20)
        except OSError as e:
            problem = f"--loopback-answer: cannot read {opts.loopback_answer}: {e.strerror or type(e).__name__}"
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
    root = control = None
    split = split_prefix(parts.path)
    if route.resp is not None and route.resp.status == 404 and not split:
        root = ask(fetch, f"{parts.scheme}://{parts.netloc}/", opts.timeout, headers)
    elif split and route.resp is not None and (route.resp.status == 404 or refusal(url, route, opts.timeout)):
        # Same host, same headers as the route request, a path no service can own.
        control = ask(fetch, control_url(parts, split[1]), opts.timeout, headers)

    one = line_one(url, anon, opts)
    pasted, notes = None, []
    if paste_text is not None:
        pasted, problem = parse_paste(paste_text)
        if one[0] == "REFUSED":
            one = line_one_pasted(url, one, pasted, problem, opts)
        else:
            pasted = None
            notes.append("--loopback-answer not used: " + (
                "line 1 read from outside" if one[0] == "PASS" else
                f"line 1 is {one[0]} from outside, and a paste never overrides that"))
    results = {
        1: one,
        5: line_five(url, route, root, control, list(headers), opts),
        7: line_seven(url, answers, opts, pasted),
    }
    for n, (word, why) in results.items():
        print(f"{n} {word:<8} {LABEL[n]}: {why}")
    for note in notes:
        print(f"  {note}")
    print(f"  {parts._replace(query='', fragment='').geturl()}")
    return max(EXIT[w] for w, _ in results.values())


if __name__ == "__main__":
    sys.exit(main())
