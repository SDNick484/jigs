#!/usr/bin/env python3
"""Tell, from inside a session, whether the jigs guard reads its shell commands.

Usage: guard_probe.py [--harness antigravity]

Run it as a shell command of the session being checked (in Claude Code through the Bash tool, in
Antigravity through run_command).
The guard (hooks/guard.py in the jigs plugin) knows this command and stops it before it runs,
with a reason that starts `jigs guard: PRESENT`. That stop is the answer: the hook is registered
in this session, python3 starts it, and its decisions reach the session.

So whatever this script prints is only seen when nothing stopped it, and it says why:

  ABSENT         Claude Code or Antigravity ran it and no guard stopped it: the hook is not
                 registered in this session. A hint follows. In Claude Code it comes from the list
                 of installed plugins: either no plugin named jigs is installed (the skill came
                 from a copy without hooks/, such as a skill uploaded to a Claude account), or one
                 is and this session did not load it (started before the install, the plugin
                 turned off, or no python3). In Antigravity it comes from the plugin folders and
                 config files under ~/.gemini/config (ANTIGRAVITY_CONFIG_DIR overrides it) and
                 the .agents folders from the current directory up to the main checkout.
  OFF            JIGS_GUARD=off is set in this environment: a registered guard lets every
                 command through, this one included.
  NOT_AVAILABLE  run by neither: this harness has no plugin hooks, and the skill's rules hold
                 as text only.

Antigravity is recognised by `--harness antigravity`, which is the reliable way, or by
ANTIGRAVITY_APP_DATA_DIR in the environment. That variable was seen in a session and is not
documented, so it is only a second signal. The flag wins over CLAUDECODE, which a session
started from a Claude Code shell would inherit.

What it cannot tell: whether the guard that answered is the current one, or whether another
session or machine has it. The hint after ABSENT reads files the harness keeps for itself, some
of them in shapes it does not document, so it is a hint, not a verdict.

Exit code: always 0. A missing guard is told to the owner in the plan; it does not stop a run.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PLUGIN = "jigs"


def installed_plugins() -> list[str] | None:
    """The `name@marketplace` keys Claude Code lists as installed, or None when unreadable."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        data = json.loads((home / "plugins" / "installed_plugins.json").read_text())
        return [str(key) for key in data["plugins"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def hint() -> str:
    keys = installed_plugins()
    if keys is None:
        return "Could not read Claude Code's list of installed plugins to say why."
    mine = [k for k in keys if k.split("@", 1)[0] == PLUGIN]
    if mine:
        return (f"A plugin named {PLUGIN} is installed ({', '.join(mine)}) and did not answer: a session"
                " started before it was installed or turned on does not have its hooks (start a new"
                " one), and a plugin turned off under /plugin has none. The hook also needs python3"
                " on the PATH Claude Code was started with.")
    return (f"No plugin named {PLUGIN} is installed: the skill came from a copy without the hook (a"
            " skill uploaded to a Claude account, `npx skills add`, or a copied folder). The"
            " install that carries it is the plugin from the jigs repository's own marketplace"
            " (its README, Install).")


def read_json(path: Path) -> dict:
    """The object in a JSON file, or an empty one when it is missing, unreadable, or not an object."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def registered(listing: Path) -> list[Path]:
    """Folders of a jigs plugin that a plugins.json points at.

    The shape of plugins.json is not documented by Google: `entries`, `path`, `include_only` and
    `exclude` are read as they appear in the files seen so far. A relative `path` in a workspace
    `.agents/plugins.json` is resolved against the folder that contains `.agents/` (not
    documented either; the global file resolves against its own folder, as before). An entry whose
    `exclude` names jigs is skipped.
    """
    found = []
    base = listing.parent.parent if listing.parent.name == ".agents" else listing.parent
    entries = read_json(listing).get("entries")
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            continue
        only = entry.get("include_only")
        if isinstance(only, list) and only and PLUGIN not in only:
            continue
        excluded = entry.get("exclude")
        if isinstance(excluded, list) and any(
                isinstance(name, str) and (name == PLUGIN or name.endswith(f"/{PLUGIN}"))
                for name in excluded):
            continue
        path = base / Path(entry["path"]).expanduser()
        if path.name == PLUGIN:
            found.append(path)
        elif (path / PLUGIN).is_dir():
            found.append(path / PLUGIN)
    return found


def workspace_folders(start: Path) -> list[Path]:
    """The folders whose `.agents` may hold this workspace's plugins, nearest first.

    Walks up from `start` and stops after the first ancestor whose `.git` is a directory (the main
    checkout). A linked worktree has a `.git` file instead, which does not stop the walk, so a
    probe run in `<workspace>/.worktrees/slug` still reaches `<workspace>/.agents`. With no such
    ancestor, only `start` is checked. Whether Antigravity walks parent folders is not documented.
    """
    chain = [start, *start.parents]
    for index, folder in enumerate(chain):
        if (folder / ".git").is_dir():
            return chain[: index + 1]
    return [start]


def turned_off(config: Path, folders: list[Path]) -> str | None:
    """The file that says jigs is disabled, or None."""
    settings = read_json(config / "config.json").get("plugins")
    mine = settings.get(PLUGIN) if isinstance(settings, dict) else None
    if isinstance(mine, dict) and mine.get("enabled") is False:
        return str(config / "config.json")
    for folder in folders:
        for manifest in (folder / "plugin.json", folder / ".antigravity-plugin" / "plugin.json"):
            if read_json(manifest).get("disabled") is True:
                return str(manifest)
        hook = read_json(folder / "hooks.json").get("jigs-guard")
        if isinstance(hook, dict) and hook.get("enabled") is False:
            return str(folder / "hooks.json")
    return None


def antigravity_state(env: dict[str, str]) -> str:
    config = Path(env.get("ANTIGRAVITY_CONFIG_DIR") or Path.home() / ".gemini" / "config")
    agents = list(dict.fromkeys(folder / ".agents" for folder in workspace_folders(Path.cwd())))
    roots = [config, *agents]
    folders = [root / "plugins" / PLUGIN for root in roots]
    folders = [folder for folder in folders if folder.is_dir()]
    for root in roots:
        folders += registered(root / "plugins.json")
    folders = list(dict.fromkeys(folders))
    off = turned_off(config, folders)
    if off:
        return (f"A plugin named {PLUGIN} looks disabled ({off}). Enable it (`agy plugin enable"
                f" {PLUGIN}` where you have agy) and start a new session.")
    if folders:
        return (f"A plugin named {PLUGIN} looks installed ({folders[0]}) and did not answer: restart"
                " the session, check that python3 is on the PATH Antigravity was started with, and"
                f" check whether {PLUGIN} is disabled in {config / 'config.json'}.")
    searched = ", ".join(str(root) for root in roots)
    return (f"No plugin named {PLUGIN} found under {searched}: the skill came from a copy"
            " without the hook. The install that carries it is the native Antigravity plugin from"
            " the jigs repository (its README, Install).")


def antigravity_hint(env: dict[str, str]) -> str:
    try:
        state = antigravity_state(env)
    except Exception:  # noqa: BLE001 - a hint that cannot be worked out must not fail the run
        state = "Could not read Antigravity's plugin folders to say why."
    return (state + " Plugin hooks are documented for the Antigravity App and command line tool only,"
            " so in the IDE the guard may not run even when installed.")


def probe(env: dict[str, str], harness: str = "") -> str:
    if env.get("JIGS_GUARD", "").lower() in ("off", "0", "false", "no"):
        return ("OFF            JIGS_GUARD=off is set: a registered guard lets every command"
                " through. The skill's rules hold as text.")
    antigravity = harness == "antigravity"
    if antigravity or (not env.get("CLAUDECODE") and env.get("ANTIGRAVITY_APP_DATA_DIR")):
        return ("ABSENT         Antigravity ran this and no guard stopped it: the jigs guard is not"
                " registered in this session. The skill's rules hold as text. " + antigravity_hint(env))
    if not env.get("CLAUDECODE"):
        return ("NOT_AVAILABLE  not run by Claude Code: this harness has no plugin hooks, so no"
                " guard can answer here. The skill's rules hold as text.")
    return ("ABSENT         Claude Code ran this and no guard stopped it: the jigs guard is not"
            " registered in this session. The skill's rules hold as text. " + hint())


def main() -> int:
    # Read by hand: argparse exits 2 on an argument it does not know, and this always exits 0.
    args = " ".join(sys.argv[1:]).replace("--harness=", "--harness ").split()
    harness = "antigravity" if ("--harness", "antigravity") in zip(args, args[1:]) else ""
    print(probe(dict(os.environ), harness))
    return 0


if __name__ == "__main__":
    sys.exit(main())
