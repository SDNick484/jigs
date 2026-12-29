#!/usr/bin/env python3
r"""Measure a live web app from outside, read only, and compare with the last run.

Usage: perf_check.py APP [APP ...] [--config PATH] [--runs DIR] [--detail] [--only PATH ...] [--address base|internal]
                     [--scratch URL] [--no-browser] [--worst] [--rounds N] [--repeats N] [--samples N] [waits, see --help]
       perf_check.py --compare OLD.json NEW.json [--worst]

APP is a name in the config (default ~/.config/perf-check/config.json; its shape is in
references/config.example.json). One app at a time, and nothing in parallel: loads that compete change the numbers.

API routes, and the health route first: --samples spaced GETs each (20 at least), standard library only. A sample runs
from sending the request to the last byte of the body. Opening the connection is timed apart. p95 is the nearest rank.
The difference from the health route at the same address is the server's own time; the rest is the network.

Pages, on desktop and on a simulated 4G phone with a slower CPU: --rounds first visits in a clean browser, and
--repeats second visits with its cache. Needs Playwright and its Chromium; without them the API part still runs, and
every page is listed as not measured, with the reason. Requests, bytes, and cache headers come from the browser's
network events, not from the page. `cls` is the total of ALL layout-shift entries, in the worst visit: whether a shift
happens depends on what arrives first, so a visit without one proves nothing. The other numbers are medians.

--worst, to accept a fix, judges a page row on its worst visit for largest paint and for the size of a first visit too. The
medians are still what is printed and saved; the worst numbers are said beside them. API routes stay on the median. Two runs
are always compared judged the same way, as the newer one was (or on the worst, with --worst), from the visits each saved.

Three config keys set aside what is not the page's fault, and each use of one is a note on its row: `ignore_writes` (exact
paths whose stopped writes do not matter), `expected` (exact path to the failing status it rightly gives a signed-out
visit), and `block_hosts` (hostnames the browser never contacts: what they would have added is not in the numbers).

Each row ends in a verdict against LIMITS:
  pass          measured in full, and within the limits
  OVER          over a limit; any doubts are listed with it, and most mean that the real number is higher still
  NO VERDICT    within the limits, but something is missing or partial, so it is not a pass
  NOT MEASURED  no numbers, with the reason: an error, a sign-in page, no answer, no browser

GET only, signed out. A write the page's own script tries (fetch, XMLHttpRequest, sendBeacon, a form) is stopped inside
the page and reported; one that gets out another way ends the visits to that page. Service workers are blocked.

Each address of an app is saved as its own dated JSON file (default ~/.local/state/perf-check/APP/) with the running
commit and the settings, and compared with the last run of the same app, address, and settings. --scratch URL measures
a copy of the app; it is saved as scratch, and never compared with the live one. The config and the saved runs hold real
addresses, so the script refuses to keep either in a repository.

Exit code: 0 everything measured and within the limits, 1 something is over a limit, 2 something has no verdict or was
not measured (whatever else was found), 64 usage. For --compare: 0 every row compared, 1 the new run is over a limit,
2 something could not be compared.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import datetime
import gzip
import http.client
import importlib.util
import json
import math
import os
import platform
import re
import socket
import statistics
import sys
import time
import traceback
import urllib.error
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

# deploy_state.py is the same file deploy-check carries; loaded by path so that only this copy is used.
_spec = importlib.util.spec_from_file_location("perf_deploy_state", Path(__file__).resolve().parent / "deploy_state.py")
deploy_state = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(deploy_state)

SKILL_DIR = Path(__file__).resolve().parents[1]
USAGE = 64
# Raise this when a change here makes the same page give another number. Runs with different values are not compared.
MEASURES = 1
LIMITS = {"cls": 0.1, "lcp_ms": 2500, "above_health_ms": 200, "first_kb": 2048}
# The notes on a visit over a limit that the median hides. judge_page knows its own notes by these, in a saved row too.
PAINT_NOTE, SIZE_NOTE = "largest paint was over the limit", "a first visit was over the size limit"
CONFIG_KEYS = {"base", "internal", "repo", "health", "marker", "pages", "api", "ignore_writes", "expected", "block_hosts"}
CDN_ANALYTICS = "/cdn-cgi/rum"  # where a CDN's own script, added to the page on its way out, posts what it timed
# What a run is: only runs that agree on all of it are compared.
IDENTITY = {"app": "app", "address": "address", "url": "URL", "settings": "settings", "parts": "parts measured",
            "measures": "way of measuring"}
MIN_SAMPLES = 20  # below this the nearest rank for p95 is just the slowest sample
GIVE_UP_AFTER = 2  # requests in a row with no answer, and then the health route is asked once more
DEVICES = (("desktop", 1280, 900, None), ("phone 4G", 390, 844, dict(
    offline=False, downloadThroughput=9e6 / 8 * .9, uploadThroughput=1.5e6 / 8 * .9, latency=85)))
LOAD_SECONDS = {"desktop": 1.3, "phone 4G": 2.0}  # for the estimate only: a load on a quick app, with its waits
METRICS = ("ttfb_ms", "lcp_ms", "cls", "requests", "cached", "kb")
CACHE_HEADERS = ("cache-control", "cdn-cache-control", "expires", "etag", "last-modified", "age", "vary",
                 "cache-status", "cf-cache-status", "x-cache", "x-cache-status")
SIGN_IN = re.compile(r"(?:^|/)(?:log-?in|sign-?in|auth(?:orize)?|sso|oauth2?|sessions?)(?=/|\.|$)", re.I)
USER_AGENT = "Mozilla/5.0 perf-check"
clock = time.perf_counter  # the tests replace it

# Runs in every frame before the page's own scripts. Every shift counts: nothing here clicks or types, and phone
# emulation marks early shifts as "recent input". A number the browser cannot give stays null, never 0.
OBSERVE = r"""(() => {
const p = window.__perf = {lcp: null, cls: null, shifts: [], blocked: [], flush: []};
const one = e => e.localName + (e.id ? '#' + e.id : '') + [...e.classList].slice(0, 2).map(c => '.' + c).join('');
const name = n => {
  if (n && n.nodeType !== 1) n = n.parentElement;
  if (!n) return 'an element that is gone';
  const out = [];
  for (let e = n; e && out.length < 3 && !['html', 'body'].includes(e.localName); e = e.parentElement) {
    out.unshift(one(e)); if (e.id) break;
  }
  return out.join(' > ') || n.localName;
};
const box = r => [r.x, r.y, r.width, r.height].map(Math.round);
const watch = (type, each) => {
  if (!PerformanceObserver.supportedEntryTypes.includes(type)) return false;
  const o = new PerformanceObserver(l => l.getEntries().forEach(each));
  o.observe({type, buffered: true});
  p.flush.push(() => o.takeRecords().forEach(each));
  return true;
};
watch('largest-contentful-paint', e => { p.lcp = e.startTime; });
if (watch('layout-shift', e => {
  p.cls += e.value;
  if (p.shifts.length < 200) p.shifts.push({at_ms: Math.round(e.startTime), value: e.value, recent_input: e.hadRecentInput,
    elements: (e.sources || []).map(s => ({what: name(s.node), from: box(s.previousRect), to: box(s.currentRect)}))});
})) p.cls = 0;

const safe = m => /^(GET|HEAD|OPTIONS)$/i.test(m || 'GET');
const block = (method, url, answer) => p.blocked.push(
  {method: String(method).toUpperCase(), url: new URL(url, location.href).href, answer});
const realFetch = window.fetch;
window.fetch = function (input, init) {
  const asked = input instanceof Request ? input : null, method = (init && init.method) || (asked && asked.method) || 'GET';
  if (safe(method)) return realFetch.apply(window, arguments);
  block(method, asked ? asked.url : String(input), !((init && init.keepalive) || (asked && asked.keepalive)));
  return Promise.reject(new TypeError('perf-check sends GET only'));
};
const X = XMLHttpRequest.prototype, open = X.open, send = X.send, asked = new WeakMap();
X.open = function (method, url) { asked.set(this, [method, url]); return open.apply(this, arguments); };
X.send = function () {
  const [method, url] = asked.get(this) || ['GET', ''];
  if (safe(method)) return send.apply(this, arguments);
  block(method, url, true);
  setTimeout(() => { this.dispatchEvent(new ProgressEvent('error')); this.dispatchEvent(new ProgressEvent('loadend')); });
};
navigator.sendBeacon = url => { block('POST', url, false); return true; };
const submit = HTMLFormElement.prototype.submit;
HTMLFormElement.prototype.submit = function () { safe(this.method) ? submit.call(this) : block(this.method, this.action, true); };
addEventListener('submit', e => {
  if (!safe(e.target.method)) { e.preventDefault(); block(e.target.method, e.target.action, true); }
}, true);
})()"""
READ = r"""marker => {
const p = window.__perf, n = performance.getEntriesByType('navigation')[0], d = document.documentElement;
p.flush.forEach(f => f());
const field = document.querySelector('input[type=password]');
return {ttfb_ms: n && n.responseStart || null, lcp_ms: p.lcp, cls: p.cls, shifts: p.shifts,
  lazy: [...document.images].filter(i => i.loading === 'lazy' && !i.complete).length,
  marker: [d.outerHTML, d.innerText, document.title].some(t => t.includes(marker)),
  password: !!(field && field.getClientRects().length)};
}"""
# naturalWidth is corrected for density, so a 2000 px file offered through srcset can say 200. Those are read again,
# from the browser's own copy, for the size of the file itself.
IMAGES = r"""() => Promise.all([...document.images].filter(i => i.currentSrc).map(async i => {
  const r = i.getBoundingClientRect();
  let natural = [i.naturalWidth, i.naturalHeight];
  if (i.srcset || i.closest('picture')) {
    const copy = new Image(); copy.src = i.currentSrc;
    natural = await Promise.race([copy.decode().then(() => [copy.naturalWidth, copy.naturalHeight], () => null),
                                  new Promise(done => setTimeout(() => done(null), 1000))]);
  }
  return {src: i.currentSrc.split('#')[0], natural, shown: [Math.round(r.width), Math.round(r.height)]};
}))"""


def say(text: str = "") -> None:
    """One line. A page chooses much of what is said here (names, URLs), so it must not add lines of its own."""
    line = "".join(c if c.isprintable() else "?" for c in text)
    print(line if len(line) <= 1000 else line[:1000] + "...", flush=True)


def brief(text: Any, most: int = 120) -> str:
    text = str(text)
    return text if len(text) <= most else text[:most] + "..."


HTTP_METHODS = {"POST", "PUT", "PATCH", "DELETE", "CONNECT", "TRACE"}


def is_number(value: Any) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:  # an integer of a thousand digits
        return False


def element_name(what: Any) -> str:
    """div#id.class > p, with no spaces but around the >: an id can hold a whole sentence."""
    return brief(" > ".join(re.sub(r"[^\w.#:/\[\]-]", "?", part) for part in str(what).split(" > ")), 100)


