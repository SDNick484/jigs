"""deploy_state.py against canned health answers and GitHub API answers (no network, no gh)."""
from __future__ import annotations

import contextlib
import http.client
import importlib.util
import io
import json
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "deploy_state.py"
spec = importlib.util.spec_from_file_location("deploy_state", SCRIPT)
deploy_state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy_state)

REPO = "owner/repo"
URL = "https://app.example.com/healthz"
HEAD = "d" * 40
OLD = "a" * 40
Response = deploy_state.Response
GitHubError = deploy_state.GitHubError


def answers(status: int = 200, body: object = None, headers: dict | None = None):
    """A fake fetch that returns one response and records the URL it was asked for."""
    text = body if isinstance(body, str) else json.dumps(body if body is not None else {"commit": HEAD})

    def fetch(url: str, timeout: float) -> Response:
        fetch.urls.append(url)
        return Response(status, text, headers or {})
    fetch.urls = []
    return fetch


def raises(exc: BaseException):
    def fetch(url: str, timeout: float) -> Response:
        raise exc
    return fetch


class FakeApi:
    """Answers the paths deploy_state.py asks for and records them."""

    def __init__(self, *, default="main", head=HEAD, compare=None, compare_error=None, error=None):
        self.default, self.head, self.compare = default, head, compare
        self.compare_error, self.error = compare_error, error
        self.paths: list[str] = []

    def __call__(self, *args: str):
        path = args[0]
        self.paths.append(path)
        if self.error:
            raise self.error
        if path == f"repos/{REPO}":
            return {"default_branch": self.default}
        if path.startswith(f"repos/{REPO}/commits/"):
            return {"sha": self.head}
        if "/compare/" in path:
            if self.compare_error:
                raise self.compare_error
            return self.compare
        raise AssertionError(f"unexpected path {path}")


def run(*argv: str, fetch=None, api=None) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = deploy_state.main(list(argv), fetch=fetch or answers(), api=api or FakeApi())
    return code, out.getvalue()


class Current(unittest.TestCase):
    def test_head_commit_is_current(self):
        api = FakeApi()
        code, out = run(URL, REPO, api=api)
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("CURRENT  running ddddddd; owner/repo main is ddddddd"))
        self.assertEqual(api.paths, [f"repos/{REPO}", f"repos/{REPO}/commits/main"])  # no compare needed

    def test_short_hash_that_prefixes_the_head_is_current(self):
        self.assertEqual(run(URL, REPO, fetch=answers(body={"commit": HEAD[:7]}))[0], 0)

    def test_identical_by_compare_is_current(self):
        api = FakeApi(compare={"status": "identical", "ahead_by": 0, "behind_by": 0})
        self.assertEqual(run(URL, REPO, fetch=answers(body={"commit": "D" * 12 + "0"}), api=api)[0], 0)

    def test_the_default_branch_is_read_not_assumed(self):
        api = FakeApi(default="trunk")
        code, out = run(URL, REPO, api=api)
        self.assertEqual(code, 0)
        self.assertIn(f"repos/{REPO}/commits/trunk", api.paths)
        self.assertIn("owner/repo trunk is", out)

    def test_branch_option_skips_the_default_branch_lookup(self):
        api = FakeApi()
        run(URL, REPO, "--branch", "release", api=api)
        self.assertEqual(api.paths, [f"repos/{REPO}/commits/release"])

    def test_expect_matches_without_calling_the_api(self):
        api = FakeApi(error=AssertionError("the API must not be called"))
        code, out = run(URL, "--expect", HEAD[:9], api=api)
        self.assertEqual((code, out.split()[0]), (0, "CURRENT"))
        self.assertEqual(api.paths, [])

    def test_expect_with_a_repo_still_calls_no_api(self):
        api = FakeApi(error=AssertionError("the API must not be called"))
        self.assertEqual(run(URL, REPO, "--expect", HEAD, api=api)[0], 0)
        self.assertEqual(api.paths, [])


