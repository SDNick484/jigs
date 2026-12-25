# Restacking, conflicts, and after "merged"

## First: read the ledger and check that the merge landed

Run `python3 <skill-dir>/scripts/ledger_check.py <clone>` and go on only on `OK` (`worker-brief.md`, "The queue ledger"). Then read the ledger (`<clone>/.worktrees/queue-state.md`) for the stack, the branch names and the merge order, then check every PR the owner says they merged (when the run merged it, `merge_pr.py` has already made this check and printed `MERGED`):

```sh
python3 <skill-dir>/scripts/landed.py OWNER/REPO <PR> [<PR> ...]     # every PR the owner says they merged
```

Go on only when every line says `LANDED`. `NOT_ON_DEFAULT` means the PR was merged into another PR's branch: GitHub shows "merged" and the default branch has none of it. Say which PR, and offer the repair: find the branch that holds the merged work (`git branch -r --contains <merge commit>`) and open a PR from it into the default branch. When the merges are spread over several branches, one PR per branch, lowest in the stack first. `WRONG_BASE` on a PR that is still open is the same mistake before it happens: if this run opened it, retarget it with `landed.py OWNER/REPO --opened <N>` (it moves the PR and reads the base back), read its CI again, and tell the owner. Step 1g runs the same check before the report, so seeing this here means a PR was opened or moved since.

One run merged a stack of PRs into each other this way before anyone noticed. This check makes it one command to see.

## Before any rebase: deepen

The push recipe in some hosted sessions ends with `git fetch --depth=1 origin <branch>`. That makes the branch tip a shallow boundary, so a later rebase finds no common ancestor and reports **every file** as an add/add conflict. If a rebase shows conflicts in files the branch never touched, this is why. Abort and deepen:

```sh
git rebase --abort
git fetch --depth=50 origin main
git fetch --depth=50 origin <branch>
```

Then rebase again. Never resolve a wall of add/add conflicts by hand.

## Restacking (initially, and after each merge)

In merge order, one branch at a time:

```sh
git fetch --depth=50 origin main
git checkout <branch-1> && git rebase origin/main
# resolve, gate, then:
git checkout <branch-2> && git rebase <branch-1>
...
```

After the owner merges the bottom PR with a merge commit, rebase the next branch onto `origin/main`; git drops the commits that are already there. If they squash-merged instead, the next branch's copies of those commits no longer match; use `git rebase --onto origin/main <old-branch-1-tip> <branch-2>` and tell them the next one should be a merge commit.

Push each with `git push --force-with-lease origin <branch>` (only branches this run created), then update the first line of each PR body: which PR it sits on, "review the last commit only", the merge order, and any renumbered slot ("The hardware step is now 12").

## Resolving append conflicts

The usual conflict is two branches appending at the same place: two README tool rows, two CHANGELOG bullets, two names in a test set, two "step 10" sections. Keep both, in merge order, and renumber what the plan renumbered. Then check, because keeping both is not always a text operation (both happened on 2026-11-12):

- **Lists of constructor calls or literals** (`assumptions.py`): joining two appended `Assumption(...)` entries dropped the `),` and `Assumption(` between them. Read the merged region as code; the gate catches the syntax error but not a merged-into-one entry that still parses.
- **Markdown tables**: joining two rows with a blank line between them splits the table into two, and the second half renders as text. Look for a blank line inside every table a conflict touched.
- **Numbered sections**: a "step 10" heading, the "Which step confirms what" table row, and any cross-reference ("see step 10") must all move together.

```sh
git diff --name-only --diff-filter=U            # during the rebase: which files conflicted
git diff origin/main -- <file>                  # after: read every conflicted region
```

Then gate the branch (next section), and `ci_state.py` after the push.

## Gate after a rebase

A worker ran the full gate on its branch before handing it back. After a rebase the question is what the new base changed, and CI will run the whole gate on the pushed branch whatever you run here. So:

