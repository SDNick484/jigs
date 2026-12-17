"""golive_check.py against a local test server on 127.0.0.1 (an ephemeral port; no other network)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import socket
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
        self.assertIn("GOLIVE_UNSET", err)

    def test_a_header_value_is_never_taken_from_the_command_line(self) -> None:
        err = self.check("https://app.example.com/healthz", "--header", f"X-Token={SECRET}!")
        self.assertNotIn(SECRET, err)


class CopyOfDeployState(unittest.TestCase):
    def test_the_copy_beside_the_script_is_the_one_used(self) -> None:
        self.assertEqual(Path(golive_check.deploy_state.__file__).resolve(), SCRIPT.parent / "deploy_state.py")


if __name__ == "__main__":
    unittest.main()
