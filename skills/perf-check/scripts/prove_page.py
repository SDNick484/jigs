#!/usr/bin/env python3
r"""Prove a page fix on the live page, by changing its files on their way into the test browser. Nothing on the server
changes, and nothing is saved.

Usage: prove_page.py APP PATH EDITS.json [--config PATH] [--address base|internal] [waits, see --help]

APP and PATH are an app and one of its pages in perf_check.py's config. EDITS.json is a list, and each edit has one of two
shapes:

  [{"path": "/static/app.css", "old": "#list{", "new": "#list{min-height:650px;"},
   {"path": "/static/hero.webp", "file": "hero-small.webp"}]

`old` has to be in the file as it is served exactly once. All old texts of one file are looked up in the served file, so
no edit sees another's result. `file` replaces the whole file, and is found from the folder EDITS.json is in; the answer
keeps the type the server gave it. EDITS.json holds the app's text, so it is refused inside a repository, as the config is.

A path is the one the browser asks for, on the app's own origin (with any path in `base`). Without a query it stands for
every request to that path, whatever its query: /app.css is also /app.css?v=3. With a query it stands for that one only.

perf_check.py loads and judges the page: the same devices, waits, marker, config keys, and limits. Each device makes 3
first visits to the page as it is, and 3 to the changed one, and each is judged on its worst visit. The changed page's
numbers are printed only when every edit was made in every changed visit. It counts what was delivered to the browser, and
these are failures: old text that is not there once, an answer other than a plain 200, a file that was not asked for, one
reached through a redirect, one the browser refused for its integrity attribute.

What changing a file in the browser does to the numbers:
  - Size: an edited file is counted uncompressed. The output says by how much that is too high.
  - Time: Playwright delivers a changed file past the simulated network. So this script holds it back for as long as that
    network would take, by its latency and by the file's size (compressed with gzip, if the server compressed it).
    Edited files wait for one another, but not for the page's other downloads.
  - Playwright turns the HTTP cache off while files are changed, so there are no repeat visits.
  - At a private address on plain http, a changed HTML page can load nothing more from the app: Chromium takes it for a
    page from a public address. Such an edit is refused. Make it in a CSS or JS file, or use the app's https address.
  - A shared worker's own files, and the script of a worker that a worker starts, do not pass through here. An edit of one
    is reported as never asked for.

GET only, signed out. A write to an edited path is stopped, and is a failure.

Exit code: 0 the page as it is was over a limit, and the changed page is within them on its worst visit; 1 the changed page
is over a limit; 2 no verdict, an edit was not made, or the page as it is was within the limits already, so that the run
proves nothing; 64 usage. The last line says which.
"""

from __future__ import annotations

import argparse
import codecs
import contextlib
import email.message
import gzip
import importlib.util
import ipaddress
import json
import os
import re
import socket
import sys
import time
import traceback
import urllib.parse
from pathlib import Path
from typing import Any, NamedTuple

_spec = importlib.util.spec_from_file_location("prove_perf_check", Path(__file__).resolve().parent / "perf_check.py")
perf_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(perf_check)

ROUNDS = 3
# What the server said of the bytes it sent, which are not the bytes the browser gets.
STALE_HEADERS = {"content-length", "content-encoding", "transfer-encoding", "etag", "last-modified", "accept-ranges", "digest",
                 "content-digest", "repr-digest", "content-md5"}
NOT_HTML = ("at a private address on plain http, a changed HTML page can load nothing more from the app, because the browser "
            "takes it for a page from a public address: make the change in a CSS or JS file")


class NotApplied(Exception):
    """Why an edit was not made. Names paths, and never an address or the text of a file."""


class Edit(NamedTuple):
    number: int
    path: str  # as the browser sends it, without the query
    query: str | None
    old: str | None
    new: str | None
    file: bytes | None

    def __str__(self) -> str:
        return f"edit {self.number}: {named(self.path, self.query)}"


def named(path: str, query: str | None = None) -> str:
    return perf_check.brief(perf_check.as_path(path) + (f"?{perf_check.as_path(query)}" if query else ""))


# ---- the edits file ----

