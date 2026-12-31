# Planning the queue

## Sorting rules

Apply in this order; the first that matches decides the group.

1. **Already has an open PR** (`scan_queue.py` shows `open_pr`): in progress. Not started again, also when that PR is marked `never a base`. A PR the script prints as `Not counted as work in progress` is not in `open_pr`: sort its issue as if it had no PR.
2. **Header `Needs the owner: before starting`**, or prose that needs them before any work ("needs the owner at home", "Before starting, check with the owner"): **needs the owner**. Write the question they have to answer, taken from the issue.
3. **Publishes or tags** (PyPI, a release tag, a deploy) even if the prose doesn't say "owner": **needs the owner**, placed last. A publish is irreversible, and what it should contain depends on what else merges first.
4. **Header `Runs after: #N` with #N still open**, or prose "run after #N": **blocked on #N**.
5. **Header `Builds on: #N`**: if #N is merged, ignore the line. If #N is in this run or has an open PR that may be a base, this issue **stacks on #N** and runs in #N's lane. If #N is not in this run and every open PR for it is marked `never a base`, this issue is **blocked on #N** until one of them merges: never start it from a fork's branch or from a PR so marked (`SKILL.md`, 1b). If #N is held (blocked, or needs the owner), this issue is held with it.
6. **Premise at risk**: another open issue's outcome can invalidate this one's design. Signs: `scan_queue.py` lists a shared identifier (an assumption id, a field name, a tool name) between the two, and the other issue verifies, measures or decides that identifier. Read both passages; if the other issue says this one would need rethinking, it is **blocked on** that issue. If it only adds to the same files, it is a collision (below), not a dependency. Example: #30 builds on assumption `H-FIXIT`; #31 says if `fixit` is missing on the real hubs "the fix-a-device issue needs rethinking". Neither cites the other by number; the shared identifier `H-FIXIT` is the link, and `scan_queue.py` prints it.
7. Otherwise: **can run now**.

`Runs after` and `Builds on` answer different questions. `Runs after` waits for something only a merge or a person can settle: a decision, a measurement, a release. `Builds on` needs code that will exist as soon as the other worker commits, so waiting for the owner to merge would only idle a worker. When the prose says "after #N" without saying which, ask what it needs from #N: its code, or its outcome.

`Needs the owner: at the end` (a gate after the PR exists, such as pushing a tag after merge) does not hold an issue: run it to the PR and put the gated step in the report.

When the header is missing, say "planned from the prose" next to that issue in the plan.

### Pull requests marked `never a base`

`scan_queue.py` marks them in two kinds:

