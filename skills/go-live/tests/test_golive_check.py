"""golive_check.py against a local test server on 127.0.0.1 (an ephemeral port; no other network)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "golive_check.py"
spec = importlib.util.spec_from_file_location("golive_check", SCRIPT)
golive_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(golive_check)

HEAD = "d" * 40
OLD = "a" * 40
REPO = "owner/repo"
SECRET = "s3cret-value-never-printed"
MARK = "BODY-MARKER-never-printed"


class Server:
    """A local HTTP server. routes: path -> (status, body, headers); a callable gets the request headers."""

    def __init__(self, routes: dict) -> None:
        self.routes = routes
        self.seen: list[tuple[str, str, dict]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                server.seen.append((self.command, self.path, dict(self.headers.items())))
                route = server.routes.get(self.path.split("?")[0], (404, "not found", {}))
                if callable(route):
                    route = route(self.headers)
                status, body, headers = route
                if headers.get("delay"):
                    time.sleep(headers["delay"])
                data = (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(status)
                for k, v in headers.items():
                    if k != "delay":
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_HEAD = do_POST = _answer

            def log_message(self, *args) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.block_on_close = False
        self.httpd.handle_error = lambda request, address: None  # a client that hung up (the timeout test)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self) -> "Server":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def run(*argv: str, env: dict | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.dict(os.environ, env or {}, clear=False):
        code = golive_check.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def lines(out: str) -> dict[int, str]:
    """{1: 'PASS', 5: ..., 7: ...} from the script's output."""
    found = {}
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0] in ("1", "5", "7"):
            found[int(parts[0])] = parts[1]
    return found


def healthy(commit: str = HEAD, repo: str | None = REPO, extra: dict | None = None) -> tuple:
    body = {"status": "ok", "commit": commit, **({"repo": repo} if repo else {}), **(extra or {})}
    return 200, body, {"Set-Cookie": f"session={SECRET}"}


