"""prove_page.py against local page servers on 127.0.0.1 (ephemeral ports; no other network).

The tests assert layout shift, bytes, requests, and exit codes, never durations. The browser tests skip where Playwright
or its browser is missing, as test_perf_check.py's do, and its server and pages are used here."""
from __future__ import annotations

import base64
import contextlib
import gzip
import hashlib
import importlib.util
import inspect
import io
import json
import re
import types
import unittest
from pathlib import Path
from unittest import mock

import test_perf_check as fixtures
from test_perf_check import MARK, MISSING, Bench, Server, healthy, page

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prove_page.py"
spec = importlib.util.spec_from_file_location("prove_page", SCRIPT)
prove_page = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prove_page)
perf_check = prove_page.perf_check  # its own copy of the module, so this is the one to patch

CSS = "body{margin:0}h1{display:none}#content{height:50px}#foot{height:100px;background:#ccc}"
JS = "setTimeout(()=>{document.getElementById('content').style.height='650px'},80)"
JUMPS = "<div id=content>Loading</div><footer id=foot>foot</footer><script src=/app.js></script>"
STYLED = "<link rel=stylesheet href=/app.css>"
FIX = {"path": "/app.css", "old": "#content{height:50px}", "new": "#content{min-height:650px}"}
QUICK = ("--settle-cap", "0.8", "--load-cap", "3", "--timeout", "3")
CSS_TYPE, JS_TYPE = {"Content-Type": "text/css"}, {"Content-Type": "text/javascript"}


def routes(**more) -> dict:
    """An app whose page jumps, and whose fix is one line of its CSS file."""
    return {"/healthz": healthy(), "/": page(JUMPS, STYLED), "/app.css": (200, CSS, CSS_TYPE), "/app.js": (200, JS, JS_TYPE),
            **{f"/{k}" if not k.startswith("/") else k: v for k, v in more.items()}}


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = prove_page.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class TrialBench(Bench):
    def setUp(self) -> None:
        super().setUp()
        here = mock.patch.object(perf_check, "on_this_machine", lambda url: False)
        here.start()
        self.addCleanup(here.stop)

    def edits(self, *edits) -> Path:
        path = self.dir / "edits.json"
        path.write_text(json.dumps(list(edits)))
        return path

    def start(self, edits: list, path: str = "/", argv: tuple = (), **app) -> tuple[int, str, str]:
        app = {"base": "https://app.example.com", "marker": MARK, "pages": [path], **app}
        return run("example-app", path, str(self.edits(*edits)), "--config", str(self.config(**app)), *QUICK, *argv)


# ---- without a browser ----

