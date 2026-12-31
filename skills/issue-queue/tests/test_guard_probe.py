"""guard_probe.py: what it says when it runs, which is only when no guard stopped it.

The guard's half (stopping the probe with `jigs guard: PRESENT`) is tested with the guard, in the
repository's tests/test_guard.py: a skill installed on its own has no guard to test against.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guard_probe.py"


class Probe(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("CLAUDECODE", "JIGS_GUARD", "ANTIGRAVITY_APP_DATA_DIR")}
        self.env["CLAUDE_CONFIG_DIR"] = str(self.config)
        self.gemini = self.config / "gemini"
        self.env["ANTIGRAVITY_CONFIG_DIR"] = str(self.gemini)
        self.workspace = self.config / "workspace"
        self.workspace.mkdir()

    def installed(self, *keys: str) -> None:
        (self.config / "plugins").mkdir(exist_ok=True)
        (self.config / "plugins" / "installed_plugins.json").write_text(
            json.dumps({"version": 2, "plugins": {k: [{"scope": "user"}] for k in keys}}))

    def run_probe(self, *args: str, cwd: Path | None = None, **env: str) -> str:
        done = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                              env={**self.env, **env}, cwd=cwd or self.workspace)
        self.assertEqual(done.returncode, 0, done.stderr)  # a missing guard never fails the run
        return done.stdout

    def test_another_harness_is_told_the_guard_is_not_available_there(self) -> None:
        out = self.run_probe()
        self.assertTrue(out.startswith("NOT_AVAILABLE"), out)
        self.assertIn("rules hold as text", out)

    def test_in_claude_code_a_skill_copy_without_the_plugin_is_absent(self) -> None:
        # The 2026-12-11 case: the skill came from a Claude account's uploads, which carry skills/ only.
        self.installed("superpowers@claude-plugins-official", "issue-queue@uploads")
        out = self.run_probe(CLAUDECODE="1")
        self.assertTrue(out.startswith("ABSENT"), out)
        self.assertIn("No plugin named jigs is installed", out)
        self.assertIn("uploaded to a Claude account", out)

    def test_an_installed_plugin_that_did_not_answer_points_at_the_session(self) -> None:
        self.installed("jigs@jigs")
        out = self.run_probe(CLAUDECODE="1")
        self.assertTrue(out.startswith("ABSENT"), out)
        self.assertIn("jigs@jigs", out)
        self.assertIn("start a new", out)

    def test_an_unreadable_plugin_list_still_answers(self) -> None:
        for content in (None, "not json", '{"plugins": 3}'):
            with self.subTest(content=content):
                path = self.config / "plugins" / "installed_plugins.json"
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.parent.mkdir(exist_ok=True)
                    path.write_text(content)
                out = self.run_probe(CLAUDECODE="1")
                self.assertTrue(out.startswith("ABSENT"), out)
                self.assertIn("Could not read", out)

    def test_a_guard_turned_off_is_named(self) -> None:
        self.assertTrue(self.run_probe(CLAUDECODE="1", JIGS_GUARD="off").startswith("OFF"))

    def write(self, path: Path, content: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))

    def in_antigravity(self) -> str:
        """The answer, the same whether Antigravity is told by the flag or by the variable."""
        by_flag = self.run_probe("--harness", "antigravity")
        self.assertEqual(by_flag, self.run_probe(ANTIGRAVITY_APP_DATA_DIR="app-data"))
        self.assertEqual(by_flag, self.run_probe("--harness=antigravity"))
        self.assertTrue(by_flag.startswith("ABSENT"), by_flag)
        self.assertIn("in the IDE the guard may not run", by_flag)
        return by_flag

    def test_in_antigravity_without_the_plugin_the_install_is_named(self) -> None:
        out = self.in_antigravity()
        self.assertIn("No plugin named jigs found", out)
        self.assertIn("native Antigravity plugin", out)

    def test_in_antigravity_an_installed_plugin_points_at_the_session(self) -> None:
        for where in (self.gemini / "plugins" / "jigs", self.workspace / ".agents" / "plugins" / "jigs"):
            with self.subTest(where=where):
                where.mkdir(parents=True)
                out = self.in_antigravity()
                self.assertIn("looks installed", out)
                self.assertIn("restart the session", out)
                self.assertIn("python3", out)
                self.assertIn("config.json", out)
                where.rmdir()

    def test_in_antigravity_a_plugin_registered_in_plugins_json_is_found(self) -> None:
        for listing in (self.gemini / "plugins.json", self.workspace / ".agents" / "plugins.json"):
            with self.subTest(listing=listing):
                self.write(listing, {"entries": [{"path": str(self.config / "clones" / "jigs")}]})
                self.assertIn("looks installed", self.in_antigravity())
                listing.unlink()

    def test_in_antigravity_a_disabled_plugin_is_named(self) -> None:
        installed = self.gemini / "plugins" / "jigs"
        for path, content in (
                (self.gemini / "config.json", {"plugins": {"jigs": {"enabled": False}}}),
                (installed / "plugin.json", {"name": "jigs", "disabled": True}),
                (installed / "hooks.json", {"jigs-guard": {"enabled": False}})):
            with self.subTest(path=path.name):
                self.write(path, content)
                self.assertIn("looks disabled", self.in_antigravity())
                path.unlink()

    def test_in_antigravity_files_of_another_shape_still_answer(self) -> None:
        for content in ("not json", "[]", '{"entries": 3, "plugins": 3}', '{"entries": [3, {"path": 3}]}'):
            with self.subTest(content=content):
                self.write(self.gemini / "plugins.json", content)
                self.write(self.gemini / "config.json", content)
                self.assertIn("No plugin named jigs found", self.in_antigravity())

    def test_in_antigravity_a_relative_path_resolves_against_the_workspace(self) -> None:
        # Relative to the folder that contains .agents/, not to .agents/ itself.
        self.write(self.workspace / ".agents" / "plugins.json",
                   {"entries": [{"path": "tools/plugins"}]})
        self.write(self.workspace / "tools" / "plugins" / "jigs" / "plugin.json", {"name": "jigs"})
        out = self.in_antigravity()
        self.assertIn("looks installed", out)
        self.assertIn(str(self.workspace / "tools" / "plugins" / "jigs"), out)

    def test_in_antigravity_a_relative_path_under_agents_is_not_read_from_there(self) -> None:
        self.write(self.workspace / ".agents" / "plugins.json", {"entries": [{"path": "tools/plugins"}]})
        self.write(self.workspace / ".agents" / "tools" / "plugins" / "jigs" / "plugin.json", {})
        self.assertIn("No plugin named jigs found", self.in_antigravity())

    def test_in_antigravity_an_exclude_of_jigs_is_not_an_installed_plugin(self) -> None:
        for exclude in (["jigs"], ["plugins/jigs"]):
            with self.subTest(exclude=exclude):
                self.write(self.workspace / ".agents" / "plugins.json", {"entries": [
                    {"path": str(self.config / "clones" / "jigs"), "exclude": exclude}]})
                self.assertIn("No plugin named jigs found", self.in_antigravity())
                (self.workspace / ".agents" / "plugins.json").unlink()

    def test_in_antigravity_a_subdirectory_of_a_worktree_finds_the_workspace_plugin(self) -> None:
        # The main checkout has a .git directory; a linked worktree has a .git file.
        (self.workspace / ".git").mkdir()
        slug = self.workspace / ".worktrees" / "slug"
        (slug / "skills" / "issue-queue").mkdir(parents=True)
        (slug / ".git").write_text("gitdir: /elsewhere/.git/worktrees/slug\n")
        self.write(self.workspace / ".agents" / "plugins" / "jigs" / "plugin.json", {"name": "jigs"})
        out = self.run_probe("--harness", "antigravity", cwd=slug)
        self.assertTrue(out.startswith("ABSENT         Antigravity"), out)
        self.assertIn("looks installed", out)
        self.assertIn(str(self.workspace / ".agents" / "plugins" / "jigs"), out)

    def test_outside_any_repository_only_the_current_directory_is_read(self) -> None:
        # Neither the parent nor the grandparent has a .git directory, so .agents above is not read.
        parent = self.config / "outside"
        here = parent / "here"
        here.mkdir(parents=True)
        self.write(parent / ".agents" / "plugins" / "jigs" / "plugin.json", {"name": "jigs"})
        out = self.run_probe("--harness", "antigravity", cwd=here)
        self.assertIn("No plugin named jigs found", out)
        self.write(here / ".agents" / "plugins" / "jigs" / "plugin.json", {"name": "jigs"})
        self.assertIn("looks installed", self.run_probe("--harness", "antigravity", cwd=here))

    def test_the_antigravity_flag_wins_over_an_inherited_claude_code_variable(self) -> None:
        out = self.run_probe("--harness", "antigravity", CLAUDECODE="1")
        self.assertTrue(out.startswith("ABSENT         Antigravity"), out)

    def test_a_guard_turned_off_is_named_in_antigravity(self) -> None:
        out = self.run_probe("--harness", "antigravity", ANTIGRAVITY_APP_DATA_DIR="app-data",
                             JIGS_GUARD="off")
        self.assertTrue(out.startswith("OFF"), out)


if __name__ == "__main__":
    unittest.main()