def read_shifts(found: Any) -> list[dict[str, Any]]:
    """The layout shifts as the page gave them. Its scripts can change that object, so only the right shape is kept."""
    def is_box(b: Any) -> bool:
        return isinstance(b, list) and len(b) == 4 and all(map(is_number, b))
    out = []
    for s in found if isinstance(found, list) else []:
        if isinstance(s, dict) and is_number(s.get("value")) and is_number(s.get("at_ms")) and isinstance(s.get("elements"), list):
            named = [{"what": element_name(e.get("what")), "from": e["from"], "to": e["to"]} for e in s["elements"]
                     if isinstance(e, dict) and is_box(e.get("from")) and is_box(e.get("to"))]
            out.append({"at_ms": s["at_ms"], "value": s["value"], "recent_input": s.get("recent_input") is True, "elements": named})
    return out


def read_blocked(found: Any) -> list[dict[str, Any]]:
    """The writes that were stopped, from any frame, a third party's included: a method and a URL, and no other text."""
    return [{"method": b["method"] if isinstance(b.get("method"), str) and b["method"] in HTTP_METHODS else "a write to", "url": str(b.get("url")),
             "answer": bool(b.get("answer"))} for b in (found if isinstance(found, list) else []) if isinstance(b, dict)]


# ---- rows and verdicts ----

def new_row(**fields: Any) -> dict[str, Any]:
    """why: the reason there are no numbers. doubts: why a number may be too low, so a pass would prove nothing."""
    return {**fields, "why": "", "silent": False, "doubts": [], "notes": [], "over": [], "verdict": ""}


def grade(row: dict[str, Any], over: list[str]) -> None:
    row["over"] = over
    row["verdict"] = ("NOT MEASURED" if row["why"] else "OVER" if over else "NO VERDICT" if row["doubts"] else "pass")


def grade_api(row: dict[str, Any], health: dict[str, Any] | None) -> None:
    """Judge the median against the health route's at the same address. health None: the config names no health route."""
    limit, over, took = LIMITS["above_health_ms"], [], row["median_ms"]
    base = health["median_ms"] if health else None
    if took is not None:
        if base is not None:
            row["above_health_ms"] = took - base
        if took <= limit:
            pass  # under the limit in all, so it cannot be that far above any health route
        elif base is None:
            row["doubts"].append(f"{took:.0f} ms, with no health route time to tell the server from the network")
        elif took - base > limit:
            over.append(f"{took - base:.0f} ms above the health route (limit {limit})")
        elif base > (health["connect_ms"] or 0) + limit:
            row["doubts"].append(f"the health route takes {base:.0f} ms itself, much more than the network, so it is no baseline")
    grade(row, over)


def median(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return statistics.median(present) if present else None


def nearest_rank(values: list[float], percent: float) -> float:
    return sorted(values)[math.ceil(len(values) * percent / 100) - 1]


def page_row(path: str, device: str, visit: str, visits: list[dict[str, Any]], asked: int,
             worst: bool = False) -> dict[str, Any]:
    """One row from the visits of one kind: medians (the worst for layout shift), judged by judge_page. worst: judged on
    the worst visit."""
    row = new_row(path=path, device=device, visit=visit, landed=visits[0].get("landed", ""))
    n = len(visits)
    failed = next((v for v in visits if v["why"]), None)
    if failed:
        at = f"visit {visits.index(failed) + 1} of {asked}: " if n > 1 else ""
        row.update(dict.fromkeys(METRICS), why=at + failed["why"], silent=failed.get("silent", False))
    else:
        row.update({k: median([v[k] for v in visits]) for k in METRICS})
        row["cls"] = max((v["cls"] for v in visits if v["cls"] is not None), default=None)
        for key in ("doubts", "notes"):
            row[key] = list(dict.fromkeys(text for v in visits for text in v[key]))
        if n < asked:
            row["doubts"].append(f"{n} of {asked} visits")
    row["visits"] = [{k: v.get(k) for k in (*METRICS, "why")} for v in visits]
    judge_page(row, worst)
    return row


def add_once(texts: list[str], text: str) -> None:
    if text not in texts:
        texts.append(text)


def judge_page(row: dict[str, Any], worst: bool = False) -> None:
    """Judge a page row, as just measured or as read from a saved run. Its why, its doubts, and the notes of its visits
    stay; `over`, the verdict, and the notes that depend on the judge are made again. A gap in the visits is a doubt.
    worst: each number is the worst visit's, and `worst` in the row holds them; the row's own fields keep the medians."""
    row.pop("worst", None)
    row["notes"] = [t for t in row["notes"] if not t.startswith((PAINT_NOTE, SIZE_NOTE))]
    if row["why"]:
        grade(row, [])
        return
    visits = row["visits"] if isinstance(row.get("visits"), list) else []
    n, first = len(visits), row.get("visit") != "repeat"
    if worst and not n:
        add_once(row["doubts"], "its single visits are not saved, so the worst one is not known")
    each, judged = {}, {}
    for key, label in (("lcp_ms", "largest paint"), ("cls", "layout shift"), ("kb", "size")):
        each[key] = [v[key] if isinstance(v, dict) and not v.get("why") and is_number(v.get(key)) else None for v in visits]
        field = row[key] = row.get(key) if is_number(row.get(key)) else None
        if gaps := each[key].count(None):
            add_once(row["doubts"], f"the browser reported no {label}" + (f" in {gaps} of {n} visits" if n > 1 else ""))
        elif field is None:
            add_once(row["doubts"], f"the browser reported no {label}")
        # The row's own number counts too: over on the median can never be within the limit on the worst.
        judged[key] = max((v for v in (*each[key], field) if v is not None), default=None) if worst else field
    of_worst = f", in the worst of {n} visits" if n > 1 else ""
    over = [f"{label} {number(key, judged[key])} (limit {number(key, LIMITS[key])})" + (of_worst if worst or key == "cls" else "")
            for key, label in (("cls", "layout shift"), ("lcp_ms", "largest paint")) if (judged[key] or 0) > LIMITS[key]]
    if first and (judged["kb"] or 0) > LIMITS["first_kb"]:
        over.append(f"{judged['kb']:.0f} KB for a first visit (limit {LIMITS['first_kb']})" + (of_worst if worst else ""))
    if not worst:  # one visit over that the median hides
        for key, limit, note, applies in (("lcp_ms", LIMITS["lcp_ms"], PAINT_NOTE, True),
                                          ("kb", LIMITS["first_kb"], SIZE_NOTE, first)):
            high = [v for v in each[key] if v is not None and v > limit]
            if applies and high and (judged[key] or 0) <= limit:
                row["notes"].append(f"{note} in {len(high)} of {n} visits, at most {number(key, max(high))}")
    if not first and (row["kb"] or 0) > LIMITS["first_kb"]:
        add_once(row["notes"], f"{row['kb']:.0f} KB again on a repeat visit: the size limit is for a first one, "
                               "but the cache saved little")
    if worst and n:
        row["worst"] = {"visits": n, **{k: v for k, v in judged.items() if first or k != "kb"}}
    grade(row, over)


def judged_worst(run: dict[str, Any]) -> bool:
    """A run saved before there was such a field was judged on the median."""
    return run.get("judged") == "worst"


def judge_again(run: dict[str, Any], worst: bool) -> None:
    """Judge the page rows of a saved run from what it holds, with no new measurement. A file can be old or changed by
    hand, so what a row said of itself is kept, and one that was no pass without saying why does not become one."""
    run["judged"] = "worst" if worst else "median"
    for row in run["pages"] if isinstance(run["pages"], list) else []:
        if not isinstance(row, dict):
            continue
        lost = [key for key in ("doubts", "notes") if not isinstance(row.get(key), list)]
        for key in ("doubts", "notes"):
            row[key] = [] if key in lost else [str(t) for t in row[key]]
        row["why"] = str(row.get("why") or "")
        if not row["why"] and not row["doubts"] and ("doubts" in lost or row.get("verdict") not in ("pass", "OVER")):
            row["doubts"].append("it was saved without a verdict, and without the reason")
        judge_page(row, worst)


def failed_page(path: str, device: str, visit: str, why: str) -> dict[str, Any]:
    return page_row(path, device, visit, [{"why": why}], 1)


def number(key: str, value: float | None) -> str:
    if value is None:
        return "none"
    if key == "cls":
        return f"{value:.3f}"
    if key == "kb":
        return f"{value * 1024:.0f} B" if value < 1 else f"{value:.1f} KB" if value < 10 else f"{value:.0f} KB"
    if key.endswith("_ms"):
        return f"{value:.1f} ms" if value < 10 else f"{value:.0f} ms"  # "0 ms" would read as a missing number
    return f"{value:g}"


def say_reasons(row: dict[str, Any]) -> None:
    for label, reasons in (("over", row["over"]), ("why", [row["why"]] if row["why"] else []), ("doubt", row["doubts"]),
                           ("note", row["notes"])):
        for reason in reasons:
            say(f"      {label}: {reason}")


def say_api(row: dict[str, Any]) -> None:
    numbers = "" if row["why"] else (
        f"median {number('_ms', row['median_ms']):>8}  p95 {number('_ms', row['p95_ms']):>8}  "
        f"max {number('_ms', row['max_ms']):>8}  {number('kb', row['kb']):>8}  connect {number('_ms', row['connect_ms'])}  ")
    say(f"  {row['path']:45} {numbers}{row['verdict']}")
    say_reasons(row)


SHOWN_WORST = (("lcp", "lcp_ms"), ("cls", "cls"), ("size", "kb"))


def say_page(row: dict[str, Any]) -> None:
    cached = f" ({row['cached']:.0f} from cache)" if row["cached"] else ""
    numbers = "" if row["why"] else (
        f"ttfb {number('ttfb_ms', row['ttfb_ms']):>8}  lcp {number('lcp_ms', row['lcp_ms']):>8}  cls {number('cls', row['cls'])}  "
        f"{row['requests']:4.0f} requests{cached}  {number('kb', row['kb']):>8}  ")
    say(f"  {row['path']:21} {row['device']:9} {row['visit']:7} {numbers}{row['verdict']}")
    if (judged := row.get("worst")) and judged["visits"] > 1:
        say(f"      judged on the worst of {judged['visits']} visits: "
            + ", ".join(f"{label} {number(key, judged[key])}" for label, key in SHOWN_WORST if key in judged))
    say_reasons(row)


# ---- API routes, standard library only ----

def without_query(url: str) -> str:
    parts = deploy_state.split_url(url)
    return parts._replace(query="", fragment="").geturl() if parts else url


def status_why(status: int, headers: Any, url: str) -> str:
    """Why an answer that is not 200 is not the route. A redirect's query is never printed: it can hold a token."""
    if 300 <= status < 400:
        target = deploy_state.split_url(headers.get("Location") or "", url)
        here = urllib.parse.urlsplit(url)
        where = (deploy_state.host_of(target) if target is None or target.hostname != here.hostname else
                 f"{target.scheme} on the same host" if target.scheme != here.scheme else
                 brief(urllib.parse.quote(target.path, safe="/%:@~+,;=")))
        return f"HTTP {status} redirect to {where}: a sign-in page, or another address for this route"
    hint = deploy_state.STATUS_HINT.get(status, "")
    return f"HTTP {status}" + (f": {hint}" if hint else "")


def not_the_api(headers: Any, body: bytes, marker: str) -> str:
    """An HTML page where data was expected is usually the sign-in page, answered with 200."""
    if "html" not in (headers.get("Content-Type") or "").lower():
        return ""
    if (headers.get("Content-Encoding") or "").lower() == "gzip":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError):
            return "HTTP 200 with a body that does not unpack"
    if not re.search(rb"<(?:!doctype|html|body|form)\b", body, re.I) or (marker and marker in body.decode("utf-8", "replace")):
        return ""  # many frameworks label a plain "ok" or a fragment as HTML
    return "HTTP 200 with an HTML page " + ("without the marker" if marker else "and no marker in the config to know it by") + \
        ": probably a sign-in page, not this route"


