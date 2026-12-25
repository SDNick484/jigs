#!/usr/bin/env python3
"""Say whether a running install is at the head of its default branch, the same way every time.

Usage: deploy_state.py HEALTH_URL OWNER/REPO [--branch NAME] [--key PATH] [--timeout SECONDS]
       deploy_state.py HEALTH_URL --expect SHA [...]
       deploy_state.py --body FILE (OWNER/REPO | --expect SHA) [...]

Reads the commit the health endpoint reports and compares it with the head of the default branch
(or --branch), read from GitHub with `gh api`. --expect SHA compares with that commit instead and
calls no API. --body FILE reads a response body the owner saved on the host (`curl -fsS URL`,
pasted into FILE; `-` is stdin) instead of fetching, for an endpoint only the host can reach.

The commit is read from a JSON body: the field --key names (dotted, `build.commit`), otherwise the
first of COMMIT_KEYS found, shallowest first. A `git describe` value (`v1.2.0-3-gabc1234`)
counts, and is the only form read from a `version` field. A body that is only a hash counts too. Redirects are not followed: a redirect from a
health URL is an access login or the wrong route, never the service.

Prints one verdict line, then detail:
  CURRENT               the endpoint reports the head commit (a short hash that is its prefix counts)
  BEHIND <n> commits    the reported commit is on the branch, n commits before its head
  NO_COMMIT             the endpoint answers 2xx but reports no commit (no field, not JSON, a login page)
  UNREACHABLE <reason>  no 2xx answer: refused, timed out, does not resolve, TLS, redirect, HTTP 4xx/5xx
  MISMATCH              a commit is reported, it is not the head, and it is not behind it on the branch:
                        ahead of it, diverged (a branch build, a squash-merged branch), unknown to GitHub,
                        or simply different from --expect (which cannot count commits)
  ERROR                 GitHub could not be read, so there is no verdict (not a statement about the install)

Exit code: 0 CURRENT, 1 BEHIND, 2 NO_COMMIT, 3 UNREACHABLE, 4 MISMATCH, 5 ERROR, 64 usage.
Standard library only, plus `gh` when there is no --expect.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

EXIT = {"CURRENT": 0, "BEHIND": 1, "NO_COMMIT": 2, "UNREACHABLE": 3, "MISMATCH": 4, "ERROR": 5}
USAGE = 64

# Field names health endpoints use for the commit, most specific first. Matched case-insensitively.
COMMIT_KEYS = ("commit", "git_commit", "commit_sha", "git_sha", "gitsha", "sha", "revision",
               "git_revision", "vcs_ref", "build_commit", "version")
HEX = re.compile(r"[0-9a-f]{7,40}")
DESCRIBE = re.compile(r".*-g([0-9a-f]{7,40})(?:-dirty)?")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
HOST = re.compile(r"[A-Za-z0-9._:-]{1,253}")

# What an HTTP status from a health URL usually means, for the UNREACHABLE line.
STATUS_HINT = {
    401: "refused: an access policy or credentials",
    403: "refused: an access policy or credentials",
    404: "no such path here: a wrong health path, or the route points at another service",
    500: "the service answered with an error: read its log",
    502: "the proxy answered, the service behind it did not",
    503: "the service or the proxy is unavailable",
    504: "the proxy timed out waiting for the service",
    530: "the proxy answered, the service behind it did not",
}


class Response:
    """One HTTP answer. A plain class, not a dataclass: the tests load this file by path, without
    registering it in sys.modules, and dataclasses need it there."""

    def __init__(self, status: int, body: str = "", headers: dict[str, str] | None = None) -> None:
        self.status, self.body, self.headers = status, body, headers or {}


class GitHubError(Exception):
    """GitHub did not answer. `absent` is True when it answered that the thing is not there (HTTP 404
    or 422: no such commit or branch); anything else (network, credentials) means no verdict."""

    def __init__(self, message: str, absent: bool = False) -> None:
        super().__init__(message)
        self.absent = absent


Fetch = Callable[[str, float], Response]
Api = Callable[..., Any]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib then raises HTTPError with the 3xx status, which fetch() returns


def fetch(url: str, timeout: float) -> Response:
    """GET url without following redirects. Any HTTP status is returned; a failure to get one raises."""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "deploy-state"})
    try:
        with opener.open(req, timeout=timeout) as r:
            return Response(r.status, r.read(1 << 20).decode("utf-8", "replace"), dict(r.headers.items()))
    except urllib.error.HTTPError as e:
        with e:
            body = e.read(1 << 16).decode("utf-8", "replace") if e.fp else ""
            return Response(e.code, body, dict(e.headers.items()) if e.headers else {})


def gh(*args: str) -> Any:
    try:
        out = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout
    except FileNotFoundError as e:
        raise GitHubError("gh is not installed; use --expect SHA") from e
    except subprocess.CalledProcessError as e:
        lines = (e.stderr or "").strip().splitlines()
        message = lines[-1] if lines else f"gh exited {e.returncode}"
        raise GitHubError(message, absent=any(f"HTTP {c}" in message for c in (404, 422))) from e
    return json.loads(out) if out.strip() else {}


def plain(text: Any, most: int = 200) -> str:
    """Text from the other end, fit for one line of output: it can say anything, and an agent reads this."""
    line = "".join(c if " " <= c <= "~" else "?" for c in str(text))
    return line if len(line) <= most else line[:most] + "..."


def split_url(url: str, base: str = "") -> urllib.parse.SplitResult | None:
    """None for a URL that does not parse, such as http://[."""
    try:
        parts = urllib.parse.urlsplit(urllib.parse.urljoin(base, url))
        parts.port  # raises when it is not a number
    except ValueError:
        return None
    return parts


