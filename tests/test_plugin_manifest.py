"""The plugin and marketplace manifests (.claude-plugin/): they parse, agree, and cover every skill."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
MARKET = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())


class Manifests(unittest.TestCase):
    def test_the_marketplace_lists_this_repo_as_its_one_plugin(self) -> None:
        self.assertEqual([p["name"] for p in MARKET["plugins"]], [PLUGIN["name"]])
        # "./" is the repository root: the plugin is the repo, so skills/ is found where it already is.
        self.assertEqual(MARKET["plugins"][0]["source"], "./")
        self.assertTrue(MARKET["owner"]["name"])

    def test_no_version_is_pinned(self) -> None:
        # With no version, an install follows the commit on the default branch. A version written here
        # would have to be raised in every pull request, and a forgotten one would hold installs back.
        self.assertNotIn("version", PLUGIN)
        self.assertNotIn("version", MARKET["plugins"][0])

    def test_every_skill_is_one_the_plugin_can_load(self) -> None:
        skills = sorted(p for p in (ROOT / "skills").iterdir() if p.is_dir())
        self.assertTrue(skills)
        for skill in skills:
            with self.subTest(skill=skill.name):
                text = (skill / "SKILL.md").read_text()
                front = re.match(r"---\n(.*?)\n---\n", text, re.S)
                self.assertIsNotNone(front, "SKILL.md starts with frontmatter")
                self.assertRegex(front.group(1), rf"(?m)^name: {re.escape(skill.name)}$")
                self.assertRegex(front.group(1), r"(?m)^description: \S")

    def test_the_readme_names_every_skill_the_plugin_installs(self) -> None:
        readme = (ROOT / "README.md").read_text()
        for skill in (p.name for p in (ROOT / "skills").iterdir() if p.is_dir()):
            with self.subTest(skill=skill):
                self.assertIn(f"skills/{skill}/SKILL.md", readme)


if __name__ == "__main__":
    unittest.main()