def header(headers: Any, name: str) -> str:
    return next((v for k, v in headers.items() if k.lower() == name), "")


def cache_of(headers: Any) -> dict[str, str]:
    lower = {k.lower(): v for k, v in headers.items()}
    return {k: lower[k] for k in CACHE_HEADERS if k in lower}


def cache_hit(cache: dict[str, str]) -> str:
    """The header that says a cache in front of the app answered, or nothing."""
    for key in ("cf-cache-status", "x-cache", "x-cache-status", "cache-status"):
        if "hit" in cache.get(key, "").lower():
            return f"{key}: {cache[key]}"
    return f"age: {cache['age']}" if cache.get("age", "0").strip() not in ("", "0") else ""


def time_route(base: str, path: str, marker: str, opts: argparse.Namespace) -> dict[str, Any]:
    """--samples spaced GETs of one route on one connection. The first bad answer ends this route, not the run."""
    row = new_row(path=path, median_ms=None, p95_ms=None, max_ms=None, headers_ms=None, connect_ms=None, connects=0,
                  above_health_ms=None, kb=None, samples_ms=[], cache={})
    url = base + path
    parts = urllib.parse.urlsplit(url)
    target = urllib.parse.quote(parts.path + (f"?{parts.query}" if parts.query else ""), safe="/?&=%:;+,@!$'()*~[]")
    con = (http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection)(
        parts.hostname, parts.port, timeout=opts.timeout)
    took, to_headers, connects, sizes = row["samples_ms"], [], [], []
    began, fresh = time.monotonic(), True
    try:
        while len(took) < opts.samples:
            if took and time.monotonic() - began > opts.route_cap:
                row["doubts"].append(f"{len(took)} of {opts.samples} samples: the route used up its {opts.route_cap:g} s")
                break
            try:
                if con.sock is None:
                    start, fresh = clock(), True
                    con.connect()
                    connects.append((clock() - start) * 1e3)
                start, waited = clock(), time.monotonic()
                con.request("GET", target, headers={"Accept-Encoding": "gzip", "User-Agent": USER_AGENT})
                resp = con.getresponse()
                headers_at, body = clock(), b""
                while chunk := resp.read1(1 << 16):
                    body += chunk
                    if time.monotonic() - waited > opts.timeout:
                        row["why"] = f"still sending after {opts.timeout:g} s: a stream, or a very slow body"
                        break
                end = clock()
            except (OSError, http.client.HTTPException) as e:
                con.close()
                if not fresh and not isinstance(e, TimeoutError):
                    fresh = True  # the server closed a connection it had kept open: ask again on a new one
                    continue
                row["why"] = deploy_state.unreachable_reason(e, opts.timeout)
                row["silent"] = not took
                break
            fresh = False
            if not row["why"]:
                row["why"] = (status_why(resp.status, resp.headers, url) if resp.status != 200 else
                              "the body was cut short" if resp.length else not_the_api(resp.headers, body, marker))
            if row["why"]:
                break
            took.append((end - start) * 1e3)
            to_headers.append((headers_at - start) * 1e3)
            sizes.append(len(body))
            row["cache"] = cache_of(resp.headers)
            time.sleep(opts.gap / 1e3)
    finally:
        con.close()
    row["connects"], row["connect_ms"] = len(connects), median(connects)
    if row["why"]:
        if took:
            row["why"] += f" at request {len(took) + 1} of {opts.samples}"
        return row
    row.update(median_ms=median(took), max_ms=max(took), headers_ms=median(to_headers), kb=median(sizes) / 1024,
               p95_ms=nearest_rank(took, 95) if len(took) >= MIN_SAMPLES else None)
    if not max(sizes):
        row["doubts"].append("the body is empty")
    elif max(sizes) > 2 * min(sizes):
        row["notes"].append(f"the body varied from {min(sizes)} to {max(sizes)} bytes")
    if hit := cache_hit(row["cache"]):
        row["notes"].append(f"answered by a cache in front of the app ({hit}), so this is not the server's own time")
    return row


# ---- pages, with Playwright ----

# How a launch without a usable sandbox ends: Playwright's words for it, and Chromium's own (the last one is for root).
NO_SANDBOX = ("Chromium sandboxing failed", "No usable sandbox", "crbug.com/638180")


def hosts_to_block(cfg: dict[str, Any]) -> list[str]:
    return sorted({h.lower() for h in cfg.get("block_hosts", [])})


def block_rules(hosts: list[str]) -> list[str]:
    """Chromium's resolver rules under which these exact names do not exist, on any scheme and port. "name." is the same
    host under another spelling."""
    return [f"MAP {host}{dot} ~NOTFOUND" for host in hosts for dot in ("", ".")]


def not_blocked(ctx: Any, hosts: list[str]) -> list[str]:
    """Those of the hosts that this context's browser was not started to block, read from its own command line."""
    try:
        cdp = ctx.browser.new_browser_cdp_session()
        try:
            line = cdp.send("SystemInfo.getInfo")["commandLine"]
        finally:
            cdp.detach()
    except Exception:  # no answer is no proof
        line = ""
    return [h for h in hosts if any(rule not in line for rule in block_rules([h]))]


class Browser:
    """Playwright's Chromium, or in `why` the reason there is none: the package missing, only its browser, or the
    sandbox that browser needs.

    Hosts are blocked here, for the whole browser, by making their names impossible to resolve. DevTools'
    Network.setBlockedURLs, sent to the page, let through a worker's requests, a WebSocket, a speculative load, a frame in
    a process of its own, and a frame's own address. Playwright's route() turns the HTTP cache off."""

    def __init__(self, block: list[str] | tuple[str, ...] = ()) -> None:
        self.why, self.chromium, self._driver = "", None, None
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.why = "Playwright is not installed (pip install playwright, then playwright install chromium)"
            return
        try:
            self._driver = sync_playwright().start()
            # Playwright leaves the sandbox off unless asked, and these pages load scripts from anywhere.
            self.chromium = self._driver.chromium.launch(
                chromium_sandbox=True, args=[f"--host-resolver-rules={', '.join(block_rules(list(block)))}"] if block else [])
        except Exception as e:  # not only Playwright's own Error: its driver can fail to start in other ways
            self.why = ("Playwright is there, but its browser is not installed (playwright install chromium)"
                        if "Executable doesn't exist" in str(e) else
                        "Chromium's sandbox does not work here, and it is not started without it (on Linux it needs a user "
                        "other than root, and unprivileged user namespaces)"
                        if any(s in str(e) for s in NO_SANDBOX) else f"the browser did not start: {first_line(e)}")

    def close(self) -> None:
        for stop in (self.chromium and self.chromium.close, self._driver and self._driver.stop):
            if stop:
                with contextlib.suppress(Exception):  # it may be gone already, and its numbers are not
                    stop()