def host_of(parts: urllib.parse.SplitResult | None) -> str:
    """The host, when it looks like one."""
    host = parts.hostname if parts else None
    return host if host and HOST.fullmatch(host) else "an unnamed host"


def unreachable_reason(err: BaseException, timeout: float) -> str:
    reason: Any = err.reason if isinstance(err, urllib.error.URLError) else err
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return f"timed out after {timeout:g}s: nothing answered (a firewall, or the wrong address)"
    if isinstance(reason, ConnectionRefusedError):
        return "connection refused: nothing is listening at that address and port"
    if isinstance(reason, socket.gaierror):
        return "the hostname does not resolve"
    if isinstance(reason, ssl.SSLError):
        return f"TLS failed: {plain(getattr(reason, 'reason', None) or reason)}"
    if isinstance(reason, (ConnectionResetError, http.client.HTTPException)):
        return "connection reset: something answered and hung up (TLS to a plain HTTP port?)"
    if isinstance(reason, ValueError):  # its text can quote what was sent, credentials included
        return f"{type(reason).__name__}: the request could not be made"
    return f"{type(reason).__name__}: {plain(reason)}"


def status_reason(resp: Response) -> str:
    if 300 <= resp.status < 400:
        loc = resp.headers.get("Location") or resp.headers.get("location") or ""
        parts = split_url(loc)
        # Never the path or the query: a query can hold a token.
        host = "nowhere" if not loc else "another path here" if parts and not parts.netloc else host_of(parts)
        return f"HTTP {resp.status} redirect to {host}: an access login or another route, not the service"
    hint = STATUS_HINT.get(resp.status, "")
    return f"HTTP {resp.status}" + (f": {hint}" if hint else "")


