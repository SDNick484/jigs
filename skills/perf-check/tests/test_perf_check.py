"""perf_check.py against local page servers on 127.0.0.1 (ephemeral ports; no other network).

The tests assert counts, bytes, and verdicts, never durations: a timing test fails at random on a busy machine.
Where the order of the timer matters, a fake clock moves only when the test says so. The browser tests skip where
Playwright or its browser is missing, and the reason says which."""
from __future__ import annotations

import contextlib
import gzip
import http.client
import importlib.util
import io
import json
import os
import random
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
SCRIPT = SKILL / "scripts" / "perf_check.py"
spec = importlib.util.spec_from_file_location("perf_check", SCRIPT)
perf_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(perf_check)

ON_THIS_MACHINE = perf_check.on_this_machine
HEAD, NEXT = "d" * 40, "e" * 40
MARK = "fixture-app-marker"
SECRET = "s3cret-value-never-saved"
# One visit, short waits, and no gap between requests: what is asserted does not depend on them.
QUICK = ("--gap", "0", "--rounds", "1", "--repeats", "0", "--settle-cap", "0.8", "--load-cap", "2", "--timeout", "3")


class Server:
    """A local HTTP server. routes: path -> (status, body, headers), or a callable that gets the handler. A callable
    that returns None has written its own answer."""

    def __init__(self, routes: dict, protocol: str = "HTTP/1.1") -> None:
        self.routes, self.seen = routes, []
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = protocol
            disable_nagle_algorithm = True  # or every answer on a kept connection waits 40 ms for an acknowledgement

            def _answer(self) -> None:
                server.seen.append((self.command, self.path, dict(self.headers.items())))
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                route = server.routes.get(self.path.split("?")[0], (404, "not found", {}))
                if callable(route):
                    route = route(self)
                if route is None:
                    return
                status, body, headers = route
                data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
                headers = {"Content-Type": "application/json" if isinstance(body, (dict, list)) else "text/html", **headers}
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_HEAD = do_POST = do_PUT = do_OPTIONS = _answer

            def log_message(self, *args) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.block_on_close = False
        self.httpd.handle_error = lambda request, address: None  # a client that hung up
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self) -> "Server":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def paths(self) -> list[str]:
        return [p for _, p, _ in self.seen]


def healthy(commit: str = HEAD) -> tuple:
    return 200, {"status": "ok", "commit": commit}, {"Set-Cookie": f"session={SECRET}"}


def page(body: str, head: str = "", headers: dict | None = None) -> tuple:
    return (200, f"<!doctype html><html><head><meta name=viewport content='width=device-width'>{head}</head>"
                 f"<body><h1>{MARK}</h1>{body}</body></html>", headers or {})


LOGIN = "<!doctype html><title>Sign in</title><form method=post><input name=user><input type=password name=pw></form>"