def first_line(e: BaseException) -> str:
    text = (str(e).strip().splitlines() or [type(e).__name__])[0]
    return re.sub(r"\s*(?:at )?\w+://\S+", "", text)[:200]


class Traffic:
    """What the browser's network events say one visit asked for. The page's own list stops at 250 entries, and gives
    no size for a file from another origin."""

    def __init__(self, page: Any, cdp: Any) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.asked: list[Any] = []
        self.done: list[Any] = []
        for event in ("requestWillBeSent", "requestServedFromCache", "responseReceived", "dataReceived", "loadingFinished",
                      "loadingFailed"):
            cdp.on(f"Network.{event}", getattr(self, event))
        page.on("request", self.asked.append)
        page.on("requestfinished", self.done.append)
        cdp.send("Network.enable")

    def requestWillBeSent(self, e: dict[str, Any]) -> None:
        url = urllib.parse.urldefrag(e["request"]["url"]).url
        if not url.startswith(("http://", "https://")):
            return  # data: and blob: never touch the network
        rid = e["requestId"]
        if "redirectResponse" in e and rid in self.rows:
            hop = self.rows.pop(rid)
            hop.update(done=True, bytes=e["redirectResponse"].get("encodedDataLength", 0), hop=True)
            self.rows[f"{rid} hop {len(self.rows)}"] = hop
        self.rows[rid] = {"url": url, "method": e["request"]["method"], "type": e.get("type", "Other"), "bytes": 0,
                          "done": False, "cached": False, "status": None, "error": "", "hop": False, "headers": {}, "sized": True}

    def requestServedFromCache(self, e: dict[str, Any]) -> None:
        if row := self.rows.get(e["requestId"]):
            row["cached"] = True

    def responseReceived(self, e: dict[str, Any]) -> None:
        if row := self.rows.get(e["requestId"]):
            r = e["response"]
            row.update(status=r["status"], headers=r["headers"], cached=row["cached"] or bool(r.get("fromDiskCache")))

    def dataReceived(self, e: dict[str, Any]) -> None:
        if row := self.rows.get(e["requestId"]):
            row["bytes"] += e["encodedDataLength"]  # replaced by the exact total when the file finishes

    def loadingFinished(self, e: dict[str, Any]) -> None:
        if row := self.rows.get(e["requestId"]):
            row.update(done=True, bytes=e["encodedDataLength"])

    def loadingFailed(self, e: dict[str, Any]) -> None:
        if row := self.rows.get(e["requestId"]):
            row.update(done=True, error="" if e.get("canceled") else e.get("errorText", "failed"))

    def files(self) -> list[dict[str, Any]]:
        """Every request so far, one row each. A web worker's are only in Playwright's own events, and its script's end
        is missing from the page's, so those two are filled in from there."""
        rows = [dict(r) for r in self.rows.values()]
        asked, done = list(self.asked), {urllib.parse.urldefrag(q.url).url: q for q in self.done}
        for row in rows:
            if not row["done"] and row["status"] is None and row["type"] == "Script" and row["url"] in done:
                row.update(done=True, **self._size(done[row["url"]]))
            length = header(row["headers"], "content-length")
            if not row["done"] and length.isdigit() and row["bytes"] >= int(length):
                row.update(done=True, unread=True)  # all here, but the script that asked never read it, so no event says so
        known = collections.Counter(r["url"] for r in rows if r["method"] != "OPTIONS")
        for q in asked:
            url = urllib.parse.urldefrag(q.url).url
            known[url] -= 1
            if url.startswith(("http://", "https://")) and known[url] < 0:
                rows.append({"url": url, "method": q.method, "type": "Worker", "bytes": 0, "done": url in done, "cached": False,
                             "status": None, "error": "", "hop": False, "headers": {}, "sized": True,
                             **(self._size(done[url]) if url in done else {})})
        return rows

    @staticmethod
    def _size(q: Any) -> dict[str, Any]:
        sizes, response = q.sizes(), q.response()
        headers = response.headers if response else {}
        out = {"status": response.status if response else None, "headers": headers, "sized": True}
        body = sizes["responseBodySize"]
        if body < 0:  # how Playwright shows a file taken from the cache
            return {**out, "cached": True, "bytes": 0}
        if body == 0 and headers.get("content-length", "0") != "0":
            body = int(headers["content-length"])
        elif body == 0:
            out["sized"] = False
        return {**out, "bytes": body + max(0, sizes["responseHeadersSize"])}


def as_path(path: str) -> str:
    """A path as the browser sends it, so that one from the config can be compared with one from the network."""
    return urllib.parse.quote(path, safe="/%:@~+,;=&!$'()*[]|")


def own_path(url: str, page_url: str) -> str | None:
    """The path of a URL on the page's own origin (scheme, host, and port), without its query. None for any other origin."""
    a, b = deploy_state.split_url(url), urllib.parse.urlsplit(page_url)
    return as_path(a.path or "/") if a and (a.scheme, a.netloc) == (b.scheme, b.netloc) else None


def on_host(url: str, hosts: list[str]) -> bool:
    parts = deploy_state.split_url(url)
    return bool(parts and (parts.hostname or "").removesuffix(".") in hosts)


def short(url: str, page_url: str) -> str:
    """A path for the app's own files; //host/path for another origin's. Escaped, so that it cannot read as prose."""
    a, b = deploy_state.split_url(url), urllib.parse.urlsplit(page_url)
    if a is None or a.scheme not in ("http", "https"):
        return "a URL that does not parse"
    path = urllib.parse.quote((a.path or "/") + (f"?{a.query}" if a.query else ""), safe="/%:@~+,;=?&!$'()*[]|")
    return path if a.netloc == b.netloc else f"//{urllib.parse.quote(a.netloc, safe=':@[]%')}{path}"