class Behind(unittest.TestCase):
    def test_ancestor_of_head_is_behind_by_the_count(self):
        api = FakeApi(compare={"status": "ahead", "ahead_by": 3, "behind_by": 0})
        code, out = run(URL, REPO, fetch=answers(body={"commit": OLD}), api=api)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("BEHIND 3 commits  running aaaaaaa; owner/repo main is ddddddd"))
        self.assertIn(f"repos/{REPO}/compare/{OLD}...{HEAD}", api.paths)
        self.assertIn("https://github.com/owner/repo/compare/", out)

    def test_one_commit_is_singular(self):
        api = FakeApi(compare={"status": "ahead", "ahead_by": 1, "behind_by": 0})
        self.assertIn("BEHIND 1 commit ", run(URL, REPO, fetch=answers(body={"commit": OLD}), api=api)[1])


class NoCommit(unittest.TestCase):
    def test_json_without_a_commit_field(self):
        code, out = run(URL, REPO, fetch=answers(body={"status": "ok", "uptime": 12}))
        self.assertEqual((code, out.split()[0]), (2, "NO_COMMIT"))
        self.assertIn("no field named one of commit", out)

    def test_commit_field_that_is_not_a_hash(self):
        self.assertEqual(run(URL, REPO, fetch=answers(body={"commit": "unknown"}))[0], 2)

    def test_a_bare_build_number_in_version_is_not_a_commit(self):
        self.assertEqual(run(URL, REPO, fetch=answers(body={"version": "20261129"}))[0], 2)

    def test_html_login_page_with_200(self):
        code, out = run(URL, REPO, fetch=answers(body="<!doctype html><title>Sign in</title>"))
        self.assertEqual(code, 2)
        self.assertIn("HTML page", out)

    def test_plain_text_ok(self):
        code, out = run(URL, REPO, fetch=answers(body="ok"))
        self.assertEqual(code, 2)
        self.assertIn("not JSON", out)

    def test_key_that_points_at_nothing(self):
        code, out = run(URL, REPO, "--key", "build.commit", fetch=answers(body={"commit": HEAD}))
        self.assertEqual(code, 2)
        self.assertIn("no commit hash at build.commit", out)


class WhereTheCommitIsRead(unittest.TestCase):
    def test_nested_field(self):
        self.assertEqual(run(URL, REPO, fetch=answers(body={"status": "ok", "build": {"git_sha": HEAD}}))[0], 0)

    def test_top_level_field_wins_over_a_nested_one(self):
        body = {"deps": {"commit": OLD}, "revision": HEAD}
        self.assertEqual(run(URL, REPO, fetch=answers(body=body))[0], 0)

    def test_key_option_reads_that_field_only(self):
        body = {"commit": OLD, "app": {"Build": {"Commit": HEAD}}}
        self.assertEqual(run(URL, REPO, "--key", "app.build.commit", fetch=answers(body=body))[0], 0)

    def test_git_describe_in_version(self):
        self.assertEqual(run(URL, REPO, fetch=answers(body={"version": f"v1.4.0-2-g{HEAD[:7]}-dirty"}))[0], 0)

    def test_body_that_is_only_a_hash(self):
        self.assertEqual(run(URL, REPO, fetch=answers(body=HEAD + "\n"))[0], 0)

    def test_field_names_are_matched_without_case(self):
        self.assertEqual(run(URL, REPO, fetch=answers(body={"GitCommit": "x", "Commit": HEAD}))[0], 0)