def _hash_in(value: Any, *, describe_only: bool = False) -> str | None:
    """The commit hash a value holds. describe_only: accept only the `git describe` form, for a field
    such as `version` where a bare number of seven digits or more is a build number, not a hash."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    if HEX.fullmatch(v) and not describe_only:
        return v
    m = DESCRIBE.fullmatch(v)
    return m.group(1) if m else None


def _by_path(data: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = next((v for k, v in data.items() if k.lower() == part.lower()), None)
    return data


def _search(data: Any) -> str | None:
    """The first commit-like value under a COMMIT_KEYS name, shallowest level first."""
    level = [data]
    while level:
        for key in COMMIT_KEYS:
            for d in level:
                for k, v in d.items():
                    if k.lower() == key and (found := _hash_in(v, describe_only=key == "version")):
                        return found
        level = [v for d in level for v in d.values() if isinstance(v, dict)]
    return None


def commit_from_body(body: str, key: str | None) -> tuple[str | None, str]:
    """(commit or None, why not)."""
    text = body.strip()
    try:
        data = json.loads(text)
    except ValueError:
        if found := _hash_in(text):
            return found, ""
        looks = "an HTML page (a login page, or the wrong route?)" if text.lstrip().startswith("<") else "not JSON"
        return None, f"the body is {looks}"
    if key:
        found = _hash_in(_by_path(data, key))
        return found, "" if found else f"no commit hash at {key}"
    if isinstance(data, dict) and (found := _search(data)):
        return found, ""
    if found := _hash_in(data):
        return found, ""
    return None, f"no field named one of {', '.join(COMMIT_KEYS)} holds a commit hash"


def same(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return a.startswith(b) or b.startswith(a)


def compare(api: Api, repo: str, branch: str | None, running: str) -> tuple[str, str, str]:
    """(verdict, verdict line suffix, detail) against the branch head on GitHub."""
    if not branch:
        branch = api(f"repos/{repo}").get("default_branch") or "main"
    head = api(f"repos/{repo}/commits/{branch}")["sha"]
    where = f"{repo} {branch} is {head[:7]}"
    if same(running, head):
        return "CURRENT", "", f"running {running[:7]}; {where}"
    try:
        c = api(f"repos/{repo}/compare/{running}...{head}")
    except GitHubError as e:
        if not e.absent:
            raise
        return "MISMATCH", "", f"running {running[:7]}, which GitHub does not know in {repo}; {where}"
    status, ahead, behind = c.get("status"), int(c.get("ahead_by", 0)), int(c.get("behind_by", 0))
    link = f"https://github.com/{repo}/compare/{running[:12]}...{head[:12]}"
    if status == "identical":
        return "CURRENT", "", f"running {running[:7]}; {where}"
    if status == "ahead":
        n = f"{ahead} commit{'s' if ahead != 1 else ''}"
        return "BEHIND", n, f"running {running[:7]}; {where}\n  {link}"
    return "MISMATCH", "", (f"running {running[:7]}, which is not on {branch}: {behind} commit(s) of its own, "
                            f"{ahead} on {branch} since they split ({status}); {where}\n  {link}")


def main(argv: list[str] | None = None, *, fetch: Fetch = fetch, api: Api = gh) -> int:
    ap = argparse.ArgumentParser(prog="deploy_state.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("args", nargs="*", metavar="HEALTH_URL|OWNER/REPO")
    ap.add_argument("--expect", metavar="SHA", help="compare with this commit; no GitHub API call")
    ap.add_argument("--branch", help="compare with this branch instead of the default branch")
    ap.add_argument("--key", help="dotted path of the commit field in the JSON body")
    ap.add_argument("--body", metavar="FILE", help="read the health response body from FILE ('-' for stdin)")
    ap.add_argument("--timeout", type=float, default=10.0)
    try:
        opts = ap.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as e:
        return 0 if e.code == 0 else USAGE
    urls = [a for a in opts.args if a.startswith(("http://", "https://"))]
    repos = [a for a in opts.args if a not in urls and REPO.fullmatch(a)]
    expect = opts.expect.strip().lower() if opts.expect else None
    if (len(urls) + len(repos) != len(opts.args) or len(urls) > 1 or len(repos) > 1
            or bool(urls) == bool(opts.body) or not (repos or expect)
            or (expect is not None and not HEX.fullmatch(expect))):
        print(__doc__, file=sys.stderr)
        return USAGE
    url, repo = (urls or [None])[0], (repos or [None])[0]

    if opts.body:
        try:
            body = sys.stdin.read() if opts.body == "-" else Path(opts.body).read_text(encoding="utf-8")
        except OSError as e:
            print(f"cannot read {opts.body}: {e.strerror}", file=sys.stderr)
            return USAGE
        source = f"body from {opts.body if opts.body != '-' else 'stdin'}"
    else:
        try:
            resp = fetch(url, opts.timeout)
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            print(f"UNREACHABLE {unreachable_reason(e, opts.timeout)}\n  {url}")
            return EXIT["UNREACHABLE"]
        if not 200 <= resp.status < 300:
            print(f"UNREACHABLE {status_reason(resp)}\n  {url}")
            return EXIT["UNREACHABLE"]
        body, source = resp.body, url

    running, why = commit_from_body(body, opts.key)
    if not running:
        print(f"NO_COMMIT  {source}: {why}")
        return EXIT["NO_COMMIT"]

    if expect:
        if same(running, expect):
            verdict, n, detail = "CURRENT", "", f"running {running[:7]}; expected {expect[:7]}"
        else:
            verdict, n, detail = "MISMATCH", "", f"running {running[:7]}; expected {expect[:7]} (--expect cannot count commits)"
    else:
        try:
            verdict, n, detail = compare(api, repo, opts.branch, running)
        except (GitHubError, KeyError, TypeError, ValueError) as e:
            print(f"ERROR  could not read {repo} from GitHub ({e}): no verdict; the commit reported is {running[:7]}")
            return EXIT["ERROR"]
    print(f"{verdict}{' ' + n if n else ''}  {detail}\n  {source}")
    return EXIT[verdict]


if __name__ == "__main__":
    sys.exit(main())