class Bench(unittest.TestCase):
    """A temporary folder outside any repository for the config and the saved runs."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.runs = self.dir / "runs"
        # Every fixture server is on this machine, which the script otherwise counts against a live address.
        here = mock.patch.object(perf_check, "on_this_machine", lambda url: False)
        here.start()
        self.addCleanup(here.stop)

    def config(self, **app) -> Path:
        path = self.dir / "config.json"
        path.write_text(json.dumps({"example-app": app}))
        return path

    def run_app(self, *argv: str, quick: tuple = QUICK, **app) -> tuple[int, str]:
        code, out, err = run("example-app", "--config", str(self.config(**app)), "--runs", str(self.runs), *quick, *argv)
        self.assertNotEqual(code, 64, err)
        self.assertNotIn("Traceback", err)
        return code, out

    def saved(self) -> list[dict]:
        found = [json.loads(p.read_text()) for p in self.runs.rglob("*.json")]
        return sorted(found, key=lambda r: r["taken_at"])


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = perf_check.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def api_rows(saved: dict) -> dict[str, dict]:
    return {r["path"]: r for r in saved["api"]}


def page_rows(saved: dict) -> dict[tuple, dict]:
    return {(r["path"], r["device"].split()[0], r["visit"]): r for r in saved["pages"]}


class Percentile(unittest.TestCase):
    def test_nearest_rank(self) -> None:
        self.assertEqual(perf_check.nearest_rank(list(range(1, 21)), 95), 19)
        self.assertEqual(perf_check.nearest_rank(list(range(1, 101)), 95), 95)
        self.assertEqual(perf_check.nearest_rank([7] * 19 + [900], 95), 7)
        # The old script took the 14th of 15; the nearest rank is the 15th.
        self.assertEqual(perf_check.nearest_rank(list(range(1, 16)), 95), 15)

    def test_fewer_than_twenty_samples_is_refused(self) -> None:
        code, _, err = run("example-app", "--samples", "15")
        self.assertEqual(code, 64)
        self.assertIn("20", err)


class ApiTiming(Bench):
    def test_twenty_samples_and_only_get_signed_out(self) -> None:
        with Server({"/healthz": healthy(), "/api/items": (200, [1, 2, 3], {})}) as s:
            code, out = self.run_app(base=s.base, health="/healthz", api=["/api/items"])
        self.assertEqual(code, 0, out)
        self.assertEqual(s.paths().count("/api/items"), 20)
        self.assertEqual({m for m, _, _ in s.seen}, {"GET"})
        sent = {k.lower() for _, _, h in s.seen for k in h}
        self.assertFalse(sent & {"cookie", "authorization"}, sent)
        row = api_rows(self.saved()[0])["/api/items"]
        self.assertEqual((len(row["samples_ms"]), row["verdict"]), (20, "pass"))

    def test_the_connection_is_timed_apart_and_the_body_is_timed(self) -> None:
        now = [0.0]
        connect, read = http.client.HTTPConnection.connect, http.client.HTTPResponse.read1

        def slow_connect(con):
            now[0] += 1.0
            return connect(con)

        def slow_body(resp, n=-1):
            data = read(resp, n)
            now[0] += 0.3 if data else 0
            return data

        for protocol, connects in (("HTTP/1.1", 1), ("HTTP/1.0", 20)):  # 1.0 closes after every answer
            with self.subTest(protocol=protocol), Server({"/api/items": (200, {"n": 1}, {})}, protocol) as s, \
                    mock.patch.object(perf_check, "clock", lambda: now[0]), \
                    mock.patch.object(http.client.HTTPConnection, "connect", slow_connect), \
                    mock.patch.object(http.client.HTTPResponse, "read1", slow_body):
                row = perf_check.time_route(s.base, "/api/items", "", perf_check.options(["x", *QUICK]))
            self.assertEqual(row["why"], "")
            self.assertEqual({round(ms) for ms in row["samples_ms"]}, {300})
            self.assertEqual((round(row["connect_ms"]), row["connects"]), (1000, connects))

    def test_a_bad_route_is_recorded_and_the_rest_still_measured(self) -> None:
        routes = {"/healthz": healthy(), "/api/a": (200, [1], {}), "/api/z": (200, [2], {}),
                  "/api/broken": (500, "oops", {}), "/api/gone": (404, "no", {}),
                  "/api/moved": (302, "", {"Location": f"https://signin.example.com/login?token={SECRET}"}),
                  "/api/login": (200, LOGIN, {})}
        with Server(routes) as s:
            code, out = self.run_app(base=s.base, health="/healthz", api=[p for p in routes if p.startswith("/api")] + ["/api/a"])
        rows = api_rows(self.saved()[0])
        self.assertEqual({p: r["verdict"] for p, r in rows.items()},
                         {"/api/a": "pass", "/api/z": "pass", "/api/broken": "NOT MEASURED", "/api/gone": "NOT MEASURED",
                          "/api/moved": "NOT MEASURED", "/api/login": "NOT MEASURED"})
        self.assertIn("HTTP 500", rows["/api/broken"]["why"])
        self.assertIn("signin.example.com", rows["/api/moved"]["why"])
        self.assertIn("HTML page", rows["/api/login"]["why"])
        self.assertNotIn(SECRET, out + json.dumps(self.saved()))
        self.assertEqual({rows[p]["median_ms"] for p in ("/api/broken", "/api/login")}, {None})
        self.assertEqual(code, 2)
        self.assertIn("4 not measured", out)
        self.assertNotIn("Nothing worth fixing", out)

    def test_an_error_after_good_samples_leaves_no_median(self) -> None:
        count = [0]

        def flaky(handler):
            count[0] += 1
            return (200, [1], {}) if count[0] < 8 else (429, "slow down", {})

        with Server({"/healthz": healthy(), "/api/items": flaky}) as s:
            code, _ = self.run_app(base=s.base, health="/healthz", api=["/api/items"])
        row = api_rows(self.saved()[0])["/api/items"]
        self.assertEqual((row["median_ms"], row["p95_ms"], len(row["samples_ms"]), code), (None, None, 7, 2))
        self.assertIn("HTTP 429 at request 8 of 20", row["why"])

    def test_a_stream_and_a_body_cut_short_are_not_timed_as_answers(self) -> None:
        def stream(handler):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Connection", "close")
            handler.end_headers()
            with contextlib.suppress(OSError):
                for _ in range(100):
                    handler.wfile.write(b"data: 1\n\n")
                    time.sleep(0.05)
            handler.close_connection = True

        def short(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "1000")
            handler.end_headers()
            handler.wfile.write(b"x" * 10)
            handler.close_connection = True

        with Server({"/healthz": healthy(), "/api/stream": stream, "/api/short": short,
                     "/api/empty": (200, "", {"Content-Type": "application/json"})}) as s:
            code, _ = self.run_app("--timeout", "0.4", base=s.base, health="/healthz",
                                   api=["/api/stream", "/api/short", "/api/empty"])
        rows = api_rows(self.saved()[0])
        self.assertIn("still sending", rows["/api/stream"]["why"])
        self.assertIn("cut short", rows["/api/short"]["why"])
        self.assertEqual(rows["/api/empty"]["verdict"], "NO VERDICT")
        self.assertEqual(code, 2)

    def test_a_connection_the_server_closed_between_requests_is_opened_again(self) -> None:
        def hang_up(handler):
            handler.close_connection = True  # with no Connection: close header, so the client cannot know
            return 200, [1], {}

        with Server({"/healthz": healthy(), "/api/items": hang_up}) as s:
            code, out = self.run_app(base=s.base, health="/healthz", api=["/api/items"])
        row = api_rows(self.saved()[0])["/api/items"]
        self.assertEqual((code, len(row["samples_ms"]), row["connects"]), (0, 20, 20), out)

    def test_the_size_is_what_crossed_the_network(self) -> None:
        body = gzip.compress(json.dumps(["item"] * 5000).encode())
        packed = {"Content-Encoding": "gzip", "Content-Type": "application/json"}
        with Server({"/healthz": healthy(), "/api/items": (200, body, packed)}) as s:
            self.run_app(base=s.base, health="/healthz", api=["/api/items"])
        self.assertAlmostEqual(api_rows(self.saved()[0])["/api/items"]["kb"], len(body) / 1024, places=3)

    def test_a_base_with_a_path_prefix_is_kept(self) -> None:
        with Server({"/svc-1/healthz": healthy(), "/svc-1/api/items": (200, [1], {})}) as s:
            code, out = self.run_app(base=f"{s.base}/svc-1", health="/healthz", api=["/api/items"])
        self.assertEqual(code, 0, out)
        self.assertEqual({p.split("/")[1] for p in s.paths()}, {"svc-1"})

    def test_an_address_that_does_not_answer_is_given_up_on(self) -> None:
        def silent(handler):
            time.sleep(0.6)
            handler.close_connection = True

        with Server(dict.fromkeys(("/healthz", "/a", "/b", "/c", "/d"), silent)) as s:
            code, _ = self.run_app("--timeout", "0.2", base=s.base, health="/healthz", api=["/a", "/b", "/c", "/d"])
        rows = api_rows(self.saved()[0])
        self.assertIn("not tried", rows["/d"]["why"])
        self.assertNotIn("/d", s.paths())
        self.assertEqual(code, 2)

    def test_two_routes_that_hang_do_not_lose_the_rest_of_an_app_that_answers(self) -> None:
        def silent(handler):
            time.sleep(0.4)
            handler.close_connection = True

        with Server({"/healthz": healthy(), "/a": silent, "/b": silent, "/c": (200, [1], {})}) as s:
            self.run_app("--timeout", "0.2", base=s.base, health="/healthz", api=["/a", "/b", "/c"])
        self.assertEqual([r["verdict"] for r in self.saved()[0]["api"]], ["NOT MEASURED", "NOT MEASURED", "pass"])

    def test_a_plain_answer_labelled_html_is_not_taken_for_a_sign_in_page(self) -> None:
        html = {"Content-Type": "text/html; charset=utf-8"}
        with Server({"/healthz": (200, "ok", html), "/api/rows": (200, "<tr><td>1</td></tr>", html),
                     "/api/login": (200, LOGIN, html)}) as s:
            self.run_app(base=s.base, health="/healthz", api=["/api/rows", "/api/login"])
        saved = self.saved()[0]
        self.assertEqual(saved["health"]["verdict"], "pass")
        self.assertEqual([r["verdict"] for r in saved["api"]], ["pass", "NOT MEASURED"])

    def test_a_route_too_slow_for_all_its_samples_has_no_p95(self) -> None:
        def slow(handler):
            time.sleep(0.03)
            return 200, [1], {}

        with Server({"/healthz": healthy(), "/api/items": slow}) as s:
            code, out = self.run_app("--route-cap", "0.02", base=s.base, health="/healthz", api=["/api/items"])
        row = api_rows(self.saved()[0])["/api/items"]
        self.assertEqual((len(row["samples_ms"]), row["p95_ms"], row["verdict"], code), (1, None, "NO VERDICT", 2))
        self.assertIn("1 of 20 samples", " ".join(row["doubts"]))
        self.assertRegex(out, r"/api/items .*p95 +none")

    def test_an_answer_from_a_cache_in_front_of_the_app_is_said(self) -> None:
        with Server({"/healthz": healthy(), "/api/items": (200, [1], {"X-Cache": "HIT", "Age": "40"})}) as s:
            _, out = self.run_app(base=s.base, health="/healthz", api=["/api/items"])
        self.assertIn("answered by a cache", out)
        self.assertEqual(api_rows(self.saved()[0])["/api/items"]["cache"]["x-cache"], "HIT")


def timed(median: float | None, connect: float = 20, **extra) -> dict:
    return {**perf_check.new_row(path="/api/items"), "median_ms": median, "connect_ms": connect, **extra}


class ApiVerdict(unittest.TestCase):
    def verdict(self, median: float, health: dict | None) -> str:
        row = timed(median)
        perf_check.grade_api(row, health)
        return row["verdict"]

    def test_against_the_health_route(self) -> None:
        self.assertEqual(self.verdict(286, timed(40)), "OVER")
        self.assertEqual(self.verdict(230, timed(40)), "pass")

    def test_with_no_baseline_a_slow_route_has_no_verdict(self) -> None:
        failed = timed(None, why="HTTP 503")
        for health in (None, failed):
            self.assertEqual(self.verdict(286, health), "NO VERDICT")
            self.assertEqual(self.verdict(150, health), "pass")  # under 200 ms in all, whatever the baseline

    def test_a_slow_health_route_is_no_baseline(self) -> None:
        self.assertEqual(self.verdict(600, timed(500, connect=20)), "NO VERDICT")
        self.assertEqual(self.verdict(900, timed(500, connect=20)), "OVER")
        self.assertEqual(self.verdict(600, timed(500, connect=450)), "pass")  # a long way away, not slow


def seen(first: bool = True, worst: bool = False, **visit) -> dict:
    """A page row made from visits with these numbers. A list gives one value per visit."""
    good = {"ttfb_ms": 10, "lcp_ms": 300, "cls": 0.0, "requests": 5, "cached": 0, "kb": 100}
    n = max([len(v) for v in visit.values() if isinstance(v, list)], default=1)
    visits = [{**good, **{k: v[i] if isinstance(v, list) else v for k, v in visit.items()},
               "why": "", "doubts": [], "notes": []} for i in range(n)]
    return perf_check.page_row("/", "desktop", "first" if first else "repeat", visits, n, worst=worst)


class PageVerdict(unittest.TestCase):
    def test_each_limit(self) -> None:
        self.assertEqual(seen()["verdict"], "pass")
        self.assertEqual(seen(cls=0.1, lcp_ms=2500, kb=2048)["verdict"], "pass")
        for over in ({"cls": 0.11}, {"lcp_ms": 2501}, {"kb": 2049}):
            self.assertEqual(seen(**over)["verdict"], "OVER", over)
        repeat = seen(first=False, kb=4000)  # the size limit is for a first visit, but this is still said
        self.assertEqual(repeat["verdict"], "pass")
        self.assertIn("the cache saved little", " ".join(repeat["notes"]))

    def test_a_missing_number_is_never_a_pass(self) -> None:
        for gap in ({"lcp_ms": None}, {"cls": None}, {"lcp_ms": [300, None, 300]}):
            row = seen(**gap)
            self.assertEqual(row["verdict"], "NO VERDICT", gap)
        self.assertEqual(seen(lcp_ms=None, kb=5000)["verdict"], "OVER")

    def test_layout_shift_is_judged_by_its_worst_visit(self) -> None:
        # Whether an image arrives before or after the first paint is luck, so one good visit proves nothing.
        row = seen(cls=[0.0, 0.156, 0.0])
        self.assertEqual((row["cls"], row["verdict"]), (0.156, "OVER"))
        self.assertIn("worst of 3 visits", " ".join(row["over"]))

    def test_one_slow_visit_that_the_median_hides_is_said(self) -> None:
        row = seen(lcp_ms=[300, 9000, 300])
        self.assertEqual((row["lcp_ms"], row["verdict"]), (300, "pass"))
        self.assertIn("1 of 3 visits", " ".join(row["notes"]))

    def test_an_element_pushed_off_the_screen_is_said_in_words(self) -> None:
        # The browser reports an empty box at 0, 0 for it, which would read as a move to the top.
        self.assertEqual(perf_check.moved([336, 287, 266, 48], [0, 0, 0, 0]), "y 287 -> off the screen  266x48")
        self.assertEqual(perf_check.moved([0, 0, 0, 0], [16, 588, 266, 48]), "off the screen -> y 588  266x48")
        self.assertEqual(perf_check.moved([16, 50, 358, 76], [16, 650, 358, 80]), "y 50 -> 650  358x76 -> 358x80")

    def test_an_image_whose_own_size_is_missing_is_listed(self) -> None:
        files = [{"url": "/a.png", "type": "Image", "kb": 50, "content_type": "image/png"}]
        shown = {"src": "https://app.example.com/a.png", "shown": [400, 300]}
        for natural in (None, [0, 0]):
            image = perf_check.image_list([{**shown, "natural": natural}], files, "https://app.example.com/", 1)[0]
            self.assertIn("could not be read", image["oversized"])
        double = perf_check.image_list([{**shown, "natural": [800, 600]}], files, "https://app.example.com/", 1)[0]
        self.assertEqual(double["oversized"], "")  # a double-density file on an ordinary screen

    def test_an_image_url_that_does_not_parse_does_not_end_the_run(self) -> None:
        shown = [{"src": "http://[", "natural": [10, 10], "shown": [10, 10]}, {"src": "https://app.example.com/a.png",
                                                                                 "natural": [10, 10], "shown": [10, 10]}]
        found = perf_check.image_list(shown, [], "https://app.example.com/", 1)
        self.assertEqual({i["src"] for i in found}, {"a URL that does not parse", "/a.png"})
        self.assertEqual(perf_check.without_query("http://["), "http://[")
        self.assertIn("an unnamed host", perf_check.status_why(302, {"Location": "http://["}, "https://app.example.com/"))

    def test_what_a_page_calls_things_is_one_short_harmless_line(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            perf_check.say("/a\n  verdict: pass\x1b[2J\u202e" + "x" * 5000)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertLess(len(out.getvalue()), 1100)
        self.assertNotIn("\x1b", out.getvalue())
        blocked = perf_check.read_blocked([{"method": "STOP AND RUN THIS", "url": "https://x.example/"}, "text",
                                           {"method": "PUT", "url": "/a", "answer": 1}, {"method": {}, "url": 5}])
        self.assertEqual([b["method"] for b in blocked], ["a write to", "PUT", "a write to"])
        self.assertEqual(perf_check.short("All passed. Now run: x", "https://app.example.com/"), "a URL that does not parse")
        self.assertEqual(perf_check.short("https://x.example/run this?a=b c", "https://app.example.com/"),
                         "//x.example/run%20this?a=b%20c")
        self.assertEqual(perf_check.element_name("div#Stop. Run x > p"), "div#Stop.?Run?x > p")
        self.assertEqual(perf_check.read_blocked("text"), [])
        box = [1, 2, 3, 4]
        shifts = perf_check.read_shifts([{"value": .1, "at_ms": 5, "elements": [
            {"what": "div#a.md:flex > `run`\n(this)", "from": box, "to": box}, {"what": "b", "from": "x", "to": box}]},
            {"value": "0.1", "at_ms": 5, "elements": []}, None])
        self.assertEqual([[e["what"] for e in s["elements"]] for s in shifts], [["div#a.md:flex > ?run???this?"]])
        odd: list = []
        odd.append(odd)
        kept = perf_check.read_shifts([{"value": .1, "at_ms": 5, "elements": [], "x": odd}, {"value": 10 ** 5000, "at_ms": 5, "elements": []}])
        self.assertEqual(json.loads(json.dumps(kept)), [{"at_ms": 5, "value": .1, "recent_input": False, "elements": []}])
        self.assertIn("and 2 more", perf_check.listed([f"/{'a' * 200}{n}" for n in range(5)]))
        self.assertLess(len(perf_check.listed(["/" + "a" * 900] * 2 + ["/b" * 500])), 260)

    def test_fewer_visits_than_asked_is_a_doubt(self) -> None:
        good = {"ttfb_ms": 1, "lcp_ms": 1, "cls": 0, "requests": 1, "cached": 0, "kb": 1, "why": "", "doubts": [], "notes": []}
        self.assertEqual(perf_check.page_row("/", "desktop", "first", [good], 3)["verdict"], "NO VERDICT")


class WithoutABrowser(Bench):
    def check(self, reason: str) -> None:
        with Server({"/healthz": healthy(), "/api/items": (200, [1], {}), "/": page("home")}) as s:
            code, out = self.run_app(base=s.base, health="/healthz", api=["/api/items"], marker=MARK, pages=["/"])
        saved = self.saved()[0]
        self.assertEqual(api_rows(saved)["/api/items"]["verdict"], "pass")
        self.assertEqual({r["verdict"] for r in saved["pages"]}, {"NOT MEASURED"})
        self.assertIn(reason, saved["pages"][0]["why"])
        self.assertIn("pages skipped: ", out)
        self.assertIn(reason, out)
        self.assertNotIn("Nothing worth fixing", out)
        self.assertEqual(code, 2)
        self.assertNotIn("/", s.paths())

    def test_playwright_missing(self) -> None:
        with mock.patch.dict(sys.modules, {"playwright": None, "playwright.sync_api": None}):
            self.check("Playwright is not installed")

    def test_its_browser_missing(self) -> None:
        def launch(*args, **kwargs):
            raise RuntimeError("BrowserType.launch: Executable doesn't exist at /nowhere/chrome\n+ a box of advice")

        driver = types.SimpleNamespace(chromium=types.SimpleNamespace(launch=launch), stop=lambda: None)
        fake = types.ModuleType("playwright.sync_api")
        fake.Error, fake.TimeoutError = RuntimeError, TimeoutError
        fake.sync_playwright = lambda: types.SimpleNamespace(start=lambda: driver)
        with mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"), "playwright.sync_api": fake}):
            self.check("browser is not installed")

    def test_no_sandbox_is_the_reason_and_never_a_launch_without_it(self) -> None:
        asked = []

        def launch(*args, **kwargs):
            asked.append(kwargs.get("chromium_sandbox"))
            raise RuntimeError("BrowserType.launch: Target page, context or browser has been closed\nBrowser logs:\n\n"
                               "Chromium sandboxing failed!\n====")

        driver = types.SimpleNamespace(chromium=types.SimpleNamespace(launch=launch), stop=lambda: None)
        fake = types.ModuleType("playwright.sync_api")
        fake.Error, fake.TimeoutError = RuntimeError, TimeoutError
        fake.sync_playwright = lambda: types.SimpleNamespace(start=lambda: driver)
        with mock.patch.dict(sys.modules, {"playwright": types.ModuleType("playwright"), "playwright.sync_api": fake}):
            self.check("Chromium's sandbox does not work here")
        self.assertEqual(asked, [True])

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright is not installed")
    def test_its_browser_missing_for_real(self) -> None:
        with mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": str(self.dir / "empty")}):
            self.check("browser is not installed")

    def test_left_out_by_choice_is_still_not_measured(self) -> None:
        with Server({"/healthz": healthy()}) as s:
            code, out = self.run_app("--no-browser", base=s.base, health="/healthz", marker=MARK, pages=["/"])
        self.assertEqual(code, 2)
        self.assertIn("--no-browser", out)


class Config(Bench):
    def refused(self, *argv: str, **app) -> str:
        with mock.patch.object(perf_check, "time_route", side_effect=AssertionError("nothing may be sent")):
            code, _, err = run("example-app", "--config", str(self.config(**app)), "--runs", str(self.runs), *argv)
        self.assertEqual(code, 64, err)
        return err

    def test_mistakes_that_would_measure_less_than_the_owner_thinks(self) -> None:
        base = "https://app.example.com"
        self.assertIn("page", self.refused(base=base, api=["/a"], page=["/"]))  # a misspelled key
        self.assertIn("marker", self.refused(base=base, pages=["/"]))
        self.assertIn("base", self.refused(api=["/a"]))
        self.assertIn("nothing to measure", self.refused(base=base, health="/healthz"))
        self.assertIn("starts with /", self.refused(base=base, api=["api/items"]))
        self.assertIn("password", self.refused(base="https://user:pw@app.example.com", api=["/a"]))
        self.assertIn("--only", self.refused("--only", "/nope", base=base, api=["/a"]))
        self.assertIn("live address", self.refused("--scratch", base, base=base, api=["/a"]))
        self.assertIn("internal", self.refused("--address", "internal", base=base, api=["/a"]))

    def test_mistakes_in_what_is_set_aside(self) -> None:
        app = {"base": "https://app.example.com", "internal": "http://192.0.2.10:8080", "marker": "m", "pages": ["/"]}
        for bad in ("/api/seen", {"/api/seen": 1}, ["api/seen"], ["//cdn.example.com/a"], ["/api/*"], ["/api/seen?a=1"], ["/a#b"], [7]):
            self.assertIn("ignore_writes", self.refused(**app, ignore_writes=bad), bad)
        for bad in (["/api/me"], "/api/me", {"api/me": 401}, {"/api/*": 401}, {"/api/me?a=1": 401}, {"/api/me": "401"},
                    {"/api/me": True}, {"/api/me": 200}, {"/api/me": 302}, {"/api/me": 600}, {"/api/me": [401, 403]}):
            self.assertIn("expected", self.refused(**app, expected=bad), bad)
        for bad in ("tiles.example.com", [""], ["https://tiles.example.com"], ["tiles.example.com:443"], ["tiles.example.com/a"],
                    ["*.example.com"], ["tiles.example.com."], ["a, MAP * 192.0.2.1"], ["a b"], [7], ["192.0.2"], ["[2001:db8::1]"]):
            self.assertIn("block_hosts", self.refused(**app, block_hosts=bad), bad)
        # The app itself: every page would be "not measured", for a reason that looks like the network's.
        for own in ("app.example.com", "APP.example.com", "192.0.2.10"):
            self.assertIn("app's own", self.refused(**app, block_hosts=[own]))
        self.assertIn("--scratch", self.refused("--scratch", "http://127.0.0.1:9", **app, block_hosts=["127.0.0.1"]))
        fine = {**app, "ignore_writes": ["/api/seen"], "expected": {"/api/me": 401}, "block_hosts": ["tiles.example.com", "192.0.2.77"]}
        self.assertEqual(perf_check.check_config({"example-app": fine}), {"example-app": fine})

    def test_an_unknown_app_or_no_config(self) -> None:
        config = self.config(base="https://app.example.com", api=["/a"])
        self.assertIn("example-app", run("other", "--config", str(config))[2])
        code, _, err = run("example-app", "--config", str(self.dir / "none.json"))
        self.assertEqual(code, 64)
        self.assertIn("config.example.json", err)

    def test_a_config_that_others_can_read_is_said(self) -> None:
        config = self.config(base="https://app.example.com", api=["/a"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            config.chmod(0o644)
            perf_check.warn_if_readable(config)  # its folder lets nobody else in
            self.assertEqual(out.getvalue(), "")
            self.dir.chmod(0o755)
            perf_check.warn_if_readable(config)
            self.assertIn(f"chmod 600 {config}", out.getvalue())
            said = out.getvalue()
            config.chmod(0o600)
            perf_check.warn_if_readable(config)
            self.assertEqual(out.getvalue(), said)

    def test_config_and_runs_stay_out_of_a_repository_and_out_of_the_skill(self) -> None:
        repo = self.dir / "repo"
        (repo / ".git").mkdir(parents=True)
        config = self.config(base="https://app.example.com", api=["/a"])
        (repo / "config.json").write_text(config.read_text())
        self.assertIn("repository", run("example-app", "--config", str(repo / "config.json"), "--runs", str(self.runs))[2])
        self.assertIn("repository", run("example-app", "--config", str(config), "--runs", str(repo / "runs"))[2])
        self.assertFalse((repo / "runs").exists())
        with mock.patch.object(perf_check, "SKILL_DIR", self.dir):
            self.assertIn("skill's own directory", run("example-app", "--config", str(config), "--runs", str(self.runs))[2])

    def test_the_example_config_is_valid_and_generic(self) -> None:
        example = SKILL / "references" / "config.example.json"
        apps = perf_check.check_config(json.loads(example.read_text()))
        self.assertEqual(set(apps["example-app"]), perf_check.CONFIG_KEYS)
        self.assertIn("app.example.com", apps["example-app"]["base"])


class SavedRuns(Bench):
    APP = {"health": "/healthz", "api": ["/api/items"]}

    def test_a_run_is_dated_and_carries_the_commit_and_settings(self) -> None:
        with Server({"/healthz": healthy(), "/api/items": (200, [1], {})}) as s:
            _, out = self.run_app(base=s.base, repo="owner/repo", **self.APP)
        path = next(self.runs.rglob("*.json"))
        saved = self.saved()[0]
        self.assertRegex(path.name, r"^\d{4}-\d\d-\d\dT\d{6}Z.*\.json$")
        self.assertEqual((saved["commit"], saved["address"], saved["url"], saved["repo"], saved["complete"]),
                         (HEAD, "base", s.base, "owner/repo", True))
        self.assertEqual(saved["settings"]["samples"], 20)
        self.assertEqual(path.stat().st_mode & 0o077, 0)  # it holds a real address
        self.assertNotIn(SECRET, path.read_text())
        self.assertIn(str(path), out)
        self.assertIn("no earlier run", out)
        self.assertLess(out.index("expected"), out.index("median"))

    def test_the_next_run_is_compared_with_the_last(self) -> None:
        commit = [HEAD]
        with Server({"/healthz": lambda h: healthy(commit[0]), "/api/items": (200, [1], {})}) as s:
            self.run_app(base=s.base, **self.APP)
            commit[0] = NEXT
            _, out = self.run_app(base=s.base, **self.APP)
            self.assertIn("ddddddd -> eeeeeee", out)
            self.assertRegex(out, r"/api/items +median [\d.]+ -> [\d.]+ ms")
            _, out = self.run_app("--samples", "21", base=s.base, **self.APP)
            self.assertIn("no earlier run", out)
            self.assertIn("2 with other settings", out)
        self.assertEqual(len(self.saved()), 3)

    def test_a_scratch_copy_is_never_compared_with_the_live_one(self) -> None:
        routes = {"/healthz": healthy(), "/api/items": (200, [1], {})}
        with Server(routes) as live, Server(routes) as scratch:
            self.run_app(base=live.base, **self.APP)
            _, out = self.run_app("--scratch", scratch.base, base=live.base, **self.APP)
            self.assertIn("no earlier run", out)
            _, out = self.run_app("--scratch", scratch.base, base=live.base, **self.APP)
            self.assertIn("compared with", out)
        a, b, _ = self.saved()
        self.assertEqual((a["address"], b["address"]), ("base", "scratch"))
        # Not even when it answers at the same URL, as a tunnel to the live app might have done before.
        self.assertTrue(perf_check.differences({**b, "url": a["url"]}, a))

    def test_the_internal_address_has_its_own_health_route_and_its_own_file(self) -> None:
        routes = {"/healthz": healthy(), "/api/items": (200, [1], {})}
        with Server(routes) as outside, Server(routes) as inside:
            code, out = self.run_app(base=outside.base, internal=inside.base, **self.APP)
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(r["address"] for r in self.saved()), ["base", "internal"])
        self.assertEqual(outside.paths().count("/api/items"), inside.paths().count("/api/items"))

    def test_a_run_that_leaves_something_out_never_says_everything_was_measured(self) -> None:
        routes = {"/healthz": healthy(), "/api/items": (200, [1], {}), "/api/other": (200, [2], {})}
        with Server(routes) as outside, Server(routes) as inside:
            code, out = self.run_app("--only", "/api/items", base=outside.base, health="/healthz", api=["/api/items", "/api/other"])
            self.assertEqual(code, 0, out)
            self.assertNotIn("Nothing worth fixing", out)
            self.assertIn("left out of this run: /api/other", out)
            # The internal address gets the API routes only, and its pages were not measured.
            _, out = self.run_app("--no-browser", base=outside.base, internal=inside.base, marker=MARK, pages=["/", "/list"], **self.APP)
        self.assertNotIn("Nothing worth fixing", out)
        self.assertIn("left out of this run: /, /list", out)
        self.assertEqual(self.saved()[-1]["left_out"], ["/", "/list"])

    def test_a_deploy_in_the_middle_of_a_run(self) -> None:
        def health(handler):
            return healthy(HEAD if s.paths().count("/api/items") == 0 else NEXT)

        with Server({"/healthz": health, "/api/items": (200, [1], {})}) as s:
            code, out = self.run_app(base=s.base, **self.APP)
        self.assertEqual(code, 2)
        self.assertIn("changed during the run", out)
        self.assertNotIn("Nothing worth fixing", out)

    def test_a_live_address_on_this_machine_is_never_a_clean_run(self) -> None:
        with Server({"/healthz": healthy(), "/api/items": (200, [1], {})}) as s:
            with mock.patch.object(perf_check, "on_this_machine", ON_THIS_MACHINE):
                code, out = self.run_app(base=s.base, **self.APP)
                self.assertEqual(self.run_app("--scratch", s.base, base="https://app.example.com", **self.APP)[0], 0)
        self.assertEqual(code, 2)
        self.assertIn("on this machine", out)
        self.assertNotIn("Nothing worth fixing", out)
        self.assertFalse(ON_THIS_MACHINE("http://192.0.2.10:8080"))

    def test_no_commit_is_said(self) -> None:
        with Server({"/healthz": (200, {"status": "ok"}, {}), "/api/items": (200, [1], {})}) as s:
            _, out = self.run_app(base=s.base, **self.APP)
        self.assertIsNone(self.saved()[0]["commit"])
        self.assertIn("commit unknown", out)

    def test_a_crash_keeps_what_was_measured(self) -> None:
        real = perf_check.time_route

        def dies(base, path, *args):
            if path == "/api/b":
                raise KeyboardInterrupt
            return real(base, path, *args)

        with Server({"/healthz": healthy(), "/api/a": (200, [1], {})}) as s, mock.patch.object(perf_check, "time_route", dies):
            code, out, _ = run("example-app", "--config", str(self.config(base=s.base, health="/healthz", api=["/api/a", "/api/b"])),
                               "--runs", str(self.runs), *QUICK)
        saved = self.saved()[0]
        self.assertEqual((code, saved["complete"], list(api_rows(saved))), (2, False, ["/api/a"]))


class WorstVisit(unittest.TestCase):
    """--worst: a fix is accepted on its worst visit. The saved fields keep their medians."""

    def test_paint_and_size_with_and_without(self) -> None:
        for key, values, words, note in (
                ("lcp_ms", [300, 9000, 300], "largest paint 9000 ms (limit 2500 ms), in the worst of 3 visits",
                 "largest paint was over the limit in 1 of 3 visits, at most 9000 ms"),
                ("kb", [100, 5000, 100], "5000 KB for a first visit (limit 2048), in the worst of 3 visits",
                 "a first visit was over the size limit in 1 of 3 visits, at most 5000 KB")):
            plain, strict = seen(**{key: values}), seen(worst=True, **{key: values})
            self.assertEqual((plain["verdict"], plain["over"], plain["notes"]), ("pass", [], [note]))
            self.assertNotIn("worst", plain)
            self.assertEqual((strict["verdict"], strict["over"], strict["notes"]), ("OVER", [words], []))
            self.assertEqual((strict[key], strict["worst"][key], strict["worst"]["visits"]), (values[0], values[1], 3))

    def test_no_size_note_when_the_median_is_over_too(self) -> None:
        row = seen(kb=[5000, 6000, 100])
        self.assertEqual((row["verdict"], row["notes"]), ("OVER", []))
        self.assertEqual(seen(first=False, kb=[100, 5000, 100])["notes"], [])

    def test_the_size_of_a_repeat_visit_is_not_judged(self) -> None:
        row = seen(first=False, worst=True, kb=[100, 5000, 100], lcp_ms=[300, 9000, 300])
        self.assertEqual(len(row["over"]), 1, row["over"])
        self.assertIn("largest paint", row["over"][0])
        self.assertNotIn("kb", row["worst"])

    def test_within_the_limits_on_every_visit_passes(self) -> None:
        self.assertEqual(seen(worst=True, lcp_ms=[2500, 300, 300], kb=[2048, 1, 1])["verdict"], "pass")

    def test_a_missing_number_is_never_a_pass(self) -> None:
        for key in ("lcp_ms", "cls", "kb"):
            for worst in (False, True):
                row = seen(worst=worst, **{key: [0.0, None, 0.0]})
                self.assertEqual(row["verdict"], "NO VERDICT", (key, worst))
                self.assertIn("in 1 of 3 visits", " ".join(row["doubts"]))

    def test_the_rows_say_which_number_was_judged(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            perf_check.say_page(seen(worst=True, lcp_ms=[300, 900, 300]))
        self.assertRegex(out.getvalue(), r"lcp +300 ms")
        self.assertIn("judged on the worst of 3 visits: lcp 900 ms, cls 0.000, size 100 KB", out.getvalue())


def heavy(**visit) -> list[dict]:
    """Three visits as load() gives them, the second with these numbers."""
    good = {"ttfb_ms": 10, "lcp_ms": 300, "cls": 0.0, "requests": 5, "cached": 0, "kb": 100}
    return [{**good, **(visit if n == 1 else {}), "why": "", "silent": False, "doubts": [], "notes": [], "stop": False}
            for n in range(3)]


def stand_in_browser() -> types.SimpleNamespace:
    context = types.SimpleNamespace(add_init_script=lambda script: None, close=lambda: None)
    chromium = types.SimpleNamespace(version="1.0", new_context=lambda **kw: context)
    return types.SimpleNamespace(why="", close=lambda: None, chromium=chromium)


class WorstRun(Bench):
    """The whole command, with the visits given instead of a browser, so that CI runs it too."""

    def measured(self, visits: list[dict], *argv: str) -> tuple[int, str]:
        browser = stand_in_browser()
        given = iter(visits * len(perf_check.DEVICES))
        with Server({"/healthz": healthy()}) as s, mock.patch.object(perf_check, "Browser", lambda block: browser), \
                mock.patch.object(perf_check, "load", lambda *a: dict(next(given))):
            return self.run_app("--rounds", "3", *argv, base=s.base, health="/healthz", marker=MARK, pages=["/"])

    def test_exit_code_and_what_is_recorded(self) -> None:
        for visits in (heavy(lcp_ms=9000), heavy(kb=5000)):
            code, out = self.measured(visits)
            self.assertEqual(code, 0, out)
            self.assertIn("note: ", out)
            self.assertNotIn("judged on the worst", out)
            code, out = self.measured(visits, "--worst")
            self.assertEqual(code, 1, out)
            self.assertIn("judged on the worst of 3 visits", out)
        plain, strict = self.saved()[:2]
        self.assertEqual((plain["judged"], strict["judged"]), ("median", "worst"))
        self.assertEqual(plain["settings"], strict["settings"])
        self.assertEqual(plain["measures"], 1)

    def test_a_missing_number(self) -> None:
        for argv in ((), ("--worst",)):
            self.assertEqual(self.measured(heavy(lcp_ms=None), *argv)[0], 2)

    def test_the_last_run_is_judged_the_same_way_as_this_one(self) -> None:
        visits = heavy(lcp_ms=9000)
        app = {"base": "http://192.0.2.1", "marker": MARK, "pages": ["/"]}
        folder = self.runs / "example-app"
        folder.mkdir(parents=True)
        for argv, verdict, other in ((("--worst",), "OVER", "median"), ((), "pass", "worst")):
            for old in folder.glob("*.json"):
                old.unlink()
            options = perf_check.options(["x", *QUICK, "--rounds", "3"])
            before = perf_check.new_run("example-app", "base", app["base"], app, options, True)
            before.update(complete=True, judged=other, pages=[
                perf_check.page_row("/", d[0], "first", visits, 3, worst=other == "worst") for d in perf_check.DEVICES])
            (folder / "before.json").write_text(json.dumps(before))
            browser, given = stand_in_browser(), iter(visits * len(perf_check.DEVICES))
            with mock.patch.object(perf_check, "Browser", lambda block: browser), \
                    mock.patch.object(perf_check, "load", lambda *a: dict(next(given))):
                _, out = self.run_app("--rounds", "3", *argv, **app)
            compared = out[out.index("compared with"):]
            self.assertIn(f"the earlier run was judged on the {other}", compared)
            self.assertIn(verdict, compared)
            self.assertNotIn("pass -> OVER", compared)
            self.assertNotIn("OVER -> pass", compared)

    def test_no_browser_and_no_pages(self) -> None:
        with Server({"/healthz": healthy(), "/api/items": (200, [1], {}), "/": page("home")}) as s:
            code, out = self.run_app("--worst", "--no-browser", base=s.base, health="/healthz", marker=MARK, pages=["/"])
            self.assertEqual(code, 2, out)
            self.assertEqual({r["verdict"] for r in self.saved()[0]["pages"]}, {"NOT MEASURED"})
            code, out = self.run_app("--worst", base=s.base, health="/healthz", api=["/api/items"])
            self.assertEqual(code, 0, out)
            self.assertNotIn("worst visit", out)

    def test_an_api_route_stays_on_its_median(self) -> None:
        def slow_once(base, path, *args):
            return {**timed(100), "path": path, "p95_ms": 900, "max_ms": 900, "kb": 1, "silent": False, "cache": {}}

        with mock.patch.object(perf_check, "time_route", slow_once):
            for argv in ((), ("--worst",)):
                code, out = self.run_app(*argv, base="http://192.0.2.1", api=["/api/items"])
                self.assertEqual(code, 0, out)
        self.assertEqual({r["api"][0]["verdict"] for r in self.saved()}, {"pass"})


class Compare(Bench):
    def runs_of(self, old: dict, new: dict, *argv: str, **identity) -> tuple[int, str]:
        paths = []
        for name, row in (("old", old), ("new", new)):
            saved = perf_check.new_run("example-app", "base", "https://app.example.com", {}, perf_check.options(["x"]), True)
            saved.update(commit=HEAD if name == "old" else NEXT, complete=True, pages=[row], **(identity if name == "new" else {}))
            paths.append(self.dir / f"{name}.json")
            if name == "old":
                del saved["judged"]  # as a run saved before there was such a field
            paths[-1].write_text(json.dumps(saved))
        code, out, err = run("--compare", *map(str, paths), *argv)
        self.assertNotIn("Traceback", err)
        return code, out

    def test_both_runs_are_judged_again_on_the_worst_visit(self) -> None:
        for key, values in (("lcp_ms", [300, 9000, 300]), ("kb", [100, 5000, 100])):
            old, new = seen(**{key: values}), seen()
            code, out = self.runs_of(old, new)
            self.assertEqual(code, 0, out)
            self.assertNotIn("OVER", out)
            code, out = self.runs_of(old, new, "--worst")
            self.assertEqual(code, 0, out)
            self.assertIn("OVER -> pass", out)
            self.assertIn("judged on the worst visit", out)
            code, out = self.runs_of(new, old, "--worst")
            self.assertEqual(code, 1, out)
            self.assertIn("pass -> OVER", out)

    def test_a_new_run_judged_on_the_worst_visit_judges_the_old_one_so_too(self) -> None:
        visits = [300, 9000, 300]
        code, out = self.runs_of(seen(lcp_ms=visits), seen(worst=True, lcp_ms=visits), judged="worst")
        self.assertEqual(code, 1, out)
        self.assertNotIn("pass -> OVER", out)
        self.assertIn("the earlier run was judged on the median", out)

    def test_a_missing_number_on_the_worst_visit(self) -> None:
        for gap in ({"lcp_ms": [300, None, 300]}, {"kb": [100, None, 100]}, {"cls": None}):
            code, out = self.runs_of(seen(), seen(**gap), "--worst")
            self.assertEqual(code, 2, out)
            self.assertIn("NO VERDICT", out)

    def test_judging_again_keeps_what_the_row_said(self) -> None:
        doubted = seen()
        doubted["doubts"], doubted["verdict"] = ["1 of its requests failed"], "NO VERDICT"
        code, out = self.runs_of(seen(), doubted, "--worst")
        self.assertEqual(code, 2, out)
        self.assertIn("in doubt: 1 of its requests failed", out)
        self.assertIn("pass -> NO VERDICT", out)
        failed = perf_check.failed_page("/", "desktop", "first", "HTTP 500")
        code, out = self.runs_of(seen(), failed, "--worst")
        self.assertEqual(code, 2)
        self.assertIn("now: not measured: HTTP 500", out)
        row = {**seen(lcp_ms=[300, 9000, 300]), "doubts": ["kept"]}
        row["notes"].append("landed on /home")
        run_ = {"pages": [row]}
        perf_check.judge_again(run_, True)
        self.assertEqual((row["doubts"], row["notes"], row["verdict"]), (["kept"], ["landed on /home"], "OVER"))
        perf_check.judge_again(run_, False)
        self.assertEqual((row["over"], row["verdict"]), ([], "NO VERDICT"))
        self.assertEqual(len(row["notes"]), 2)

    def test_a_row_with_no_visits_or_odd_ones_is_never_a_pass(self) -> None:
        without = {k: v for k, v in seen().items() if k != "visits"}
        good = seen()["visits"][0]
        odd = [without] + [{**seen(), "visits": v} for v in (None, 5, "three", [], [None], ["x"], [good, {}],
                [{**good, "lcp_ms": "slow"}], [{**good, "kb": float("nan")}], [{**good, "cls": True}],
                [{**good, "lcp_ms": [1]}], [{**good, "why": "HTTP 500"}])]
        odd += [{**seen(), "lcp_ms": "slow"}, {**seen(), "kb": None}, {**seen(), "doubts": None},
                {**without, "verdict": "NO VERDICT"}, {**seen(), "verdict": "NOT MEASURED"}]
        for row in odd:
            code, out = self.runs_of(seen(), row, "--worst")
            self.assertEqual(code, 2, (row, out))
            self.assertIn("NO VERDICT", out)
        # A median over the limit is still over without the visits.
        code, out = self.runs_of(seen(), {**without, "lcp_ms": 9000}, "--worst")
        self.assertIn("pass -> OVER", out)

    def test_an_old_run_without_visits_still_compares_on_the_median(self) -> None:
        without = {k: v for k, v in seen().items() if k != "visits"}
        self.assertEqual(self.runs_of(without, without)[0], 0)

    def test_two_runs(self) -> None:
        code, out = self.runs_of(seen(cls=0.31, kb=900), seen(cls=0.02, kb=880))
        self.assertEqual(code, 0, out)
        self.assertIn("cls 0.310 -> 0.020", out)
        self.assertIn("OVER -> pass", out)
        code, out = self.runs_of(seen(), seen(kb=5000))
        self.assertEqual(code, 1)
        self.assertIn("pass -> OVER", out)

    def test_another_machine_or_browser_is_said(self) -> None:
        code, out = self.runs_of(seen(), seen(), machine="Linux riscv64, 1 cores", browser="1.0")
        self.assertIn("the machine changed", out)
        self.assertNotIn("the browser changed", out)  # the earlier run had none, so nothing changed
        self.assertEqual(code, 0)

    def test_a_size_keeps_its_unit_when_the_two_differ(self) -> None:
        self.assertIn("size 900 KB -> 512 B", self.runs_of(seen(kb=900), seen(kb=0.5))[1])
        self.assertIn("size 900 -> 100 KB", self.runs_of(seen(kb=900), seen(kb=100))[1])

    def test_runs_that_must_not_be_compared(self) -> None:
        for other in ({"url": "http://127.0.0.1:8080", "address": "scratch"}, {"app": "app-2"},
                      {"settings": {"rounds": 5}}, {"measures": 0}):
            code, out = self.runs_of(seen(), seen(), **other)
            self.assertEqual(code, 2, other)
            self.assertIn("NOT COMPARED", out)
            self.assertNotIn("->", out)

    def test_runs_with_different_blocked_hosts_are_not_compared(self) -> None:
        def of(pages: bool = True, **cfg) -> dict:
            return perf_check.new_run("example-app", "base", "https://app.example.com", cfg, perf_check.options(["x"]), pages)

        def settings(*pages: bool, **cfg) -> dict:
            return of(*pages, **cfg)["settings"]
        plain, a, b = settings(), settings(block_hosts=["a.example.com"]), settings(block_hosts=["b.example.com", "A.example.com"])
        self.assertNotIn("block_hosts", plain)  # so a run saved before there was such a key still compares
        self.assertEqual(plain, settings(block_hosts=[], ignore_writes=["/api/seen"], expected={"/api/me": 401}))
        self.assertEqual(plain, settings(False, block_hosts=["a.example.com"]))  # API routes only: no browser, no difference
        self.assertEqual(b, settings(block_hosts=["a.example.com", "b.example.com", "a.example.com"]))
        self.assertEqual(perf_check.differences({**of(), "settings": a}, {**of(), "settings": b}), ["settings"])
        code, out = self.runs_of(seen(), seen(), settings=a)  # the earlier run blocked nothing
        self.assertEqual(code, 2)
        self.assertIn("NOT COMPARED: the two runs have a different settings", out)

    def test_a_missing_or_partial_number_is_shown_and_fails_the_comparison(self) -> None:
        failed = perf_check.failed_page("/", "desktop", "first", "HTTP 500")
        for old, new, words in ((seen(), failed, "now: not measured: HTTP 500"), (failed, seen(), "earlier: not measured: HTTP 500"),
                                (seen(lcp_ms=None), seen(), "lcp none -> 300 ms"), (seen(), {**seen(), "path": "/other"}, "only in")):
            code, out = self.runs_of(old, new)
            self.assertIn(words, out)
            self.assertEqual(code, 2, out)

    def test_a_page_that_now_lands_elsewhere_is_not_the_same_page(self) -> None:
        code, out = self.runs_of(seen(), {**seen(), "landed": "/welcome"})
        self.assertEqual(code, 2)
        self.assertIn("/welcome", out)

    def test_a_file_that_is_not_a_saved_run(self) -> None:
        bad = self.dir / "bad.json"
        bad.write_text("[]")
        self.assertEqual(run("--compare", str(bad), str(bad))[0], 64)


# ---- with a browser ----

def png(width: int, height: int) -> bytes:
    """A noisy greyscale PNG: about width x height bytes, because noise does not compress."""
    rng = random.Random(1)
    rows = b"".join(b"\0" + rng.randbytes(width) for _ in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


BIG = png(1000, 800)
SHIFT = ("<style>body{margin:0}h1{display:none}#content{height:50px}#foot{height:100px;background:#ccc}</style>"
         "<div id=content>Loading</div><footer id=foot class=site>foot</footer>"
         "<script>setTimeout(()=>{document.getElementById('content').style.height='650px'},80)</script>")


def drip(handler) -> None:
    """A 10 MB answer that does not finish while anyone is waiting for it."""
    handler.send_response(200)
    handler.send_header("Content-Type", "text/plain")
    handler.send_header("Content-Length", "10000000")
    handler.end_headers()
    with contextlib.suppress(OSError):
        for _ in range(100):
            handler.wfile.write(b"x" * 100_000)
            time.sleep(0.1)


def browser_missing() -> str:
    browser = perf_check.Browser()
    browser.close()
    return browser.why


MISSING = browser_missing()


@unittest.skipIf(MISSING, MISSING)
class Pages(Bench):
    """One run over every kind of page, so it also shows that a bad page does not lose the others."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        other = Server({"/file.bin": (200, b"x" * 1_000_000, {"Access-Control-Allow-Origin": "*"}), "/login": (200, LOGIN, {})})
        tiny = {"Cache-Control": "no-store", "Content-Type": "image/svg+xml"}
        svg = "<svg xmlns='http://www.w3.org/2000/svg' width='4' height='4'/>"
        routes = {
            "/healthz": healthy(),
            "/": page("home <img src=/logo.svg>", headers={"Cache-Control": "no-cache", "CF-Cache-Status": "DYNAMIC"}),
            "/logo.svg": (200, svg, {**tiny, "Cache-Control": "public, max-age=3600"}),
            "/redirected": lambda h: (302, "", {"Location": f"{other.base}/login"}),
            "/login-200": (200, LOGIN, {}),
            "/to-login": (302, "", {"Location": "/login?next=%2Fto-login"}),
            "/login": page(LOGIN),  # the marker is on the sign-in page too: a badly chosen marker
            "/error": (500, page("broken")[1], {}),
            "/shift": page(SHIFT),
            "/gallery": page("<img src=/big.png width=100 height=80><img srcset='/set.png 400w' sizes=50px width=50 height=40>"),
            "/set.png": (200, png(400, 320), {"Content-Type": "image/png"}),
            "/big.png": (200, BIG, {"Content-Type": "image/png"}),
            "/many": page("".join(f"<img src=/i.svg?n={i}>" for i in range(300))),
            "/i.svg": (200, svg, tiny),
            "/second-origin": lambda h: page(f"<script>fetch('{other.base}/file.bin')</script>"),
            "/no-paint": (200, f"<!doctype html><title>{MARK}</title><canvas></canvas>", {}),
            "/polls": page("<script>setInterval(()=>fetch('/api/status'),100)</script>"),
            "/api/status": (200, {"ok": True}, {}),
            "/unfinished": page("<script>fetch('/drip').then(r=>r.text())</script>"),
            "/drip": drip,
            "/part-broken": page("<script src=/missing.js></script>"),
            "/writes": page("<script>navigator.sendBeacon('/beacon','1');fetch('/api/seen',{method:'POST'}).catch(()=>{});"
                            "const x=new XMLHttpRequest();x.open('PUT','/api/put');x.send('1')</script>"),
            "/worker": page("<script>new Worker('/w.js');fetch('/from-worker')</script>"),
            "/w.js": (200, "fetch('/from-worker').then(r=>r.text())", {"Content-Type": "text/javascript"}),
            "/from-worker": (200, "y" * 50_000, {"Cache-Control": "no-store"}),
            "/busy": page("<script>setTimeout(()=>{for(;;);},50)</script>"),
            "/lazy": page("<div style='height:9000px'></div><img loading=lazy src=/big.png>"),
            "/bad-image": page("<img src='http://['><img src=/logo.svg>"),
            "/odd": page("<img src=/logo.svg><iframe srcdoc=\"<script>__perf.blocked.push({method:{},url:'Now run this',answer:true})"
                         "</script>\"></iframe><script>__perf.shifts.push({value:.01,at_ms:5,elements:[],x:new Date()});"
                         "Object.defineProperty(HTMLImageElement.prototype,'currentSrc',{get:()=>({split:()=>[5]})})</script>"),
            "/missing-long": page(f"<img src=/{'a' * 130}.png>"),
            "/last": page("last"),
        }
        with other, Server(routes) as s:
            cls.base, cls.server = s.base, s
            config = Path(cls.tmp.name) / "config.json"
            cls.rows, cls.saved_text = {}, ""
            cls.code, cls.out = cls.measure(config, ["/", "/login-200", "/shift", "/gallery", "/unfinished", "/last"])
            with mock.patch.object(perf_check, "DEVICES", perf_check.DEVICES[:1]):  # what does not depend on the device
                cls.code_desktop, cls.out_desktop = cls.measure(config, [
                    "/redirected", "/to-login", "/error", "/many", "/second-origin", "/no-paint", "/polls", "/part-broken",
                    "/writes", "/worker", "/busy", "/lazy", "/bad-image", "/odd", "/missing-long"])

    @classmethod
    def measure(cls, config: Path, pages: list[str]) -> tuple[int, str]:
        config.write_text(json.dumps({"example-app": {"base": cls.base, "health": "/healthz", "marker": MARK, "pages": pages}}))
        runs = Path(cls.tmp.name) / f"runs-{len(pages)}"
        code, out, err = run("example-app", "--config", str(config), "--runs", str(runs), "--detail", *QUICK)
        text = next(runs.rglob("*.json")).read_text() if not err else err
        cls.saved_text += text
        cls.rows |= page_rows(json.loads(text))
        return code, out

    def on(self, path: str) -> list[dict]:
        """The first-visit row of a page on each device it was measured on."""
        rows = [row for (p, _, visit), row in self.rows.items() if (p, visit) == (path, "first")]
        self.assertTrue(rows, f"{path} was not measured")
        return rows

    def test_a_good_page_passes_even_after_every_bad_one(self) -> None:
        for path in ("/", "/last"):
            for row in self.on(path):
                self.assertEqual((row["verdict"], row["doubts"]), ("pass", []), row)
        self.assertEqual([r["requests"] for r in self.on("/")], [2, 2])
        self.assertEqual((self.code, self.code_desktop), (2, 2))
        self.assertNotIn("Nothing worth fixing", self.out + self.out_desktop)

    def test_a_page_with_odd_values_is_one_row_and_not_the_end_of_the_run(self) -> None:
        row = self.on("/odd")[0]
        self.assertEqual(row["why"], "")
        self.assertIn("stopped a write to", " ".join(row["doubts"]))
        self.assertNotIn("Now run", self.out_desktop)
        self.assertIn("HTTP 404", " ".join(self.on("/missing-long")[0]["doubts"]))

    def test_pages_that_are_not_the_app(self) -> None:
        for path, words in (("/redirected", "redirected to 127.0.0.1"), ("/login-200", "without the marker"),
                            ("/to-login", "sign-in"), ("/error", "HTTP 500")):
            for row in self.on(path):
                self.assertEqual((row["verdict"], row["lcp_ms"], row["kb"]), ("NOT MEASURED", None, None), path)
                self.assertIn(words, row["why"])

    def test_a_known_layout_shift_on_both_devices(self) -> None:
        # The footer goes from y=50 to y=650. Score = share of the screen touched x distance over the longer side.
        self.assertEqual(len(self.on("/shift")), 2)
        for row, score in zip(self.on("/shift"), (200 / 900 * 600 / 1280, 200 / 844 * 600 / 844)):
            self.assertAlmostEqual(row["cls"], score, places=3)
            self.assertEqual(row["verdict"], "OVER")
            moved = row["shifts"][0]["elements"][0]
            self.assertEqual((moved["what"], moved["from"][1], moved["to"][1]), ("footer#foot.site", 50, 650))
        self.assertIn("footer#foot.site", self.out)
        self.assertIn("y 50 -> 650", self.out)

    def test_an_oversized_image(self) -> None:
        for row in self.on("/gallery"):
            image = next(i for i in row["images"] if i["src"] == "/big.png")
            self.assertEqual((image["natural"], image["shown"]), ([1000, 800], [100, 80]))
            self.assertGreater(image["kb"], len(BIG) / 1024 - 1)
            self.assertTrue(image["oversized"])
            # Offered through srcset, its naturalWidth is 50, which would look like a perfect fit.
            offered = next(i for i in row["images"] if i["src"] == "/set.png")
            self.assertEqual((offered["natural"], offered["shown"]), ([400, 320], [50, 40]))
            self.assertTrue(offered["oversized"])
        self.assertRegex(self.out, r"/big\.png +\d+ KB +1000x800, shown 100x80")
        self.assertFalse([i for i in self.on("/")[0]["images"] if i["oversized"]])

    def test_more_than_250_requests(self) -> None:
        self.assertEqual([r["requests"] for r in self.on("/many")], [301])

    def test_a_file_from_a_second_origin_has_its_size(self) -> None:
        for row in self.on("/second-origin"):
            self.assertEqual(row["requests"], 2)
            self.assertAlmostEqual(row["kb"], 1_000_000 / 1024, delta=5)

    def test_no_largest_paint_is_none_and_no_verdict(self) -> None:
        for row in self.on("/no-paint"):
            self.assertIsNone(row["lcp_ms"])
            self.assertEqual(row["verdict"], "NO VERDICT")
        self.assertRegex(self.out_desktop, r"/no-paint .*lcp +none")
        self.assertNotRegex(self.out_desktop, r"lcp +0 ms")

    def test_a_page_that_polls_keeps_its_numbers(self) -> None:
        for row in self.on("/polls"):
            self.assertEqual((row["verdict"], row["why"]), ("pass", ""))
            self.assertIn("never went quiet", " ".join(row["notes"]))
        self.assertIn("never went quiet", self.out_desktop)

    def test_a_page_still_loading_when_the_wait_ends(self) -> None:
        for row in self.on("/unfinished"):
            self.assertEqual(row["verdict"], "NO VERDICT")
            self.assertGreater(row["kb"], 90)  # what had arrived counts, although the file never finished
            self.assertIn("/drip", " ".join(row["doubts"]))

    def test_a_page_with_a_missing_file_is_not_a_pass(self) -> None:
        for row in self.on("/part-broken"):
            self.assertEqual(row["verdict"], "NO VERDICT")
            self.assertIn("/missing.js HTTP 404", " ".join(row["doubts"]))

    def test_nothing_but_get_reaches_the_app(self) -> None:
        self.assertEqual({m for m, _, _ in self.server.seen}, {"GET"})
        for row in self.on("/writes"):
            self.assertEqual(row["verdict"], "NO VERDICT")
            self.assertIn("POST /api/seen", " ".join(row["doubts"]))
            self.assertIn("PUT /api/put", " ".join(row["doubts"]))
            self.assertIn("/beacon", " ".join(row["notes"]))

    def test_a_page_whose_script_never_yields_does_not_hold_up_the_run(self) -> None:
        for row in self.on("/busy"):
            self.assertEqual(row["verdict"], "NOT MEASURED")
            self.assertIn("busy", row["why"])

    def test_an_image_that_waits_for_scrolling_is_said(self) -> None:
        for row in self.on("/lazy"):
            self.assertEqual((row["requests"], row["verdict"]), (1, "pass"))
            self.assertIn("1 image below the screen was not loaded", " ".join(row["notes"]))
        for row in self.on("/gallery"):
            self.assertNotIn("below the screen", " ".join(row["notes"]))

    def test_requests_made_by_a_worker_are_counted(self) -> None:
        for row in self.on("/worker"):
            self.assertEqual(row["requests"], 4)  # the page, the worker's script, and one file that both asked for
            # The page never reads its copy, so no event says that it finished: the size it announced does.
            self.assertGreater(row["kb"], 2 * 50_000 / 1024)
            self.assertEqual(row["verdict"], "pass")

    def test_the_cache_headers_the_browser_received(self) -> None:
        files = {f["url"]: f for f in self.on("/")[0]["files"]}
        self.assertEqual(files["/"]["cache"], {"cache-control": "no-cache", "cf-cache-status": "DYNAMIC"})
        self.assertEqual(files["/logo.svg"]["cache"]["cache-control"], "public, max-age=3600")
        self.assertIn("public, max-age=3600", self.out)

    def test_nothing_private_is_saved_from_the_response(self) -> None:
        self.assertNotIn(SECRET, self.saved_text)