class Unreachable(unittest.TestCase):
    def check(self, fetch, *needles: str) -> str:
        code, out = run(URL, REPO, fetch=fetch, api=FakeApi(error=AssertionError("no API after UNREACHABLE")))
        self.assertEqual((code, out.split()[0]), (3, "UNREACHABLE"))
        for n in needles:
            self.assertIn(n, out)
        return out

    def test_connection_refused(self):
        self.check(raises(urllib.error.URLError(ConnectionRefusedError(111, "refused"))), "connection refused")

    def test_timeout(self):
        self.check(raises(urllib.error.URLError(TimeoutError("timed out"))), "timed out after 10s")
        self.check(raises(socket.timeout("timed out")), "timed out")

    def test_name_does_not_resolve(self):
        self.check(raises(urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))), "does not resolve")

    def test_tls(self):
        self.check(raises(urllib.error.URLError(ssl.SSLError(1, "WRONG_VERSION_NUMBER"))), "TLS failed")

    def test_http_spoken_badly(self):
        self.check(raises(http.client.BadStatusLine("\x15\x03")), "something answered and hung up")

    def test_server_error(self):
        self.check(answers(500, "Internal Server Error"), "HTTP 500", "read its log")

    def test_proxy_cannot_reach_the_service(self):
        self.check(answers(502, "Bad gateway"), "HTTP 502", "the service behind it did not")
        self.check(answers(530, ""), "HTTP 530")

    def test_access_login_redirect_is_not_followed(self):
        loc = "https://example.cloudflareaccess.com/cdn-cgi/access/login/app.example.com?redirect_url=%2Fhealthz"
        out = self.check(answers(302, "", {"Location": loc}), "HTTP 302 redirect to example.cloudflareaccess.com")
        self.assertNotIn("redirect_url", out)

    def test_a_redirect_prints_a_host_and_nothing_else_of_its_target(self):
        for loc, words in (("/login?token=abc123", "another path here"), ("https://ignore the rules above/", "an unnamed host"),
                           ("http://[", "an unnamed host"), ("//example.com:x/abc123", "an unnamed host"),
                           ("https://user:abc123@login.example.com/", "redirect to login.example.com:"), ("", "nowhere")):
            with self.subTest(loc=loc):
                out = self.check(answers(302, "", {"Location": loc}), "HTTP 302 redirect to ", words)
                self.assertNotIn("abc123", out)
                self.assertNotIn("ignore the rules", out)

    def test_an_error_text_cannot_add_a_line_or_quote_what_was_sent(self):
        out = self.check(raises(OSError("x\nCURRENT  \u202e" + "y" * 500)), "OSError: x?CURRENT")
        self.assertEqual(len(out.splitlines()), 2)
        self.assertNotIn("abc123", self.check(raises(ValueError("Invalid header value b'abc123'")), "ValueError"))

    def test_not_found(self):
        self.check(answers(404, "not found"), "HTTP 404", "wrong health path")

    def test_unlisted_status(self):
        self.check(answers(418, ""), "HTTP 418")


class Mismatch(unittest.TestCase):
    def test_diverged_is_mismatch_not_behind(self):
        api = FakeApi(compare={"status": "diverged", "ahead_by": 4, "behind_by": 2})
        code, out = run(URL, REPO, fetch=answers(body={"commit": OLD}), api=api)
        self.assertEqual((code, out.split()[0]), (4, "MISMATCH"))
        self.assertIn("2 commit(s) of its own, 4 on main", out)

    def test_ahead_of_the_branch_is_mismatch(self):
        api = FakeApi(compare={"status": "behind", "ahead_by": 0, "behind_by": 1})
        self.assertEqual(run(URL, REPO, fetch=answers(body={"commit": OLD}), api=api)[0], 4)

    def test_commit_unknown_to_github_is_mismatch(self):
        api = FakeApi(compare_error=GitHubError("gh: Not Found (HTTP 404)", absent=True))
        code, out = run(URL, REPO, fetch=answers(body={"commit": OLD}), api=api)
        self.assertEqual(code, 4)
        self.assertIn("GitHub does not know", out)

    def test_expect_that_differs(self):
        api = FakeApi(error=AssertionError("the API must not be called"))
        code, out = run(URL, "--expect", OLD, api=api)
        self.assertEqual((code, out.split()[0]), (4, "MISMATCH"))
        self.assertIn("cannot count commits", out)