def check_edits(data: Any, folder: Path) -> list[Edit]:
    if not isinstance(data, list) or not data:
        raise perf_check.Usage("no edits: the edits file is one JSON list, with an object for each edit")
    edits = []
    for n, e in enumerate(data, 1):
        def bad(text: str) -> Exception:
            return perf_check.Usage(f"edit {n}: {text}")
        if not isinstance(e, dict) or set(e) not in ({"path", "old", "new"}, {"path", "file"}):
            raise bad('an edit is {"path", "old", "new"}, or {"path", "file"}, and nothing else')
        if not all(isinstance(v, str) for v in e.values()):
            raise bad("every value is text")
        if not re.fullmatch(r"/(?!/)[^#]*", e["path"]):
            raise bad("a path starts with /, and has no host and no #")
        path, asks, query = e["path"].partition("?")
        body = None
        if "file" in e:
            try:
                body = (folder / Path(e["file"]).expanduser()).read_bytes()
            except OSError as why:
                raise bad(f"cannot read its file ({why.strerror})") from why
        elif not e["old"]:
            raise bad("old is empty")
        elif e["old"] == e["new"]:
            raise bad("old and new are the same, so it changes nothing")
        edits.append(Edit(n, perf_check.as_path(path), perf_check.as_path(query) if asks else None, e.get("old"), e.get("new"), body))
    for e in edits:
        if e.file is not None and sum(other.path == e.path for other in edits) > 1:
            raise perf_check.Usage(f"{e} replaces the whole file, so it is the only edit that file can have")
    return edits


def read_edits(path: Path) -> list[Edit]:
    path = perf_check.keep_private(path, "the edits file")
    perf_check.warn_if_readable(path)
    try:
        return check_edits(json.loads(path.read_text(encoding="utf-8")), path.parent)
    except OSError as e:
        raise perf_check.Usage(f"cannot read the edits file ({e.strerror})") from e
    except ValueError as e:
        raise perf_check.Usage(f"the edits file is not valid JSON: {e}") from e


# ---- changing one answer ----

def rewrite(body: bytes, edits: list[Edit], content_type: str) -> bytes:
    """The file with all its edits made, each found in the file as it was served. NotApplied when one cannot be."""
    if edits[0].file is not None:
        if edits[0].file == body:
            raise NotApplied(f"{edits[0]}: the replacement is the file that is served already")
        return edits[0].file
    header = email.message.Message()
    header["Content-Type"] = content_type
    charset = header.get_content_charset("utf-8")
    try:
        codecs.lookup(charset)
    except LookupError:
        charset = "utf-8"
    places = []
    for e in edits:
        try:
            old, new = e.old.encode(charset), e.new.encode(charset)
        except UnicodeError:
            raise NotApplied(f"{e}: its text cannot be written in the file's own encoding") from None
        at = body.find(old)
        if at < 0:
            raise NotApplied(f"{e}: the old text is not in the file as it is served")
        if body.find(old, at + 1) >= 0:
            raise NotApplied(f"{e}: the old text is in the file {max(2, body.count(old))} times, and it has to be there once")
        places.append((at, at + len(old), new, e))
    places.sort(key=lambda p: p[:2])
    for before, after in zip(places, places[1:]):
        if after[0] < before[1]:
            raise NotApplied(f"{after[3]}: it overlaps edit {before[3].number}")
    for start, end, new, _ in reversed(places):
        body = body[:start] + new + body[end:]
    return body


def arrival(began: float, now: float, free: float, size: int, net: dict[str, Any] | None) -> float:
    """When a file would have arrived over the simulated network: the latency is the least time to an answer, and the bytes
    follow, once the edited file before it is through (`free`). All in seconds."""
    if not net:
        return now
    return max(now, began + net["latency"] / 1e3, free) + size / net["downloadThroughput"]


def origin(base: str) -> str:
    """The origin as the browser writes it: in lower case, without the scheme's own port."""
    parts = urllib.parse.urlsplit(base)
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = "" if parts.port in (None, {"http": 80, "https": 443}[parts.scheme]) else f":{parts.port}"
    return f"{parts.scheme}://{host}{port}"


class Trial:
    """The edits, and which requests they are for."""

    def __init__(self, base: str, edits: list[Edit], timeout: float, cut_off: bool = False) -> None:
        self.origin, self.edits, self.timeout, self.cut_off = origin(base), edits, timeout, cut_off

    def edits_for(self, url: str) -> list[Edit]:
        path = perf_check.own_path(url, self.origin)
        if path is None:
            return []
        query = perf_check.as_path(urllib.parse.urlsplit(url).query)
        return [e for e in self.edits if e.path == path and e.query in (None, query)]

    def edited(self, url: str) -> bool:
        return bool(self.edits_for(url))


