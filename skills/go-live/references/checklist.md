# The lines

Eight apply to every app. Line 9 applies only to a service that is used through a client that has to be configured with it, and line 10 only on a host with a log watcher.

Each line says what it was learned from, what to read, what counts as a pass, and how it is usually missed. The names (the deploy tool, the tracker, the access layer, the distribution) are the ones step 0 of the skill read from the repo's rules file. Examples use `app.example.com`, `signin.example.com` for a sign-in page, and addresses in 192.0.2.0/24.

A line's answer is one of: **pass** (read, and it holds), **missing** (read, and it does not), **refused** or **down** (asked over the network, and turned away or not answered), or **not read** (nobody could read it this run; say why). "Probably fine" is not one of them. Lines 9 and 10 alone may answer **does not apply**, with the reason in one clause; lines 1 to 8 never do.

## What these come from

- On 2026-12-01 a test from outside the host asked an app's health path as a client with no browser, and got a redirect to the access layer's sign-in page. The health path was behind sign-in, so nothing but a browser could tell whether the app was up. (Lines 1 and 5.)
- A pre-check of a remote server that was about to go live, and of a sibling that had been live for weeks on the same hostname, read lines 1, 5 and 7 as refused (HTTP 401) for both. The access layer answers every request with no credentials before any service sees it, so line 1 could not pass from outside for any service on that hostname, and a refusal could not be told from a missing route. The same pre-check printed `DOWN` for a server whose upstream device was off, which answered its health path with 503 and the right commit. (Lines 1, 5 and 7.)
- On 2026-12-03 tracker entries for nine apps were added by hand in one sitting. Every one of them read as health unknown until the tracker's next probe; one was expected to read as down because its probe would be refused, not because it was down; two public routes were left that no tracked app claimed. The tracker gained a separate state for a refused probe that same day, because a refusal had been counted as an outage. (Lines 1, 5 and 6.)
- On 2026-12-08 and 2026-12-09 apps that were already running were adopted into the deploy tool one at a time, from commands pasted to the host. When that was done, four of them still had no deploy manifest in their repo, and some were not in the deploy tool's registry at all. (Lines 2 and 7.)

## 1. The health path answers, with its commit and repo, for every client with no browser

**Read:** `golive_check.py HEALTH_URL --repo OWNER/REPO`. Then the handler in the repo, to see that the commit comes from the build (a file the installer or the deploy tool writes) and not from a constant.

**Pass:** `1 PASS`, one of two ways, and the report says which:
- *from outside*: 2xx with no credentials, a commit, and the repo the route should lead to;
- *on the host*: the owner pasted the output of the loopback command in `owner-block.md`, and `golive_check.py --loopback-answer FILE` reads a 2xx with a commit and the repo (`1 PASS ... (read on the host, pasted)`). This counts only when the script's reading from outside is `REFUSED` and step 0 found that the deploy tool and the tracker read health on the host or with a service credential. Why: where the access layer answers every request with no credentials before any service sees it, no handler can pass from outside, and the other way to pass is a bypass on the health path, which makes every service's health path on that hostname public for the sake of a checklist. A `MISSING` or `DOWN` from outside is never overridden by a paste.

**Usually missed by:**
- a health path that sits behind the app's own sign-in, or behind the access layer (`REFUSED`). The tracker's probe and the deploy tool's post-deploy check are clients with no browser, so they see a refusal where the app is fine;
- an answer with a status and no commit (`MISSING ... no commit`): `deploy-check` then prints `NO_COMMIT` on every later deploy, and nothing can say whether the app is current;
- an answer with no repo: a route that points at another app on the same host answers 200 and passes everything else;
- a commit that is a constant or the word `unknown` outside a build (a source archive, a test run). Read where the value comes from.

**Under a shared hostname:** the health path a client outside can reach is the one under the service's own prefix, not the one at the root; read which the handler serves. Where the access layer refuses it, there is nothing in the app to fix: the pasted answer is the evidence, or the owner decides on a bypass.

**Fix:** a pull request to the app (health handler, and the build step that stamps the commit). This is in the repo, so it comes first in the block.

## 2. The repo carries the deploy tool's manifest, and CI rehearses a release

**Read:** the manifest at the path the deploy tool's documentation gives; the tool's own validator on it, if it has one (run it locally; it reads files only); the CI workflow, for a job that builds a release the way the deploy tool will (the same build command, the same artifact), and its last run on the default branch.

**Pass:** the manifest exists, the validator accepts it, and a CI job that builds the release from it passed on the merged commit.

**Usually missed by:** an app first installed by its own installer and never given a manifest, so the deploy tool cannot take it over later; a manifest copied from the reference app with that app's port, paths or health path still in it (read every value against this repo); a CI job that runs the tests but never builds the release the deploy tool will build.

