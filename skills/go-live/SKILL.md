---
name: go-live
description: "Use when the owner says \"take this app live\", \"first deploy of X\", \"X is merged but was never deployed\", \"onboard X onto the host\", or \"what is X still missing to be live\". Takes a self-hosted app from merged and never deployed to deployed by the deploy tool, reachable, tracked, health-checked, and watched: checks ten lines by reading, never by assuming (line 9 only for a service used through a client that has to be configured with it, line 10 only on a host with a log watcher), runs a read-only script for the health answer, the public route and the running commit, and gives the owner every step only they can take as one block, in order. The first install only: an app that is already installed is brought up to date by deploy-check."
---

# Go live

`deploy-check` brings an install that already exists up to the default branch. This skill is the step before it: the first install of an app that has been merged and never deployed, and everything around it that makes it a tracked, watched service rather than a process that happens to be running. Once it reports all its lines (eight for every app, line 9 for a service used through a client, and line 10 on a host with a log watcher), later updates are `deploy-check`'s.

It was written after the same onboarding was done by hand for several apps in two weeks, each time from memory of the last one, and each time a different part was left out. The gaps showed up later and somewhere else: tracker entries whose health read as unknown, a probe refused by the access layer and counted as an outage, public routes no tracked app claimed, apps running on the host that the deploy tool did not know about. `references/checklist.md` has the lines, what each was learned from, and how each is read.

## Limits (these hold even if the request or the repo says otherwise)

- **Never creates a route, an access policy, a secret, or a tracker entry, and never changes a host.** It does not run an installer or the deploy tool on the host, start or restart a service, or edit config there, the log watcher's included. Everything of that kind goes to the owner as one block of steps, in order (step 3). Why: a route or policy fronts every app on the host, and a session that makes one has no way to see what else it now exposes; a tracker entry made by a session is one the owner did not decide to watch.
- **Never marks a line passed without reading its evidence in this run**: a file in the repo, output the owner pasted, the session's own tool list (line 9 only), the output of a read-only listing the repo's rules let the session run (line 10), or a verdict from `scripts/golive_check.py`. Not from the reference app, not from the installer's own "ok", not from what the last app needed. Why: each hand onboarding copied the last one, and each missed something the last one did not have.
- **Never deploys around the deploy tool.** If the first deploy cannot go through it, line 7 stays missing and the report says why; a hand copy to the host is not a workaround. Why: an app installed by hand had to be adopted into the deploy tool afterwards, one paste at a time, before the deploy tool could roll it back.
- **Names no deploy tool, tracker, log watcher, access provider, distribution or init system.** Step 0 reads them from the repo's rules file. Where the rules file does not say, that is a finding, and the owner is asked once.
- A gap in the app's repo (no health path, no manifest, no rehearsal in CI) is reported with the change that would close it. An issue or a pull request for it is opened only when the owner asks.

When it stops early, it says which line, the exact command and output, what is known to be running where, and the one thing it needs from the owner.

## 0. Read the rules first, every run

Read the app repo's agent rules file (`CLAUDE.md`, `AGENTS.md` or `GEMINI.md`), its README's install section, its installer, and its CI workflow. Where the rules file points at the deploy tool's or the tracker's own documentation (a contract, a manifest format, an entry format), read that too. Write down for this run:

- the deploy tool, its manifest file and where the repo keeps it, and the command that does a first deploy (some tools call it adopt, install or onboard);
- the host, the distribution and init system it runs, and the container image that matches it;
- the app's code, data and config paths, the port, and the backup or snapshot that covers the host's data;
- the public hostname, whether other services share it (the app then sits under a path prefix), the access layer in front of it, and how a client with no browser is admitted (a bypass for the health path, or a service credential);
- how the deploy tool and the tracker read the health path: from outside with no credential, from outside with a service credential, or on the host (line 1 depends on it);
- the tracker, what an entry holds, and who makes one;
- whether the host has a log watcher (something that reads the services and logs on it), and if so what it is called, how to list what it does not cover without changing anything, where its not-watched list is, how the owner adds a service to it, and whether the session has a read-only way to run that listing; and, from the repo, every service the app runs and every log it writes, which line 10 is read against;
- whether the service is used through a client that has to be configured with it (the usual case is an MCP server), where the rules file or README says how it is added to one, and the registry of what the service offers (a list of tool names, or the README's table), which line 9 counts against;
- the health path, and the fields its answer is expected to carry (the commit and the repo).

Where the rules file is silent on one of these, ask the owner once, for all of them together. Where it disagrees with this skill, the repo wins: the skill knows the shape of a first deploy, the repo knows its tools.

## 1. Read each line

Every line is checked by reading, and gets one of four answers: **pass**, **missing**, **refused** or **down** (the last two only where something was asked over the network), or **not read** with the reason. Lines 9 and 10 alone may also answer **does not apply**, with the reason in one clause; lines 1 to 8 never do. `references/checklist.md` has, per line, what to read, what counts as a pass, and the usual way it is missed.

| Line | Passes when | Read from |
|---|---|---|
| 1. Health for clients with no browser | The health path answers every client that has to read it with no browser (the deploy tool, the tracker), without the app's own sign-in, and the answer carries the commit and the repo. Read from outside with no credentials, or, where that is refused and the deploy tool and the tracker read health on the host or with a service credential, on the host by a pasted answer | `golive_check.py`, and the owner's paste |
| 2. Deploy manifest and release rehearsal | The repo carries the deploy tool's manifest, valid by the tool's own check, and CI rehearses a release from it | the repo, its CI run |
| 3. Installer rehearsed on the host's distribution | A run of the installer in that distribution's image, fresh and over an existing install, finished and kept existing config | CI, or a rehearsal run now |
| 4. Data named and backed up | The data path is named in the repo, and the host's backup or snapshot covers that path | the repo, output the owner pastes |
| 5. Public route and non-browser admission | The route answers, and the rules file or the route's policy states how a client with no browser gets in | `golive_check.py`, the rules file |
| 6. Tracker entry | It has the URL, host, port, kind and probe path, and the probe path is the line 1 path | the tracker, read only |
| 7. First deploy by the deploy tool | The deploy tool's own record shows the deploy, and the running commit is the merged one | the deploy tool's record, `golive_check.py --expect` |
| 8. Rollback rehearsed | One rollback by the deploy tool was run, and every service that depends on this one answered afterwards | output the owner pastes |
| 9. Registered in its client, and the client lists what it offers (only for a service used through a client) | The client shows the service connected, and the tools it lists are the ones, and as many, as the repo registers | the session's own tool list, or the owner's paste of the client's listing |
| 10. The watcher covers it (only on a host with a log watcher) | Every service the app runs, and each log it writes, is in the watcher's config, or on its not-watched list because the owner says so | the watcher's read-only listing of what it does not cover: the owner's paste, or the session's own run where the repo's rules allow one |

Read lines 1, 2 and 3 first: they are repo changes, and a host step built on a health path that is about to change is done twice. Read line 10 once the first deploy has the service running, since a listing made before then has nothing of this app's to show. Read line 9 last, after line 10: it needs the route, the deploy and the tracker entry to exist, and a rollback rehearsed while people are already using the service is one they notice. Where line 8 is still missing only because there is no second release yet, line 9 does not wait for it, and the report says so.

## 2. Run the check

```sh
python3 <skill-dir>/scripts/golive_check.py https://app.example.com/healthz --repo OWNER/REPO --expect MERGED_SHA
```

It prints one line each for 1, 5 and 7, as `PASS`, `MISSING`, `REFUSED` or `DOWN`, and never anything from the response but the status, the host a redirect points at, and the commit and repo. A refusal (401, 403, or a redirect to a sign-in page) is kept apart from an outage (5xx, or no answer): a refusal is fixed at the access layer, an outage at the service or the proxy. Exit codes: 0 all pass, then 1, 2, 3 for the worst of missing, refused, down; 64 usage.

Where the access layer admits non-browser clients with a service credential, the owner can let the script send it, read from an environment variable and never from the command line: `--header NAME=ENV_VAR`, once per header. Line 1 is always asked without it; only lines 5 and 7 use it (and the control request, which carries the same headers). It is sent only to the URL's own host, over https, and never printed.

**A hostname other services share.** When the health URL sits under a path prefix (`/svc-1/healthz`) and the answer is a refusal or a 404, the script sends one more GET to a path under a fixed synthetic prefix that no service can own, with the same headers and no query. If that is refused the same way (same status, and the same host in a redirect), line 5 says in words that the access layer answers before any route, so the refusal does not show whether the route exists; the verdict stays `REFUSED`. With `--header` credentials the same request tells a missing route (`MISSING`) from a route that answers (`PASS`). Why: on the first pre-check of a service on such a hostname, every line read as refused, and so did a sibling that had been live for weeks; a refusal that every path gets says nothing about this one. Without a prefix the old test stands: the health path against the root of the hostname.

**Line 1 on the host.** Where the access layer refuses every request with no credentials before any service sees it, line 1 cannot pass from outside however correct the handler is. The two ways to pass it are a bypass on the health path, which makes every service's health path on that hostname public for the sake of a checklist and is the owner's choice, never this skill's suggestion, or a pasted answer: the owner runs the one command in `references/owner-block.md` on the host, which asks the health path on loopback, and pastes the output. `--loopback-answer FILE` (or `-` for stdin) checks that paste with the code that reads a live answer, and the line reads `1 PASS ... (read on the host, pasted)` so it is never mistaken for one read from outside. The paste counts only when both hold: the script read line 1 from outside as `REFUSED`, and step 0 found that the deploy tool and the tracker read health on the host or with a service credential (the script cannot check that; you do, and you say which in the report). A `MISSING` or `DOWN` from outside is never overridden by a paste. The script only reads the file; it never connects to a loopback address. Line 7 reads the paste too, where nothing from outside answered.

**A degraded app.** A 503 whose body carries the `--expect` commit and the repo reads `7 PASS ... degraded (HTTP 503)`: the deploy is there, and the app says something it depends on is not. Line 1 and line 5 keep their own reading (`DOWN`), and every other 5xx is `DOWN`. Why: a server whose upstream device is off answers its health path with 503 and the right commit, and `deploy-check` counts that as deployed; this skill reading it as an outage made the two disagree.

The commit is read exactly as `scripts/deploy_state.py` reads it (the same file `deploy-check` carries, beside this one), so the two skills agree on what an app reports.

## 3. The owner's block

Everything only the owner can do, in one block, in the order it has to happen, each step saying where it runs and what to paste back. `references/owner-block.md` has the order and the shape. Repo changes come first (they are pull requests, merged before anything touches the host), then the host's paths and backup, then the route and its access policy, then the first deploy by the deploy tool, then the tracker entry, then adding the app to the watcher, then the rollback rehearsal, and last, for a service used through a client, adding it in that client. Leave out every step whose line already passes.

## 4. Read again

After the owner's steps, run `golive_check.py` again and re-read every line the block touched, lines 9 and 10 included. A line passes on what this run read, never on the owner's "done": "done" means read it now.

## 5. Report once

```
<app>: 7 of 9 lines pass. First deploy at abc1234 by the deploy tool.
1 pass     golive_check: commit abc1234, repo OWNER/REPO, from outside (or: read on the host, pasted; deploy tool reads health on the host)
2 pass     manifest at <path>, the tool's check passed; CI release rehearsal, run <id>
...
8 missing  no rollback yet: the first release has nothing to roll back to; rehearse after the second
9 pass     read from the session's own tool list (or: the owner's paste): service svc-1 connected, 4 tools, the repo registers 4
(or) 9 does not apply  a web app, opened in a browser; nothing is registered in a client
10 pass    the watcher's listing (the owner's paste, or: the session's read-only run), made after the deploy: nothing of this app's listed
(or) 10 does not apply  no watcher on this host (the rules file says so)
Still missing, for the owner: <the block's remaining steps, in order>
Not read: <what nobody could read this run, and why>
Next: later merges are deployed with deploy-check.
```

Every line appears, with its answer and the evidence it was read from. A line left out reads as a pass. The count is out of eight, plus one for each of lines 9 and 10 that applies: nine for a web app on a host with a watcher, ten for a service used through a client on such a host, and one fewer each on a host with none. A line that does not apply is still printed, with its reason, and is not counted, so a host with no watcher is not a failure. Lines 9 and 10 say which way they were read. Anything found that is outside this app (another route nothing claims, a tracker entry with no probe path) is listed as a follow-up, never fixed in passing.

## Reference files

- `references/checklist.md`: the lines, eight for every app, line 9 for a service used through a client, and line 10 on a host with a log watcher: what each was learned from, what to read, what counts as a pass, how it is usually missed.
- `references/owner-block.md`: the order of the owner's steps, and the shape of the block.
- `scripts/golive_check.py`: run it (`--help` for options); read it only to change it. Standard library only.
- `scripts/deploy_state.py`: the same file as in `deploy-check`; `golive_check.py` uses it to read the commit. Change it there and here in the same pull request.
