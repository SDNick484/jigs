# The report

One message, five sections, always in this order. A section with nothing to report says "none found" and what was read to find that; a section with no source says which source it needed.

```
Retro, 2026-12-02 to 2026-12-16 (two weeks)
Read: 47 repositories pushed in the period (gh); the workstream tracker; 85 session transcripts.
Not read: the skill catalog (not on this machine), so section 5 cannot say "listed" or "rejected".

1. Waiting on the owner (3 items, oldest first)
   31d  away  repo-a#13  issue gate: put a real download on the machine before the run can start
   28d  desk  repo-b#21  green PR, a dependency update; with 12 more like it: 13 in all, one sitting
   14d  desk  repo-c#12  issue gate: decide that v1 is ready to publish
   Sources: waiting.py over 47 repositories; the tracker's owner steps. Not counted: 1 draft.

2. Stale records (2)
   "merge PR 16" is the next step on a workstream; PR 16 merged 2026-12-10 (tracker entry 2026-12-09).
   workstream-x is active; last activity 2026-11-24; its repository was not pushed in the period.
   Sources: tracker next steps and log; gh for each PR's state.

3. Health (1 down, 7 refused, 2 never checked)
   down: app-a, HTTP 502 since 2026-12-05 (11 days).
   refused: app-b, app-c, ... HTTP 403 to an unauthenticated probe: reached the access layer; says nothing about the app.
   never checked: app-d (no check on record).
   Sources: the tracker's deploy checks.

4. Rules broken (1)
   2026-12-11 and 2026-12-12, project-p, at least six pull requests opened with a branch as the base (first at 22:26): the rule "every pull request targets the default branch" in the issue-queue skill and its guard.
   Not counted: refusals by the guard in sessions that were testing it; merges the owner asked for in the turn before.
   Source: session transcripts.

5. Skill candidates (1, 1 held)
   Candidate: adding a new package to a packaging overlay. Done 2026-12-01, 2026-12-08, 2026-12-11 and 2026-12-14 (repo-e PRs 11, 12, 13, 18). Forgotten: the overlay's CI check and rules file were added only on the fourth, after three packages went in without it. Catalog: not listed.
   Held: the security scan and fix round on 2026-12-08 and 2026-12-15 (two occurrences, nothing known to have been forgotten).
   Sources: the repository's commit history; transcripts.

Which of these do you want acted on?
```

Rules for the layout:

- Counts in the heading; the oldest item first in section 1.
- Every line has a date or an age, and a name the owner can find (repository and number, workstream, session folder). Names appear in the owner's report; they do not appear in anything committed to a public repository.
- "Not counted" lines are how the owner sees what was looked at and set aside, and why. Leave them in.
- Do not recommend in the report. The closing question is the only request.
