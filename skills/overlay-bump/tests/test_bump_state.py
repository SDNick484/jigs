"""bump_state.py against throwaway overlays and upstream repositories in a temporary directory.
No network: every upstream is a local repository, or a recorded answer."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("bump_state", SCRIPTS / "bump_state.py")
bump_state = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bump_state)

ENV = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]
ATOM = "app-misc/demo"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *ENV, *args], check=True, capture_output=True, text=True).stdout


def commit(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")


def metadata(kind: str, value: str) -> str:
    return f'<pkgmetadata><upstream><remote-id type="{kind}">{value}</remote-id></upstream></pkgmetadata>\n'


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.overlay, self.upstream = self.root / "overlay", self.root / "upstream"
        for repo in (self.overlay, self.upstream):
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
        commit(self.upstream, {"a": "1"})

    def tags(self, *names: str) -> None:
        for i, name in enumerate(names):
            # Every other one annotated, so ls-remote lists a peeled line too.
            git(self.upstream, "tag", *(["-a", "-m", name] if i % 2 else []), name)

    def package(self, *versions: str, url: str | None = None, dist: list[str] | None = None,
                extra: dict[str, str] | None = None) -> None:
        url = str(self.upstream) if url is None else url
        files = {f"{ATOM}/demo-{v}.ebuild": f'EAPI=8\nEGIT_REPO_URI="{url}"\n' for v in versions}
        entries = [f"demo-{v}.tar.gz" for v in versions if "9999" not in v] if dist is None else dist
        files[f"{ATOM}/Manifest"] = "".join(f"DIST {n} 1 BLAKE2B 00\n" for n in entries)
        commit(self.overlay, {**files, **(extra or {})})

    def run_it(self, *argv: str, **kw) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = bump_state.main(list(argv) or [ATOM, str(self.overlay)], **kw)
        return code, out.getvalue()

    def state(self, **kw) -> dict:
        return bump_state.build(self.overlay, ATOM, **kw)


class Verdicts(Base):
    def test_a_newer_tag(self):
        self.tags("v1.2.0", "v1.3.0", "v1.10.0", "nightly")
        self.package("1.2.0", "9999")
        r = self.state()
        self.assertEqual((r["verdict"], r["current"], r["newest"]["version"]), ("NEWER", "1.2.0", "1.10.0"))
        self.assertEqual((r["tags"], r["tags_not_versions"]), (4, 1))
        self.assertEqual([(e["version"], e["live"]) for e in r["ebuilds"]], [("1.2.0", False), ("9999", True)])
        code, out = self.run_it()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("NEWER  app-misc/demo: 1.2.0 here, 1.10.0 upstream"))

    def test_no_newer_tag(self):
        self.tags("v1.1.0", "v1.2.0")
        self.package("1.2.0")
        code, out = self.run_it()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("CURRENT  "))

    def test_a_revision_and_a_trailing_zero_are_the_same_version(self):
        self.tags("v1.2")
        self.package("1.2.0-r1")
        self.assertEqual(self.state()["verdict"], "CURRENT")

    def test_a_newer_pre_release_is_listed_and_not_counted(self):
        self.tags("v1.2.0", "v1.3.0-rc1", "v2.0.0b2")
        self.package("1.2.0")
        r = self.state()
        self.assertEqual(r["verdict"], "CURRENT")
        self.assertEqual(r["newer_prerelease"]["tag"], "v2.0.0b2")

    def test_from_a_pre_release_the_release_is_newer(self):
        self.tags("v1.3.0_rc1", "v1.3.0")
        self.package("1.3.0_rc1")
        self.assertEqual(self.state()["verdict"], "NEWER")

    def test_a_live_ebuild_only(self):
        self.tags("v1.0.0")
        self.package("9999")
        r = self.state()
        self.assertEqual((r["verdict"], r["current"], r["stated"]), ("UNKNOWN", None, []))
        self.assertIn("live ebuild only", r["reason"])

    def test_tags_below_the_current_version_show_nothing(self):
        self.tags("v0.9.0")
        self.package("1.2.0")
        r = self.state()
        self.assertEqual(r["verdict"], "UNKNOWN")
        self.assertIn("below the current version", r["reason"])

    def test_a_newer_tag_with_no_tag_for_the_current_version_says_so(self):
        self.tags("2026.1.1")
        self.package("1.2.0")
        r = self.state()
        self.assertEqual(r["verdict"], "NEWER")
        self.assertTrue(any("same scheme" in n for n in r["notes"]))

    def test_another_components_tags_are_not_read(self):
        self.tags("v1.2.0", "other-v9.0.0", "demo-v1.3.0")
        self.package("1.2.0")
        self.assertEqual(self.state()["newest"]["version"], "1.3.0")


class TagSeries(Base):
    def test_only_the_series_src_uri_downloads_is_read(self):
        commit(self.overlay, {f"{ATOM}/demo-2.0.ebuild":
                              'SRC_URI="https://github.com/one/demo/archive/refs/tags/v2-${PV}.tar.gz -> ${P}.tar.gz"\n'})
        r = self.state(ls=lambda url: (["v2-2.0", "v2-2.1", "v9.0"], ""))
        self.assertEqual((r["verdict"], r["newest"]["tag"]), ("NEWER", "v2-2.1"))


class Upstreams(Base):
    def test_an_upstream_it_cannot_read(self):
        self.package("1.2.0", url=str(self.root / "gone"))
        code, out = self.run_it()
        self.assertEqual(code, 2)
        self.assertIn("the upstream could not be read", out)

    def test_an_address_that_would_run_a_command_is_never_given_to_git(self):
        marker = self.root / "ran"
        self.package("1.2.0", url=f"ext::touch {marker}")
        r = self.state()
        self.assertEqual(r["verdict"], "UNKNOWN")
        self.assertFalse(marker.exists())
        self.assertEqual(self.state(upstream=f"ext::touch% {marker}")["verdict"], "UNKNOWN")
        self.assertFalse(marker.exists())

    def test_no_upstream_at_all(self):
        commit(self.overlay, {f"{ATOM}/demo-1.0.ebuild": 'EAPI=8\nSRC_URI="https://example.com/demo-${PV}.deb"\n',
                              f"{ATOM}/metadata.xml": metadata("pypi", "demo")})
        r = self.state()
        self.assertEqual(r["verdict"], "UNKNOWN")
        self.assertIn("pass --upstream", r["reason"])
        self.assertTrue(any("remote-id pypi demo" in n for n in r["notes"]))

    def test_upstream_named_on_the_command_line(self):
        self.tags("v2.0")
        commit(self.overlay, {f"{ATOM}/demo-1.0.ebuild": "EAPI=8\n"})
        code, out = self.run_it(ATOM, str(self.overlay), "--upstream", str(self.upstream))
        self.assertEqual(code, 0, out)

    def test_addresses_from_metadata_src_uri_and_homepage(self):
        asked: list[str] = []

        def ls(url):
            asked.append(url)
            return ["v1.0"], ""

        files = {f"{ATOM}/demo-1.0.ebuild":
                 'MY_PN="Demo"\nSRC_URI="https://github.com/OWNER/${MY_PN}/archive/refs/tags/v${PV}.tar.gz -> ${P}.tar.gz"\n'
                 'HOMEPAGE="https://github.com/OWNER/website"\n',
                 f"{ATOM}/metadata.xml": metadata("github", "owner/demo")}
        commit(self.overlay, files)
        r = self.state(ls=ls)
        self.assertEqual(asked, ["https://github.com/OWNER/Demo.git"])
        self.assertEqual(r["upstream"]["from"], "demo-1.0.ebuild SRC_URI")

    def test_a_bundled_parts_repository_is_listed_and_not_read(self):
        commit(self.overlay, {f"{ATOM}/demo-1.0.ebuild":
                              'SRC_URI="https://github.com/one/demo/archive/v${PV}.tar.gz\n'
                              '\thttps://github.com/other/runtime/releases/download/v2/runtime.zip"\n'})
        r = self.state(ls=lambda url: (["v1.0"], ""))
        self.assertEqual((r["verdict"], r["upstream"]["url"]), ("CURRENT", "https://github.com/one/demo.git"))
        self.assertTrue(any("other/runtime" in n for n in r["notes"]))

    def test_two_repositories_are_not_chosen_between(self):
        commit(self.overlay, {f"{ATOM}/demo-1.0.ebuild":
                              'SRC_URI="https://github.com/one/demo/archive/v${PV}.tar.gz"\n',
                              f"{ATOM}/metadata.xml": metadata("github", "two/demo")})
        r = self.state(ls=lambda url: self.fail("asked " + url))
        self.assertEqual(r["verdict"], "UNKNOWN")
        self.assertIn("more than one repository", r["reason"])


class Manifest(Base):
    def test_an_entry_no_ebuild_uses(self):
        self.tags("v1.2.0")
        self.package("1.2.0", dist=["demo-1.1.0.tar.gz", "demo-1.2.0.gh.tar.gz", "vendored-3.4.crate",
                                    "demo-1.2.0-deps.tar.xz"])
        m = self.state()["manifest"]
        self.assertEqual(m["versions"], {"1.2.0": ["demo-1.2.0.gh.tar.gz", "demo-1.2.0-deps.tar.xz"]})
        self.assertEqual(m["unused"], [{"file": "demo-1.1.0.tar.gz", "version": "1.1.0"}])
        self.assertEqual(m["untied"], ["vendored-3.4.crate"])
        self.assertIn("UNUSED demo-1.1.0.tar.gz", self.run_it()[1])

    def test_a_release_with_no_entry(self):
        self.tags("v1.2.0")
        self.package("1.2.0", dist=[])
        self.assertEqual(self.state()["manifest"]["without_entry"], ["1.2.0"])


class Stated(Base):
    def test_a_version_stated_in_a_readme(self):
        self.tags("v1.2.0")
        other = {"app-misc/other/Manifest": "DIST other-1.2.0.tar.gz 1 BLAKE2B 00\n"}
        readme = ("| Package | Version |\n| app-misc/demo | 1.2.0 |\n| other | 11.2.0 |\n"
                  "| other | 1.2.0.2026 |\nsee v1.2.0.\n")
        self.package("1.2.0", extra={"README.md": readme, **other})
        (self.overlay / "untracked.txt").write_text("demo 1.2.0\n")
        found = self.state()["stated"]
        self.assertEqual([(s["file"], s["line"], s["names_package"]) for s in found],
                         [("README.md", 2, True), ("README.md", 5, False)])
        self.assertIn("README.md:2  [names the package]", self.run_it()[1])

    def test_control_characters_from_a_file_are_not_printed(self):
        self.tags("v1.2.0")
        self.package("1.2.0", extra={"README.md": "demo 1.2.0 \x1b[31m\n"})
        self.assertNotIn("\x1b", self.run_it()[1])


class CommandLine(Base):
    def test_usage_and_missing(self):
        self.assertEqual(self.run_it("demo")[0], 64)
        self.assertEqual(self.run_it("../x", str(self.overlay))[0], 64)
        self.assertEqual(self.run_it(ATOM, str(self.overlay), "--fetch")[0], 64)
        self.assertEqual(self.run_it(ATOM, str(self.overlay))[0], 5)
        self.assertEqual(self.run_it(ATOM, str(self.root))[0], 5)

    def test_json_and_the_checkout_is_left_alone(self):
        self.tags("v1.3")
        self.package("1.2")
        before = git(self.overlay, "status", "--porcelain")
        code, out = self.run_it(ATOM, str(self.overlay), "--json")
        self.assertEqual((code, json.loads(out)["verdict"]), (0, "NEWER"))
        self.assertEqual(git(self.overlay, "status", "--porcelain"), before)


if __name__ == "__main__":
    unittest.main()