- `It counts as work in progress` (a collaborator's PR from a fork, or a bot's from a branch here): its issue is in progress like any other. An issue that `Builds on` that one is blocked on #N until that PR merges, not stacked.
- `Not counted as work in progress` (anyone else's PR): sort the issue it says it closes as if it had no PR, and name the PR in the plan as not counted.

## Lanes and collisions

For each pair of runnable issues, decide which case it is. The question is always "could two workers edit the same lines?"

| Case | Test | What to do |
|---|---|---|
| Disjoint | No file in common, or only files one of them creates | Same time, from `main`, no stack |
| Append points only | The common files are lists both add to, **one entry per line**: a table row, a changelog bullet, a route or tool registration, a name in a registry, a numbered step | Same time, from `main`; stack the finished branches in merge order and resolve the appends once |
| Same code | Both change the body of the same existing function, the same schema, the same config block; both extend the same paragraph or the same one-line list; or one has `Builds on` the other | One lane, in order; the second starts from the first's finished branch |

Open the shared spot and look at its shape before calling it an append point. A paragraph that several issues each extend, or a list written on one line, is the same code: every branch rewrites the same lines. Put those issues in one lane, or offer the owner a small first PR that turns the spot into a table or a one-per-line list, and run the rest after it merges. Git merges two additions on different lines by itself and conflicts on two edits to the same line, so a sentence listing every flag, or an enum written on one line, conflicts once per branch however small each change is. One run resolved about twenty such conflicts by hand across seven branches, all from four spots of this kind. When three or more issues share such a spot, offer a prep PR first: one row or one item per line, and a heading per issue where each will add a section. It is a PR like any other; the run never writes to the default branch to prepare it.

If you cannot tell whether a shared file is an append point or the same code, treat it as the same code. A lane that was not needed costs a few minutes; a parallel edit that was not safe costs a hand-merged conflict and a review that can't trust it. Two agents rewriting one function in parallel produce a conflict that has to be resolved by guessing what both meant; a lane costs minutes and removes the guess.

A lane is a chain: `#12 → #13 → #15`. Lanes that share nothing run at the same time. A lane can fork: `#13` and `#14` both build on `#12` and are disjoint from each other, so both start when `#12`'s worker commits. Stacked branches merge bottom first; say so in the plan.

Collect, per runnable issue, the append points it will touch: what the issue names, plus what the repo's rules say changes together (for a new tool in an MCP server, for example: `server.py`, the README tool table, CHANGELOG `[Unreleased]`, the tool-name set in `tests/test_tools.py`, a HARDWARE_VALIDATION step, maybe `assumptions.py`). Two issues sharing any of these conflict after the first merge.

- The merge order in the plan is provisional until every worker has reported. Reorder when the work says so: a branch that came back smaller than expected (documentation only, say) moves to the bottom, where it merges first and stops blocking the branches that were stacked on it. Slots already handed out keep their numbers. Say in the report that the order changed and why.
- Stack when two or more runnable issues share an append point. Merge order: the smallest and most independent first, the one most likely to need review rework last (rework low in a stack forces restacking everything above it).
- Hand out numbered slots in merge order: next free checklist step, next migration number. Write them into each worker's brief so no two branches write the same "step 10": an issue's own number is a suggestion written before other work landed.
- A single runnable issue needs no stack, but still check its append points against open PRs and against issues that will run later (they tell the owner where the next conflict will be).
- When the plan stacks anything (a lane of two or more, or branches stacked for their append points) and `scan_queue.py` printed `delete branches on merge: off`, add a **Suggestion** line to the plan: turn on "Automatically delete head branches" (Settings, General). With it on, when a PR merges and its branch is deleted, GitHub moves any PR that pointed at that branch to the default branch, so a base typed by hand outside the scripts heals itself instead of merging into the branch below. It is the owner's setting: the run never changes it (Limits). The script reads it from `gh api repos/OWNER/REPO -q .delete_branch_on_merge`; GitHub shows it only to a token that can administer the repository, so `unknown` gets no suggestion, only a mention. Why: both stacks that merged into their own branches (2026-12-02 and 2026-12-11) were in repositories with it off.

## What a long run costs

The orchestrator pays for every turn it takes, and each turn re-reads everything the run has put in its context so far. One run of 26 issues took 343 orchestrator turns and by the end re-read several hundred thousand tokens on each. Three habits keep that down, and all three are cheaper than a stronger or weaker model:

- **Fewer turns.** One `ci_state.py ... --wait` for the batch, not a watcher per PR. Workers reply once (`worker-brief.md`). Dispatch every worker that can start in one response.
- **Less text.** Send a gate's or an installer's output to a file under `.queue/` and print its summary line. The scripts print verdicts; don't print their JSON unless you are debugging them.
- **A new session at a natural stop.** The ledger holds everything a new session needs. When the owner merges, the report is that stop: say in it that the next step ("merged", or "continue the issue queue") can be started in a new session. When the run merges for the owner there is no such stop; keep going.

On the tier of the session itself: sorting and lanes (1b, 1c) are judgment, and a wrong lane costs a hand-merged conflict. After the plan is posted, the run is mostly scripts and their verdicts, and the standard tier is enough for it. Which model the session runs on is the owner's; if you can tell it is the heavy tier, say this in one line under the plan.

## Plan format (posted before starting)

The `Model` column shows the issue's tier and, in brackets, the model your harness file gives for it on this run:

```markdown
**Queue plan for OWNER/REPO** (main is GREEN at abc1234; planned from the prose for #30-#33: no header lines)

| # | Issue | Group | Model | Why |
|---|---|---|---|---|
| 32 | stop `call` adding history noise | run now | standard (<model>) | no dependency, no owner step |
| 31 | hardware validation 10-13 | needs the owner | standard (<model>) | needs you at home with the remotes; brings 2 decisions back |
| 30 | harmony_fix_device | blocked on #31 | heavy (<model>) | rests on H-FIXIT, which #31 checks |
| 33 | release 0.4.0 | needs the owner, last | standard (<model>) | publishes; question below |

**Lanes:** <#32 alone | A: #12 → #13 and #14 (both start when #12 commits) · B: #16, at the same time as A>
**Collisions:** <none among runnable | list of shared append points and the stack order>
**Numbers handed out:** <HARDWARE_VALIDATION step 14 → #30 (when it runs)>
**Merge order:** <...>
**Who merges:** <you, each PR | the run, as CI goes green (you said so) | asking below; workers start meanwhile>
**Guard:** <present | absent: <the probe's hint>; the plugin from the jigs marketplace carries it, and the run goes on under the written rules | off (JIGS_GUARD=off) | not available here>
**Suggestion:** <only when the run stacks and delete-branches-on-merge is off: turn on "Automatically delete head branches" (Settings, General). Yours to change; the run never does>
**Starting now:** #32. <or: "Waiting for your answer on X before starting.">

**Questions for you:**
- #33: ...
```

## Report format (sent once, when every started PR has finished CI)

```markdown
All N PRs are open with CI green.

| PR | What it does | Check when reviewing | Unverified on hardware |
|---|---|---|---|
| #34 | ... | the decision taken on X (and why) | ... or "nothing: no hub behaviour" |

**To merge** (every PR targets `main`; `landed.py --opened` read each one back <or: "#35 was opened against `<branch>` and I moved it to `main`">):
1. Merge #34 with a merge commit (not squash).
2. Reply "merged". I check it landed on `main`, rebase #35 onto it and re-read CI.
3. Merge #35 the same way.
**Still held:** #31 (needs you at home), #30 (after #31 settles H-FIXIT), #33 (your call: ...).
```

"Check when reviewing" is the thing a reviewer can't see from the diff: a decision the worker made, a deviation from the prompt, a test that was scaled down. Take it from the PR description's decisions section.
