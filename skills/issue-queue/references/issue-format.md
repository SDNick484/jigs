# The prompt issue format (the queue's contract)

A prompt issue is read twice: by a planner deciding what can run, and by a fresh session doing the work. The prose serves the session; three header lines serve the planner. A fourth, `Check`, serves whoever closes the step the issue leaves behind.

## Why add header lines (and not only labels)

Planning #30 to #33 from prose alone showed two failures a planner can't be trusted to avoid:

- **The dependency was written in the other issue.** #30 (`harmony_fix_device`) never mentions #31. #31 says "If `fixit` is missing ... the fix-a-device issue needs rethinking before anyone builds it", naming #30 by description, not number. A planner reading #30 alone would start it.
- **"Owner" is not a gate.** #30 says "the owner's 4.15.600 hubs" and "the owner also runs webOS" and needs nothing from them. #31 says "It needs the owner at home with the remotes". A keyword match can't tell them apart; a line that says `Needs the owner: no` can.

Labels were the other option. They are good for filtering but carry no reason and no issue number, and the reasons are what the plan shows the owner. Header lines next to the existing `**Suggested model:**` line keep everything in the one place the writer already edits. Labels stay optional.

## Template

```markdown
This issue is a prompt for a fresh agent session. Paste it, or say "work the issue queue in <repo>".

**Suggested model:** <heavy | standard | fast>. <one-line reason>
**Runs after:** <none | #N (why: what it must settle first)>
**Builds on:** <none | #N (what it uses from it)>   (optional; leave the line out when there is nothing)
**Needs the owner:** <no | before starting: why | at the end: what step, e.g. pushing the tag>
**Check:** <deployed; look /path; at phone>   (only with an "at the end" part; how that step is settled, words below)
**Reserves:** <none | HARDWARE_VALIDATION step 14, ...>   (a suggestion; the queue run assigns the final numbers)

## Goal
<one paragraph; ends with "One PR against `main`, CI green.">

## Why
<the problem, concretely>

## What is already on `main` to build on
<only when it builds on recent work; cite the PRs>

## What to build
<the design, decisions already made, refusal cases>

## Tests and docs
<what to test; which docs change, per the repo's agent rules file (CLAUDE.md, AGENTS.md, GEMINI.md)>

## Done when
The PR is open with the verification gate and CI green, and its description lists the decisions made, any deviation from this prompt, and what is unverified on hardware.
```

Rules for the header:

- `Runs after` names issues by number with the reason, and is written on **both** sides: if #31 can overturn #30, #31 also says so in prose ("If X, #30 needs rethinking") so a reader of either finds the other.
- `Builds on` is for code, `Runs after` is for outcomes. "Uses the session cookie #13 adds" is `Builds on: #13`: the queue starts this issue from #13's branch without waiting for a merge. "#31 decides whether this design survives" is `Runs after: #31`: the queue holds it. Writing a code dependency as `Runs after` is safe but serialises the whole plan behind the owner's merges.
- Name the files the issue creates and the existing files it edits, under "What to build". The planner uses them to decide what can run at the same time. Name only the files this issue touches. Never list another lane's files to say "do not edit X", because `scan_queue.py` extracts every filename in the body to compute pairwise overlaps.
- `Needs the owner: at the end` means the session can run to the PR and stop there (for example a release PR whose tag push needs the owner). `before starting` means the queue holds it.
- An "at the end" step says only what the owner does. "Deploy it, then look at the list" is two things, and where deploys happen by themselves the first is already done when the owner reads it. Write "say whether the prices line up", and put `deployed` on the `Check` line.
- Model choice is a tier, not a model name. An issue outlives the session that wrote it and may be run from another harness; each harness file (`harnesses/`) maps the tier to what it runs, and model names go out of date.
  - `heavy`: a new subsystem, safety-relevant refusals, tricky concurrency.
  - `standard`: well-bounded feature work, checklists, mechanical releases.
  - `fast`: small edits or mechanical scaffolds that a test proves.

  Name one tier first; an alternative after "or". An issue written earlier with a model name still works: `scan_queue.py` prints the tier it reads from the line (`Opus`, `Sonnet` and `Haiku`, and their counterparts elsewhere), or `unknown`, in which case choose from the reason and say so in the plan.

## The `Check` line

An "at the end" step waits for a person even when a machine could see that it is done. In one tracker with 104 of these steps, half of the closed ones had taken nine days or more, and more than a third of all 104 mentioned a deploy, an install, or an upgrade. The `Check` line says how the step is settled, so a tracker that reads it can close what evidence settles and show what is left with the place it has to be done. Words are separated by `;`:

| Word | It is settled when | Who settles it |
|---|---|---|
| `deployed` | every deploy of this repository runs a commit that includes the pull request | the tracker |
| `up` | the same, and each of them answers its health check | the tracker |
| `managed` | the deploy tool has taken this repository's app over | the tracker |
| `tag v1.2.0` | that tag exists | the tracker |
| `look /path` | the owner has seen that page | the owner |
| `at place` | the owner has done the step there: `phone`, `car`, `host`, `desk`, one lowercase word | the owner |

    **Needs the owner:** at the end: say whether the prices line up with the shelf labels
    **Check:** deployed; look /list; at phone

- The line belongs with an "at the end" part. Without one there is nothing to settle.
- When every word is the tracker's, the step closes by itself. So a step that asks anything of the owner needs a `look` or an `at`: `deployed` alone, beside "say whether it reads well", would close it with nobody having looked. `scan_queue.py` prints a note for an issue whose step closes that way.
- When the owner's part is only the deploy, and deploys happen by themselves, write `Needs the owner: no` and leave the line out. There is no step.
- A word that is not in the table makes a tracker ignore the whole line, so that a typing mistake never closes a step. `scan_queue.py` prints such a word while the issue can still be fixed.
- `look` takes a path and never a whole address: the issue may be public.
- The line is optional. An issue without it works as before, and older issues need no change.

## Changes to #30 to #33 under this format

Only header lines are added; the prose stays.

| Issue | Add |
|---|---|
| #30 fix a device | `**Runs after:** #31 (H-FIXIT must be checked on the real hubs; if fixit is missing or shaped differently on 4.15.600, this prompt is rewritten first)` · `**Needs the owner:** no` · `**Reserves:** HARDWARE_VALIDATION step 14` |
| #31 hardware validation | `**Runs after:** none` · `**Needs the owner:** before starting: at home with the remotes, does the physical steps, and decides the two questions under "Decisions to bring back"` · and in its prose, "#30" instead of "the fix-a-device issue" |
| #32 history noise | `**Runs after:** none` · `**Needs the owner:** no` |
| #33 release 0.4.0 | `**Runs after:** #31, #30, #32 (the owner decides which must land first)` · `**Needs the owner:** before starting (which issues to wait for) and at the end (pushing the v0.4.0 tag publishes to PyPI)` |

The opening line of each changes from "Paste it, or say 'do issue #N in mcp-server-harmony'" to "... or say 'work the issue queue in mcp-server-harmony'". "Do issue #N" would trigger the single-issue skill, which stops for approval before committing; a prompt issue is already the approval to reach a PR.