class Visit:
    """One changed visit: makes the edits, and keeps count of what reached the browser. Playwright does not always pass on
    an error raised in a handler, so each one is kept in `problems`."""

    def __init__(self, ctx: Any, trial: Trial, net: dict[str, Any] | None) -> None:
        self.ctx, self.trial, self.net = ctx, trial, net
        self.problems: list[str] = []
        self.made: set[int] = set()
        self.files: dict[str, tuple[int, int, bool]] = {}  # path: bytes counted, bytes as sent, was it compressed
        self.excess = self.started = self.finished = 0
        self.free = 0.0
        ctx.on("request", self.asked)
        ctx.on("console", self.heard)
        ctx.route(trial.edited, self.handle)

    def handle(self, route: Any) -> None:
        """Takes the route and nothing else. Playwright gives the request to a handler that has room for a second argument,
        even one with a default, such as the path to edit: the edit is then skipped, and nothing says so."""
        self.started += 1
        try:
            self.answer(route)
        except Exception as e:
            path = named(urllib.parse.urlsplit(route.request.url).path)
            self.problems.append(str(e) if isinstance(e, NotApplied) else f"{path}: the edit failed ({type(e).__name__})")
            with contextlib.suppress(Exception):  # the visit may be over
                route.abort()
        finally:
            self.finished += 1

    def answer(self, route: Any) -> None:
        request, began = route.request, time.monotonic()
        edits, path = self.trial.edits_for(request.url), named(urllib.parse.urlsplit(request.url).path)
        if request.method in ("HEAD", "OPTIONS"):
            return route.continue_()
        if request.method != "GET":
            raise NotApplied(f"stopped {perf_check.brief(request.method, 10)} {path}: this check sends GET only")
        if self.trial.cut_off and request.is_navigation_request():
            raise NotApplied(f"{path}: {NOT_HTML}")
        try:
            answer = route.fetch(max_redirects=0, timeout=self.trial.timeout * 1e3)
            body = answer.body()
        except Exception as e:  # its text can hold an address
            raise NotApplied(f"{path}: no answer that could be read ({type(e).__name__})") from e
        if answer.status != 200:
            raise NotApplied(f"{path}: the server answered HTTP {answer.status}, and only a plain 200 can be edited")
        new = rewrite(body, edits, perf_check.header(answer.headers, "content-type"))
        packed = bool(perf_check.header(answer.headers, "content-encoding"))
        sent = len(gzip.compress(new, 6)) if packed else len(new)
        now = time.monotonic()
        self.free = arrival(began, now, self.free, sent, self.net)
        headers = {k: v for k, v in answer.headers.items() if k.lower() not in STALE_HEADERS} | {"content-length": str(len(new))}
        try:
            if self.free > now and self.net:
                self.ctx.pages[0].wait_for_timeout((self.free - now) * 1e3)  # not sleep(): the other requests go on meanwhile
            route.fulfill(status=200, headers=headers, body=new)
            self.ctx.pages[0]  # Playwright says nothing when the page was closed before that
        except Exception as e:
            raise NotApplied(f"{path}: the visit ended before the edited file was delivered") from e
        self.made.update(e.number for e in edits)
        self.files[path] = (len(new), sent, packed)
        self.excess += len(new) - sent

    def asked(self, request: Any) -> None:
        """Playwright shows a redirect's target here, but not to the handler."""
        if request.redirected_from and self.trial.edited(request.url):
            self.problems.append(f"{named(urllib.parse.urlsplit(request.url).path)}: reached through a redirect, where it cannot be "
                                 "edited. If it is the page, give the path that the redirect leads to")

    def heard(self, message: Any) -> None:
        """A file refused for its hash was delivered all the same, and only the browser's console says what became of it."""
        if message.type == "error" and "integrity" in message.text:
            for url in filter(self.trial.edited, re.findall(r"https?://[^\s'\"]+", message.text)):
                self.problems.append(f"{named(urllib.parse.urlsplit(url).path)}: the browser refused the edited file, because of the "
                                     "integrity attribute it is loaded with: take that out with another edit, where it is written")

    def failures(self) -> list[str]:
        """Why this visit does not show the changed page, or nothing."""
        out = list(self.problems)
        if self.started > self.finished:
            out.append("an edited file was still waiting when the visit ended")
        if not out:
            out = [f"{e}: the page never asked for it in a way that can be edited" for e in self.trial.edits if e.number not in self.made]
        return list(dict.fromkeys(out))