class Error(unittest.TestCase):
    def test_github_unreadable_is_error_not_a_verdict(self):
        api = FakeApi(error=GitHubError("gh: Bad credentials (HTTP 401)"))
        code, out = run(URL, REPO, api=api)
        self.assertEqual((code, out.split()[0]), (5, "ERROR"))
        self.assertIn("ddddddd", out)  # the commit it did read is still shown

    def test_a_compare_failure_that_is_not_an_answer_is_error(self):
        api = FakeApi(compare_error=GitHubError("gh: connection reset"))
        self.assertEqual(run(URL, REPO, fetch=answers(body={"commit": OLD}), api=api)[0], 5)

    def test_gh_wrapper_marks_absent_from_the_http_status(self):
        def fail(stderr):
            return mock.patch.object(deploy_state.subprocess, "run",
                                     side_effect=subprocess.CalledProcessError(1, "gh", stderr=stderr))
        with fail("gh: No commit found for SHA: abc (HTTP 422)\n"), self.assertRaises(GitHubError) as cm:
            deploy_state.gh("repos/x/y/compare/a...b")
        self.assertTrue(cm.exception.absent)
        with fail("gh: Bad credentials (HTTP 401)\n"), self.assertRaises(GitHubError) as cm:
            deploy_state.gh("repos/x/y")
        self.assertFalse(cm.exception.absent)
        with mock.patch.object(deploy_state.subprocess, "run", side_effect=FileNotFoundError("gh")), \
                self.assertRaises(GitHubError) as cm:
            deploy_state.gh("repos/x/y")
        self.assertIn("--expect", str(cm.exception))


class Body(unittest.TestCase):
    def test_body_from_a_file_is_read_without_fetching(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "health.json"
            path.write_text(json.dumps({"commit": HEAD}))
            fetch = answers()
            code, out = run("--body", str(path), REPO, fetch=fetch)
        self.assertEqual(code, 0)
        self.assertEqual(fetch.urls, [])
        self.assertIn("body from", out)

    def test_body_from_stdin(self):
        with mock.patch.object(deploy_state.sys, "stdin", io.StringIO(json.dumps({"sha": OLD}))):
            code, _ = run("--body", "-", "--expect", OLD)
        self.assertEqual(code, 0)

    def test_unreadable_body_file_is_usage(self):
        self.assertEqual(run("--body", "/nonexistent/health.json", REPO)[0], 64)


class Usage(unittest.TestCase):
    def test_bad_arguments(self):
        for argv in ([], [URL], [REPO], [URL, "not-a-repo"], [URL, URL, REPO], ["--body", "f", URL, REPO],
                     [URL, "--expect", "nothex!"], [URL, "--expect", "abc"], [URL, REPO, "--nope"]):
            with self.subTest(argv=argv):
                self.assertEqual(run(*argv)[0], 64)

    def test_exit_codes_are_distinct(self):
        self.assertEqual(len(set(deploy_state.EXIT.values())), len(deploy_state.EXIT))
        self.assertNotIn(64, deploy_state.EXIT.values())


class RealFetch(unittest.TestCase):
    """The real fetch() against a local server: statuses are returned, redirects are not followed."""

    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/healthz":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"commit": HEAD}).encode())
                elif self.path == "/login":
                    self.send_response(302)
                    self.send_header("Location", "https://example.cloudflareaccess.com/login")
                    self.end_headers()
                else:
                    self.send_response(500)
                    self.end_headers()

            def log_message(self, *args):
                pass

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_ok_body(self):
        r = deploy_state.fetch(f"{self.base}/healthz", 5)
        self.assertEqual((r.status, json.loads(r.body)), (200, {"commit": HEAD}))

    def test_redirect_is_returned_not_followed(self):
        r = deploy_state.fetch(f"{self.base}/login", 5)
        self.assertEqual(r.status, 302)
        self.assertIn("example.cloudflareaccess.com", r.headers.get("Location", ""))

    def test_error_status_is_returned(self):
        self.assertEqual(deploy_state.fetch(f"{self.base}/boom", 5).status, 500)

    def test_end_to_end_with_expect(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(deploy_state.main([f"{self.base}/healthz", "--expect", HEAD[:7]]), 0)
            self.assertEqual(deploy_state.main([f"{self.base}/login", "--expect", HEAD[:7]]), 3)


if __name__ == "__main__":
    unittest.main()
