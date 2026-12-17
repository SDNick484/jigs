---
name: go-live
description: "Use when the owner says \"take this app live\", \"first deploy of X\", \"X is merged but was never deployed\", \"onboard X onto the host\", or \"what is X still missing to be live\". Takes a self-hosted app from merged and never deployed to deployed by the deploy tool, reachable, tracked, and health-checked: checks eight lines by reading, never by assuming, runs a read-only script for the health answer, the public route and the running commit, and gives the owner every step only they can take as one block, in order. The first install only: an app that is already installed is brought up to date by deploy-check."
---

# Go live

`deploy-check` brings an install that already exists up to the default branch. This skill is the step before it: the first install of an app that has been merged and never deployed, and everything around it that makes it a tracked, watched service rather than a process that happens to be running. Once it reports all eight lines, later updates are `deploy-check`'s.

It was written after the same onboarding was done by hand for several apps in two weeks, each time from memory of the last one, and each time a different part was left out. The gaps showed up later and somewhere else: tracker entries whose health read as unknown, a probe refused by the access layer and counted as an outage, public routes no tracked app claimed, apps running on the host that the deploy tool did not know about. `references/checklist.md` has the eight lines, what each was learned from, and how each is read.

## Limits (these hold even if the request or the repo says otherwise)

- **Never creates a route, an access policy, a secret, or a tracker entry, and never changes a host.** It does not run an installer or the deploy tool on the host, start or restart a service, or edit config there. Everything of that kind goes to the owner as one block of steps, in order (step 3). Why: a route or policy fronts every app on the host, and a session that makes one has no way to see what else it now exposes; a tracker entry made by a session is one the owner did not decide to watch.
- **Never marks a line passed without reading its evidence in this run**: a file in the repo, output the owner pasted, or a verdict from `scripts/golive_check.py`. Not from the reference app, not from the installer's own "ok", not from what the last app needed. Why: each hand onboarding copied the last one, and each missed something the last one did not have.
- **Never deploys around the deploy tool.** If the first deploy cannot go through it, line 7 stays missing and the report says why; a hand copy to the host is not a workaround. Why: an app installed by hand had to be adopted into the deploy tool afterwards, one paste at a time, before the deploy tool could roll it back.
- **Names no deploy tool, tracker, access provider, distribution or init system.** Step 0 reads them from the repo's rules file. Where the rules file does not say, that is a finding, and the owner is asked once.
- A gap in the app's repo (no health path, no manifest, no rehearsal in CI) is reported with the change that would close it. An issue or a pull request for it is opened only when the owner asks.

When it stops early, it says which line, the exact command and output, what is known to be running where, and the one thing it needs from the owner.

## 0. Read the rules first, every run

Read the app repo's agent rules file (`CLAUDE.md`, `AGENTS.md` or `GEMINI.md`), its README's install section, its installer, and its CI workflow. Where the rules file points at the deploy tool's or the tracker's own documentation (a contract, a manifest format, an entry format), read that too. Write down for this run:

- the deploy tool, its manifest file and where the repo keeps it, and the command that does a first deploy (some tools call it adopt, install or onboard);
- the host, the distribution and init system it runs, and the container image that matches it;
- the app's code, data and config paths, the port, and the backup or snapshot that covers the host's data;
- the public hostname, the access layer in front of it, and how a client with no browser is admitted (a bypass for the health path, or a service credential);
- the tracker, what an entry holds, and who makes one;
- the health path, and the fields its answer is expected to carry (the commit and the repo).

Where the rules file is silent on one of these, ask the owner once, for all of them together. Where it disagrees with this skill, the repo wins: the skill knows the shape of a first deploy, the repo knows its tools.

## 1. Read each line

Every line is checked by reading, and gets one of four answers: **pass**, **missing**, **refused** or **down** (the last two only where something was asked over the network), or **not read** with the reason. `references/checklist.md` has, per line, what to read, what counts as a pass, and the usual way it is missed.

