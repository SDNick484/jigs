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
| Branch prefix | `claude/` |
| Rules file | `CLAUDE.md` |

**Add to the shared rules:** nothing.