class EditsFile(TrialBench):
    def refused(self, *edits, path: str = "/", argv: tuple = (), **app) -> str:
        with mock.patch.object(perf_check, "Browser", side_effect=AssertionError("nothing may be loaded")), \
                mock.patch.object(perf_check, "read_commit", side_effect=AssertionError("nothing may be sent")):
            code, _, err = self.start(list(edits), path, argv, **app)
        self.assertEqual(code, 64, err)
        return err

    def test_edits_that_cannot_be_what_was_meant(self) -> None:
        self.assertIn("no edits", self.refused())
        for bad in ("text", {"path": "/a.css"}, {"path": "/a.css", "old": "a"}, {"path": "/a.css", "new": "a"},
                    {"path": "/a.css", "old": "", "new": "a"}, {"path": "/a.css", "old": 1, "new": "a"},
                    {"path": "/a.css", "old": "a", "new": "b", "file": "x"}, {"path": "/a.css", "old": "a", "new": "b", "count": 2},
                    {"path": "a.css", "old": "a", "new": "b"}, {"path": "//cdn.example.com/a.css", "old": "a", "new": "b"},
                    {"path": "https://app.example.com/a.css", "old": "a", "new": "b"}, {"path": "/a.css#x", "old": "a", "new": "b"}):
            self.assertIn("edit 2", self.refused(FIX, bad), bad)
        self.assertIn("changes nothing", self.refused({"path": "/a.css", "old": "a", "new": "a"}))
        self.assertIn("cannot read", self.refused({"path": "/a.png", "file": "none.png"}))
        (self.dir / "a.png").write_bytes(b"1")
        for other in ({"path": "/a.png", "file": "a.png"}, {"path": "/a.png?v=1", "old": "a", "new": "b"}):
            self.assertIn("replaces the whole file", self.refused({"path": "/a.png", "file": "a.png"}, other))

    def test_a_file_that_is_not_a_list_of_edits(self) -> None:
        config = self.config(base="https://app.example.com", marker=MARK, pages=["/"])
        for text in ("{", '{"path": "/a.css"}'):
            (self.dir / "edits.json").write_text(text)
            self.assertEqual(run("example-app", "/", str(self.dir / "edits.json"), "--config", str(config))[0], 64)
        self.assertIn("cannot read", run("example-app", "/", str(self.dir / "none.json"), "--config", str(config))[2])

    def test_the_app_and_the_page_come_from_the_config(self) -> None:
        config = str(self.config(base="https://app.example.com", marker=MARK, pages=["/"]))
        edits = str(self.edits(FIX))
        self.assertIn("no app other", run("other", "/", edits, "--config", config)[2])
        self.assertIn("not a page", run("example-app", "/other", edits, "--config", config)[2])
        self.assertIn("internal", run("example-app", "/", edits, "--config", config, "--address", "internal")[2])

    def test_the_edits_file_stays_out_of_a_repository(self) -> None:
        config = str(self.config(base="https://app.example.com", marker=MARK, pages=["/"]))
        (self.dir / "repo" / ".git").mkdir(parents=True)
        inside = self.dir / "repo" / "edits.json"
        inside.write_text(json.dumps([FIX]))
        code, _, err = run("example-app", "/", str(inside), "--config", config)
        self.assertEqual(code, 64)
        self.assertIn("the edits file is in a repository", err)

    def test_the_rest_of_the_options(self) -> None:
        self.assertIn("wait", self.refused(FIX, argv=("--timeout", "0")))
        self.assertEqual(run("--help")[0], 0)
        self.assertEqual(run()[0], 64)


class PrivateAddress(TrialBench):
    """The browser gives a changed HTML page no address, so a page on plain http can no longer reach a private one."""

    def at(self, base: str, *found: str) -> bool:
        with mock.patch.object(prove_page.socket, "getaddrinfo", return_value=[(2, 1, 6, "", (a, 0)) for a in found]):
            return prove_page.html_is_cut_off(base)

    def test_which_addresses(self) -> None:
        self.assertTrue(self.at("http://app.example.com:8080", "192.0.2.10"))
        self.assertTrue(self.at("http://app.example.com", "2000::1", "2001:db8::1"))
        self.assertTrue(self.at("http://app.example.com", "127.0.0.1"))  # a name for this machine is no secure context
        self.assertFalse(self.at("http://app.example.com", "2000::1"))
        self.assertFalse(self.at("https://app.example.com", "192.0.2.10"))
        self.assertFalse(self.at("http://127.0.0.1:8080", "127.0.0.1"))
        self.assertFalse(self.at("http://[::1]:8080", "::1"))
        self.assertFalse(self.at("http://copy.localhost:8080", "127.0.0.1"))
        with mock.patch.object(prove_page.socket, "getaddrinfo", side_effect=OSError):
            self.assertFalse(prove_page.html_is_cut_off("http://app.example.com"))  # the visit will say why

    def test_an_edit_of_the_page_is_refused_there_before_anything_is_sent(self) -> None:
        with mock.patch.object(prove_page, "html_is_cut_off", lambda base: True), \
                mock.patch.object(perf_check, "read_commit", side_effect=AssertionError("nothing may be sent")):
            code, _, err = self.start([{"path": "/", "old": "a", "new": "b"}], base="http://192.0.2.10:8080")
        self.assertEqual(code, 64)
        self.assertIn("CSS or JS file", err)
        self.assertNotIn("192.0.2.10", err)