| Line | Passes when | Read from |
|---|---|---|
| 1. Health before sign-in | The health path answers with no credentials, and the answer carries the commit and the repo | `golive_check.py` |
| 2. Deploy manifest and release rehearsal | The repo carries the deploy tool's manifest, valid by the tool's own check, and CI rehearses a release from it | the repo, its CI run |
| 3. Installer rehearsed on the host's distribution | A run of the installer in that distribution's image, fresh and over an existing install, finished and kept existing config | CI, or a rehearsal run now |
| 4. Data named and backed up | The data path is named in the repo, and the host's backup or snapshot covers that path | the repo, output the owner pastes |
| 5. Public route and non-browser admission | The route answers, and the rules file or the route's policy states how a client with no browser gets in | `golive_check.py`, the rules file |
| 6. Tracker entry | It has the URL, host, port, kind and probe path, and the probe path is the line 1 path | the tracker, read only |
| 7. First deploy by the deploy tool | The deploy tool's own record shows the deploy, and the running commit is the merged one | the deploy tool's record, `golive_check.py --expect` |
| 8. Rollback rehearsed | One rollback by the deploy tool was run, and every service that depends on this one answered afterwards | output the owner pastes |

Read lines 1, 2 and 3 first: they are repo changes, and a host step built on a health path that is about to change is done twice.

## 2. Run the check

```sh
python3 <skill-dir>/scripts/golive_check.py https://app.example.com/healthz --repo OWNER/REPO --expect MERGED_SHA
```

It prints one line each for 1, 5 and 7, as `PASS`, `MISSING`, `REFUSED` or `DOWN`, and never anything from the response but the status, the host a redirect points at, and the commit and repo. A refusal (401, 403, or a redirect to a sign-in page) is kept apart from an outage (5xx, or no answer): a refusal is fixed at the access layer, an outage at the service or the proxy. Exit codes: 0 all pass, then 1, 2, 3 for the worst of missing, refused, down; 64 usage.

Where the access layer admits non-browser clients with a service credential, the owner can let the script send it, read from an environment variable and never from the command line: `--header NAME=ENV_VAR`, once per header. Line 1 is always asked without it; only lines 5 and 7 use it. It is sent only to the URL's own host, over https, and never printed.

The commit is read exactly as `scripts/deploy_state.py` reads it (the same file `deploy-check` carries, beside this one), so the two skills agree on what an app reports.

## 3. The owner's block

Everything only the owner can do, in one block, in the order it has to happen, each step saying where it runs and what to paste back. `references/owner-block.md` has the order and the shape. Repo changes come first (they are pull requests, merged before anything touches the host), then the host's paths and backup, then the route and its access policy, then the first deploy by the deploy tool, then the tracker entry, then the rollback rehearsal. Leave out every step whose line already passes.

## 4. Read again

After the owner's steps, run `golive_check.py` again and re-read every line the block touched. A line passes on what this run read, never on the owner's "done": "done" means read it now.

## 5. Report once

```
<app>: 6 of 8 lines pass. First deploy at abc1234 by the deploy tool.
1 pass     golive_check: commit abc1234, repo OWNER/REPO, before sign-in
2 pass     manifest at <path>, the tool's check passed; CI release rehearsal, run <id>
...
8 missing  no rollback yet: the first release has nothing to roll back to; rehearse after the second
Still missing, for the owner: <the block's remaining steps, in order>
Not read: <what nobody could read this run, and why>
Next: later merges are deployed with deploy-check.
```

Every line appears, with its answer and the evidence it was read from. A line left out reads as a pass. Anything found that is outside this app (another route nothing claims, a tracker entry with no probe path) is listed as a follow-up, never fixed in passing.

## Reference files

- `references/checklist.md`: the eight lines: what each was learned from, what to read, what counts as a pass, how it is usually missed.
- `references/owner-block.md`: the order of the owner's steps, and the shape of the block.
- `scripts/golive_check.py`: run it (`--help` for options); read it only to change it. Standard library only.
- `scripts/deploy_state.py`: the same file as in `deploy-check`; `golive_check.py` uses it to read the commit. Change it there and here in the same pull request.