def is_poll(row: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    """A stream, or a request the page repeats: the same URL, but for a timestamp in its query."""
    def bare(url: str) -> str:
        return re.sub(r"([?&][\w.-]*=)\d{10,}", r"\1", url)
    return row["type"] == "EventSource" or (row["type"] in ("XHR", "Fetch") and
                                            sum(bare(r["url"]) == bare(row["url"]) for r in rows) > 2)


def count(n: int, thing: str) -> str:
    return f"{n} {thing}" + ("" if n == 1 else "s")


def listed(items: list[str], most: int = 3) -> str:
    items = list(dict.fromkeys(items))
    return ", ".join(brief(i) for i in items[:most]) + (f", and {len(items) - most} more" if len(items) > most else "")


def load(ctx: Any, url: str, cfg: dict[str, Any], net: dict | None, opts: argparse.Namespace) -> dict[str, Any]:
    """One visit. `why` when it is not the app's own page; otherwise its numbers, with every reason to doubt them.
    cfg is the app's entry in the config. When it has block_hosts, the context comes from a Browser given those hosts."""
    from playwright.sync_api import Error, TimeoutError as Late
    out: dict[str, Any] = {**dict.fromkeys(METRICS), "why": "", "silent": False, "doubts": [], "notes": [], "stop": False}
    doubts, notes = out["doubts"], out["notes"]
    hosts = hosts_to_block(cfg)
    if hosts and (missing := not_blocked(ctx, hosts)):
        return {**out, "why": f"the browser was started without blocking {', '.join(missing)}, so nothing was loaded"}
    page = ctx.new_page()
    try:
        cdp = ctx.new_cdp_session(page)
        traffic = Traffic(page, cdp)
        if net:
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
            cdp.send("Network.emulateNetworkConditions", net)
        try:
            answer = page.goto(url, wait_until="commit", timeout=opts.timeout * 1e3)
        except Late:
            return {**out, "why": f"no answer within {opts.timeout:g} s", "silent": True}
        except Error as e:
            text = first_line(e)
            if "ERR_NAME" in text and (to := [r["url"] for r in traffic.rows.values() if on_host(r["url"], hosts)]):
                return {**out, "why": f"redirected to {urllib.parse.urlsplit(to[-1]).hostname}, which block_hosts blocks"}
            return {**out, "why": "the answer is a download, not a page" if "Download" in text else text.split(": ", 1)[-1],
                    "silent": any(s in text for s in ("ERR_CONNECTION", "ERR_NAME", "ERR_ADDRESS", "ERR_INTERNET"))}
        unfinished = capped = False
        try:
            page.wait_for_load_state("load", timeout=opts.load_cap * 1e3)
        except Late:
            unfinished = True
        if not unfinished:
            try:
                page.wait_for_load_state("networkidle", timeout=opts.settle_cap * 1e3)
            except Late:
                capped = True
        page.wait_for_timeout(300)
        try:
            page.wait_for_function("() => true", timeout=opts.timeout * 1e3)  # evaluate() has no time limit of its own
        except Late:
            return {**out, "why": f"its script kept the page busy for {opts.timeout:g} s, so no number could be read"}
        rows = traffic.files()
        got = page.evaluate(READ, cfg.get("marker", ""))
        blocked = []
        for frame in page.frames:
            try:
                blocked += read_blocked(frame.evaluate("() => window.__perf ? window.__perf.blocked : []"))
            except Error:
                pass  # a frame that went away; the page itself was read above
        want, here = urllib.parse.urlsplit(url), urllib.parse.urlsplit(page.url)
        moved = here.path.rstrip("/") != want.path.rstrip("/")
        out["landed"] = here.path if moved else ""
        if here.hostname != want.hostname or (here.port != want.port and here.scheme == want.scheme):
            return {**out, "why": f"redirected to {here.hostname}: a sign-in page or another site, not the app"}
        if answer is None or answer.status != 200:
            return {**out, "why": status_why(answer.status, {}, url) if answer else "no answer to read"}
        if moved and SIGN_IN.search(here.path) and not SIGN_IN.search(want.path):
            return {**out, "why": f"landed on {here.path}: a sign-in page"}
        if not got["marker"]:
            return {**out, "why": "HTTP 200 without the marker: a sign-in or error page, or the marker is wrong"}
        if got["password"] and not SIGN_IN.search(want.path):
            doubts.append("the page asks for a password: if it is the sign-in page, choose a marker that page does not have")
        if moved:
            notes.append(f"landed on {here.path}")
        if got["lazy"]:
            notes.append(f"{count(got['lazy'], 'image')} below the screen {'was' if got['lazy'] == 1 else 'were'} not loaded "
                         "(loading=lazy): scrolling there downloads more than this")

        polls = [r for r in rows if is_poll(r, rows)]
        # What never left the browser is not in the numbers. A request to a blocked host that was answered is, with a doubt.
        rows = [r for r in rows if not on_host(r["url"], hosts) or r["hop"] or r["status"] is not None or r["bytes"]]
        reached = sorted({urllib.parse.urlsplit(r["url"]).hostname.removesuffix(".") for r in rows if on_host(r["url"], hosts)})
        if reached:
            doubts.append(f"{', '.join(reached)} answered, although block_hosts names it: the numbers include it")
        if shut_out := [h for h in hosts if h not in reached]:
            notes.append(f"block_hosts kept the browser from {', '.join(shut_out)}: the requests, their bytes, and any shift "
                         "they cause, are not in the numbers")
        still = [short(r["url"], url) for r in rows if not r["done"] and r not in polls]
        if unfinished or still:
            doubts.append(f"still loading after {opts.load_cap if unfinished else opts.settle_cap:g} s"
                          + (f" ({listed(still)})" if still else "") + ": the real numbers are higher")
        elif capped and (lasting := polls or [r for r in rows if r.get("unread")]):
            notes.append(f"the network never went quiet ({listed([short(r['url'], url) for r in lasting])}): "
                         f"the wait ended after {opts.settle_cap:g} s" + (", and the request count depends on it" if any(p in rows for p in polls) else ""))
        elif capped:
            doubts.append(f"still making requests after {opts.settle_cap:g} s: the real numbers are higher")
        def answered(r: dict[str, Any]) -> str:
            return f"{brief(short(r['url'], url), 90)} {r['error'] or 'HTTP ' + str(r['status'])}"
        expected = {as_path(path): status for path, status in cfg.get("expected", {}).items()}
        failed = [r for r in rows if r["error"] or (r["status"] or 0) >= 400]
        known = [r for r in failed if not r["error"] and r["method"] in ("GET", "HEAD")
                 and expected.get(own_path(r["url"], page.url)) == r["status"]]
        if known:
            notes.append(f"{', '.join(dict.fromkeys(map(answered, known)))}: the answer the config calls expected, so not a failure")
        bad = [answered(r) for r in failed if r not in known]
        if bad:
            doubts.append(f"{len(bad)} of its requests failed ({listed(bad)}): the page may be incomplete")
        if unsized := [short(r["url"], url) for r in rows if r["done"] and not r["sized"]]:
            doubts.append(f"no size for {listed(unsized)}")
        ignored = {as_path(path) for path in cfg.get("ignore_writes", [])}
        stopped, blocked = blocked, []
        for b in stopped:
            path = own_path(b["url"], page.url)
            reason = ("the CDN's own analytics, not the page's" if path == CDN_ANALYTICS and b["method"] == "POST" else
                      "the config's ignore_writes says that the page does not need it" if path in ignored else "")
            if reason:
                notes.append(f"stopped {b['method']} {short(without_query(b['url']), url)}: {reason}")
            elif not on_host(b["url"], hosts):  # the note on block_hosts covers those
                blocked.append(b)
        for needed, where, text in ((True, doubts, "the page may be incomplete"), (False, notes, "it asks for no answer")):
            if tried := [f"{b['method']} {short(without_query(b['url']), url)}" for b in blocked if b["answer"] is needed]:
                where.append(f"stopped {listed(tried)}: this check sends GET only, and {text}")
        if wrote := [f"{r['method']} {short(without_query(r['url']), url)}" for r in rows
                     if r["method"] not in ("GET", "HEAD", "OPTIONS")]:
            doubts.append(f"the page sent {listed(wrote)} in a way this check cannot stop, so it was not loaded again")
        out.update({k: got[k] if is_number(got[k]) else None for k in ("ttfb_ms", "lcp_ms", "cls")}, requests=len(rows), cached=sum(r["cached"] for r in rows),
                   kb=sum(r["bytes"] for r in rows) / 1024, stop=bool(unfinished or wrote), shifts=read_shifts(got["shifts"]))
        out["files"] = [{"url": short(r["url"], url), "type": r["type"], "status": r["status"], "kb": round(r["bytes"] / 1024, 1),
                         "from_cache": r["cached"], "content_type": header(r["headers"], "content-type"),
                         "cache": cache_of(r["headers"])} for r in rows if not r["hop"]]
        try:
            out["images"] = image_list(page.evaluate(IMAGES), out["files"], url, 2 if net else 1)
        except (Error, ValueError, TypeError, LookupError, AttributeError, ArithmeticError):  # what the page gives here can have any shape
            out["images"] = None
        return out
    except Error as e:  # the page or the browser went away under us
        return {**out, "why": f"the browser failed: {first_line(e)}"}
    finally:
        try:
            page.close()
        except Error:
            pass


def image_list(shown: list[dict[str, Any]], files: list[dict[str, Any]], url: str, density: int) -> list[dict[str, Any]]:
    """Each image with its file size, its own size, and its size on the page. A double-density file has 4 times the
    pixels an ordinary screen shows, which is normal, so only more than that is oversized."""
    size = {}
    for f in files:
        size[f["url"]] = max(size.get(f["url"], 0), f["kb"])
    vector = {f["url"] for f in files if "svg" in f["content_type"]}
    out: dict[str, dict[str, Any]] = {}
    for i in shown:
        if not i["src"].startswith(("http://", "https://")):
            continue
        src = short(i["src"], url)
        pixels = i["shown"][0] * i["shown"][1] * density ** 2
        kb, why, own = size.get(src), "", i["natural"][0] * i["natural"][1] if i["natural"] else 0
        if (kb or 0) >= 10 and not pixels:
            why = "downloaded and not shown"
        elif (kb or 0) >= 10 and src not in vector and own > 4 * pixels:
            why = f"{own / pixels:.0f} times the pixels the screen shows"
        elif (kb or 0) >= 100 and kb * 1024 > pixels:
            why = "more than one byte for each pixel shown"
        elif (kb or 0) >= 10 and src not in vector and not own:
            why = "its own size could not be read: compare it by hand"
        if src not in out or pixels > out[src]["pixels"]:  # the same file twice: its largest use counts
            out[src] = {"src": src, "kb": kb, "natural": i["natural"], "shown": i["shown"], "oversized": why, "pixels": pixels}
    for f in files:
        if f["type"] == "Image" and f["url"] not in out:
            why = "a background, or no longer on the page: compare its size by hand" if f["kb"] >= 100 else ""
            out[f["url"]] = {"src": f["url"], "kb": f["kb"], "natural": None, "shown": None, "oversized": why, "pixels": 0}
    return sorted(({k: v for k, v in i.items() if k != "pixels"} for i in out.values()), key=lambda i: -(i["kb"] or 0))


def measure_page(browser: Any, base: str, path: str, cfg: dict[str, Any], device: tuple,
                 opts: argparse.Namespace) -> list[dict[str, Any]]:
    """The first-visit row and the repeat-visit row of one page on one device."""
    name, width, height, net = device
    first: list[dict[str, Any]] = []
    repeat: list[dict[str, Any]] = []
    for n in range(opts.rounds):
        ctx = browser.new_context(viewport=dict(width=width, height=height), is_mobile=bool(net),
                                  device_scale_factor=2 if net else 1, service_workers="block")
        try:
            ctx.add_init_script(OBSERVE)
            first.append(load(ctx, base + path, cfg, net, opts))
            if first[-1]["why"] or first[-1]["stop"]:
                break
            if n < opts.repeats:
                repeat.append(load(ctx, base + path, cfg, net, opts))
                if repeat[-1]["why"] or repeat[-1]["stop"]:
                    break
        finally:
            ctx.close()
    rows = [page_row(path, name, "first", first, opts.rounds, opts.worst)]
    worst = max(first, key=lambda v: v["cls"] or 0)
    rows[0].update({k: worst.get(k, []) for k in ("shifts", "images")}, files=first[0].get("files", []))
    if repeat:
        rows.append(page_row(path, name, "repeat", repeat, opts.repeats, opts.worst))
    elif opts.repeats:
        why = "the first visit failed" if first[-1]["why"] else "the first visit was cut short"
        rows.append(failed_page(path, name, "repeat", why))
    return rows


def say_cache(row: dict[str, Any]) -> None:
    """What the browser was told about caching: a CDN can replace the app's own headers."""
    files = row.get("files")
    if not files:
        return
    groups: dict[str, list[str]] = {}
    for f in files[1:]:
        groups.setdefault(f["cache"].get("cache-control", "none sent"), []).append(cache_hit(f["cache"]))
    def one(value: str, hits: list[str]) -> str:
        from_cdn = sum(bool(h) for h in hits)
        return f"{count(len(hits), 'file')}: {value}" + (f" ({from_cdn} from a cache in front of the app)" if from_cdn else "")
    page = files[0]["cache"].get("cache-control", "none sent")
    hit = cache_hit(files[0]["cache"])
    say(f"      cache-control: the page: {brief(page)}" + (f" ({hit})" if hit else "")
        + "".join(f"; {one(v, h)}" for v, h in sorted(groups.items(), key=lambda g: -len(g[1]))[:4]))


def moved(before: list[int], after: list[int]) -> str:
    """Where an element went. The browser gives an empty box at 0, 0 for one that is off the screen."""
    (x, y, w, h), (x2, y2, w2, h2) = before, after
    if not (w or h) or not (w2 or h2):
        off = "off the screen"
        return f"{f'y {y}' if w or h else off} -> {f'y {y2}' if w2 or h2 else off}  {w or w2}x{h or h2}"
    return (f"y {y} -> {y2}" + (f"  x {x} -> {x2}" if x != x2 else "")
            + (f"  {w}x{h} -> {w2}x{h2}" if (w, h) != (w2, h2) else f"  {w}x{h}"))


def say_detail(row: dict[str, Any]) -> None:
    if row["visit"] != "first" or row["why"]:
        return
    shifts = sorted(row["shifts"], key=lambda s: -s["value"])
    say(f"      shifts, {row['device']}: {len(shifts) or 'none'}")
    for s in shifts[:5]:
        say(f"        {s['value']:.3f} at {s['at_ms']} ms" + (f", {len(s['elements'])} elements" if len(s["elements"]) > 3 else ""))
        for e in s["elements"][:3]:
            say(f"          {e['what']}  {moved(e['from'], e['to'])}")
    if row["images"] is None:
        say(f"      oversized images, {row['device']}: not known, because the images could not be read")
    big = [i for i in row["images"] or [] if i["oversized"]]
    if row["images"] is not None:
        say(f"      oversized images, {row['device']}: {len(big) or 'none'} of {len(row['images'])}")
    for i in big[:10]:
        natural = "x".join(map(str, i["natural"])) if i["natural"] else "size not known"
        shown = "x".join(map(str, i["shown"])) if i["shown"] else "size not known"
        say(f"        {brief(i['src'])}  {i['kb']:.0f} KB  {natural}, shown {shown}  ({i['oversized']})")
    if len(shifts) > 5 or len(big) > 10 or any(len(s["elements"]) > 3 for s in shifts):
        say("        the rest are in the saved file")


# ---- one run: one app at one address ----

def new_run(app: str, address: str, url: str, cfg: dict[str, Any], opts: argparse.Namespace, pages: bool) -> dict[str, Any]:
    settings = {k: getattr(opts, k) for k in ("samples", "gap", "rounds", "repeats", "timeout", "route_cap", "load_cap",
                                              "settle_cap")} | {"only": sorted(opts.only)}
    if pages and hosts_to_block(cfg):  # it changes the pages' numbers. Only when set, so that older runs still compare
        settings["block_hosts"] = hosts_to_block(cfg)
    return {"app": app, "address": address, "url": url, "settings": settings, "parts": "api and pages" if pages else "api",
            "measures": MEASURES, "judged": "worst" if opts.worst else "median", "repo": cfg.get("repo"), "taken_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "commit": None, "browser": None, "machine": f"{platform.system()} {platform.machine()}, {os.cpu_count()} cores",
            "complete": False, "seconds": None, "doubts": [], "notes": [], "left_out": [],
            "health": None, "api": [], "pages": []}


def read_commit(url: str, timeout: float) -> tuple[str | None, str]:
    """(commit, why not), read the way deploy_state.py reads it."""
    try:
        resp = deploy_state.fetch(url, timeout)
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        return None, deploy_state.unreachable_reason(e, timeout)
    if resp.status != 200:
        return None, status_why(resp.status, resp.headers, url)
    return deploy_state.commit_from_body(resp.body, None)


def answers(url: str, timeout: float) -> bool:
    """True when anything at all comes back from this URL, whatever its status."""
    try:
        deploy_state.fetch(url, timeout)
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
        return False
    return True


def on_this_machine(url: str) -> bool:
    """True when the URL's address belongs to this machine: only then can a socket be bound to it. Sends nothing."""
    try:
        found = socket.getaddrinfo(urllib.parse.urlsplit(url).hostname, 0, type=socket.SOCK_DGRAM)
    except OSError:
        return False
    for family, kind, proto, _, address in found:
        try:
            with socket.socket(family, kind, proto) as s:
                s.bind(address)
            return True
        except OSError:
            pass
    return False


def measure(run: dict[str, Any], cfg: dict[str, Any], opts: argparse.Namespace) -> None:
    """Fill `run` in place, so that what was measured is there to save if this stops half way."""
    base, marker, health = run["url"], cfg.get("marker", ""), cfg.get("health")
    api, pages = wanted(cfg, opts)
    measured = {*api, *(pages if run["parts"] != "api" else [])}
    run["left_out"] = [p for p in dict.fromkeys([*cfg.get("api", []), *cfg.get("pages", [])]) if p not in measured]
    silent, slowest = 0, []

    def tried(row: dict[str, Any]) -> None:
        nonlocal silent
        if silent >= GIVE_UP_AFTER:
            return  # once given up on, an address stays given up on
        silent = silent + 1 if row["silent"] else 0
        if silent == GIVE_UP_AFTER and answers(base + (health or "/"), opts.timeout):
            silent = 0  # those routes hang, but the app is there

    def done(path: str, began: float) -> None:
        slowest.append((time.monotonic() - began, path))
        so_far = sum(s for s, _ in slowest)
        if so_far > 60 >= so_far - slowest[-1][0]:
            say(f"  past a minute, mostly because of {max(slowest)[1]} ({max(slowest)[0]:.0f} s)")

    gone = f"not tried: the last {GIVE_UP_AFTER} requests got no answer"
    if run["address"] != "scratch" and on_this_machine(base):
        run["doubts"].append("this address is on this machine, so no time includes the network: measure the live app from "
                             "another machine, and a copy with --scratch")
    why = "the config names no health route"
    if health:
        run["commit"], why = read_commit(base + health, opts.timeout)
    say(f"  {run['address']}: commit {run['commit'][:7] if run['commit'] else f'unknown ({why})'}")
    if health:
        run["health"] = time_route(base, health, marker, opts)
        tried(run["health"])
        grade(run["health"], [])
        say_api(run["health"])
    for path in api:
        began = time.monotonic()
        row = time_route(base, path, marker, opts) if silent < GIVE_UP_AFTER else {**timeless(path), "why": gone}
        tried(row)
        grade_api(row, run["health"])
        run["api"].append(row)
        say_api(row)
        done(path, began)
    if run["parts"] == "api":
        if pages:
            say("  pages: asked for at the base address only (--address internal measures them here)")
    elif pages:
        browser = None
        try:
            if opts.no_browser:
                skipped = "left out with --no-browser"
            else:
                browser = Browser(hosts_to_block(cfg))
                skipped = browser.why
            if skipped:
                say(f"  pages skipped: {skipped}")
            else:
                run["browser"] = browser.chromium.version
                say(f"  pages: medians of {count(opts.rounds, 'first visit')} and {count(opts.repeats, 'repeat visit')}. "
                    "cls is the total of every layout shift in the worst visit, which can be higher than the windowed score "
                    "other tools show")
            for path in pages:
                began = time.monotonic()
                for device in DEVICES:
                    if skipped or silent >= GIVE_UP_AFTER:
                        kinds = ("first", "repeat") if opts.repeats else ("first",)
                        rows = [failed_page(path, device[0], kind, f"skipped: {skipped}" if skipped else gone) for kind in kinds]
                    else:
                        rows = measure_page(browser.chromium, base, path, cfg, device, opts)
                        tried(rows[0])
                    run["pages"] += rows
                    for row in rows:
                        if not skipped:
                            say_page(row)
                    if device is DEVICES[0]:
                        say_cache(rows[0])
                    if opts.detail and not skipped:
                        say_detail(rows[0])
                done(path, began)
            if not skipped and run["address"] == "base" and all(r["why"] and not r["silent"] for r in all_rows(run)):
                run["notes"].append("nothing at this address could be measured. " + (
                    "--address internal measures the pages without what stands in front of the app" if cfg.get("internal") else
                    "If the app has an address with no sign-in layer in front, add it to the config as internal"))
        finally:
            if browser:
                browser.close()
    if health:
        after, _ = read_commit(base + health, opts.timeout)
        if after != run["commit"]:
            run["doubts"].append(f"the running commit changed during the run ({(run['commit'] or 'unknown')[:7]} to "
                                 f"{(after or 'unknown')[:7]}), so the numbers mix two versions")
    run["slowest"] = [[path, round(s)] for s, path in sorted(slowest, reverse=True)[:3]]
    run["complete"] = True


def timeless(path: str) -> dict[str, Any]:
    return new_row(path=path, median_ms=None, p95_ms=None, max_ms=None, connect_ms=None, above_health_ms=None, kb=None, samples_ms=[])


def all_rows(run: dict[str, Any]) -> list[dict[str, Any]]:
    return ([run["health"]] if run["health"] else []) + run["api"] + run["pages"]


def exit_code(run: dict[str, Any]) -> int:
    rows = all_rows(run)
    if not run["complete"] or run["doubts"] or not rows or any(r["why"] or r["doubts"] for r in rows):
        return 2
    return 1 if any(r["over"] for r in rows) else 0


def say_summary(run: dict[str, Any]) -> None:
    verdicts = [r["verdict"] for r in all_rows(run)]
    say(f"  {verdicts.count('OVER')} over a limit, {verdicts.count('NO VERDICT')} with no verdict, "
        f"{verdicts.count('NOT MEASURED')} not measured, {verdicts.count('pass')} passed (limits: layout shift {LIMITS['cls']}, "
        f"largest paint {LIMITS['lcp_ms']} ms, API median {LIMITS['above_health_ms']} ms above the health route, "
        f"first visit {LIMITS['first_kb']} KB)")
    if judged_worst(run) and run["pages"]:
        say("  pages are judged on the worst visit, and API routes on the median")
    for label, texts in (("doubt", run["doubts"]), ("note", run["notes"])):
        for text in texts:
            say(f"  {label}: {text}")
    if not run["complete"]:
        say("  the run stopped early: what is not listed above was not measured")
    if run["left_out"]:
        say(f"  left out of this run: {listed(run['left_out'], 8)}")
    if exit_code(run) == 0:
        say("  What was measured is within the limits." if run["left_out"] else
            "  Nothing worth fixing: everything was measured, and is within the limits.")
    if (run["seconds"] or 0) > 60:
        say(f"  took {run['seconds']} s. Longest: " + ", ".join(f"{path} {s} s" for path, s in run.get("slowest", [])))


# ---- saved runs ----

def save(run: dict[str, Any], runs: Path) -> Path:
    folder = runs / run["app"]
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.datetime.fromisoformat(run["taken_at"]).strftime("%Y-%m-%dT%H%M%SZ")
    for n in range(1, 1000):
        path = folder / f"{stamp}-{run['address']}{f'-{n}' if n > 1 else ''}.json"
        try:
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                json.dump(run, f, indent=1)
            return path
        except FileExistsError:
            continue
    raise OSError(f"no free name for {stamp} in {folder}")


def read_run(path: Path) -> dict[str, Any] | None:
    try:
        run = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    needed = {*IDENTITY, "taken_at", "commit", "complete", "health", "api", "pages"}
    return run if isinstance(run, dict) and needed <= set(run) else None


def differences(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Why two runs must not be compared. Names what differs, not the values: a URL is private."""
    return [label for key, label in IDENTITY.items() if old[key] != new[key]]


def compare(old: dict[str, Any], new: dict[str, Any], worst: bool = False) -> bool:
    """Print old against new, row by row. True when every row had full numbers on both sides. Both are judged the same
    way, on the worst visit if `worst` or if the new run was, or a changed verdict could be the change of judge alone."""
    a, b = (r["commit"][:7] if r["commit"] else "unknown" for r in (old, new))
    say(f"  compared with {old['taken_at'][:19]}Z, commit {a} -> {b}"
        + (" (the same commit: a difference is noise, data, or a change that is not committed)" if a == b != "unknown" else ""))
    worst = worst or judged_worst(new)
    for label, run in (("earlier", old), ("this", new)):
        was_worst = judged_worst(run)
        if was_worst != worst:
            say(f"    the {label} run was judged on the {'worst visit' if was_worst else 'median'}, and is judged again "
                f"on the {'worst visit' if worst else 'median'}")
        if was_worst or worst:  # also a run already judged so: its visits are what count, not what the file says of them
            judge_again(run, worst)
    if worst and new["pages"]:
        say("    pages are judged on the worst visit, and API routes on the median")
    whole = True
    for label, run in (("earlier", old), ("this", new)):
        for text in run.get("doubts", []) + ([] if run["complete"] else ["it stopped early"]):
            whole = False
            say(f"    the {label} run: {text}")
    for key in ("browser", "machine"):
        if old.get(key) != new.get(key) and old.get(key) and new.get(key):
            say(f"    the {key} changed, {old[key]} -> {new[key]}: times may differ for that reason")

    def keyed(run: dict[str, Any]) -> dict[tuple, dict[str, Any]]:
        return {(r["path"], r.get("device", ""), r.get("visit", "")): r for r in all_rows(run)}
    before, after = keyed(old), keyed(new)
    for key in {**after, **before}:
        name = "  ".join(k for k in key if k)
        was, now = before.get(key), after.get(key)
        if was is None or now is None:
            whole = False
            say(f"    {name}  only in {'this' if was is None else 'the earlier'} run")
            continue
        gone = [f"{when}: not measured: {r['why']}" for when, r in (("earlier", was), ("now", now)) if r["why"]]
        if not gone and was.get("landed", "") != now.get("landed", ""):
            gone = [f"not the same page: it landed on {was['landed'] or key[0]}, and now on {now['landed'] or key[0]}"]
        if gone:
            whole = False
            say(f"    {name}  " + "; ".join(gone))
            continue
        fields = (("median", "median_ms"), ("p95", "p95_ms"), ("size", "kb")) if "median_ms" in now else (
            ("lcp", "lcp_ms"), ("cls", "cls"), ("requests", "requests"), ("size", "kb"))
        say(f"    {name}  " + "  ".join(f"{label} {bare(k, was[k], now[k])} -> {number(k, now[k])}" for label, k in fields)
            + f"  {was['verdict']}" + (f" -> {now['verdict']}" if was["verdict"] != now["verdict"] else ""))
        if worst and ("worst" in was or "worst" in now):
            before_worst, after_worst = was.get("worst", {}), now.get("worst", {})
            say("      judged on the worst visit: " + "  ".join(
                f"{label} {bare(k, before_worst.get(k), after_worst.get(k))} -> {number(k, after_worst.get(k))}"
                for label, k in SHOWN_WORST if k in before_worst or k in after_worst))
        for when, r in (("earlier", was), ("now", now)):
            for doubt in r["doubts"]:
                whole = False
                say(f"      {when}, in doubt: {doubt}")
    return whole


def bare(key: str, value: float | None, other: float | None) -> str:
    """A number without its unit, where the one after the arrow has the same."""
    text, after = number(key, value).split(), number(key, other).split()
    return text[0] if text[1:] == after[1:] else " ".join(text)


def compare_with_last(run: dict[str, Any], runs: Path, saved: Path) -> None:
    found, unread = [], 0
    for path in (runs / run["app"]).glob("*.json"):
        if path != saved:
            old = read_run(path)
            unread += old is None
            if old:
                found.append(old)
    same = [r for r in found if not differences(r, run)]
    if unread:
        say(f"  {unread} saved files could not be read, and were left out")
    if same:
        compare(max(same, key=lambda r: r["taken_at"]), run)
        return
    near = sum(differences(r, run) == ["settings"] for r in found)
    say("  no earlier run of this app at this address with these settings, so nothing to compare with"
        + (f" ({near} with other settings)" if near else ""))


# ---- config and command line ----

class Usage(Exception):
    pass


# A name, or a whole IPv4 address: Chromium reads any other name that ends in a number as an address of another spelling.
_LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
HOSTNAME = re.compile(rf"(?:\d{{1,3}}\.){{3}}\d{{1,3}}|(?:{_LABEL}\.)*(?!(?:\d+|0x[0-9a-f]*)$){_LABEL}", re.I | re.A)


def check_config(data: Any) -> dict[str, dict[str, Any]]:
    """The apps in a config, or Usage. Strict on purpose: a misspelled key would measure less, and look like a pass."""
    if not isinstance(data, dict) or not data:
        raise Usage("the config is one JSON object, with an entry for each app")
    for app, cfg in data.items():
        def bad(text: str) -> Usage:
            return Usage(f"config, {app}: {text}")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", app):
            raise bad("an app's name takes letters, digits, '.', '_', and '-': it names a folder")
        if not isinstance(cfg, dict):
            raise bad("not an object")
        if unknown := set(cfg) - CONFIG_KEYS:
            raise bad(f"unknown key {', '.join(sorted(unknown))} (known: {', '.join(sorted(CONFIG_KEYS))})")
        if "base" not in cfg:
            raise bad("no base")
        for key in ("base", "internal"):
            if key in cfg:
                check_url(cfg[key], f"config, {app}: {key}")
        for key in ("pages", "api"):
            if not isinstance(cfg.get(key, []), list):
                raise bad(f"{key} is a list of paths")
        for path in [*cfg.get("pages", []), *cfg.get("api", []), *([cfg["health"]] if "health" in cfg else [])]:
            if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
                raise bad(f"a path starts with / and has no host: {path}")
        if not cfg.get("pages") and not cfg.get("api"):
            raise bad("no pages and no api, so nothing to measure")
        if cfg.get("pages") and not str(cfg.get("marker", "")).strip():
            raise bad("pages need a marker, text that only the app's own pages contain: a sign-in page can answer 200 too")
        check_set_aside(cfg, bad)
    return data


def check_set_aside(cfg: dict[str, Any], bad: Callable[[str], Usage]) -> None:
    """The three keys that keep something from costing a page its verdict. A loose entry would hide a real failure."""
    writes, expected, hosts = cfg.get("ignore_writes", []), cfg.get("expected", {}), cfg.get("block_hosts", [])
    for key, value, kind, shape in (("ignore_writes", writes, list, "a list of paths"), ("block_hosts", hosts, list, "a list of hostnames"),
                                    ("expected", expected, dict, 'an object of path to status, such as {"/api/me": 401}')):
        if not isinstance(value, kind):
            raise bad(f"{key} is {shape}")
    for key, paths in (("ignore_writes", writes), ("expected", expected)):
        for path in paths:
            if not isinstance(path, str) or not re.fullmatch(r"/(?!/)[^?#*]*", path):
                raise bad(f"{key} takes exact paths, which start with / and have no host, query, or *: {path}")
    for path, status in expected.items():
        if type(status) is not int or not 400 <= status <= 599:
            raise bad(f"expected takes one failing status, 400 to 599, for each path: {path}")
    for host in hosts:
        if not isinstance(host, str) or not HOSTNAME.fullmatch(host):
            raise bad(f"block_hosts takes exact hostnames, with no scheme, port, path, or *: {host}")
        if host.lower() in [urllib.parse.urlsplit(cfg[k]).hostname for k in ("base", "internal") if k in cfg]:
            raise bad(f"block_hosts names the app's own host: {host}")


def check_url(url: Any, what: str) -> str:
    parts = urllib.parse.urlsplit(url if isinstance(url, str) else "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Usage(f"{what} must be an http or https URL")
    if parts.username is not None or parts.password is not None:
        raise Usage(f"{what} carries a user name or password: this check is signed out")
    if parts.query or parts.fragment:
        raise Usage(f"{what} carries a query or a fragment: put it in the path of a page")
    return url.rstrip("/")


def keep_private(path: Path, what: str) -> Path:
    path = path.expanduser().resolve()
    if SKILL_DIR in (path, *path.parents):
        raise Usage(f"{what} is in the skill's own directory, which an update replaces: keep it elsewhere")
    if any((p / ".git").exists() for p in (path, *path.parents)):
        raise Usage(f"{what} is in a repository, and it holds real addresses: keep it outside")
    return path


def warn_if_readable(config: Path) -> None:
    """Only a warning: on some mounted disks a mode cannot be changed."""
    try:
        file, folder = config.stat().st_mode, config.parent.stat().st_mode
    except OSError:
        return  # the read that follows says why
    if os.name == "posix" and file & 0o077 and folder & 0o077:
        say(f"note: other users of this computer can open {config}, which holds real addresses: chmod 600 {config}")


def read_config(config: Path) -> dict[str, dict[str, Any]]:
    warn_if_readable(config)
    try:
        return check_config(json.loads(config.read_text(encoding="utf-8")))
    except OSError as e:
        raise Usage(f"cannot read {config} ({e.strerror}): copy {SKILL_DIR / 'references' / 'config.example.json'} there "
                    "and fill it in, readable by you only (chmod 700 for the folder, 600 for the file)") from e
    except ValueError as e:
        raise Usage(f"{config} is not valid JSON: {e}") from e


def wanted(cfg: dict[str, Any], opts: argparse.Namespace) -> tuple[list[str], list[str]]:
    return tuple([p for p in dict.fromkeys(cfg.get(kind, [])) if not opts.only or p in opts.only] for kind in ("api", "pages"))


def addresses(cfg: dict[str, Any], opts: argparse.Namespace) -> list[tuple[str, str, bool]]:
    """(name, url, with pages) for each address to measure. By default the internal one gets the API routes only."""
    if opts.scratch:
        return [("scratch", opts.scratch, True)]
    if opts.address:
        return [(opts.address, cfg[opts.address].rstrip("/"), True)]
    both = [("base", cfg["base"].rstrip("/"), True)]
    if cfg.get("internal") and wanted(cfg, opts)[0]:
        both.append(("internal", cfg["internal"].rstrip("/"), False))
    return both


def say_expected(cfg: dict[str, Any], opts: argparse.Namespace) -> None:
    api, pages = wanted(cfg, opts)
    where = addresses(cfg, opts)
    routes = (len(api) + bool(cfg.get("health"))) * len(where)
    loads = 0 if opts.no_browser else opts.rounds + opts.repeats
    seconds = routes * opts.samples * (opts.gap / 1e3 + 0.06) + len(pages) * loads * sum(LOAD_SECONDS.values())
    say(f"  expected: about {max(1, round(seconds))} s for {count(routes, 'route')} x {opts.samples} requests and "
        f"{count(len(pages), 'page')} x {count(loads * len(DEVICES), 'load')}")
    if seconds > 60:
        say("  that is longer than a minute because of the number of " + ("pages" if pages and loads else "routes")
            + ", which are loaded one at a time so they do not compete. --only PATH measures one")


def options(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="perf_check.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    config = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config") / "perf-check" / "config.json"
    state = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state") / "perf-check"
    ap.add_argument("apps", nargs="*", metavar="APP")
    ap.add_argument("--config", type=Path, default=config, metavar="PATH")
    ap.add_argument("--runs", type=Path, default=state, metavar="DIR", help="where runs are saved")
    ap.add_argument("--compare", nargs=2, type=Path, metavar=("OLD", "NEW"), help="compare two saved runs, and measure nothing")
    ap.add_argument("--worst", action="store_true",
                    help="judge pages on their worst visit, not the median (API routes stay on the median); with --compare, "
                         "judge both saved runs so")
    ap.add_argument("--detail", action="store_true", help="list the shifting elements and the oversized images")
    ap.add_argument("--only", action="append", default=[], metavar="PATH", help="measure only this page or route (repeatable)")
    ap.add_argument("--address", choices=("base", "internal"), help="measure this address only, pages included")
    ap.add_argument("--scratch", metavar="URL", help="measure a copy of the app at URL instead of the live one")
    ap.add_argument("--no-browser", action="store_true", help="API routes only; the pages are listed as not measured")
    ap.add_argument("--rounds", type=int, default=3, help="first visits for each page and device (3)")
    ap.add_argument("--repeats", type=int, default=1, help="repeat visits for each page and device (1)")
    ap.add_argument("--samples", type=int, default=MIN_SAMPLES, help="requests for each route (20, which is also the least)")
    ap.add_argument("--gap", type=float, default=50, metavar="MS", help="pause between requests to a route (50)")
    ap.add_argument("--timeout", type=float, default=10, metavar="S", help="longest wait for an answer (10)")
    ap.add_argument("--route-cap", type=float, default=15, metavar="S", help="longest time for one API route (15)")
    ap.add_argument("--load-cap", type=float, default=15, metavar="S", help="longest wait for a page to load (15)")
    ap.add_argument("--settle-cap", type=float, default=3, metavar="S", help="longest wait after that for a quiet network (3)")
    opts = ap.parse_args(argv)
    if bool(opts.apps) == bool(opts.compare):
        raise Usage("name an app from the config, or give --compare OLD NEW")
    if opts.samples < MIN_SAMPLES:
        raise Usage(f"--samples takes {MIN_SAMPLES} or more: with fewer, p95 is just the slowest request")
    if opts.rounds < 1 or not 0 <= opts.repeats <= opts.rounds:
        raise Usage("--rounds takes 1 or more, and --repeats from 0 to --rounds")
    if min(opts.timeout, opts.route_cap, opts.load_cap, opts.settle_cap) <= 0 or opts.gap < 0:
        raise Usage("a wait must be more than 0")
    if opts.scratch:
        opts.scratch = check_url(opts.scratch, "--scratch")
        if len(opts.apps) != 1 or opts.address:
            raise Usage("--scratch takes one app, and no --address")
    return opts


def compare_files(old_path: Path, new_path: Path, worst: bool = False) -> int:
    old, new = read_run(old_path), read_run(new_path)
    for path, run in ((old_path, old), (new_path, new)):
        if run is None:
            raise Usage(f"{path} is not a saved run")
    if differs := differences(old, new):
        say(f"NOT COMPARED: the two runs have a different {', '.join(differs)}")
        return 2
    return 2 if not compare(old, new, worst) else 1 if any(r["over"] for r in all_rows(new)) else 0


def run_apps(opts: argparse.Namespace) -> int:
    config = keep_private(opts.config, "the config")
    runs = keep_private(opts.runs, "the folder for saved runs")
    apps = read_config(config)
    for app in opts.apps:  # every mistake before the first request
        if app not in apps:
            raise Usage(f"no app {app} in the config (it has: {', '.join(apps)})")
        cfg = apps[app]
        known = {*cfg.get("pages", []), *cfg.get("api", [])}
        if unknown := [p for p in opts.only if p not in known]:
            raise Usage(f"--only {unknown[0]} is not a page or a route of {app}")
        if opts.address and not cfg.get(opts.address):
            raise Usage(f"{app} has no {opts.address} address")
        if opts.scratch in [cfg[k].rstrip("/") for k in ("base", "internal") if k in cfg]:
            raise Usage(f"--scratch is a live address of {app}")
        if opts.scratch and on_host(opts.scratch, hosts_to_block(cfg)):
            raise Usage(f"--scratch is at a host in block_hosts of {app}")
    code = 0
    for app in dict.fromkeys(opts.apps):
        say(app)
        say_expected(apps[app], opts)
        for name, url, pages in addresses(apps[app], opts):
            run = new_run(app, name, url, apps[app], opts, pages)
            began = time.monotonic()
            try:
                measure(run, apps[app], opts)
            finally:  # also when it was stopped by hand: what was measured is kept, and marked incomplete
                run["seconds"], run["exit"] = round(time.monotonic() - began), exit_code(run)
                say_summary(run)
                path = save(run, runs)
                say(f"  saved: {path}")
            compare_with_last(run, runs, path)
            code = max(code, run["exit"])
    return code


def main(argv: list[str] | None = None) -> int:
    try:
        opts = options(sys.argv[1:] if argv is None else argv)
        return compare_files(*opts.compare, opts.worst) if opts.compare else run_apps(opts)
    except SystemExit as e:
        return 0 if e.code == 0 else USAGE
    except Usage as e:
        print(f"usage: {e}", file=sys.stderr)
        return USAGE
    except KeyboardInterrupt:
        print("stopped by hand", file=sys.stderr)
        return 2
    except Exception:  # Python's own exit code for a crash is 1, which here means "over a limit"
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