| The rebase | The repo has CI | Run locally before pushing |
|---|---|---|
| Applied with no conflict | yes | Nothing. Push; CI on the new base is the gate, and `ci_state.py` reads it. |
| Had conflicts you resolved | yes | The gate's static checks (lint, format, types) and the tests of every file a conflict touched. Then push. |
| Either | no (`NO_CI`) | The full gate. Nothing else will run it. |

When the gate took under about two minutes in step 1a, skip the table and run all of it every time: it costs less than one failed CI round trip.

Why: this rule used to be "the full gate after every rebase", written for a suite that ran in seconds. On a repo whose suite took eight to fifteen minutes, branches were gated by the worker, rebased when the default branch moved, and gated again in full, several of them twice, for a result CI then produced a third time. The full local gate after a rebase catches nothing CI does not; what it buys is a faster answer, and only when the gate is fast.

What never changes: `ci_state.py` decides green, a red CI run after a rebase is fixed on the branch, and a conflict's merged region is read as code (above) before anything is run.

## Clean up what merged

Every worker left a worktree and a virtualenv under `<clone>/.worktrees/`, and a local branch. Do this after the restack, not before: a squash-merged branch below another needs its old tip for `git rebase --onto`, and the tip is easiest to find while the branch still exists. Dry run first, and show the owner the table:

```sh
python3 <skill-dir>/scripts/cleanup_merged.py <clone>                # a table, nothing changes
python3 <skill-dir>/scripts/cleanup_merged.py <clone> --apply        # removes the REMOVE rows
```

One verdict per worktree under `.worktrees/`, whether this run made it or an earlier one left it:

- `REMOVE`: a pull request from the branch is merged, its merge commit is on the default branch, the branch has nothing past what was merged, and the worktree is clean. `--apply` runs `git worktree remove`, then `git branch -D`, then `git worktree prune`.
- `KEEP_OPEN`: a pull request from the branch is open. Still in use.
- `KEEP_DIRTY`: changes or untracked files outside `.queue/`. Work no one has committed; never removed.
- `KEEP_UNMERGED`: commits no merged pull request has, or no pull request at all. This includes a branch that got commits after its pull request merged, and one merged into another pull request's branch (`landed.py` says `NOT_ON_DEFAULT`).

The verdict comes from the pull request, not from `git branch --merged`: after a squash merge the branch is not an ancestor of the default branch, so git calls finished work unmerged and the check would keep everything.

What it never does, so none of it needs a second look: no `--force` (git itself refuses a worktree with changes), no remote branch deleted (a merged branch on GitHub is the owner's setting, see the note on opening the PR in `worker-brief.md`), nothing outside `.worktrees/`. `-D` on the branch is safe only because the script has just shown the work is on the default branch; do not run it by hand on anything else.

If a `REMOVE` row fails (a locked worktree, a file git will not discard), the script says so and goes on. Report it; do not retry with `--force`. `git worktree remove` also refuses a worktree whose `.queue/` folder is not excluded from git, so a run whose setup skipped the exclude lines in `worker-brief.md` sees every row fail the same way.

Then update the ledger: take the removed rows out. When no open row is left in the ledger, the run is finished: say so, and say that `<clone>/.worktrees/shared-rules.md` and the ledger can be deleted (they are not removed for you: they are the record if the owner asks what happened).

## After "merged": the two-line report

Set the merged row's stage to `merged` in the ledger, and change "Started from" on each branch that was rebased onto the default branch. Then report, with the cleanup count on the second line and every `KEEP_DIRTY` row named with its path:

```
#26 is in main. #27 and #28 are rebased on it, the gate passes on both, and CI is green on both. Next to merge: #27.
Cleaned up 1 worktree and branch; kept 1 with uncommitted work: <clone>/.worktrees/rate-limit-ui.
```

When that was the last open row: "The run is finished: shared-rules.md and the ledger can go."

Then re-sort the queue (`scan_queue.py`): a merged PR may unblock an issue. If one becomes runnable, say so and include it in the plan; start it if the plan is unambiguous.
