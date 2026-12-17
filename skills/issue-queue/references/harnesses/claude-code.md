# Harness: Claude Code

You are here if your tool list has an `Agent` tool (older versions name it `Task`). Trust your actual tool list over this file where they disagree, and say what differed in the report.

| Action in the skill | Here |
|---|---|
| Dispatch a worker | The `Agent` tool: the Part 2 brief as `prompt`, `model` from the tier. Send the calls for every worker that can start now in one response, so they run at the same time. |
| Model for each tier | heavy: `opus` · standard: `sonnet` · fast: `haiku` |
| Wait for workers | A foreground call returns when its worker finishes; a background worker sends a completion notice. Don't poll. |
| Resume a worker | Message the same agent with the failure if your tools allow it. Otherwise dispatch a new worker on the same worktree, and tell it its earlier commits are on the branch. |
| Wait for CI | One foreground `ci_state.py OWNER/REPO <PR> <PR> ... --wait` for every open PR. It returns on the first change or after nine minutes; run it again for the rest. Not one background watcher per PR. |
| Ask the owner (who merges, step 1d) | `AskUserQuestion` if your tool list has it, with the two answers as options; otherwise plain text. |
| Check the guard (step 0) | `python3 <skill-dir>/scripts/guard_probe.py` through the Bash tool, on its own. See below. |
| Branch prefix | `claude/` |
| Rules file | `CLAUDE.md` |

## Checking the guard

The guard is a hook in the `jigs` plugin, and the hook arrives only with the plugin installed from the jigs repository's marketplace. A skill uploaded to a Claude account reaches Claude Code as a plugin too, but one holding `skills/` only: on 2026-12-11 that copy ran a session whose text rules arrived and whose guard did not. So don't look for `hooks/` beside this skill; ask the session.

The guard knows `guard_probe.py` and stops it before it runs. So:

- **Refused, with a reason that starts `jigs guard: PRESENT`**: the hook is registered in this session and its answers reach you. Plan line: `Guard: present`. This refusal is the one you asked for; nothing else was refused.
- **It runs and prints `ABSENT`**: nothing stopped it. Plan line: `Guard: absent`, with the hint the script prints (no `jigs` plugin installed, or one installed that this session did not load). Tell the owner in the plan that the install with the guard is the plugin from the repository's marketplace (the jigs README, Install), and go on.
- **It prints `OFF`**: the owner started this session with `JIGS_GUARD=off`. Plan line: `Guard: off`.

What it proves: a command of this session went through the hook and the hook answered, so this session has the guard. What it does not prove: that the guard is the current version (the reason names the file that answered, so an old install shows in its path), that another machine or a later session has it, or that the guard catches every forbidden command (it reads commands as text; `hooks/guard.py` says what it misses).

**Add to the shared rules** (only when the check said `present`): a guard reads every shell command of a run, the workers' too, and refuses the ones the skill's rules forbid: a pull request opened or merged by hand, `--no-verify` or a changed `core.hooksPath`, a commit on or a push to the default branch, a pushed tag or a release. It also asks the owner before a pull request is opened against, or moved to, a branch that is not the default branch. A refusal that starts `jigs guard:` is the rule, not an obstacle. Do what it says; never reword the command to get it past, and put the refusal in the report if the work cannot go on without the command. The guard is not there in every install, so the rules hold without it.
