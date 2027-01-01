"""The plugin manifests, for Claude Code (.claude-plugin/) and for Antigravity (.antigravity-plugin/, and what it
reads from the repository root): they parse, agree, and cover every skill."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
ANTIGRAVITY = json.loads((ROOT / ".antigravity-plugin" / "plugin.json").read_text())
MARKET = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
# Antigravity loads this many bytes of a skill's body, and of a rule file, and leaves out the rest without saying so.
ANTIGRAVITY_BYTES = 24_000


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
                # Claude.ai refuses an uploaded skill whose description has an XML tag, and reads `<package>` as one.
                self.assertNotRegex(front.group(1), r"[<>]", "no angle brackets in the frontmatter")

    def test_the_readme_names_every_skill_the_plugin_installs(self) -> None:
        readme = (ROOT / "README.md").read_text()
        for skill in (p.name for p in (ROOT / "skills").iterdir() if p.is_dir()):
            with self.subTest(skill=skill):
                self.assertIn(f"skills/{skill}/SKILL.md", readme)



class AntigravityPlugin(unittest.TestCase):
    def test_the_manifest_equals_the_claude_code_one(self) -> None:
        for key in ("name", "homepage", "repository"):
            self.assertTrue(ANTIGRAVITY[key])
        self.assertEqual(ANTIGRAVITY, PLUGIN)

    def test_no_version_is_pinned(self) -> None:
        self.assertNotIn("version", ANTIGRAVITY)

    def test_the_root_hooks_file_runs_the_guard_before_every_shell_command(self) -> None:
        hooks = json.loads((ROOT / "hooks.json").read_text())
        # Each top-level key is a hook's name, and holds its events.
        self.assertEqual(list(hooks), ["jigs-guard"])
        self.assertEqual(list(hooks["jigs-guard"]), ["PreToolUse"])
        (entry,) = hooks["jigs-guard"]["PreToolUse"]
        self.assertEqual(entry["matcher"], "run_command")
        (hook,) = entry["hooks"]
        self.assertEqual(hook["type"], "command")
        self.assertGreater(hook["timeout"], 0)
        # Antigravity runs it in the plugin's root and expands no variable in it: a relative path.
        program, script = hook["command"].split()
        self.assertEqual(program, "python3")
        self.assertTrue(script.startswith("./"), script)
        self.assertTrue((ROOT / script).is_file())

    def test_each_harness_has_its_own_hooks_file(self) -> None:
        # Claude Code reads hooks/hooks.json, whose top-level key is "hooks"; the root file must not look like one.
        self.assertIn("hooks", json.loads((ROOT / "hooks" / "hooks.json").read_text()))
        self.assertNotIn("hooks", json.loads((ROOT / "hooks.json").read_text()))
        self.assertNotIn("hooks", PLUGIN)

    def test_the_rule_it_brings_is_the_two_lines_of_the_readme(self) -> None:
        rules = [ln for ln in (ROOT / "rules" / "AGENTS.md").read_text().splitlines() if ln.startswith("- ")]
        section = (ROOT / "README.md").read_text().split("### Any session: two lines", 1)[1]
        block = re.search(r"```markdown\n(.*?)\n```", section, re.S)
        self.assertEqual(rules, block.group(1).splitlines())
        self.assertEqual(len(rules), 2)

    def test_the_root_agents_file_includes_the_rules_of_this_repository(self) -> None:
        text = (ROOT / "AGENTS.md").read_text()
        self.assertIn("@[CLAUDE.md](./CLAUDE.md)", text.splitlines())
        self.assertIn("read that file", text)
        self.assertTrue((ROOT / "CLAUDE.md").is_file())

    def assert_loads_whole(self, name: str, text: str) -> None:
        size = len(text.encode("utf-8"))
        self.assertLessEqual(size, ANTIGRAVITY_BYTES,
                             f"{name} is {size} bytes; Antigravity loads only the first {ANTIGRAVITY_BYTES}")

    def test_every_skill_body_is_loaded_whole(self) -> None:
        files = sorted((ROOT / "skills").glob("*/SKILL.md"))
        self.assertTrue(files)
        for path in files:
            name = path.relative_to(ROOT).as_posix()
            with self.subTest(skill=name):
                # The body is all that follows the frontmatter's closing line. `agy plugin validate .` strips the
                # blank lines around it first, so this count is a byte or two higher than the one it prints.
                front = re.match(r"---\n.*?\n---\n", path.read_text(encoding="utf-8"), re.S)
                self.assertIsNotNone(front, "SKILL.md starts with frontmatter")
                self.assert_loads_whole(f"the body of {name}", front.string[front.end():])

    def test_every_rule_file_is_loaded_whole(self) -> None:
        # CLAUDE.md is one of them: the root AGENTS.md includes it.
        for name in ("rules/AGENTS.md", "CLAUDE.md"):
            with self.subTest(rule=name):
                self.assert_loads_whole(name, (ROOT / name).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