class Rewriting(unittest.TestCase):
    def change(self, body: bytes, *pairs, kind: str = "text/css") -> bytes:
        return prove_page.rewrite(body, [prove_page.Edit(n, "/a", None, old, new, None) for n, (old, new) in enumerate(pairs, 1)], kind)

    def test_every_old_text_is_found_in_the_file_as_served(self) -> None:
        self.assertEqual(self.change(b"a b c", ("a", "c"), ("c", "a")), b"c b a")  # neither sees what the other wrote
        for body, pairs in ((b"abc", [("x", "y")]), (b"abab", [("ab", "y")]), (b"aaa", [("aa", "y")]), (b"abc", [("ab", "1"), ("bc", "2")])):
            with self.assertRaises(prove_page.NotApplied):
                self.change(body, *pairs)

    def test_the_text_is_in_the_files_own_encoding(self) -> None:
        self.assertEqual(self.change("é1".encode("latin-1"), ("é", "è"), kind="text/css; charset=ISO-8859-1"), "è1".encode("latin-1"))
        self.assertEqual(self.change("é1".encode(), ("é", "è"), kind="text/css; charset=nonsense"), "è1".encode())
        with self.assertRaises(prove_page.NotApplied):
            self.change(b"a", ("a", "\u2603"), kind="text/css; charset=latin-1")

    def test_a_replacement_that_is_the_file_already_served(self) -> None:
        with self.assertRaises(prove_page.NotApplied):
            prove_page.rewrite(b"same", [prove_page.Edit(1, "/a", None, None, None, b"same")], "")


