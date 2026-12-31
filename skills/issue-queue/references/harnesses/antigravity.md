# Harness: Antigravity (`agy`)

You are here if your tool list has `invoke_subagent`. The tool names and parameters below were written down from queue runs in Antigravity up to December 2026, most of them are not in Google's documentation, and they have not been checked against other versions. Trust your actual tool list over this file where they disagree, and say what differed in the report.

| Action in the skill | Here |
|---|---|
| Dispatch a worker | One call for every lane that can run now, so that they start together: `invoke_subagent(Subagents=[{TypeName: "self", Workspace: "inherit", Role: "Issue #<N> worker", Prompt: <Part 2 brief>, Model: <from the tier>}, ...])`. `Workspace: "inherit"` because the orchestrator already made the worktrees. |
| Model for each tier | `"inherit"` for every tier, which is what `invoke_subagent` asks for unless the owner says otherwise. Only when the owner opts in to tiered worker models, at kickoff or in the plan: heavy `"pro"` · standard `"flash"` · fast `"flash_lite"` |
| Wait for workers | After dispatching, end your turn and call no more tools. You are woken when a worker replies. Don't poll. |
| Resume a worker | `send_message(Recipient=<the worker's conversation id>, Message=<the failure and what to do>)`, then end your turn. |
| Wait for CI | One `run_command` for the batch: `python3 <skill-dir>/scripts/ci_state.py OWNER/REPO <every open PR> --wait`, with a short `WaitMsBeforeAsync` (1000) so that it goes to the background and `NotificationTimeoutSeconds=600` (the script gives up after 540). Then call no more tools: you are woken when it finishes. If a PR is still pending then, start it again. No polling loop. |
| Ask the owner | Who merges (step 1d) does not block: plain text, with the plan, and start the workers. A question the plan cannot go on without (an unclear dependency, a choice of stack): `ask_question`. |
| Check the guard (step 0) | `python3 <skill-dir>/scripts/guard_probe.py --harness antigravity` through `run_command`, on its own. See below. |
| Branch prefix | `agy/` |
| Rules file | `GEMINI.md` or `AGENTS.md` |

## Checking the guard

The guard is a hook in the `jigs` plugin (`hooks.json` at the plugin's root), and it arrives only with the plugin installed: skills registered or copied on their own come without it. So don't look for `hooks/` beside this skill; ask the session. The guard knows `guard_probe.py` and stops it before it runs:

- **Refused, with a reason that starts `jigs guard: PRESENT`**: the hook is registered in this session and its answers reach you. Plan line: `Guard: present`. This refusal is the one you asked for; nothing else was refused.
- **It runs and prints `ABSENT`**: nothing stopped it. Plan line: `Guard: absent`, with the hint the script prints. Tell the owner in the plan that the install with the guard is the native plugin (the jigs README, Install), and go on. Google documents plugin hooks for the Antigravity App and command line tool, not for the IDE.
- **It prints `OFF`**: this session has `JIGS_GUARD=off`. Plan line: `Guard: off`.

Keep the `--harness antigravity`: the script's other way to recognise Antigravity is an environment variable that is not documented.

**Add to the shared rules** (only when the check said `present`): a guard reads every shell command of a run, the workers' too, and refuses the ones the skill's rules forbid: a pull request opened or merged by hand, `--no-verify` or a changed `core.hooksPath`, a commit on or a push to the default branch, a pushed tag or a release. It also asks the owner before a pull request is opened against, or moved to, a branch that is not the default branch. A refusal that starts `jigs guard:` is the rule, not an obstacle. Do what it says; never reword the command to get it past, and put the refusal in the report if the work cannot go on without the command. The guard is not there in every install, so the rules hold without it.

## Why the extra rules

Unless the project's execution policy says otherwise, every shell command that is not on the allowlist stops and waits for a person to approve it. A worker waiting for approval holds up its whole lane, and nobody is watching a parallel run. The repository's README says which policy or allowlist the owner can set; these rules keep the number of prompts down either way.

**Add to the shared rules** (Part 1 of `../worker-brief.md`), as written:

```text
- Read, search and edit files with your file tools, not with shell commands such as cat, grep or
  find: here a shell command can stop and wait for a person's approval, and a waiting worker
  holds up its lane.
- Keep shell commands few. Run the whole gate as one command, and stage and commit as one command.
  Run the gate again after every fix.
- Never put `cd` in a command. Pass `Cwd=<worktree>` to run_command where the tool has it, and
  still write `git -C <worktree> ...` and `<worktree>/.venv/bin/python -m ...`: an allowlist
  matches on how a command starts.
```

The orchestrator follows the same three rules for its own commands.
