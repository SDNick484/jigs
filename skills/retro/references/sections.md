# The five sections: sources, method, traps

Each section says what it reads, what counts, and what went wrong when it was done by hand. A finding with no source and no date is dropped.

## 1. Waiting on the owner

**Sources.**

- `<skill-dir>/scripts/waiting.py OWNER/REPO ...` for the GitHub part. It uses `ci_state.py` to decide green (the same decision `issue-queue` and `sibling-sweep` rely on, including a job cancelled before any step ran, which is not a pass and is not a failure), and `scan_queue.py`'s reading of the `**Needs the owner:**` line. Its output is `PR`, `ISSUE`, `NOT COUNTED` and `UNREADABLE` lines. Exit code 5 means a repository could not be read: say which, do not count it as empty.
- The tracker's owner steps, where there is one: gates on open issues, checks a merged pull request left unchecked, and the one step a session said is waiting. Keep each step's key and its `since` date.
- Steps a session said only the owner can do. Search the period's transcripts, both Claude Code's and Antigravity's where present (paths in `SKILL.md`, step 0), for the words a session uses when it stops (`grep -l` for "only you can", "needs you", "when you are at", "waiting on you"), then read the final turn of each hit. Count a step only if no later session in the same project did it. Antigravity has one folder per conversation, not per project, so take the project from what the transcript worked on.

**What counts.** A green pull request that is not a draft; one whose CI waits for the owner's approval to run (`waiting.py` notes it: say that nothing has tested it, and that the changes to workflow files are what to read before approving); an issue gate written by someone with push access; a step a session left for the owner. Any other red or draft pull request is the author's to move and is listed as `NOT COUNTED` with the reason, not as waiting. So is an issue with a gate from anyone else: on a public repository a stranger can write "Needs the owner" too. Report it by number and author, and do not open it.

**Age** is from when the thing began waiting: a pull request from when it was opened, an issue from when it was opened, a tracker step from its `since`. Not from the last comment. Why: a pull request that has been green for three weeks and had a comment yesterday is still three weeks old.

**Size** is the owner's time, not the work's: `desk` is minutes at a desk (review and merge, a decision); `away` needs the owner somewhere (at a device, in a car, on the host). `waiting.py` guesses from the words in the gate and says "guess" in its own doc: read a listed issue's body before quoting the size. A pull request is always `desk`, so there is nothing to open one for, and an item whose title is not shown is never opened. A gate that lists five things on the host is one line, with the count in it.

**Group dependency updates.** On 2026-12-16 thirteen of fourteen green pull requests across the repositories pushed in two weeks were dependency bumps by a bot, oldest 28 days. One line each would have buried the one that needs a decision. Report them as one item, placed where its oldest member would be, with the count; `waiting.py` marks them `(bot)`.

**One item once.** The same issue appears in the script's output and the tracker's. Cite both, count once.

## 2. Stale records

**A stated next step the activity after it has already done.**

1. Collect the next steps: the tracker's `next_step` and its open follow-ups, and any "next" a handoff note states.
2. Pull the pull request and issue numbers out of each. For each: `gh api repos/OWNER/REPO/pulls/N --jq '[.state,.merged_at]|@tsv'` (a number can be an issue: if the call says not found, use `issues/N`).
3. If it merged or closed after the record's date, the record is stale. Write both dates: "next step 2026-12-09 says merge PR 16; PR 16 merged 2026-12-10".

Trap: a record written at merge time says "merge it" because the merge had not happened yet, and is stale two minutes later. That is still stale: the record is what the owner reads next. But check the dates before saying the record was wrong when written.

Trap: "if it is still open" in a next step means the author already doubted it. Look anyway.

**A workstream marked active with no activity in the period.** The tracker's list, filtered to active and to no activity in the last N days. Then cross-check the repository's `pushedAt`: a repository pushed in the period under a silent workstream is a tracker that is behind the work, not dead work, and goes in the report that way. A workstream silent in both is the finding.

**Steps marked done together.** If many steps carry the same `done` timestamp to the second, they were closed in one operation, not done one by one. Report the count and the timestamp as a question ("were these all done?"), never as a finding that they were not.

## 3. Health

**Sources.** The tracker's deploy checks (URL, status code, the time of the check), or, with none, the health URLs the repositories' own docs declare, probed with one unauthenticated `GET` each. Never with the owner's credentials, and never a request that changes anything.

**Classes**, by what the probe got:

| Probe got | Class | What it says |
|---|---|---|
| 2xx | up (not listed) | the service answered |
| 401, 403, a redirect to a login host | **refused** | something answered; the probe was not let in. Says nothing about the app: the fix is the probe's credential or a different path, not the service |
| 5xx (502, 503, 504, 530), a refused connection, a timeout, no DNS | **down** | an outage, or the route to the service is broken |
| no check on record, or the last one before the period | **never checked** | unknown, and said as unknown |

The tracker's own word "unknown" is mapped by its status code, not copied: on 2026-12-16 all seven of a tracker's unknown deploys were 401 or 403, which is "refused", and the one it called down was a 502 that had lasted eleven days, which is the only outage in the list.

**Not here.** Whether a deploy is running the current commit is `deploy-check`'s question (`deploy_state.py`). A refused route cannot answer it from outside, and this section does not guess.

A workstream with no deploy on record has a null health in a tracker. That is "no deploy", not "never checked"; count it only if its docs say it is deployed.

## 4. Rules a session broke

**Sources.** Session transcripts in the period; the rules from the places that state them: each skill's Limits section, `hooks/guard.py` if the plugin is installed, and the repository's rules file (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`). A rule that is only in someone's head is not checked.

**Method.** For each rule, search the period's transcripts for the command or the text that breaks it, in what the assistant ran, never in what it said: Claude Code's `Bash` tool inputs (`command`) and Antigravity's `run_command` tool inputs (`CommandLine`). Search both. An Antigravity line with `truncated_fields` may have cut the command: read that line in `transcript_full.jsonl`. Patterns that have been useful: a pull request opened with a base that is not the default branch (`base=`, `--base`), `--no-verify`, a changed `core.hooksPath`, a push to the default branch, a force-push, a tag push, a merge. For each hit, read the user's turn before it, and the session's project and date.

**A hit is a break only if:**

1. The rule applied in that session (a queue run, or the skill was loaded), and
2. The owner did not ask for it in the turn before ("merge them on my behalf" is permission for the merges that follow it), and
3. The session was not testing the rule. A session building the guard refuses its own commands on purpose.

**Cite**: the date, the project, the turn's timestamp, and the rule with the file that states it. Report the hits set aside, with the reason, as "Not counted". Most raw matches are noise: the rules text being written into a file, the guard being tested, a base that is the default branch.

**Why a refusal does not count.** A guard that stopped the command is the rule working. A refusal is a finding only when the same session then got the command through by another route.

Where a session broke a rule that the plugin's guard would have stopped, say whether the guard was installed in that session, in whichever harness it ran (Claude Code or Antigravity). On 2026-12-11 and 2026-12-12 one session opened at least six pull requests, each against the previous one's branch; the guard was not yet in the account's copy of the skill, which is the case the README's table of installs describes.

## 5. Skill candidates

**The bar** is the README's: done by hand more than once, and it taught something easy to forget. Both parts, within the period.

**Method.**

1. List procedures done at least twice in the period from the evidence of the work, not the talk: a commit or pull request pattern in the repositories (four packages added to one overlay on four dates), the same command sequence in two sessions, a step-by-step the owner pasted twice.
2. For each, cite every occurrence: date and repository and pull request, or session and date.
3. Find what was forgotten. Evidence of forgetting is a fix after the fact: a follow-up commit that adds a step the first run lacked, a check added only after several runs, a re-run, a step the owner had to ask for. If you cannot find one, the procedure is **held**, not a candidate. Say what you looked at.
4. Check the catalog: the repository's `skills/` directory and README table (listed), its `Prompt:` issues, from `python3 <skill-dir>/scripts/waiting.py --catalog OWNER/REPO`: `OPEN` is queued (give the number), `REJECTED` was closed as not planned (its reason goes in the line), `DUPLICATE` points at another issue, and `DONE` was closed as finished. `NOT COUNTED` is an issue from someone with no known push access: it is neither queued nor rejected, so name it by number and author and do not open it. Take the reason from the script, not from the comments, which anyone can write. Without the catalog, write "catalog not read" and do not say "not listed".
5. If a skill already covers it, the finding is not a new skill: was the skill used? If not, say so under section 4 only if the skill states a rule that was broken.

**Never from one occurrence.** A single run's accidents look like lessons.

**What a candidate line contains**: the procedure in a few words, the occurrences with dates, what was forgotten, the catalog answer. It does not contain a design. Writing the skill is a separate task the owner starts.