class Handler(unittest.TestCase):
    """The handler with a stand-in for Playwright's route, for what a local server does not do."""

    def visit(self, net: dict | None = None, cut_off: bool = False) -> prove_page.Visit:
        ctx = types.SimpleNamespace(on=lambda *a: None, route=lambda *a: None, pages=[types.SimpleNamespace(wait_for_timeout=self.waits.append)])
        return prove_page.Visit(ctx, prove_page.Trial("https://app.example.com", [prove_page.Edit(1, "/a.css", None, "a", "b", None)], 3, cut_off), net)

    def setUp(self) -> None:
        self.waits, self.did = [], []

    def route(self, url: str = "https://app.example.com/a.css", method: str = "GET", status: int = 200, body: bytes = b"a", fail: str = "",
              navigation: bool = False, **headers) -> types.SimpleNamespace:
        def step(name, result=None):
            def call(**kw):
                self.did.append((name, kw))
                if name == fail:
                    raise RuntimeError("connect ECONNREFUSED 192.0.2.10:443")
                return result
            return call
        answer = types.SimpleNamespace(status=status, body=lambda: body, headers={k.replace("_", "-"): v for k, v in headers.items()})
        request = types.SimpleNamespace(url=url, method=method, is_navigation_request=lambda: navigation, redirected_from=None)
        return types.SimpleNamespace(request=request, fetch=step("fetch", answer), fulfill=step("fulfill"), abort=step("abort"), continue_=step("continue"))

    def test_it_takes_one_argument_or_playwright_would_fill_the_second(self) -> None:
        self.assertEqual(len(inspect.signature(self.visit().handle).parameters), 1)
        self.assertEqual(len(inspect.signature(prove_page.Trial("https://app.example.com", [], 3).edited).parameters), 1)

    def test_headers_that_no_longer_fit_are_gone(self) -> None:
        v = self.visit()
        v.handle(self.route(content_encoding="br", content_length="99", etag='"1"', digest="x", content_type="text/css", cache_control="no-store"))
        sent = self.did[-1][1]
        self.assertEqual((sent["body"], sent["headers"]), (b"b", {"content-type": "text/css", "cache-control": "no-store", "content-length": "1"}))
        self.assertEqual(v.failures(), [])

    def test_only_a_get_becomes_a_request(self) -> None:
        for method in ("POST", "PUT", "DELETE"):
            v = self.visit()
            v.handle(self.route(method=method))
            self.assertIn(f"{method} /a.css", v.failures()[0])
        self.assertEqual({name for name, _ in self.did}, {"abort"})
        self.did.clear()
        v = self.visit()
        v.handle(self.route(method="HEAD"))
        self.assertEqual([name for name, _ in self.did], ["continue"])
        self.assertIn("never asked", v.failures()[0])  # it was let through, and it is no edit

    def test_a_redirect_is_never_followed(self) -> None:
        v = self.visit()
        v.handle(self.route(status=302, location="https://other.example.com/"))
        self.assertEqual(self.did[0], ("fetch", {"max_redirects": 0, "timeout": 3000}))
        self.assertIn("HTTP 302", v.failures()[0])

    def test_an_error_in_the_handler_is_a_failure_and_names_no_address(self) -> None:
        for step in ("fetch", "fulfill"):
            v = self.visit()
            v.handle(self.route(fail=step))
            self.assertIn("/a.css", v.failures()[0])
            self.assertNotIn("192.0.2.10", " ".join(v.failures()))
        v = self.visit()
        with mock.patch.object(prove_page, "rewrite", side_effect=ZeroDivisionError):
            v.handle(self.route())
        self.assertIn("ZeroDivisionError", v.failures()[0])

    def test_a_file_delivered_to_a_page_that_is_gone_is_a_failure(self) -> None:
        v = self.visit()
        v.ctx.pages = []
        v.handle(self.route())
        self.assertIn("the visit ended", v.failures()[0])

    def test_a_request_that_is_not_finished_is_a_failure(self) -> None:
        v = self.visit()
        v.handle(self.route())
        v.started += 1
        self.assertIn("still waiting", v.failures()[0])

    def test_a_frames_page_where_html_is_cut_off(self) -> None:
        v = self.visit(cut_off=True)
        v.handle(self.route(navigation=True))
        self.assertIn("CSS or JS file", v.failures()[0])

    def test_which_requests_an_edit_is_for(self) -> None:
        Edit = prove_page.Edit
        trial = prove_page.Trial("https://APP.example.com:443", [Edit(1, "/a.css", None, "a", "b", None), Edit(2, "/b", "v=2", "a", "b", None)], 3)
        for url, numbers in (("/a.css", [1]), ("/a.css?v=1", [1]), ("/b?v=2", [2]), ("/b", []), ("/b?v=22", []), ("/a.css/x", [])):
            self.assertEqual([e.number for e in trial.edits_for(f"https://app.example.com{url}")], numbers, url)
        for url in ("http://app.example.com/a.css", "https://app.example.com:8443/a.css", "https://other.example.com/a.css", "http://["):
            self.assertFalse(trial.edited(url), url)

    def test_an_edited_file_arrives_no_sooner_than_the_simulated_network_would_bring_it(self) -> None:
        net = {"latency": 100, "downloadThroughput": 1000}
        self.assertEqual(prove_page.arrival(10, 10.02, 0, 500, net), 10.6)  # the latency, then the bytes
        self.assertEqual(prove_page.arrival(10, 11, 0, 500, net), 11.5)  # a server slower than the latency
        self.assertEqual(prove_page.arrival(10, 10.02, 12, 500, net), 12.5)  # after another edited file
        self.assertEqual(prove_page.arrival(10, 10.02, 12, 500, None), 10.02)  # desktop: as it came
        for encoding, most in (({"content_encoding": "gzip"}, 1), ({}, 100)):
            self.waits.clear()
            self.visit(net={"latency": 0, "downloadThroughput": 1000}).handle(self.route(body=b"a" + b"x" * 99_999, **encoding))
            # Rounded: the wait is (now + seconds) - now, on a clock reading that is not a round number.
            self.assertTrue(most - 1 < round(sum(self.waits) / 1000, 6) <= most, (encoding, self.waits))


# ---- with a browser ----