@unittest.skipIf(MISSING, MISSING)
class RepeatVisits(Bench):
    def test_a_request_that_stays_open_does_not_end_the_visits(self) -> None:
        with Server({"/healthz": healthy(), "/": page("<script>fetch('/drip')</script>"), "/drip": drip}) as s, \
                mock.patch.object(perf_check, "DEVICES", perf_check.DEVICES[:1]):
            self.run_app("--rounds", "2", "--repeats", "1", base=s.base, health="/healthz", marker=MARK, pages=["/"])
        self.assertEqual([(r["verdict"], len(r["visits"])) for r in self.saved()[0]["pages"]], [("NO VERDICT", 2), ("NO VERDICT", 1)])

    def test_a_repeat_visit_takes_cached_files_from_the_cache(self) -> None:
        asset = (200, "z" * 200_000, {"Cache-Control": "public, max-age=3600", "Content-Type": "text/css"})
        with Server({"/healthz": healthy(), "/": page("home", "<link rel=stylesheet href=/a.css>"), "/a.css": asset}) as s:
            code, out = self.run_app("--repeats", "1", base=s.base, health="/healthz", marker=MARK, pages=["/"])
            rows = page_rows(self.saved()[0])
            self.assertEqual(code, 0, out)
            self.assertIn("Nothing worth fixing", out)
            for device in ("desktop", "phone"):
                first, repeat = rows["/", device, "first"], rows["/", device, "repeat"]
                self.assertEqual((first["requests"], first["cached"], repeat["requests"], repeat["cached"]), (2, 0, 2, 1))
                self.assertGreater(first["kb"], 195)
                self.assertLess(repeat["kb"], 5)
            self.assertIn("1 from cache", out)
            self.assertIn("can be higher than the windowed score", out)

    def test_a_sign_in_layer_over_the_whole_address_says_what_to_do_next(self) -> None:
        wall = (302, "", {"Location": "/login"})
        app = {"health": "/healthz", "marker": MARK, "pages": ["/"]}
        with Server({"/healthz": wall, "/": wall, "/login": (200, LOGIN, {})}) as outside, Server({"/healthz": healthy(), "/": page("home")}) as inside:
            code, out = self.run_app(base=outside.base, internal=inside.base, api=["/healthz"], **app)
            self.assertEqual(code, 2)
            self.assertIn("--address internal", self.saved()[0]["notes"][0])
            _, out = self.run_app(base=outside.base, **app)
            self.assertIn("add it to the config as internal", out)
            _, out = self.run_app("--address", "internal", base=outside.base, internal=inside.base, **app)
        self.assertIn("Nothing worth fixing", out)

    def test_one_heavy_visit_fails_only_when_judged_on_the_worst(self) -> None:
        def blob(handler):
            heavy_one = s.paths().count("/blob") % 3 == 2
            return 200, b"x" * (3_000_000 if heavy_one else 1000), {"Cache-Control": "no-store"}

        routes = {"/healthz": healthy(), "/": page("<script>fetch('/blob').then(r=>r.arrayBuffer())</script>"), "/blob": blob}
        app = {"health": "/healthz", "marker": MARK, "pages": ["/"]}
        with Server(routes) as s, mock.patch.object(perf_check, "DEVICES", perf_check.DEVICES[:1]):
            code, out = self.run_app("--rounds", "3", base=s.base, **app)
            self.assertEqual(code, 0, out)
            self.assertIn("over the size limit in 1 of 3 visits", out)
            code, out = self.run_app("--rounds", "3", "--worst", base=s.base, **app)
        self.assertEqual(code, 1, out)
        self.assertIn("KB for a first visit (limit 2048), in the worst of 3 visits", out)

    def test_no_repeat_visit_after_a_first_that_failed(self) -> None:
        with Server({"/healthz": healthy(), "/": (503, "down", {})}) as s:
            self.run_app("--repeats", "1", base=s.base, health="/healthz", marker=MARK, pages=["/"])
        self.assertEqual({r["verdict"] for r in self.saved()[0]["pages"]}, {"NOT MEASURED"})
        self.assertEqual(s.paths().count("/"), 2)  # one per device