class EditedBrowser:
    """Stands in for the browser in perf_check.measure_page: each context it gives out makes the edits."""

    def __init__(self, browser: Any, trial: Trial, net: dict[str, Any] | None) -> None:
        self.browser, self.trial, self.net = browser, trial, net
        self.visits: list[Visit] = []

    def new_context(self, **settings: Any) -> Any:
        ctx = self.browser.new_context(**settings)
        self.visits.append(Visit(ctx, self.trial, self.net))
        return ctx


def html_is_cut_off(base: str) -> bool:
    """True when a changed HTML page at this address could load nothing more from it. Chromium gives a page that did not
    come from the network a public address, and a public page on plain http may not ask a private address for anything. A
    secure context may, and so may this machine's own names for itself."""
    parts = urllib.parse.urlsplit(base)
    host = parts.hostname.rstrip(".")
    if parts.scheme == "https" or host == "localhost" or host.endswith(".localhost"):
        return False
    with contextlib.suppress(ValueError):
        if ipaddress.ip_address(host).is_loopback:
            return False
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False  # then no visit gets an answer, and it says so
    return not all(ipaddress.ip_address(f[4][0].split("%")[0]).is_global for f in found)


# ---- the trial ----

def without_host(text: str, cfg: dict[str, Any]) -> str:
    """The reasons perf_check gives can name the app's host. This output is copied into issues."""
    for key in ("base", "internal"):
        if key in cfg:
            host = re.escape(urllib.parse.urlsplit(cfg[key]).hostname)
            text = re.sub(rf"(?<![\w.-]){host}(?![\w-]|\.\w)", "the app's host", text, flags=re.I)
    return text


def say_row(row: dict[str, Any], cfg: dict[str, Any]) -> None:
    shown = {**row, "why": without_host(row["why"], cfg), "landed": ""}
    for key in ("doubts", "notes", "over"):
        shown[key] = [without_host(t, cfg) for t in row[key]]
    perf_check.say_page(shown)


def say_files(visits: list[Visit], rows: list[dict[str, Any]]) -> None:
    say, number = perf_check.say, perf_check.number
    files = {path: size for v in visits for path, size in v.files.items()}
    say("sizes of the edited files, which are counted uncompressed:")
    for path, (counted, sent, packed) in files.items():
        say(f"  {path}: {number('kb', counted / 1024)}, " + (
            f"or about {number('kb', sent / 1024)} with gzip (the server compresses it)" if packed else "and the server does not compress it"))
    if excess := max(v.excess for v in visits) / 1024:
        say(f"  so the size of a changed visit reads about {number('kb', excess)} too high")
        limit = perf_check.LIMITS["first_kb"]
        for row in rows:
            if limit < (row.get("worst", {}).get("kb") or 0) <= limit + excess:
                say(f"  {row['device']}: within the size limit if that is taken off")


def say_change(before: dict[str, Any], after: dict[str, Any]) -> None:
    was, now = before.get("worst", {}), after.get("worst", {})
    perf_check.say(f"  {after['device']}, worst visits: " + ", ".join(
        f"{label} {perf_check.number(key, was.get(key))} -> {perf_check.number(key, now.get(key))}"
        for label, key in perf_check.SHOWN_WORST) + f"  {before['verdict']} -> {after['verdict']}")


def prove(cfg: dict[str, Any], path: str, edits: list[Edit], opts: argparse.Namespace) -> int:
    say = perf_check.say
    base, health = cfg[opts.address].rstrip("/"), cfg.get("health")
    doubts = []
    if perf_check.on_this_machine(base):
        doubts.append("this address is on this machine, so no time includes the network: run this from another machine")

    def running() -> str | None:
        return perf_check.read_commit(base + health, opts.timeout)[0] if health else None

    commit = running()
    say(f"{path}, commit {commit[:7] if commit else 'unknown'}. {perf_check.count(ROUNDS, 'first visit')} for each device as it is, "
        "and as many changed")
    browser = perf_check.Browser(perf_check.hosts_to_block(cfg))
    try:
        if browser.why:
            say(f"not proved: {browser.why}")
            return 2

        def measure(with_browser: Any, device: tuple) -> dict[str, Any]:
            return perf_check.measure_page(with_browser, base, path, cfg, device, opts)[0]
        say("as it is")
        before = []
        for device in perf_check.DEVICES:
            before.append(measure(browser.chromium, device))
            say_row(before[-1], cfg)
        if any(row["why"] for row in before):
            say("not proved: the page as it is could not be measured, so nothing was changed")
            return 2
        trial = Trial(base, edits, opts.timeout, html_is_cut_off(base))
        after, visits = [], []
        for device in perf_check.DEVICES:
            edited = EditedBrowser(browser.chromium, trial, device[3])
            after.append(measure(edited, device))
            visits += edited.visits
            failures = list(dict.fromkeys(text for v in edited.visits for text in v.failures()))
            if failures:
                say(f"not proved: the edits were not all made, so the changed page has no numbers ({device[0]})")
                for text in failures + ([after[-1]["why"]] if after[-1]["why"] else []):
                    say(f"  {without_host(text, cfg)}")
                return 2
    finally:
        browser.close()
    if commit != running():
        doubts.append("the running commit changed during the trial, so the numbers mix two versions")
    say("changed")
    for row in after:
        say_row(row, cfg)
    say(f"every edit was made in each of {perf_check.count(len(visits), 'changed visit')}")
    say_files(visits, after)
    say("as it is -> changed")
    for pair in zip(before, after):
        say_change(*pair)
    for text in doubts:
        say(f"  doubt: {text}")
    return verdict(before, after, doubts)