**Fix:** a pull request to the app.

## 3. The installer was rehearsed on the distribution the host runs

**Read:** the CI job or the rehearsal record that ran the installer in a container of the host's distribution (from step 0). If there is none and a container runtime is on your machine, run the rehearsal now, the same way `deploy-check` step 2 does it: fresh, then over an existing install with a marker written into its config, which must survive.

**Pass:** both runs finished without error, left the service file, user, paths and config where the repo says, and kept the marker.

**Usually missed by:** a rehearsal on the developer's own distribution; a rehearsal of the fresh case only (the first install passes, the second run of the installer rewrites config); an installer that assumes a package or command the host's distribution does not have. Say what the rehearsal cannot show: the real init system as PID 1, the real network, and the real data.

**Fix:** a pull request to the app (the installer, or a CI job that rehearses it).

## 4. The data location is named, and the backup or snapshot covers it

**Read:** the repo's rules file and README for the data path (a database file, an upload directory); the installer for what it creates there and with what owner. Then the backup or snapshot that covers the host: its configuration, which the owner pastes (for example the list of paths or volumes it includes, or the last run's record for that path).

**Pass:** the path is named in the repo, and the owner's paste shows the backup includes it and has run since the path was created.

**Usually missed by:** data outside the path the backup covers (an app that writes beside its code, or to a path the reference app did not use); a backup that covers a parent volume that the app's data is not on; a backup that covers the path and has not run since. "The host is backed up" is not a pass.

**Fix:** a repo change if the path is not named; a host step for the owner if the backup does not cover it.

## 5. The public route exists, and it is stated how a client with no browser is admitted

**Read:** `golive_check.py` line 5; the rules file for how non-browser clients get in (a bypass on the health path, or a service credential held by the tracker and the deploy tool). If a credential is the answer, the owner can pass it to the script with `--header NAME=ENV_VAR`.

**Pass:** `5 PASS`, and the rules file (or the route's policy, as the owner pastes it) states the admission. A route that answers only a browser is a route a probe cannot read.

**Usually missed by:** a route made for the browser and tested in one, so every probe is refused; a hostname with no route at all, which answers the proxy's catch-all 404 (`5 MISSING`); a route that leads to another app (line 1's repo check catches this one). `REFUSED` is a policy question, `DOWN` is a service or proxy question: do not fix one as the other.

**Under a shared hostname:** the route is a path rule on a hostname other services use. Read that the rule is for this prefix only (not the whole hostname), and that the rules file says which callers are admitted: people through the access layer, and automated callers only by a credential the app itself lists. A service credential that the access layer admits and the app does not list is a refusal by the app, which is correct, not a gap. For a prefixed URL the script sends one control request to a path no service can own: a refusal that the control gets too is the access layer answering before any route, and shows nothing about whether this route exists (`REFUSED`, in words); with `--header` credentials the control tells `MISSING` (no route for the prefix) from `PASS`.

**Fix:** host steps for the owner: the route, then its access policy. Never made by the session.

## 6. The tracker entry has the URL, host, port, kind, and probe path

**Read:** the tracker's entry for the app, read only (its interface, its API, or the owner's paste). Compare each field with what step 0 wrote down.

**Pass:** all five present, the probe path is line 1's health path, and the tracker's last probe of it reads up (not unknown, not refused).

**Usually missed by:** an entry with no probe path, so the tracker shows unknown for ever; an entry probing the app's root, which is behind sign-in; a port or host copied from the reference app; a public route that no entry claims, so the route keeps working after the app is gone and nothing notices.

**Under a shared hostname:** the tracker's probe path is the prefixed health path (`/svc-1/healthz`), and the entry says how the probe is admitted (the bypass, or the service credential the app lists). An entry that probes the root of a shared hostname probes no service.

**Fix:** a step for the owner, with every field's value written out. Never made by the session.

## 7. The first deploy went through the deploy tool, and the running commit is the merged one

**Read:** the deploy tool's own record for the app (its status file, its log, its registry: whatever its documentation names), which the owner pastes; then `golive_check.py --expect MERGED_SHA`.

**Pass:** the deploy tool's record shows a deploy of the merged commit, and `7 PASS`. A 503 whose body carries the merged commit and the repo reads `7 PASS ... degraded (HTTP 503)`: deployed, and the app says something it depends on is not up (an upstream device that is off, for example). Say so in the report; it is not an outage of the deploy. Line 1 and line 5 still read `DOWN` for it, and any other 5xx is `DOWN`.

**Usually missed by:** an app installed by its installer by hand, which is running and current and unknown to the deploy tool: the next merge is not deployed, and nothing rolls it back. A commit that matches is not enough; the record must be the deploy tool's.

**Fix:** a host step for the owner: the deploy tool's first-deploy command, by commit hash.

