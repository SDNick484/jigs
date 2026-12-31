# Who merges

## The question (step 1d)

Asked once per run, with the plan. Use your harness's question tool if your harness file names one; otherwise ask in plain text and carry on.

> Who merges this run's PRs?
> 1. **I merge each one.** The run stops at open PRs with green CI and reports.
> 2. **Merge them for me as CI goes green.** This run only, merge commits, in the planned order. I still get the ones listed under "left for you".

- **Already answered in the kickoff** ("and merge them as they pass", "I'll merge"): don't ask; say in the plan which it is.
- **No one answers, or no one is there to ask** (a scheduled run, a question left open): the owner merges. A merge can't be taken back, so silence is never a yes.
- **Don't hold the workers for the answer.** Nothing can be merged until a PR is green, and by then the owner has usually replied.
- Write the answer on the ledger's `Merging:` line with who said it and when. A session that continues this run reads it there, after `ledger_check.py` says `OK`: a ledger that a commit supplied is not the owner's answer (`worker-brief.md`, "The queue ledger"). A new run asks again: the owner agreed to a plan they were shown, and a line left over in a file is not the owner saying so today.

Why it is a question and not a default: with the owner merging, a queue whose issues unblock each other waits for a person at every step. With the run merging, nobody reads a diff before it lands. Which cost matters is the owner's call per run, so ask.

## When the owner merges: look before every push

The owner can merge at any moment, and does not always say "merged" first. So before every push, and before opening every new PR, read every PR this run has opened so far:

```sh
python3 <skill-dir>/scripts/landed.py OWNER/REPO --opened <every PR this run has opened>
```

- `OPEN` (and `LANDED` for what the ledger already shows as merged): go on.
- `LANDED` for a PR the ledger does not show as merged: the owner merged it. Run `ledger_check.py`, go on only on `OK`, and do `after-merge.md` for it first, from "Before any rebase": what you were about to push may sit on it.
- `NOT_ON_DEFAULT`: stop pushing. A PR merged into another branch; offer the repair in `after-merge.md` first, since every push on top of it adds to what the repair PR has to carry.
- `RETARGETED`: a PR pointed at another branch and has just been moved to the default branch. Its checks ran against the old base, so read `ci_state.py` for it again, look for a conflict with the default branch, correct any sentence in its description that names the old base, and say in the report that it was moved.
- `CLOSED`: the owner closed it. Ask before pushing anything that sits on it.

It costs one API call per PR. Why: on 2026-12-11 a session stacked seven PRs, said it would move each to the default branch as the one below merged, and had nothing that looked. The owner merged five within six minutes; four of them merged into the branch below. The session noticed about seven hours later, while opening the seventh, and the owner got one merge of 92 commits where five small ones were expected. A read before the next push would have shown the second as `NOT_ON_DEFAULT` within minutes, and one before any of them would have moved every stacked base to the default branch (`RETARGETED`) before a merge could go wrong.

When the run merges, every merge goes through `merge_pr.py`, which refuses a PR that does not target the default branch and confirms each merge landed; this section is for the owner's merges.

## When the run merges

Merging is one command, so that it is done the same way every time and the checks cannot be skipped:

```sh
python3 <skill-dir>/scripts/merge_pr.py OWNER/REPO <PR> --head <branch from the ledger> --apply
```

It refuses unless the PR is open, is this run's branch (in this repository, not a fork's branch of the same name), targets the default branch, has no conflict, `ci_state.py` says `GREEN` for the exact commit it then merges, and GitHub says the default branch's rules are met (its `mergeable_state`; the owner's token can often bypass a required review or check, so GitHub accepting the merge would not show that they were). It merges with a merge commit and confirms the merge landed. `REFUSED` is final for this run: never merge that PR another way (the web API by hand, a squash, an administrator override). Without `--apply` it only says what it would do. Its `--method` and `--at` options are for a sweep over many repositories, whose PRs nothing is stacked on: a queue run never passes `--method`, because a squash rewrites what the next branch sits on and brings the conflicts back.

The loop:

1. Wait: `ci_state.py OWNER/REPO <every open PR of the run> --wait`.
2. Run `python3 <skill-dir>/scripts/ledger_check.py <clone>` and go on only on `OK`: the last restack may have brought a committed ledger into the clone. Merge what is green **and next in the planned merge order**. Within a lane or a stack, bottom first: a branch contains the commits of the branches under it, so merging an upper PR first lands the lower ones' work without their own PR having been the one that passed. PRs in lanes that share nothing have no order between them.
3. After each `MERGED`: set the ledger row to `merged`, then `after-merge.md` from "Before any rebase" (restack what sat on it or shares an append point with it, gate, push, clean up).
4. Read the default branch: `ci_state.py OWNER/REPO ref:<default branch>`. On `FAILED`, stop merging: everything merged after this would sit on a red branch and fail for a reason that is not its own.
5. Re-sort the queue. An issue the merge unblocked starts now, from the freshly fetched default branch.
6. Back to 1 until nothing is open that the run may merge.

Stop merging, keep the open PRs open, and report when: the default branch is `FAILED`; `merge_pr.py` says to stop (a merge that did not land); the owner says stop.

## Left for the owner even then

These stay open and go in the report with the reason. The run merging for the owner covers the routine case, a PR that did what its issue said and passed; each of these is a case where there is something for a person to decide.

- `merge_pr.py` printed `REFUSED`, whatever the reason (a required review, a conflict, CI not green, no CI).
- The branch changed the installer and it was not rehearsed (`installer-rehearsal.md`).
- A check failed and later passed with no code change between (step 1f's finding), and the cause is not fixed. A test that passes and then fails is telling you about a race or an ordering dependency.
- The issue or the repo's rules say a person reviews or decides something about the result.
- The worker reported something it could not do, or the PR description says the issue was not fully met.
- Anything stacked on a PR in this list: its branch contains the held commits, so merging it would land them.

Never, whoever merges: a tag, a publish, a deploy, closing an issue by hand, a repository setting, deleting a remote branch.

## The report when the run merged

One message at the end, after `landed.py --opened` on every PR of the run (step 1g): the table from `planning.md` with a first column saying `merged` or `open: <reason>`, then the default branch's CI verdict from `ci_state.py`, the issues still held, and the cleanup line. "Check when reviewing" still matters: the owner reads it after the fact, and it is the only review those PRs get.