@unittest.skipIf(MISSING, MISSING)
class Trials(TrialBench):
    """One visit on desktop, but for the first test, which is a whole run."""

    def prove(self, server: Server, *edits, whole: bool = False, sends: tuple = ("GET",), **app) -> tuple[int, str]:
        with contextlib.ExitStack() as stack:
            stack.enter_context(server)
            if not whole:
                stack.enter_context(mock.patch.object(perf_check, "DEVICES", perf_check.DEVICES[:1]))
                stack.enter_context(mock.patch.object(prove_page, "ROUNDS", 1))
            code, out, err = self.start(list(edits), base=server.base, health="/healthz", **app)
        self.assertEqual(err, "")
        self.assertEqual({m for m, _, _ in server.seen}, set(sends))
        self.assertNotIn("127.0.0.1", out)
        return code, out

    def numbers(self, out: str) -> tuple[list[float], list[float]]:
        """The layout shift of each row, as it is and changed."""
        before, _, after = out.partition("\nchanged")
        return tuple([float(n) for n in re.findall(r"ttfb .* cls ([\d.]+)", part)] for part in (before, after))

    def not_proved(self, result: tuple[int, str], *words: str) -> None:
        code, out = result
        self.assertEqual(code, 2, out)
        self.assertEqual(len(self.numbers(out)[0]), 1, out)
        self.assertNotIn("\nchanged", out)
        self.assertEqual(len(re.findall(r"cls [\d.]+", out)), 1, out)  # only the page as it is has a number
        for word in words:
            self.assertIn(word, out)

    def test_an_edit_that_moves_the_number(self) -> None:
        server = Server(routes())
        code, out = self.prove(server, FIX, whole=True)
        self.assertEqual(code, 0, out)
        before, after = self.numbers(out)
        self.assertEqual((len(before), after), (2, [0, 0]))
        self.assertGreater(min(before), 0.1)
        self.assertIn("in each of 6 changed visits", out)
        self.assertIn("in the worst of 3 visits", out)
        self.assertNotIn("proves nothing", out)
        self.assertEqual(server.paths().count("/"), 12)

    def test_a_change_that_is_not_enough(self) -> None:
        code, out = self.prove(Server(routes()), {**FIX, "new": "#content{height:51px}"})
        self.assertEqual(code, 1, out)
        self.assertGreater(self.numbers(out)[1][0], 0.1)
        self.assertIn("still over", out)

    def test_old_text_that_is_missing_or_there_twice(self) -> None:
        self.not_proved(self.prove(Server(routes()), {**FIX, "old": "#content{height:49px}"}), "/app.css", "is not in the file")
        self.not_proved(self.prove(Server(routes()), {**FIX, "old": "height:"}), "/app.css", "2 times")

    def test_a_file_the_page_never_asks_for(self) -> None:
        self.not_proved(self.prove(Server(routes(**{"other.css": (200, CSS, CSS_TYPE)})), FIX, {**FIX, "path": "/other.css"}),
                        "edit 2", "/other.css", "never asked")

    def test_an_answer_that_is_not_a_plain_200(self) -> None:
        self.not_proved(self.prove(Server(routes(**{"app.css": (404, CSS, CSS_TYPE)})), FIX), "/app.css", "HTTP 404")
        moved = {"app.css": (302, "", {"Location": "/moved.css"}), "moved.css": (200, CSS, CSS_TYPE)}
        self.not_proved(self.prove(Server(routes(**moved)), FIX), "HTTP 302")
        self.not_proved(self.prove(Server(routes(**moved)), {**FIX, "path": "/moved.css"}), "through a redirect")

    def test_a_replacement_file(self) -> None:
        (self.dir / "small.png").write_bytes(fixtures.png(10, 8))
        heavy = {"/": page("<img src=/big.png width=100 height=80>"), "big.png": (200, fixtures.png(2000, 1500), {"Content-Type": "image/png"})}
        code, out = self.prove(Server(routes(**heavy)), {"path": "/big.png", "file": "small.png"})
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"size 2\d\d\d KB -> \d+ B  OVER -> pass")

    def test_two_edits_in_one_file_and_two_files(self) -> None:
        # Half of the jump is in each edit, so the number is 0 only when both were made.
        halves = {"app.css": (200, "body{margin:0}h1{display:none}#a,#b{overflow:hidden}#a{height:9px}#b{height:8px}#foot{height:100px;background:#ccc}", CSS_TYPE),
                  "app.js": (200, "setTimeout(()=>{for(const i of ['a','b'])document.getElementById(i).style.height='400px'},80)", JS_TYPE),
                  "/": page("<div id=a>a</div><div id=b>b</div><footer id=foot>foot</footer><script src=/app.js></script>", STYLED)}
        a, b = ({"path": "/app.css", "old": f"#{i}{{height:{n}px}}", "new": f"#{i}{{height:400px}}"} for i, n in (("a", 9), ("b", 8)))
        both, one = self.prove(Server(routes(**halves)), a, b), self.prove(Server(routes(**halves)), a)
        self.assertEqual((both[0], self.numbers(both[1])[1]), (0, [0]), both[1])
        self.assertGreater(self.numbers(one[1])[1][0], 0)
        no_jump = {"path": "/app.js", "old": "['a','b']", "new": "['b']"}
        code, out = self.prove(Server(routes(**halves)), no_jump, b)
        self.assertEqual((code, self.numbers(out)[1]), (0, [0]), out)

    def test_an_edit_of_the_page_itself_and_every_version_of_a_file(self) -> None:
        links = "".join(f"<link rel=stylesheet href='/app.css?v={n}'>" for n in (1, 2))
        code, out = self.prove(Server(routes(**{"/": page(JUMPS, links)})), FIX)  # the second would undo the first
        self.assertEqual((code, self.numbers(out)[1]), (0, [0]), out)
        code, out = self.prove(Server(routes()), {"path": "/", "old": "</head>", "new": "<style>#content{min-height:650px}</style></head>"})
        self.assertEqual((code, self.numbers(out)[1]), (0, [0]), out)

    def test_a_file_that_was_sent_compressed(self) -> None:
        long = CSS + "/*" + "x" * 300_000 + "*/"
        packed = {"app.css": (200, gzip.compress(long.encode()), {**CSS_TYPE, "Content-Encoding": "gzip"})}
        code, out = self.prove(Server(routes(**packed)), FIX)
        self.assertEqual((code, self.numbers(out)[1]), (0, [0]), out)
        self.assertRegex(out, r"size [\d.]+ KB -> 29\d KB")
        self.assertRegex(out, r"/app\.css: 293 KB, or about \d+ B with gzip")
        self.assertIn("reads about 29", out)

    def test_a_size_that_is_over_only_because_it_is_uncompressed(self) -> None:
        long = CSS + "/*" + "x" * 3_000_000 + "*/"
        packed = {"app.css": (200, gzip.compress(long.encode()), {**CSS_TYPE, "Content-Encoding": "gzip"})}
        code, out = self.prove(Server(routes(**packed)), FIX)
        self.assertEqual(code, 1, out)
        self.assertIn("within the size limit if", out)

    def test_an_integrity_attribute_that_refuses_the_edited_file(self) -> None:
        hashed = "sha256-" + base64.b64encode(hashlib.sha256(CSS.encode()).digest()).decode()
        pinned = {"/": page(JUMPS, f"<link rel=stylesheet href=/app.css integrity='{hashed}'>")}
        self.not_proved(self.prove(Server(routes(**pinned)), FIX), "/app.css", "integrity")
        code, out = self.prove(Server(routes(**pinned)), FIX, {"path": "/", "old": f" integrity='{hashed}'", "new": ""})
        self.assertEqual((code, self.numbers(out)[1]), (0, [0]), out)

    def test_a_page_without_the_marker(self) -> None:
        code, out = self.prove(Server(routes(**{"/": (200, fixtures.LOGIN, {})})), FIX)
        self.assertEqual((code, self.numbers(out)), (2, ([], [])), out)
        self.assertIn("without the marker", out)
        code, out = self.prove(Server(routes()), {"path": "/", "old": MARK, "new": "x"})
        self.assertEqual((code, self.numbers(out)[1]), (2, []), out)
        self.assertIn("without the marker", out.partition("\nchanged")[2])

    def test_a_page_that_does_not_show_the_problem(self) -> None:
        # Not 0: whoever reads only the exit code would take it for a proof.
        code, out = self.prove(Server(routes(**{"app.js": (200, "1", JS_TYPE)})), FIX)
        self.assertEqual(code, 2, out)
        self.assertIn("proves nothing", out.splitlines()[-1])
        self.assertNotIn("the changed page is within the limits", out)

    def test_a_change_that_makes_a_good_page_worse(self) -> None:
        good = CSS.replace(FIX["old"], FIX["new"])
        code, out = self.prove(Server(routes(**{"app.css": (200, good, CSS_TYPE)})), {**FIX, "old": FIX["new"], "new": FIX["old"]})
        self.assertEqual(code, 1, out)
        self.assertIn("the change put the page over a limit", out.splitlines()[-1])
        self.assertNotIn("still over", out)

    def test_nothing_but_get_reaches_the_app(self) -> None:
        # The page's own write is stopped inside the page. A worker's gets past that, and is stopped at the edited path.
        write = "fetch('/app.css',{method:'POST'}).catch(()=>{})"
        code, out = self.prove(Server(routes(**{"app.js": (200, f"{JS};{write}", JS_TYPE)})), FIX)
        self.assertEqual(code, 2, out)
        self.assertIn("stopped POST /app.css", out)

    def test_a_write_from_a_worker_to_an_edited_path(self) -> None:
        worker = {"app.js": (200, f"{JS};new Worker('/w.js')", JS_TYPE), "w.js": (200, "fetch('/api/save',{method:'POST'})", JS_TYPE)}
        save = {"path": "/api/save", "old": "a", "new": "b"}
        server = Server(routes(**worker))
        code, out = self.prove(server, FIX, save, sends=("GET", "POST"))  # as it is, a worker's write does get out
        self.assertEqual(code, 2, out)
        self.assertEqual([m for m, p, _ in server.seen if p == "/api/save"], ["POST"])  # that one, and none from the changed visit
        self.assertIn("POST /api/save", out)

    def test_a_workers_files(self) -> None:
        worker = {"app.js": (200, "new Worker('/w.js').onmessage=()=>{" + JS + "}", JS_TYPE), "w.js": (200, "importScripts('/w2.js');postMessage(jump)", JS_TYPE),
                  "w2.js": (200, "self.jump=1", JS_TYPE)}
        code, out = self.prove(Server(routes(**worker)), {"path": "/w2.js", "old": "self.jump=1", "new": "throw 1"})
        self.assertEqual((code, self.numbers(out)[1]), (0, [0]), out)
        shared = {**worker, "app.js": (200, JS + ";new SharedWorker('/w.js')", JS_TYPE)}
        code, out = self.prove(Server(routes(**shared)), {"path": "/w2.js", "old": "self.jump=1", "new": "throw 1"})
        self.assertEqual((code, self.numbers(out)[1]), (2, []), out)
        self.assertIn("never asked", out)

    def test_a_commit_that_changed_during_the_trial(self) -> None:
        commits = iter((fixtures.HEAD, fixtures.NEXT))
        code, out = self.prove(Server(routes(healthz=lambda h: healthy(next(commits)))), FIX)
        self.assertEqual(code, 2, out)
        self.assertIn("commit changed", out)

    def test_why_html_is_refused_at_a_private_address(self) -> None:
        """What Chromium itself does. A plain name for this machine stands in for the private address: neither is a secure
        context. If this fails, Chromium has changed, and the refusal may no longer be needed."""
        from playwright.sync_api import sync_playwright
        with Server(routes()) as server, sync_playwright() as pw:
            browser = pw.chromium.launch(chromium_sandbox=True, args=["--host-resolver-rules=MAP app.test 127.0.0.1"])
            self.addCleanup(server.seen.clear)
            for rewritten in ("/", "/app.css"):
                body, ctx = server.routes[rewritten][1], browser.new_context()
                kind = "text/html" if rewritten == "/" else "text/css"
                ctx.route(lambda url: url.endswith(rewritten), lambda route: route.fulfill(status=200, content_type=kind, body=body))
                tab, failed = ctx.new_page(), []
                tab.on("requestfailed", lambda request: failed.append(request.url.rsplit("/", 1)[1]))
                tab.goto(server.base.replace("127.0.0.1", "app.test") + "/", wait_until="load")
                self.assertEqual(sorted(failed), ["app.css", "app.js"] if rewritten == "/" else [])
                ctx.close()
            browser.close()


if __name__ == "__main__":
    unittest.main()