## 8. A rollback was rehearsed once, including any service that depends on this one

**Read:** the output of one rollback by the deploy tool, which the owner pastes: the commit before and after, and the health answer of this app and of every service that depends on it (a sidecar, a client, a second service from the same repo), read after the rollback.

**Pass:** the rollback finished, this app reports the commit it was rolled back to, and every dependent answers.

**Usually missed by:** a dependent that was not restarted with the app, so it holds the old code or a dead connection; a rollback over a migration (`deploy-check`'s `references/rollback.md` says when not to). On a first deploy there is nothing to roll back to: the line is **missing** until the second release, and the report says so rather than passing it.

**Under a shared hostname:** where nothing depends on the service, the rehearsal checks the service itself and the other services on the same hostname, since they share the route table: a rollback that touches the route or the access policy touches all of them.

**Fix:** a host step for the owner, run once, after the second release if need be.

## 9. The service is registered in its client, and the client lists what it offers

**Applies only when** step 0 found that the service is reached through a client that has to be configured with it (the rules file or README says how it is added to a client; a remote MCP server is the usual case). For every other app the answer is **does not apply**, with the reason in one clause (for example, "a web app opened in a browser"), and the report does not count the line. Why: for a web app the end of the list is a person opening the URL; for a service a client connects to there is one more step, and it is the one with no reminder anywhere. The deploy tool reports success, the tracker reads healthy, and the service has no users. It is also the only line that goes through the protocol the service speaks; every other line reads a health path, and `golive_check.py` stays GET only and does not speak that protocol.

**Read:** one of these, in this order, and the report says which:
- *the session's own tool list*, when the session is running in the client the service was registered in and that client shows the session its connected services: the service's tools are present, and their count is what the repo registers (a registry such as a `TOOL_NAMES` list, or the README's tool table). Reading the list is enough. The session never calls one of the tools to prove the line, since a call may change something;
- *a paste from the owner*: the client's own listing for the service, with its name, that it is connected, and the tools or their count.

**Pass:** the service is connected, and the tools listed are the ones the repo registers, as many as it registers (`svc_get_status` and the rest of the registry for `svc-1`, for example).

**Missing, refused, down:**
- registered and the tools did not load: **missing**, with what the client showed;
- the client reports it could not connect: **refused** where it says a sign-in or permission error, **down** where it says a timeout or a 5xx, the same split `golive_check.py` makes;
- a tool count that differs from the repo's: **missing**, naming both numbers. The client may be holding an older listing, or the route may lead to another service.

**Order:** read last, after line 10, and its step is last in the owner's block, after the rollback rehearsal's step is given. Why: a rollback rehearsed while people are using the service is one they notice. Where line 8 is still missing because there is no second release yet, line 9 does not wait for it, and the report says so.

**Usually missed by:** a service that is deployed, routed, tracked and healthy and was never added in the client, so nobody can use it; a client that holds a listing from before the last release; a first connection that stops at the access layer's sign-in, because the client was added but never signed in.

**Fix:** a step for the owner, in the client's settings (see `owner-block.md`). Never made by the session.

## 10. The watcher covers it

**Applies only when** step 0 found a log watcher on the host: something that reads the services and logs there. The repo's rules file says whether there is one, what it is called, and how to list what it does not cover. On a host with none the answer is **does not apply**, "no watcher on this host", which is not a failure. A rules file that says nothing either way is not a "no": ask the owner. Why: an app can pass every other line (deployed, reachable, tracked, health-checked) with nothing reading its error log. A watcher that finds new apps by itself still asks the owner before watching them, so found is not watched.

**Read:** the watcher's own read-only listing of what it does not cover (a dry run), made after the first deploy. The owner runs it on the host and pastes it, or the session runs it where the repo's rules give it a read-only way; the report says which. Set it against the app's services and logs from step 0, and where one of them is on the not-watched list, ask the owner whether that is deliberate. Where the listing leaves out the not-watched list, or does not look for one of the app's logs, the owner pastes those lines of the watcher's config too.

**Pass:** nothing of this app's is listed. Every service it runs, and each log it writes, is in the watcher's config, or on its not-watched list and the owner says that is deliberate.

**Missing:** a service or log of this app's is listed as not covered, or is on the not-watched list and the owner has not said it is meant to be.

**Usually missed by:** an app that is healthy and tracked, so nobody thinks to look at the watcher; a listing made before the first deploy, which shows nothing of this app's because there is nothing yet to find; a second service from the same repo (a worker, a sidecar) left out when the first was added; a log in a file of the app's own that the watcher does not look for, so it is neither watched nor listed.

**Fix:** a step for the owner on the host: the watcher's add step, or an entry on its not-watched list (see `owner-block.md`). The session never edits the watcher's config and never runs the add step.