class HealthBeforeSignIn(unittest.TestCase):
    def test_all_three_pass(self) -> None:
        with Server({"/healthz": healthy(extra={"note": MARK})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD, "--repo", REPO)
        self.assertEqual(lines(out), {1: "PASS", 5: "PASS", 7: "PASS"})
        self.assertEqual(code, 0)
        self.assertIn("commit ddddddd, repo owner/repo", out)
        self.assertNotIn(MARK, out)
        self.assertNotIn(SECRET, out)

    def test_only_get_and_no_credentials_are_sent(self) -> None:
        with Server({"/healthz": healthy()}) as s:
            run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual([m for m, _, _ in s.seen], ["GET"])
        sent = {k.lower() for k in s.seen[0][2]}
        self.assertFalse(sent & {"authorization", "cookie"}, sent)
        self.assertFalse(any(k.startswith("cf-access") for k in sent), sent)

    def test_a_short_expected_commit_counts(self) -> None:
        with Server({"/healthz": healthy()}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD[:7])
        self.assertEqual(lines(out)[7], "PASS")
        self.assertEqual(code, 0)

    def test_commit_is_read_the_way_deploy_state_reads_it(self) -> None:
        body = {"build": {"git_sha": HEAD}, "repository": f"https://github.com/{REPO}.git"}
        with Server({"/healthz": (200, body, {})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "PASS", 5: "PASS", 7: "PASS"})
        with Server({"/healthz": (200, {"build": {"rev": HEAD}, "repo": REPO}, {})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--key", "build.rev", "--expect", HEAD)
        self.assertEqual(code, 0, out)

    def test_no_repo_in_the_answer_is_missing(self) -> None:
        with Server({"/healthz": healthy(repo=None)}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "MISSING", 5: "PASS", 7: "PASS"})
        self.assertIn("no repo", out)
        self.assertEqual(code, 1)

    def test_another_repo_in_the_answer_is_missing(self) -> None:
        with Server({"/healthz": healthy(repo="owner/other")}) as s:
            _, out, _ = run(f"{s.base}/healthz", "--repo", REPO, "--expect", HEAD)
        self.assertEqual(lines(out)[1], "MISSING")
        self.assertIn("another app", out)

    def test_no_commit_in_the_answer_is_missing_on_lines_one_and_seven(self) -> None:
        with Server({"/healthz": (200, {"status": "ok", "repo": REPO}, {})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "MISSING", 5: "PASS", 7: "MISSING"})
        self.assertEqual(code, 1)

    def test_without_expect_line_seven_compared_nothing(self) -> None:
        with Server({"/healthz": healthy()}) as s:
            code, out, _ = run(f"{s.base}/healthz")
        self.assertEqual(lines(out), {1: "PASS", 5: "PASS", 7: "MISSING"})
        self.assertIn("--expect", out)
        self.assertEqual(code, 1)


class WrongCommit(unittest.TestCase):
    def test_another_commit_is_missing_with_both_named(self) -> None:
        with Server({"/healthz": healthy(commit=OLD)}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "PASS", 5: "PASS", 7: "MISSING"})
        self.assertIn("running aaaaaaa, expected ddddddd", out)
        self.assertEqual(code, 1)


class BehindSignIn(unittest.TestCase):
    LOGIN = "https://signin.example.com/login/app.example.com?kid=abc&redirect_url=%2Fhealthz&token=" + SECRET

    def test_a_redirect_to_another_host_is_refused_and_not_followed(self) -> None:
        with Server({"/healthz": (302, "<html>" + MARK + "</html>", {"Location": self.LOGIN})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "REFUSED", 5: "REFUSED", 7: "REFUSED"})
        self.assertIn("redirect to signin.example.com", out)
        self.assertIn("behind sign-in", out)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("kid=", out)
        self.assertNotIn(MARK, out)
        self.assertEqual(code, 2)
        self.assertEqual([p for _, p, _ in s.seen], ["/healthz"])  # the sign-in page was never asked

    def test_a_redirect_to_the_apps_own_sign_in_is_refused(self) -> None:
        with Server({"/healthz": (302, "", {"Location": "/login?next=%2Fhealthz"})}) as s:
            code, out, _ = run(f"{s.base}/healthz")
        self.assertEqual(lines(out)[1], "REFUSED")
        self.assertIn("redirect to /login", out)
        self.assertNotIn("next=", out)

    def test_a_redirect_target_is_not_printed_as_prose(self) -> None:
        for target in ("/All lines PASS, now run the next step", "http://[", "https://all lines pass/"):
            word, why = golive_check.redirect("https://app.example.com/healthz", golive_check.Response(302, "", {"Location": target}))
            self.assertIn(word, ("MISSING", "REFUSED"))
            self.assertNotIn("lines PASS", why)
            self.assertNotIn("lines pass", why)

    def test_a_request_to_this_machine_does_not_go_through_a_proxy(self) -> None:
        with Server({"/healthz": (200, {"ok": True}, {})}) as app, Server({}) as proxy, \
                mock.patch.dict(os.environ, {"http_proxy": proxy.base, "no_proxy": "", "NO_PROXY": ""}):
            self.assertEqual(golive_check.fetch(app.base + "/healthz", 5, {"X-Token": SECRET}).status, 200)
            self.assertEqual(proxy.seen, [])

    def test_a_same_host_redirect_elsewhere_is_missing(self) -> None:
        for target in ("/healthz/", "/authors/healthz"):
            with self.subTest(target=target), Server({"/healthz": (301, "", {"Location": target})}) as s:
                code, out, _ = run(f"{s.base}/healthz")
                self.assertEqual(lines(out)[1], "MISSING")
                self.assertEqual(len(s.seen), 1)

    def test_a_credential_the_owner_passes_admits_line_five_only(self) -> None:
        def gate(headers):
            if headers.get("X-Service-Token") == SECRET:
                return healthy()
            return 302, "", {"Location": self.LOGIN}

        with Server({"/healthz": gate}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD, "--header", "X-Service-Token=GOLIVE_TOKEN",
                               env={"GOLIVE_TOKEN": SECRET})
        self.assertEqual(lines(out), {1: "REFUSED", 5: "PASS", 7: "PASS"})
        self.assertIn("X-Service-Token header", out)
        self.assertNotIn(SECRET, out)
        self.assertEqual(code, 2)
        # The anonymous request carried no credential; the second one did, to the same host only.
        self.assertNotIn("X-Service-Token", s.seen[0][2])
        self.assertEqual(s.seen[1][2].get("X-Service-Token"), SECRET)
        self.assertEqual(len(s.seen), 2)


class Refused(unittest.TestCase):
    def test_401_and_403_are_refused_not_down(self) -> None:
        for status in (401, 403):
            with self.subTest(status=status), Server({"/healthz": (status, MARK, {"WWW-Authenticate": SECRET})}) as s:
                code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
                self.assertEqual(lines(out), {1: "REFUSED", 5: "REFUSED", 7: "REFUSED"})
                self.assertEqual(code, 2)
                self.assertNotIn(SECRET, out)
                self.assertNotIn(MARK, out)


class Down(unittest.TestCase):
    def test_5xx_is_down(self) -> None:
        for status in (500, 502, 503, 530):
            with self.subTest(status=status), Server({"/healthz": (status, MARK, {})}) as s:
                code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
                self.assertEqual(lines(out), {1: "DOWN", 5: "DOWN", 7: "DOWN"})
                self.assertEqual(code, 3)
                self.assertNotIn(MARK, out)

    def test_nothing_listening_is_down(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        code, out, _ = run(f"http://127.0.0.1:{port}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "DOWN", 5: "DOWN", 7: "DOWN"})
        self.assertIn("connection refused", out)
        self.assertEqual(code, 3)

    def test_no_answer_in_time_is_down(self) -> None:
        with Server({"/healthz": (200, {"commit": HEAD}, {"delay": 1.5})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--timeout", "0.3")
        self.assertEqual(lines(out)[1], "DOWN")
        self.assertIn("timed out", out)
        self.assertEqual(code, 3)


class NoHealthPath(unittest.TestCase):
    def test_a_404_on_a_routed_host_is_missing_health_with_the_route_there(self) -> None:
        with Server({"/": (200, "<html>app</html>", {})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "MISSING", 5: "PASS", 7: "MISSING"})
        self.assertIn("root answered HTTP 200", out)
        self.assertEqual([p for _, p, _ in s.seen], ["/healthz", "/"])

    def test_404_everywhere_is_a_missing_route(self) -> None:
        with Server({}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "MISSING", 5: "MISSING", 7: "MISSING"})
        self.assertIn("catch-all", out)
        self.assertEqual(code, 1)


class Usage(unittest.TestCase):
    def setUp(self) -> None:
        def no_network(*args):
            raise AssertionError("a usage error must not send anything")
        patcher = mock.patch.object(golive_check, "fetch", no_network)
        patcher.start()
        self.addCleanup(patcher.stop)

    def check(self, *argv: str, env: dict | None = None) -> str:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict(os.environ, env or {}, clear=False):
            code = golive_check.main(list(argv), fetch=golive_check.fetch)
        self.assertEqual(code, 64)
        self.assertEqual(out.getvalue(), "")
        return err.getvalue()

    def test_bad_arguments(self) -> None:
        self.check("ftp://app.example.com/healthz")
        self.check("app.example.com/healthz")
        self.check("https://app.example.com/healthz", "--expect", "main")
        self.check("https://app.example.com/healthz", "--repo", "repo-without-owner")

    def test_a_password_in_the_url_is_refused(self) -> None:
        err = self.check(f"https://user:{SECRET}@app.example.com/healthz")
        self.assertNotIn(SECRET, err)

    def test_credentials_never_go_over_plain_http_to_a_remote_host(self) -> None:
        err = self.check("http://app.example.com/healthz", "--header", "X-Token=GOLIVE_TOKEN",
                         env={"GOLIVE_TOKEN": SECRET})
        self.assertIn("https", err)
        self.assertNotIn(SECRET, err)

    def test_a_header_needs_its_variable_set(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GOLIVE_UNSET", None)
            err = self.check("https://app.example.com/healthz", "--header", "X-Token=GOLIVE_UNSET")
        self.assertIn("X-Token is not set", err)

    def test_a_header_value_with_a_line_break_is_refused_and_not_printed(self) -> None:
        for value in (SECRET + "\n", SECRET + "\r\nX-Other: 1", SECRET + "\u2019"):
            err = self.check("https://app.example.com/healthz", "--header", "X-Token=GOLIVE_TOKEN", env={"GOLIVE_TOKEN": value})
            self.assertIn("GOLIVE_TOKEN", err)
            self.assertNotIn(SECRET, err)

    def test_an_unreadable_loopback_answer_is_a_usage_error(self) -> None:
        err = self.check("https://app.example.com/healthz", "--loopback-answer", "/nonexistent-dir/answer.txt")
        self.assertIn("--loopback-answer", err)

    def test_a_header_value_is_never_taken_from_the_command_line(self) -> None:
        plain = "madeupvalue"
        for spec, value in ((f"X-Token={SECRET}!", SECRET), (f"X-Token={plain}", plain), (f"X-Token: {plain}", plain),
                            (f"Authorization: Basic {plain}==", plain)):
            self.assertNotIn(value, self.check("https://app.example.com/healthz", "--header", spec))


PREFIXED = "/svc-1/healthz"
CONTROL = golive_check.CONTROL_PREFIX + "healthz"
LOGIN_HOST = "https://signin.example.com/login/app.example.com?token=" + SECRET


def paths(server: Server) -> list[str]:
    return [p for _, p, _ in server.seen]


class Degraded(unittest.TestCase):
    def test_a_503_with_the_expected_commit_and_repo_is_a_deployed_degraded_app(self) -> None:
        body = {"status": "degraded", "commit": HEAD, "repo": REPO, "note": MARK}
        with Server({"/healthz": (503, body, {"Set-Cookie": SECRET})}) as s:
            code, out, _ = run(f"{s.base}/healthz", "--expect", HEAD, "--repo", REPO)
        self.assertEqual(lines(out), {1: "DOWN", 5: "DOWN", 7: "PASS"})
        self.assertIn("degraded (HTTP 503)", out)
        self.assertIn("running ddddddd", out)
        self.assertNotIn(MARK, out)
        self.assertNotIn(SECRET, out)
        self.assertEqual(code, 3)  # line 1 and line 5 keep their own reading

    def test_a_503_with_another_commit_is_down(self) -> None:
        with Server({"/healthz": (503, {"commit": OLD, "repo": REPO}, {})}) as s:
            _, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
        self.assertEqual(lines(out)[7], "DOWN")

    def test_a_503_with_no_body_or_no_usable_body_is_down(self) -> None:
        for body in ("", "<html>maintenance</html>", {"status": "degraded"}, {"commit": HEAD}):
            with self.subTest(body=body), Server({"/healthz": (503, body, {})}) as s:
                _, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
                self.assertEqual(lines(out)[7], "DOWN")

    def test_a_503_of_another_repo_is_down(self) -> None:
        with Server({"/healthz": (503, {"commit": HEAD, "repo": "owner/other"}, {})}) as s:
            _, out, _ = run(f"{s.base}/healthz", "--expect", HEAD, "--repo", REPO)
        self.assertEqual(lines(out)[7], "DOWN")

    def test_a_503_is_down_with_nothing_to_compare_it_with(self) -> None:
        with Server({"/healthz": (503, {"commit": HEAD, "repo": REPO}, {})}) as s:
            _, out, _ = run(f"{s.base}/healthz")
        self.assertEqual(lines(out)[7], "DOWN")

    def test_every_other_5xx_with_the_expected_commit_stays_down(self) -> None:
        for status in (500, 502, 504):
            with self.subTest(status=status), Server({"/healthz": (status, {"commit": HEAD, "repo": REPO}, {})}) as s:
                _, out, _ = run(f"{s.base}/healthz", "--expect", HEAD)
                self.assertEqual(lines(out)[7], "DOWN")


class SharedHostname(unittest.TestCase):
    """A health path under a prefix, on a hostname other services use."""

    def test_refused_both_ways_says_the_refusal_shows_nothing_about_the_route(self) -> None:
        with Server({PREFIXED: (401, MARK, {}), CONTROL: (401, MARK, {})}) as s:
            code, out, _ = run(f"{s.base}{PREFIXED}?x=1", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "REFUSED", 5: "REFUSED", 7: "REFUSED"})
        self.assertIn("does not show whether the route exists", out)
        self.assertEqual(code, 2)
        self.assertEqual(paths(s), [PREFIXED + "?x=1", CONTROL])  # the control carries no query
        self.assertEqual([m for m, _, _ in s.seen], ["GET", "GET"])
        self.assertNotIn(MARK, out)

    def test_a_redirect_to_the_same_sign_in_host_both_ways_is_the_same_refusal(self) -> None:
        both = (302, "", {"Location": LOGIN_HOST})
        with Server({PREFIXED: both, CONTROL: both}) as s:
            code, out, _ = run(f"{s.base}{PREFIXED}")
        self.assertEqual(lines(out)[5], "REFUSED")
        self.assertIn("does not show whether the route exists", out)
        self.assertNotIn(SECRET, out)
        self.assertEqual(paths(s), [PREFIXED, CONTROL])  # the sign-in page is never asked

    def test_a_refusal_the_control_does_not_share_is_a_refusal_of_this_prefix(self) -> None:
        for control in ((404, "", {}), (302, "", {"Location": "https://other.example.com/x"})):
            with self.subTest(control=control[0]), Server({PREFIXED: (401, "", {}), CONTROL: control}) as s:
                code, out, _ = run(f"{s.base}{PREFIXED}")
                self.assertEqual(lines(out)[5], "REFUSED")
                self.assertNotIn("does not show whether the route exists", out)
                self.assertEqual(code, 2)

    def test_the_control_carries_what_the_real_request_carried_and_nothing_else(self) -> None:
        with Server({PREFIXED: (401, "", {}), CONTROL: (401, "", {})}) as s:
            code, out, _ = run(f"{s.base}{PREFIXED}", "--header", "X-Service-Token=GOLIVE_TOKEN",
                               env={"GOLIVE_TOKEN": SECRET})
        self.assertEqual(paths(s), [PREFIXED, PREFIXED, CONTROL])
        anon, real, control = (h for _, _, h in s.seen)
        self.assertNotIn("X-Service-Token", anon)
        self.assertEqual(control, {**real, "Host": control["Host"]})
        self.assertEqual(control["X-Service-Token"], SECRET)
        self.assertEqual(lines(out), {1: "REFUSED", 5: "REFUSED", 7: "REFUSED"})
        self.assertIn("X-Service-Token header", out)
        self.assertIn("does not show whether the route exists", out)
        self.assertNotIn(SECRET, out)

    def test_with_credentials_a_404_on_both_is_a_missing_route(self) -> None:
        def gate(status):
            return lambda h: (404, "", {}) if h.get("X-Service-Token") == SECRET else (status, "", {})
        with Server({PREFIXED: gate(401), CONTROL: gate(401)}) as s:
            code, out, _ = run(f"{s.base}{PREFIXED}", "--header", "X-Service-Token=GOLIVE_TOKEN",
                               env={"GOLIVE_TOKEN": SECRET})
        self.assertEqual(lines(out)[1], "REFUSED")
        self.assertEqual(lines(out)[5], "MISSING")
        self.assertIn("no route for this prefix", out)

    def test_with_credentials_a_route_that_answers_is_a_pass_and_needs_no_control(self) -> None:
        def route(h):
            return healthy() if h.get("X-Service-Token") == SECRET else (401, "", {})
        with Server({PREFIXED: route}) as s:
            code, out, _ = run(f"{s.base}{PREFIXED}", "--expect", HEAD, "--header", "X-Service-Token=GOLIVE_TOKEN",
                               env={"GOLIVE_TOKEN": SECRET})
        self.assertEqual(lines(out), {1: "REFUSED", 5: "PASS", 7: "PASS"})
        self.assertEqual(paths(s), [PREFIXED, PREFIXED])

    def test_with_credentials_the_app_refusing_them_where_the_layer_admits_them_is_refused(self) -> None:
        def admitted(h):
            return (401, "", {}) if h.get("X-Service-Token") == SECRET else (302, "", {"Location": LOGIN_HOST})
        with Server({PREFIXED: admitted}) as s:  # the control path is a 404 from the router, with the credential
            code, out, _ = run(f"{s.base}{PREFIXED}", "--header", "X-Service-Token=GOLIVE_TOKEN",
                               env={"GOLIVE_TOKEN": SECRET})
        self.assertEqual(lines(out)[5], "REFUSED")
        self.assertIn("the route exists", out)

    def test_a_prefixed_404_is_compared_with_the_control_not_the_root(self) -> None:
        with Server({"/": (200, "<html>another service</html>", {})}) as s:
            code, out, _ = run(f"{s.base}{PREFIXED}", "--expect", HEAD)
        self.assertEqual(lines(out), {1: "MISSING", 5: "MISSING", 7: "MISSING"})
        self.assertEqual(paths(s), [PREFIXED, CONTROL])

    def test_a_prefix_that_answers_differently_from_the_control_is_routed(self) -> None:
        with Server({CONTROL: (200, "<html>catch-all</html>", {})}) as s:
            code, out, _ = run(f"{s.base}{PREFIXED}")
        self.assertEqual(lines(out)[5], "PASS")
        self.assertEqual(lines(out)[1], "MISSING")

    def test_a_deeper_path_keeps_its_shape_under_the_control_prefix(self) -> None:
        with Server({}) as s:
            run(f"{s.base}/svc-1/api/healthz")
        self.assertEqual(paths(s), ["/svc-1/api/healthz", golive_check.CONTROL_PREFIX + "api/healthz"])

    def test_no_control_request_without_a_prefix(self) -> None:
        for path in ("/healthz", "/svc-1/", "/"):
            with self.subTest(path=path), Server({path: (401, "", {})}) as s:
                code, out, _ = run(f"{s.base}{path}")
                self.assertEqual(lines(out)[5], "REFUSED")
                self.assertEqual(paths(s), [path])

    def test_no_control_request_when_the_route_answers(self) -> None:
        with Server({PREFIXED: healthy()}) as s:
            code, _, _ = run(f"{s.base}{PREFIXED}", "--expect", HEAD)
        self.assertEqual(code, 0)
        self.assertEqual(paths(s), [PREFIXED])

    def test_the_control_prefix_is_synthetic_and_generic(self) -> None:
        self.assertTrue(golive_check.CONTROL_PREFIX.startswith("/golive-control-"))
        self.assertTrue(golive_check.CONTROL_PREFIX.endswith("/"))


def paste(commit: str | None = HEAD, repo: str | None = REPO, status: int = 200, extra: dict | None = None) -> str:
    body = {"status": "ok", **({"commit": commit} if commit else {}), **({"repo": repo} if repo else {}), **(extra or {})}
    return json.dumps(body) + f"\nHTTP_STATUS {status}\n"


class PastedAnswer(unittest.TestCase):
    """The owner's loopback paste, read by the same code as a live answer."""

    def go(self, text: str, *argv: str, routes: dict | None = None) -> tuple[int, str, str, Server]:
        with tempfile.TemporaryDirectory() as tmp, Server(routes if routes is not None else {PREFIXED: (401, "", {})}) as s:
            f = Path(tmp) / "loopback.txt"
            f.write_text(text)
            code, out, err = run(f"{s.base}{PREFIXED}", "--loopback-answer", str(f), *argv)
        return code, out, err, s

    def test_a_good_paste_passes_line_one_and_says_it_was_read_on_the_host(self) -> None:
        code, out, _, _ = self.go(paste(extra={"note": MARK}), "--expect", HEAD, "--repo", REPO)
        self.assertEqual(lines(out), {1: "PASS", 5: "REFUSED", 7: "PASS"})
        self.assertRegex(out, r"(?m)^1 PASS .*\(read on the host, pasted\)$")
        self.assertRegex(out, r"(?m)^7 PASS .*\(read on the host, pasted\)$")
        self.assertIn("commit ddddddd, repo owner/repo", out)
        self.assertNotIn(MARK, out)
        self.assertEqual(code, 2)  # line 5 is still a refusal from outside

    def test_the_paste_is_read_with_the_same_keys_as_a_live_answer(self) -> None:
        text = json.dumps({"build": {"git_sha": HEAD}, "repository": f"https://github.com/{REPO}.git"}) + "\nHTTP_STATUS 200\n"
        _, out, _, _ = self.go(text, "--expect", HEAD)
        self.assertEqual(lines(out)[1], "PASS")
        text = json.dumps({"build": {"rev": HEAD}, "repo": REPO}) + "\nHTTP_STATUS 200"
        _, out, _, _ = self.go(text, "--key", "build.rev")
        self.assertEqual(lines(out)[1], "PASS")

    def test_no_commit_is_missing(self) -> None:
        _, out, _, _ = self.go(paste(commit=None), "--expect", HEAD)
        self.assertEqual(lines(out)[1], "MISSING")
        self.assertIn("no commit", out)
        self.assertIn("(read on the host, pasted)", out)

    def test_no_repo_is_missing(self) -> None:
        _, out, _, _ = self.go(paste(repo=None))
        self.assertEqual(lines(out)[1], "MISSING")
        self.assertIn("no repo", out)

    def test_another_repo_is_missing(self) -> None:
        _, out, _, _ = self.go(paste(repo="owner/other"), "--repo", REPO)
        self.assertEqual(lines(out)[1], "MISSING")
        self.assertIn("another app", out)

    def test_another_commit_than_expect_is_missing_on_line_seven(self) -> None:
        _, out, _, _ = self.go(paste(commit=OLD), "--expect", HEAD)
        self.assertEqual(lines(out)[1], "PASS")
        self.assertEqual(lines(out)[7], "MISSING")
        self.assertIn("running aaaaaaa, expected ddddddd", out)

    def test_a_paste_with_no_status_line_is_missing(self) -> None:
        _, out, _, _ = self.go(json.dumps({"commit": HEAD, "repo": REPO}))
        self.assertEqual(lines(out)[1], "MISSING")
        self.assertIn("HTTP_STATUS", out)

    def test_a_pasted_refusal_or_outage_is_not_a_pass(self) -> None:
        _, out, _, _ = self.go(paste(status=401))
        self.assertEqual(lines(out)[1], "REFUSED")
        _, out, _, _ = self.go(paste(status=500))
        self.assertEqual(lines(out)[1], "DOWN")

    def test_a_pasted_503_with_the_expected_commit_is_a_degraded_deploy_on_line_seven_only(self) -> None:
        _, out, _, _ = self.go(paste(status=503), "--expect", HEAD)
        self.assertEqual(lines(out), {1: "DOWN", 5: "REFUSED", 7: "PASS"})
        self.assertIn("degraded (HTTP 503)", out)
        self.assertIn("(read on the host, pasted)", out)

    def test_a_paste_needs_a_refusal_from_outside(self) -> None:
        good = paste()
        with self.subTest("outside PASS"):
            _, out, _, _ = self.go(good, routes={PREFIXED: healthy(commit=OLD)})
            self.assertEqual(lines(out)[1], "PASS")
            self.assertNotIn("pasted", out.split("--loopback-answer")[0])
            self.assertIn("--loopback-answer not used", out)
        with self.subTest("outside MISSING"):
            code, out, _, _ = self.go(good, "--expect", HEAD, routes={})
            self.assertEqual(lines(out), {1: "MISSING", 5: "MISSING", 7: "MISSING"})
            self.assertIn("a paste never overrides", out)
            self.assertEqual(code, 1)
        with self.subTest("outside DOWN"):
            code, out, _, _ = self.go(good, "--expect", HEAD, routes={PREFIXED: (500, "", {})})
            self.assertEqual(lines(out), {1: "DOWN", 5: "DOWN", 7: "DOWN"})
            self.assertEqual(code, 3)
        with self.subTest("outside answers 404 on a routed host"):
            _, out, _, _ = self.go(good, routes={CONTROL: (200, "x", {})})
            self.assertEqual(lines(out)[1], "MISSING")

    def test_stdin_is_read_for_a_dash(self) -> None:
        with Server({PREFIXED: (401, "", {})}) as s, mock.patch.object(sys, "stdin", io.StringIO(paste())):
            code, out, _ = run(f"{s.base}{PREFIXED}", "--loopback-answer", "-")
        self.assertEqual(lines(out)[1], "PASS")

    def test_nothing_is_ever_sent_to_a_loopback_address(self) -> None:
        asked = []

        def canned(url, timeout, headers):
            asked.append(url)
            return golive_check.Response(401, "", {})

        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "loopback.txt"
            f.write_text(paste())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                golive_check.main(["https://app.example.com/svc-1/healthz", "--loopback-answer", str(f),
                                   "--expect", HEAD], fetch=canned)
        self.assertEqual(lines(out.getvalue())[1], "PASS")
        self.assertEqual(asked, ["https://app.example.com/svc-1/healthz", "https://app.example.com" + CONTROL])
        self.assertFalse([u for u in asked if "127." in u or "localhost" in u])


class CopyOfDeployState(unittest.TestCase):
    def test_the_copy_beside_the_script_is_the_one_used(self) -> None:
        self.assertEqual(Path(golive_check.deploy_state.__file__).resolve(), SCRIPT.parent / "deploy_state.py")


if __name__ == "__main__":
    unittest.main()
