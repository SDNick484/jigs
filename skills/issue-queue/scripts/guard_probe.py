#!/usr/bin/env python3
"""Tell, from inside a session, whether the jigs guard reads its shell commands.

Usage: guard_probe.py

Run it as a shell command of the session being checked (in Claude Code, through the Bash tool).
The guard (hooks/guard.py in the jigs plugin) knows this command and stops it before it runs,
with a reason that starts `jigs guard: PRESENT`. That stop is the answer: the hook is registered
in this session, python3 starts it, and its decisions reach the session.

So whatever this script prints is only seen when nothing stopped it, and it says why:

  ABSENT         Claude Code ran it and no guard stopped it: the hook is not registered in this
                 session. A hint follows, from Claude Code's list of installed plugins: either no
                 plugin named jigs is installed (the skill came from a copy without hooks/, such
                 as a skill uploaded to a Claude account), or one is and this session did not
                 load it (started before the install, the plugin turned off, or no python3).
  OFF            JIGS_GUARD=off is set in this environment: a registered guard lets every
                 command through, this one included.
  NOT_AVAILABLE  not run by Claude Code (no CLAUDECODE in the environment): this harness has
                 no plugin hooks, and the skill's rules hold as text only.

What it cannot tell: whether the guard that answered is the current one, or whether another
session or machine has it. The hint after ABSENT reads a file Claude Code keeps for itself, so
it is a hint, not a verdict.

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


def probe(env: dict[str, str]) -> str:
    if env.get("JIGS_GUARD", "").lower() in ("off", "0", "false", "no"):
        return ("OFF            JIGS_GUARD=off is set: a registered guard lets every command"
                " through. The skill's rules hold as text.")
    if not env.get("CLAUDECODE"):
        return ("NOT_AVAILABLE  not run by Claude Code: this harness has no plugin hooks, so no"
                " guard can answer here. The skill's rules hold as text.")
    return ("ABSENT         Claude Code ran this and no guard stopped it: the jigs guard is not"
            " registered in this session. The skill's rules hold as text. " + hint())


def main() -> int:
    print(probe(dict(os.environ)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
