# jigs

Agent Skills for recurring engineering work. A jig holds the work so the same cut comes out the
same way every time; each skill here does that for one procedure that was first done by hand,
more than once, and taught something easy to forget.

## Layout

```
skills/
  <name>/
    SKILL.md        when to use it, the procedure, what it never does on its own
    references/     detail the main file points to (optional)
    scripts/        steps that must run identically every time (optional)
    tests/          tests for those scripts (optional)
```

One directory per skill. Each is self-contained and works without the rest of this repo.

## Install

### Claude Code: as a plugin

This repo is a Claude Code plugin and its own marketplace, so every skill here installs in one
step (Claude Code 2.1.275 or later):

```
/plugin install jigs --marketplace SDNick484/jigs
```

On an older version, `/plugin marketplace add SDNick484/jigs` and then `/plugin install jigs@jigs`.
The skills load as `jigs:issue-queue`, `jigs:deploy-check` and so on. The plugin has no version
number: an install follows the commits on `main`. A marketplace you add yourself does not update
on its own until you turn that on under `/plugin`, Marketplaces; `/plugin marketplace update jigs`
takes the changes by hand.

The plugin also carries a guard for `issue-queue`, and for the merges of `sibling-sweep`
(`hooks/guard.py`), a hook that reads each shell
command before it runs. A skill's rules are text a worker can still get wrong; the guard refuses
the command instead. It needs `python3` on the `PATH`.

