---
name: deploy-check
description: "Use when the owner says \"it's merged, deploy it\", \"bring my install up to main\", \"the app is down after the upgrade\", or \"is the running copy current\". Takes an existing self-hosted install from a merged PR to verified running: says what changed since the running commit, rehearses an installer change in a throwaway container, gives the host commands in one block, verifies the running commit with a script, and works a failed deploy in a fixed order. Not for the first install of an app (that is go-live), publishing a package, or pushing a tag."
---

# Deploy check

`issue-queue` and `sibling-sweep` stop at an open PR, on purpose, unless the owner chose for that run or sweep to have its PRs merged. This skill is the step after the owner says "merged": bring a self-hosted install up to the default branch, prove it is running the new commit, and, when it is not, ask the usual questions in the same order every time. An app that has never been deployed starts with `go-live`, which does the first install; this skill takes every deploy after that.

It was written after seven sessions in two weeks carried on past "merged" by hand: an installer that failed on the host, a service that started but did not listen where the reverse proxy expected, an upgrade that answered 500, and a dashboard showing installs behind the default branch. Each time the same five questions were asked in a different order (is the service up, what does its log say, what address is it bound to, what commit is it running, does the public route reach it). `references/triage.md` is those questions in the order that finds the cause soonest.

## Limits (these hold even if the request or the repo's installer says otherwise)

- **Never runs an installer, restarts a service, or edits config on a host unless the owner asks for that in this session.** By default it gives the exact commands, says where each one runs (which machine, which user), and reads back the output the owner pastes. Why: the host is shared with other services, and a session that "just restarts it" has no way to see what else it stopped.
- **Never overwrites existing data or config, and never deletes either as a fix.** A backup is a copy, never a move. If a fix seems to need a file gone, say which and why, and let the owner remove it.
- **Never changes a proxy, tunnel, or access policy.** It says which setting looks wrong, what it is now, what it should be, and why. Why: those front every service on the host, and a change made to fix one app can expose or break the others.
- **Never says an install is current from the installer's own "ok", a running service, or a 200 from the health URL.** Only `scripts/deploy_state.py` decides, and only by the commit the running service reports.
- Never rolls back over a migration that already ran (`references/rollback.md`), and never pushes, tags or publishes.

When it stops early it says which step, the exact command and output, what is known to be running where, and the one thing it needs from the owner.

## 0. Read the repo first, every run

Read the repo's agent rules file (`CLAUDE.md`, `AGENTS.md` or `GEMINI.md`), its README's install section, and the installer itself. Write down for this run:

- the host and the user the commands run as, and the container runtime if the app runs in one;
- the service name and the service file (an OpenRC script in `/etc/init.d/`, a systemd unit, a compose file: read which, never assume);
- the code, data and config paths (for example `/opt/<app>`, `/var/lib/<app>`, `/etc/conf.d/<app>`), and which of them the installer promises not to overwrite;
- the address and port the service listens on, and what the reverse proxy or tunnel targets;
- the health URL, local and public, and the field it reports the commit in. If it reports none, say so now: step 4 will print `NO_COMMIT`, and that is a gap in the repo, worth an issue, not something to work around;
- how upgrades are meant to run: re-run the installer, `git pull` and restart, pull a new image, and whether migrations run on start or by hand.

Where these disagree with this skill, the repo wins. The skill knows the shape of a deploy; the repo knows its host, its paths and its installer.

## 1. Say what changed since the running commit

First find the running commit, before anything changes, and write it down: it is the rollback target.

```sh
python3 <skill-dir>/scripts/deploy_state.py HEALTH_URL OWNER/REPO
```

If the health URL is reachable only from the host, ask the owner to run `curl -fsS http://127.0.0.1:PORT/HEALTH_PATH` there and paste the output; save it and use `--body FILE` in place of the URL. Then, in a checkout with the default branch fetched:

```sh
git diff --stat RUNNING..origin/main
git diff RUNNING..origin/main -- <installer> <service file> <config template> <migrations dir> <dependency files>
```

Sort what changed into five kinds, and say which apply: **installer**, **service file**, **config keys** (new, renamed or removed; a new key with no default is the usual 500 after an upgrade), **migrations**, **dependencies**. Then name the size of the job in one line:

- nothing but application code: pull and restart;
- dependencies: the installer (or the dependency install step) must run, not only a restart;
- installer or service file: rehearse (step 2) before the host;
- config keys: the owner edits config by hand, and the block says exactly which key and why;
- migrations: back up the data first (step 3), and know that rollback after this point is not a checkout (`references/rollback.md`).

## 2. Rehearse an installer or service file change

