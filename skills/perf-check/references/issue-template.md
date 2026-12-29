# The issue this skill drafts

When `issue-queue` is installed, its `references/issue-format.md` is the format, and it wins over this copy: read it for the header lines and what each may say. This is the short version for when it is not there.

One issue per confirmed problem. Two pages slow for the same reason are one issue; one page slow for two reasons is two.

```markdown
This issue is a prompt for a fresh agent session. Paste it, or say "work the issue queue in <repo>".

**Suggested model:** <heavy | standard | fast>. <one-line reason>
**Runs after:** <none | #N (why: for example, an open pull request that rewrites this page)>
**Needs the owner:** <no | at the end: a CDN setting only the owner can change, or the deploy where nothing deploys by itself>
**Check:** <deployed>   (only with an "at the end" part, and with `at desk` or `at host` beside it when the owner has something to do)
**Reserves:** none

## Goal
<Page or route> goes from <measured> to <target number> or less, <on which device, first or repeat visit>, on the worst visit (the median for an API route). One PR against `main`, CI green.

## Why
Measured on <date> at commit <sha>, on the live app, <N> visits each:

| | Now | Limit | Target |
|---|---|---|---|
| `/gallery`, phone, first visit | 34 MB | 2 MB | 1.5 MB |

## Cause
<What the code does, with file and line, and the count that explains the number: 212 full-size originals shown at 160 px.>

## What to build
<The change, and what was proved: "a scratch copy with 500 made-up items went from X to Y". Label anything not proved: "Estimate: ...">
<Files it creates and edits. What the app's rules file rules out, such as a new dependency.>

## Tests and docs
<Tests that count work (queries, requests, bytes), never time.>

## Done when
The PR is open with the checks green, and its description lists the decisions made and any deviation from this prompt. After the deploy, the owner says "check <app> again after the fix", and the number is compared with the target: with `--worst`, so the worst visit of a page has to meet it.
```

Before showing it to the owner:

- **The target is a number this check can measure again**, for the same page, device, and visit. "Faster" cannot be checked. A page's target is for its worst visit, so set it from the `judged on the worst` line of `--worst` (or `--compare OLD.json NEW.json --worst` on a saved run), not from the median.
- **No hostname, address, or real data.** Name pages by path. A path can hold real data too, such as a person's name or a private title: write `/items/<id>`.
- **Nothing from the config or a saved run is attached.** Copy the numbers.
- **The fix is allowed.** Read the app's rules file first: a ban on new dependencies, or on a build step, rules out many of the usual fixes.
- **A step only the owner can do is on the `Needs the owner` line**, not only in the text, because a queue run reads that line to decide what to hold.