| When | Command | What happens |
|---|---|---|
| Always | A pull request opened with a base that is not the default branch (`gh pr create --base`, or the API with `base=`) | You are asked to approve it |
| Always | An open pull request moved to a base that is not the default branch (`gh pr edit --base`, or the API's `PATCH` with `base=`) | You are asked to approve it |
| During a queue run | Opening a pull request by hand (`open_pr.py` does it) | Refused |
| During a queue run | Merging one by hand (`merge_pr.py` does it) | Refused |
| During a queue run | `--no-verify`, or a changed `core.hooksPath` | Refused |
| During a queue run | A commit on the default branch, or a push to it | Refused |
| During a queue run | Pushing a tag, creating a release, or publishing a draft of one | Refused |
| During a queue run | The same through `gh api`: a merge, a write to the default branch, a tag, or a release | Refused |
| During a sweep | Merging a pull request by hand, through `gh` or its API (`merge_pr.py` does it) | Refused |

A run is recognised by what it leaves on disk: a `.queue/` folder in the checkout, or in a worktree
under its `.worktrees/`. So a checkout with worktrees left over from an old run still counts as
one; `cleanup_merged.py` removes them. A sweep is recognised by the `.sweep/` folder it keeps beside
its checkouts, in the folder the command runs in or in one above it; the sweep removes it when it is
finished, and one left behind keeps refusing until you remove it. The first two rows hold in every repository, with or without
a run, because a pull request opened against another pull request's branch merges into that branch
and stops there; the question says to use the default branch instead, and moving a base to the
default branch is never asked about. The guard reads the command as text. It is not a sandbox: it
stops the honest mistake, and misses what it cannot work out from that (such as a branch name held
in a variable, a command built by `xargs`, a git alias, or a script that calls git itself). To turn it off, start Claude Code with `JIGS_GUARD=off` in the environment.

#### Which install carries the guard

| Install | The skills | The guard |
|---|---|---|
| The plugin from this repository's marketplace (above) | Yes | Yes |
| A skill uploaded to a Claude account. Claude Code loads it as a plugin from the account's uploads, but that plugin holds `skills/` only | Yes | No |
| `npx skills add`, or a copied `skills/<name>/` (below) | Yes | No |

So the skill's text can arrive without its guard. On 2026-12-11 a session on a machine that had
only the uploaded copy stacked seven pull requests with each base typed by hand. The guard would
have asked about every one; it was not there, and four of them merged into the branch below. For
the guard on a machine, install the plugin from this repository's marketplace on that machine, and
drop the uploaded copy, so the skill loads once and from the install that has the hook. A plugin is
installed per machine; each machine you run from needs it.

`issue-queue` checks at the start of every run and says on its plan's `Guard:` line whether the
guard answered (`present`), did not (`absent`, with the likely reason), was turned off, or cannot
exist in that harness (`not available here`). The check is a command the guard is written to stop
(`skills/issue-queue/scripts/guard_probe.py`): when the stop comes back, the hook is registered in
that session. A missing guard is reported, not a reason to stop: the skill's rules hold as text.

A plugin reaches Claude Code only. A skill saved to a Claude account, or installed in another
harness, is a separate copy and is updated the way it was installed.

### Any session: two lines for your global instructions

The guard needs the plugin, and a skill's rules reach only a session that loads the skill. A
session that just opens pull requests (building from a pasted prompt, say) may have neither; it
always reads your global instructions (in Claude Code, `~/.claude/CLAUDE.md`; in another harness,
its global rules file). These two lines carry the rule it needs:

```markdown
- Every pull request targets the default branch, whatever branch its work started from: a pull request merges into its base and stops there, and GitHub still shows it as merged. Never type another pull request's branch as the base.
- A pull request whose branch was started from another pull request's branch begins its description with the merge order: "Merge after #N; review the last commits only."
```

### Any harness: one skill at a time

With Node.js and git, from the project you want the skill in:

```sh
npx skills add SDNick484/jigs --skill issue-queue
```

Add `-a claude-code -a codex -a antigravity -y` to choose the agents and skip the prompts, and
`-g` to install for your user instead of the project. `npx skills add SDNick484/jigs --list`
shows every skill here, and `npx skills update` takes later changes. Checked with version 1.9.0
of the installer, which is the open `skills` command line tool and not part of this repo. It
sends install telemetry by default; its documentation says how to turn that off.

Or copy `skills/<name>/` into your skills directory by hand:

| Harness | Skills directory |
|---|---|
| Claude Code | `~/.claude/skills/`, or a project's `.claude/skills/` |
| Antigravity | a workspace's `.agents/skills/` |
| OpenAI Codex | `~/.agents/skills/` |

These paths change between versions; your harness's documentation has the current ones, and the
one for skills shared across all your projects.

To run, `issue-queue` needs Python 3 and the GitHub command line tool (`gh`), signed in.

`issue-queue` runs in all three. Its procedure is written in action words (dispatch a worker,
resume it, wait), and `skills/issue-queue/references/harnesses/` has one short file per harness
saying how each is done there. In a harness with no way to start a subagent it works the queue
one issue at a time. `hardware-run`, `retro` and `sibling-sweep` have been run in Claude Code only.
`signoff` has had one run, by hand, before it was written down.

## Skills

| Skill | Use it to |
|---|---|
| [`deploy-check`](skills/deploy-check/SKILL.md) | Take a self-hosted install from "merged" to verified running: say what changed since the running commit, rehearse an installer change in a throwaway container, give the host commands in one block, decide from the commit the service reports whether it is current, and work a failed deploy in a fixed order. Also: rolling back, and adding a deployed remote MCP server to a client. |
| [`go-live`](skills/go-live/SKILL.md) | Take a self-hosted app from merged and never deployed to deployed by the deploy tool, reachable, tracked, health-checked, and watched: read ten lines (health before sign-in, deploy manifest, installer rehearsal, data and backup, public route, tracker entry, first deploy, rollback, registration in a client for a service used through one, and coverage by the host's log watcher where there is one), check the health answer, the route and the running commit with a read-only script, and give the owner every remaining step as one block, in order. The first install only; later deploys are `deploy-check`'s. |
| [`hardware-run`](skills/hardware-run/SKILL.md) | Record a sitting with a real device and a repository's hardware validation checklist: decide what each observation means for the registry of unverified assumptions, and return one pull request that updates every place the result is stated (registry, checklist, status tables and prose, changelog, scanned captures). Where the device has a web interface and a browser tool is there, it takes the readings from the admin page itself, read only. |
| [`issue-queue`](skills/issue-queue/SKILL.md) | Work a repository's open `Prompt:` issues: decide what can run now and in what order, run each to an open pull request with CI green, report once, and restack after merges. Also writes a prompt issue in the queue's format, and turns a written plan into a queue: seeds an empty repository, and writes the tasks' dependencies so independent ones run at the same time. |
| [`overlay-bump`](skills/overlay-bump/SKILL.md) | Take one package in a Gentoo overlay to a new upstream version: a read-only script reports the ebuilds, the Manifest entries, the newest upstream tag, and every file that states the old version; then what changed upstream is read, and one pull request carries the new ebuild, the Manifest, and what the overlay's rules say changes with them, naming the last build phase that completed. It never installs the package or merges. A first ebuild for a new package is not covered. |
| [`perf-check`](skills/perf-check/SKILL.md) | Find out whether a live self-hosted web app is slow, where, and why: measure every kind of page (first and repeat visits, on desktop and a simulated phone) and every API route against the health route with a read-only script, judge the numbers against fixed limits, find the cause in the code, prove a fix on the live page in a test browser or on a scratch copy, and draft one prompt issue per confirmed problem for `issue-queue`. A number that is missing or partial is reported as no verdict, never as a pass. It changes no app code, and files nothing without your approval. |
| [`release-prep`](skills/release-prep/SKILL.md) | Prepare a release up to the tag and never the tag: read the checkout with a script (every place a version is stated and whether they agree, the latest tag, the commits since, the changelog's unreleased section, CI on the default branch), propose the next version with the reason for the owner to confirm, open one pull request that makes every stated version and the changelog true, then hand the owner the tag and publish commands in one block with the list of what waits downstream, and check afterwards that what was published matches the tag. A repository that states no version is reported as following its default branch and left alone. |
| [`retro`](skills/retro/SKILL.md) | Review a period of work from its records and return one report in five fixed sections: what is waiting on you and for how long, which records no longer match the work, which deploys are refused, down, or never checked, which rules a session broke, and which hand procedures have earned a skill. It only reports: it changes no record, closes nothing, and files nothing until you say which items to act on. |
| [`scan-fixes`](skills/scan-fixes/SKILL.md) | Take one security scan's report (SARIF) for one repository to open fix pull requests: a read-only script says which files moved, changed, or are copies since the scan, every finding gets one status with its proof (open, already fixed, not reproducible, fixed elsewhere, or yours to decide), and the open ones are grouped so no two pull requests edit the same file. After you pick, each is fixed with a test that failed first and reviewed by an agent that did not write the fix. It never files an issue for an open hole, never puts the report or its exploit steps in the repository, and never merges. |
| [`signoff`](skills/signoff/SKILL.md) | Clear the steps that finished work left for you: close the ones live evidence proves (the running commit includes the change, the tag exists, the check is required) with the proof written down, show you the ones that need eyes as a screenshot with one question, and group the rest into short sittings by place, with the commands ready to paste. It runs nothing on a host, changes no setting, and never closes a step on a guess. `retro` tells you what is waiting; `signoff` settles it. |
| [`sibling-sweep`](skills/sibling-sweep/SKILL.md) | Take one change across a family of similar repositories: find every repository it applies to with a probe, separate what is identical from what must be worked out per repository, pilot one, then open one pull request per repository with CI verified and report in one table. Merges them, one at a time, only when you chose that for the sweep. |

## What to say

A skill loads when a request matches its description, so the wording matters less than naming the
job. These are the requests each one was written for.

| Skill | Say |
|---|---|
| `go-live` | "take <app> live" · "first deploy of <app>" · "what is <app> still missing to be live" |
| `issue-queue` | "work the issue queue in OWNER/REPO" · "write a prompt issue for <idea>" · "turn `docs/plans/<plan>.md` into prompt issues in OWNER/REPO" · "merged" (after you merge a PR from a run) |
| `hardware-run` | "do the hardware pass on OWNER/REPO" · "run steps 10-13 of the hardware checklist" · "record what the device did" |
| `overlay-bump` | "bump CATEGORY/PACKAGE in the overlay" · "is this package behind upstream" · "package the new tags" |
| `perf-check` | "performance test <app>" · "why is <app> slow" · "check <app> again after the fix" |
| `release-prep` | "prepare a release of OWNER/REPO" · "get this ready to tag" · "what is left before we ship" · "it's tagged" (after you push the tag the skill handed you) |
| `retro` | "what is waiting on me" · "review the last two weeks" · "is anything stale or down" · "what should become a skill" |
| `scan-fixes` | "fix the findings in this scan report for OWNER/REPO" · "which of these findings are still open" · "here is the SARIF, open PRs" |
| `signoff` | "run signoff" · "clear what's waiting on me" · "what can be ticked off" · "what can I clear while I'm at <place>" |
| `sibling-sweep` | "apply this to all the siblings" · "roll this fix out everywhere" · "which repos still need X" |

Asking for one numbered issue ("address issue #12") is deliberately not an `issue-queue` request:
that usually means "show me before committing", and a prompt issue is already the approval to
reach a pull request.

### issue-queue: from a plan to merged pull requests

Three requests, in order. Each stops and shows you something before it changes anything.

1. **File the plan.**

   ```
   Turn docs/plans/<plan>.md into prompt issues in OWNER/REPO. The repo is empty.
   Show me the list (title, builds on, runs after, needs the owner, files) before filing.
   ```

   In an empty repository it first offers one commit to the default branch holding the spec and
   the plan, and waits for your word: without it no worker can branch or read the plan. Read the
   list before you approve it. One long chain means either the plan really is sequential or a
   task claims to need more than it does, and that is cheaper to fix in the plan than in ten
   filed issues.

2. **Run it.**

   ```
   Work the issue queue in OWNER/REPO.
   ```

   It posts a plan, asks who merges, and starts. The **Lanes** line says what runs at the same
   time and what waits for what; the table says what is held and why. It ends with one report:
   each pull request, what to check when reviewing it, and the merge order.

3. **Merge, then say "merged".** It rebases what is left, re-reads CI and starts anything the
   merge unblocked. Use merge commits for stacked pull requests, not squash.

   If you answered "merge them for me" in step 2, this step is the run's: it merges each pull
   request when its CI is green, in the planned order, with a merge commit, and carries on with
   what that unblocks. It still leaves you the ones a person should decide (a required review,
   an installer change it could not rehearse, a check that failed and then passed), and it never
   tags, publishes or deploys. To skip the question, say it up front: "Work the issue queue in
   OWNER/REPO and merge as CI passes."

### issue-queue in Antigravity: approvals

By default Antigravity asks you to approve each shell command that is not on its allowlist, and a
queue run issues many of them from several workers at once. A worker waiting for an approval
holds up its lane. Two ways to let a run through:

- **Set the project's execution policy** to run commands in the sandbox, or to always proceed.
  The skill tells workers to stay inside `<clone>/.worktrees/` and never push or merge, and only
  the orchestrator pushes and opens pull requests. Those are instructions, not a barrier: with
  always proceed, nothing asks you before any command, and that includes a push, a merge, and a
  release.
- **Or keep approvals and allowlist only the read-only scripts**, each by its full path, so you
  are still asked before a push, a merge, or a release:
  - `python3 <skill-dir>/scripts/scan_queue.py`
  - `python3 <skill-dir>/scripts/prepush_check.py`
  - `python3 <skill-dir>/scripts/ledger_check.py`

  Most of the others are left out because they have an option that changes something
  (`landed.py --opened` moves a pull request, for one), and a prefix cannot leave an option out.
  This is no barrier to an agent that can write to the scripts' folder or to the clone's
  `.git/config` without asking you, and a redirect (`> file`) after an allowed command may go
  unasked too.

Expect many approvals with the second way. A shorter prefix is not a safe shortcut, because the
allowlist matches how a command starts and not what it does:

- `python3` and `.venv/bin/python` run any program, `merge_pr.py` included.
- `gh api repos/` also matches a merge, a release, and a commit (`-X PUT`, `-f`). Naming the
  method first does not help, since a later `-X` replaces it.
- `git` commands can run other programs or write files (`git difftool -x`, `git rebase --exec`,
  `git log --output`).
- `pytest` and the other gate tools run the code on the branch, which can do anything you can.

The setting names are Antigravity's as of November 2026.

You don't write the header lines (`Builds on`, `Runs after`, `Needs the owner`) yourself. The
skill derives them from the plan, so the plan is where to be precise. Per task:

| In the plan | Why |
|---|---|
| The files it creates, and the existing files it edits | Decides what can run at the same time. Two tasks that only create files are independent; two that change the same function are not. |
| What it uses from an earlier task, by name (`Consumes: access.admin_required`) | Becomes `Builds on`: the task starts from the other's branch without waiting for a merge. |
| Anything that must be merged or decided first | Becomes `Runs after`: the task is held. |
| Any step only you can do (at a device, pushing a tag, a deploy) | Becomes `Needs the owner`. |

And once, at the top of the plan:

- **The files every task adds to** (a route table, shared test fixtures, a status line in the
  rules file). Plans tend to leave these out of each task's list; naming them once lets the run
  treat them as append points and not as a reason to serialise.
- **A constraints section** (language and versions, the checks that must pass, what must never be
  committed). Until the first task creates the repository's rules file, this is what workers
  follow.
- **No instruction about ordering**, such as "pull requests stack in task order". It makes one
  chain out of tasks that could have run side by side. Let the dependencies decide.

## Conventions

- **Generic.** Skills carry no hostnames, addresses, names or account details, and use
  placeholders such as `mcp.example.com` and `user@example.com`. Anything specific to one
  repository belongs in that repository's own rules file (`CLAUDE.md`, `AGENTS.md` or `GEMINI.md`), which a skill
  reads when it runs.
- **Limits stated.** Every skill says what it never does without you (merge, tag, publish, send,
  delete, spend) and what it reports when it stops.
- **Self-contained.** A script two skills need is copied into each. CI fails if the copies differ.

## Checks

CI runs three jobs, all standard library Python:

- the repo's tests, `python -m unittest discover -s tests -v`, then each skill's own from
  `skills/<name>/tests/`
- a privacy scan over every tracked file and every commit's author, committer and message:
  `python .github/scripts/privacy_scan.py`. It reports the location and the rule, never the
  matched text. A denylist of terms no pattern can know is read from the `PRIVACY_DENYLIST`
  secret; without it (forks, local runs) only the pattern checks run.
- a copy check: `python .github/scripts/check_script_copies.py`

## License

MIT. See [LICENSE](LICENSE).