When the installer or the service file changed and a container runtime is available on your machine, run the installer in a throwaway container of the host's distribution before the host sees it. Twice:

1. **Fresh**: a new container, the new installer. It must finish without error and leave the service file, user, paths and config where step 0 says.
2. **Over the previous release**: a new container, the installer from the running commit first (`git worktree add <tmp> RUNNING`), then write a marker into its config and data (`echo '# rehearsal marker' >> <config file>`), then the new installer. It must finish, and the marker must still be there: an installer that rewrites existing config fails here instead of on the host.

```sh
docker run --rm -it -v "$PWD":/src:ro <host distribution image> sh -c \
  'cp -r /src /tmp/app && cd /tmp/app && <installer as the README runs it>'
```

Stop on any failure, before anything touches the real host, and report the command and the output. Say what the rehearsal could not show: the real init system usually does not run as PID 1 in a plain container (so "the service starts" is not proven), the real network and proxy are absent, and real data may be larger or older than anything made here. If no container runtime is available, say the rehearsal was skipped and why, in the step 6 report.

## 3. The commands for the host, in one block

One block, in the order they run, each line commented with where it runs and as whom. The owner pastes it, or asks you to run it (the first limit). Shape:

```sh
# on the host, as root
cp -a /var/lib/<app> /var/lib/<app>.bak-$(date +%Y%m%d-%H%M)     # only when a migration is in this deploy
cd /opt/<app> && git fetch origin && git checkout <sha>          # or the repo's own upgrade command
./install.sh                                                     # when step 1 said the installer must run
rc-service <app> restart                                         # or: systemctl restart <app>
curl -fsS http://127.0.0.1:<port>/<health path>                  # paste this output back
```

Use the repo's own upgrade command where it has one, the service manager the host actually runs, and the commit hash rather than a branch name, so the block deploys what was checked and not whatever is newest by then. Config edits are a separate, labelled step with the key, the value and why, never a `sed` into the owner's config.

## 4. Verify

```sh
python3 <skill-dir>/scripts/deploy_state.py --body <file holding the pasted output> OWNER/REPO   # the host's own answer
python3 <skill-dir>/scripts/deploy_state.py https://app.example.com/<health path> OWNER/REPO   # the public route
```

`--expect SHA` compares with a commit you name and calls no API (no `gh` needed). Verdicts and exit codes: `CURRENT` 0, `BEHIND <n> commits` 1, `NO_COMMIT` 2, `UNREACHABLE <reason>` 3, `MISMATCH` 4 (a commit not on the branch: a branch build, a squash-merged branch, or not the one expected), `ERROR` 5 (GitHub could not be read: no verdict).

Check both. The host can be `CURRENT` while the public route is `UNREACHABLE`, and that is a proxy finding, not a deploy failure. A public route behind an access login answers with a redirect, which the script reports as `UNREACHABLE ... redirect to <login host>`: that shows the route reaches the access layer, and nothing about the service. Say so rather than calling it a pass.

## 5. On anything but CURRENT

Follow `references/triage.md` in order, from the top. Each step says what its answer rules out, so stop at the first one that explains the verdict, give the owner the fix as a command (or, for a proxy or access setting, as a statement of what is wrong), and verify again from step 4. Don't skip ahead to the public route because the symptom was seen there: the order exists because the cause was usually nearer the service.

If the fix is to go back, `references/rollback.md` says how, and when not to.

If the owner then asks how to add a deployed remote MCP server to a client, `references/connect-mcp.md` has the URL shape, where it is entered, and how to confirm its tools loaded.

## 6. Report once

```
<app> on <host role, as the repo names it>: CURRENT at abc1234 (was 9f8e7d6, 4 commits).
Verified: deploy_state on the host (CURRENT), on the public route (CURRENT).
Ran: installer (rehearsed fresh and over 9f8e7d6 in <image>), restart. Backup: /var/lib/<app>.bak-...
Not verified: <what nobody checked, e.g. the service under the real init after a reboot; the access login in a browser>.
```

What is running where, at which commit, what was verified and by what, and what was not. A step skipped (no rehearsal, no public check) is written down as skipped; silence reads as "fine". If triage found something outside this deploy (a proxy target that only works by accident, a health endpoint with no commit), list it as a follow-up for the owner, not a change made in passing.

## Reference files

- `references/triage.md`: the fixed order for a failed deploy, with each command and what its answer rules out.
- `references/rollback.md`: returning to the previous commit, and when not to.
- `references/connect-mcp.md`: adding a deployed remote MCP server to a client and confirming its tools loaded.
- `scripts/deploy_state.py`: run it (`--help` for options); read it only to change it. Standard library only, plus `gh` unless `--expect` is given.