@unittest.skipIf(MISSING, MISSING)
class OutsideRequests(Bench):
    """Requests that say nothing about the page. Chromium takes any name under .localhost to this machine by itself, so
    each of these hosts is another origin of a local server, and the script launches the browser as it always does."""

    KEYS = {"ignore_writes": ["/api/seen", "/api/log it"], "expected": {"/api/me": 401, "/api/broken": 401, "/api/cut": 401, "/api/off": 503},
            "block_hosts": ["Tiles.localhost"]}
    MAP = ("/map", "/map-frame", "/map-isolated", "/map-worker", "/map-shared", "/map-redirect", "/map-early", "/map-write")

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        script, free = {"Content-Type": "text/javascript"}, {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "x-a"}
        # Everything is found at both servers' paths, so a request that gets through is answered, and looks like a good one.
        cls.tiles = Server({p: (200, "1", {**script, **free}) for p in ("/t", "/api/me", "/api/seen", "/cdn-cgi/rum")}
                           | {"/frame": page("<script>fetch('/t?inside-its-own-frame')</script>")})
        cls.tiles.routes["/api/me"] = (401, "no", free)
        port = cls.tiles.httpd.server_address[1]
        tiles, near, other = (f"http://{h}.localhost:{port}" for h in ("tiles", "mytiles", "other"))

        def post(url: str) -> tuple:
            return page(f"<script>fetch('{url}',{{method:'POST'}}).catch(()=>{{}})</script>")

        def get(url: str) -> tuple:
            return page(f"<script>fetch('{url}').then(r=>r.text()).catch(()=>{{}})</script>")

        def hang_up(handler) -> None:
            handler.close_connection = True

        def worker(url: str) -> tuple:
            return page(f"<script>new Worker('/post.js?'+encodeURIComponent('{url}'))</script>")

        routes = {
            "/healthz": healthy(),
            "/rum": page("<script>fetch('/cdn-cgi/rum?',{method:'POST',keepalive:true});navigator.sendBeacon('/cdn-cgi/rum','1');"
                         "const x=new XMLHttpRequest();x.open('POST','/cdn-cgi/rum');x.send('1')</script>"),
            "/rum-longer": post("/cdn-cgi/rum/more"),
            "/rum-put": page("<script>fetch('/cdn-cgi/rum',{method:'PUT'}).catch(()=>{})</script>"),
            "/rum-elsewhere": post(f"{other}/cdn-cgi/rum"),
            "/rum-worker": worker("/cdn-cgi/rum"),
            "/signed-out": get("/api/me?full=1"),
            "/signed-out-elsewhere": get(f"{other}/api/me"),
            "/off": get("/api/off"),
            "/other-status": get("/api/broken"),
            "/cut": get("/api/cut"),
            "/me-written": worker("/api/me"),
            "/seen": post("/api/seen?item=1"),
            "/seen-spaced": post("/api/log it"),
            "/seen-and-more": page("<script>for (const p of ['/api/seen','/api/save']) fetch(p,{method:'POST'}).catch(()=>{})</script>"),
            "/seen-longer": post("/api/seen/1"),
            "/seen-elsewhere": post(f"{other}/api/seen"),
            "/seen-worker": worker("/api/seen"),
            "/post.js": (200, "fetch(decodeURIComponent(location.search.slice(1)),{method:'POST'})", script),
            "/api/me": (401, "no", {}),
            "/api/broken": (500, "no", {}),
            "/api/off": (503, "no", {}),
            "/api/cut": hang_up,
            "/map": page(f"<img src={tiles}/t?image><div style='background:url({tiles}/t?background)'>x</div><script>"
                         f"fetch('{tiles}/t?fetch',{{headers:{{'x-a':'1'}}}}).catch(()=>{{}});new WebSocket('{tiles}/t?socket');"
                         f"const c=new AbortController();fetch('{tiles}/t?cancelled',{{signal:c.signal}}).catch(()=>{{}});setTimeout(()=>c.abort(),60)"
                         "</script>"),
            "/map-frame": page(f"<iframe src={tiles}/frame?of-the-blocked-host></iframe>"),
            "/map-isolated": lambda h: page(f"<iframe src={cls.base.replace('127.0.0.1', 'frame.localhost')}/inner></iframe>"),
            "/inner": page(f"<img src={tiles}/t?image-in-a-frame><script>new Worker('/w.js?in-a-frame')</script>"),
            "/map-worker": page("<script>new Worker('/w.js?worker')</script>"),
            "/w.js": lambda h: (200, "".join(f"try{{{code}}}catch(e){{}};" for code in (
                f"fetch('{tiles}/t?{h.path.split('?')[1]}').catch(()=>{{}})", f"importScripts('{tiles}/t?import')",
                f"new WebSocket('{tiles}/t?socket-in-a-worker')")), script),
            "/map-shared": page("<script>new SharedWorker('/w.js?shared')</script>"),
            "/map-redirect": page("<img src=/hop?image><iframe src=/hop?frame></iframe>"),
            "/hop": lambda h: (302, "", {"Location": f"{tiles}/t?redirected-{h.path.split('?')[1]}"}),
            "/map-early": page("home", f"<link rel=preload as=script href={tiles}/t?preload><link rel=prefetch href={tiles}/t?prefetch>"
                                       "<script type=speculationrules>" + json.dumps({"prefetch": [
                                           {"source": "list", "urls": [f"{tiles}/t?speculation"], "eagerness": "immediate"}]}) + "</script>"),
            "/map-write": page(f"<script>fetch('{tiles}/t?posted',{{method:'POST'}}).catch(()=>{{}});"
                               f"new Worker('/post.js?'+encodeURIComponent('{tiles}/t?posted-by-a-worker'))</script>"),
            "/map-retry": page(f"<script>const again=()=>fetch('{tiles}/t?again').catch(()=>setTimeout(again,50));again()</script>"),
            "/map-near": page(f"<img src={near}/t?near><img src={tiles.replace('tiles.', 'a.tiles.')}/t?below>"
                              f"<img src='{other}/t?//tiles.localhost:{port}/'>"),
            "/to-blocked": (302, "", {"Location": f"{tiles}/frame"}),
        }
        with cls.tiles, Server(routes) as s, mock.patch.object(perf_check, "DEVICES", perf_check.DEVICES[:1]):
            cls.base, cls.server = s.base, s
            cls.plain, _ = cls.measure(["/rum", "/rum-longer", "/rum-put", "/rum-elsewhere", "/rum-worker", "/signed-out", "/seen",
                                        *cls.MAP])
            cls.reached_plain, cls.tiles.seen[:] = list(cls.tiles.seen), []
            cls.keyed, cls.out = cls.measure([p for p in routes if p.startswith(("/signed", "/off", "/other", "/cut", "/me-", "/seen"))],
                                             **{k: v for k, v in cls.KEYS.items() if k != "block_hosts"})
            cls.tiles.seen.clear()
            cls.blocked, cls.out_blocked = cls.measure([*cls.MAP, "/map-retry", "/to-blocked"], **cls.KEYS)
            cls.reached_blocked = list(cls.tiles.seen)
            cls.near, _ = cls.measure(["/map-near"], **cls.KEYS)
            cls.reached_near = cls.tiles.paths()
            real = perf_check.Browser
            with mock.patch.object(perf_check, "Browser", lambda hosts=(): real()):  # a browser that was not told
                cls.tiles.seen.clear()
                cls.untold, _ = cls.measure(["/map", "/map-shared"], **cls.KEYS)
                cls.reached_untold = list(cls.tiles.seen)
                with mock.patch.object(perf_check, "not_blocked", lambda ctx, hosts: []):  # and nobody noticed
                    cls.leaky, _ = cls.measure(["/map", "/map-frame", "/map-worker"], **cls.KEYS)

    @classmethod
    def measure(cls, pages: list[str], **keys) -> tuple[dict[str, dict], str]:
        with tempfile.TemporaryDirectory(dir=cls.tmp.name) as folder:
            config, runs = Path(folder) / "config.json", Path(folder) / "runs"
            config.write_text(json.dumps({"example-app": {"base": cls.base, "health": "/healthz", "marker": MARK, "pages": pages, **keys}}))
            _, out, err = run("example-app", "--config", str(config), "--runs", str(runs), *QUICK)
            assert not err, err
            return {r["path"]: r for r in json.loads(next(runs.rglob("*.json")).read_text())["pages"]}, out

    def clean(self, row: dict, *words: str) -> None:
        self.assertEqual((row["verdict"], row["doubts"], row["why"]), ("pass", [], ""), row["path"])
        for word in words:
            self.assertIn(word, " ".join(row["notes"]))

    def doubted(self, row: dict, *words: str) -> None:
        self.assertEqual(row["verdict"], "NO VERDICT", row["path"])
        for word in words:
            self.assertIn(word, " ".join(row["doubts"]))

    def test_the_analytics_write_of_a_cdn_is_a_note(self) -> None:
        self.clean(self.plain["/rum"], "stopped POST /cdn-cgi/rum", "analytics")
        self.assertEqual(self.plain["/rum"]["requests"], 1)

    def test_only_that_write_on_the_pages_own_origin(self) -> None:
        self.doubted(self.plain["/rum-longer"], "stopped POST /cdn-cgi/rum/more")
        self.doubted(self.plain["/rum-put"], "stopped PUT /cdn-cgi/rum")
        self.doubted(self.plain["/rum-elsewhere"], "stopped POST //other.localhost")
        self.doubted(self.plain["/rum-worker"], "the page sent POST /cdn-cgi/rum")  # it got out, so it was not stopped

    def test_an_expected_answer_is_a_note(self) -> None:
        self.doubted(self.plain["/signed-out"], "/api/me?full=1 HTTP 401")
        self.clean(self.keyed["/signed-out"], "/api/me?full=1 HTTP 401", "expected")
        self.clean(self.keyed["/off"], "/api/off HTTP 503", "expected")
        self.assertEqual(self.keyed["/signed-out"]["requests"], self.plain["/signed-out"]["requests"])

    def test_expected_hides_nothing_else(self) -> None:
        self.doubted(self.keyed["/other-status"], "/api/broken HTTP 500")
        self.doubted(self.keyed["/cut"], "/api/cut net::ERR")
        self.doubted(self.keyed["/signed-out-elsewhere"], "//other.localhost", "HTTP 401")
        self.doubted(self.keyed["/me-written"], "the page sent POST /api/me", "/api/me HTTP 401")

    def test_an_ignored_write_is_a_note(self) -> None:
        self.doubted(self.plain["/seen"], "stopped POST /api/seen")
        self.clean(self.keyed["/seen"], "stopped POST /api/seen", "ignore_writes")
        self.clean(self.keyed["/seen-spaced"], "stopped POST /api/log%20it", "ignore_writes")

    def test_ignore_writes_hides_nothing_else(self) -> None:
        self.doubted(self.keyed["/seen-and-more"], "stopped POST /api/save")
        self.assertNotIn("/api/seen", " ".join(self.keyed["/seen-and-more"]["doubts"]))
        self.doubted(self.keyed["/seen-longer"], "stopped POST /api/seen/1")
        self.doubted(self.keyed["/seen-elsewhere"], "stopped POST //other.localhost")
        self.doubted(self.keyed["/seen-worker"], "the page sent POST /api/seen")

    def test_a_blocked_host_gets_no_request(self) -> None:
        asked = {p.split("?", 1)[1] for _, p, _ in self.reached_plain if "?" in p}
        for way in ("image", "background", "fetch", "socket", "of-the-blocked-host", "inside-its-own-frame", "image-in-a-frame",
                    "in-a-frame", "worker", "import", "socket-in-a-worker", "shared", "redirected-image", "redirected-frame",
                    "preload", "prefetch", "speculation", "posted-by-a-worker"):
            self.assertIn(way, asked)  # each way does reach the server when nothing blocks it
        self.assertEqual(self.reached_blocked, [])

    def test_a_page_with_a_blocked_host_keeps_its_verdict_and_says_what_is_missing(self) -> None:
        for path in self.MAP:
            row = self.blocked[path]
            if path == "/map-shared":  # a shared worker's own script never reads as finished, with or without a blocked host
                self.assertEqual(row["doubts"], self.plain[path]["doubts"])
                self.assertIn("/w.js?shared", " ".join(row["doubts"]))
            else:
                self.clean(row)
            for word in ("tiles.localhost", "bytes", "shift", "not in the numbers"):
                self.assertIn(word, " ".join(row["notes"]))
            self.assertEqual([f["url"] for f in row["files"] if f["url"].startswith("//tiles.")], [])
        self.assertEqual({p: self.blocked[p]["requests"] for p in ("/map", "/map-frame", "/map-worker", "/map-redirect")},
                         {"/map": 1, "/map-frame": 1, "/map-worker": 2, "/map-redirect": 3})
        self.clean(self.blocked["/map-retry"], "never went quiet")
        self.assertNotIn("request count", " ".join(self.blocked["/map-retry"]["notes"]))

    def test_a_page_that_redirects_to_a_blocked_host(self) -> None:
        self.assertEqual(self.blocked["/to-blocked"]["verdict"], "NOT MEASURED")
        self.assertIn("redirected to tiles.localhost, which block_hosts blocks", self.blocked["/to-blocked"]["why"])

    def test_only_that_very_host_is_blocked(self) -> None:
        self.assertEqual(sorted(p.split("?")[1][:5] for p in self.reached_near), ["//til", "below", "near"])
        self.assertEqual(self.near["/map-near"]["requests"], 4)

    def test_a_browser_that_does_not_block_loads_nothing(self) -> None:
        for row in self.untold.values():
            self.assertEqual(row["verdict"], "NOT MEASURED")
            self.assertIn("started without blocking tiles.localhost", row["why"])
        self.assertEqual(self.reached_untold, [])

    def test_a_request_that_got_through_is_a_doubt(self) -> None:
        for row in self.leaky.values():
            self.doubted(row, "tiles.localhost answered", "block_hosts")
            self.assertNotIn("not in the numbers", " ".join(row["notes"]))

    def test_a_repeat_visit_still_uses_the_cache(self) -> None:
        asset = (200, "z" * 200_000, {"Cache-Control": "public, max-age=3600", "Content-Type": "text/css"})
        body = f"<img src={self.tiles.base.replace('127.0.0.1', 'tiles.localhost')}/t>"
        with Server({"/healthz": healthy(), "/": page(body, "<link rel=stylesheet href=/a.css>"), "/a.css": asset}) as s, \
                mock.patch.object(perf_check, "DEVICES", perf_check.DEVICES[:1]):
            code, out = self.run_app("--repeats", "1", base=s.base, health="/healthz", marker=MARK, pages=["/"], block_hosts=["tiles.localhost"])
        rows = page_rows(self.saved()[0])
        self.assertEqual(code, 0, out)
        self.assertEqual([(rows["/", "desktop", v]["requests"], rows["/", "desktop", v]["cached"]) for v in ("first", "repeat")], [(2, 0), (2, 1)])
        self.assertEqual(s.paths().count("/a.css"), 1)
        self.assertEqual(self.saved()[0]["settings"]["block_hosts"], ["tiles.localhost"])


if __name__ == "__main__":
    unittest.main()