def verdict(before: list[dict[str, Any]], after: list[dict[str, Any]], doubts: list[str]) -> int:
    """Says the result and gives the exit code. A doubt about the page as it is does not count against a change that took
    it away, as long as that page showed the problem."""
    say = perf_check.say
    shown = any(row["over"] for row in before)
    if doubts or any(row["why"] or row["doubts"] for row in after) or not shown and any(row["doubts"] for row in before):
        code = 2
        say("no verdict: something is missing or in doubt, as said above")
    elif any(row["over"] for row in after):
        code = 1
        say("the changed page is still over a limit" if shown else
            "the change put the page over a limit: as it is, it was within them")
    elif not shown:
        code = 2  # not 0: whoever reads only the exit code would take it for a proof
        say("this proves nothing: the page as it is does not show the problem, since it is within the limits already")
    else:
        code = 0
        say("the changed page is within the limits on its worst visit")
    return code


# ---- command line ----

def options(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="prove_page.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    config = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config") / "perf-check" / "config.json"
    ap.add_argument("app", metavar="APP")
    ap.add_argument("path", metavar="PATH", help="a page of the app, as the config has it")
    ap.add_argument("edits", type=Path, metavar="EDITS.json")
    ap.add_argument("--config", type=Path, default=config, metavar="PATH")
    ap.add_argument("--address", choices=("base", "internal"), default="base", help="which of the app's addresses to load it from (base)")
    ap.add_argument("--timeout", type=float, default=10, metavar="S", help="longest wait for an answer (10)")
    ap.add_argument("--load-cap", type=float, default=15, metavar="S", help="longest wait for the page to load (15)")
    ap.add_argument("--settle-cap", type=float, default=3, metavar="S", help="longest wait after that for a quiet network (3)")
    opts = ap.parse_args(argv)
    if min(opts.timeout, opts.load_cap, opts.settle_cap) <= 0:
        raise perf_check.Usage("a wait must be more than 0")
    opts.rounds, opts.repeats, opts.worst = ROUNDS, 0, True  # what measure_page reads besides
    return opts


def run(opts: argparse.Namespace) -> int:
    apps = perf_check.read_config(perf_check.keep_private(opts.config, "the config"))
    if opts.app not in apps:
        raise perf_check.Usage(f"no app {opts.app} in the config (it has: {', '.join(apps)})")
    cfg = apps[opts.app]
    if opts.path not in cfg.get("pages", []):
        raise perf_check.Usage(f"{opts.path} is not a page of {opts.app} in the config")
    if opts.address not in cfg:
        raise perf_check.Usage(f"{opts.app} has no {opts.address} address")
    edits = read_edits(opts.edits)
    base = cfg[opts.address].rstrip("/")
    if (of_page := Trial(base, edits, opts.timeout).edits_for(base + opts.path)) and html_is_cut_off(base):
        raise perf_check.Usage(f"{of_page[0]}: {NOT_HTML}")
    return prove(cfg, opts.path, edits, opts)


def main(argv: list[str] | None = None) -> int:
    try:
        return run(options(sys.argv[1:] if argv is None else argv))
    except SystemExit as e:
        return 0 if e.code == 0 else perf_check.USAGE
    except perf_check.Usage as e:
        print(f"usage: {e}", file=sys.stderr)
        return perf_check.USAGE
    except KeyboardInterrupt:
        print("stopped by hand", file=sys.stderr)
        return 2
    except Exception:  # Python's own exit code for a crash is 1, which here means "still over a limit"
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
