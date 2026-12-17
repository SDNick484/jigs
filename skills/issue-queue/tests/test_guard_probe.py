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
        self.env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "JIGS_GUARD")}
        self.env["CLAUDE_CONFIG_DIR"] = str(self.config)

    def installed(self, *keys: str) -> None:
        (self.config / "plugins").mkdir(exist_ok=True)
        (self.config / "plugins" / "installed_plugins.json").write_text(
            json.dumps({"version": 2, "plugins": {k: [{"scope": "user"}] for k in keys}}))

    def run_probe(self, **env: str) -> str:
        done = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                              env={**self.env, **env})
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


if __name__ == "__main__":
    unittest.main()
