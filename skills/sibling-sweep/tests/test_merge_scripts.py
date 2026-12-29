"""merge_pr.py as this skill carries it. It is tested in issue-queue, and the copy check keeps the two
the same; what that cannot see is a script it imports missing from this folder."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "merge_pr.py"


class MergeScripts(unittest.TestCase):
    def test_it_starts_with_only_what_is_beside_it(self):
        done = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (64, ""))  # no arguments: usage, and no API call
        self.assertIn("--method LIST", done.stdout)


if __name__ == "__main__":
    unittest.main()
