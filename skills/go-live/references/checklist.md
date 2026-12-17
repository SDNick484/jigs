# The eight lines

Each line says what it was learned from, what to read, what counts as a pass, and how it is usually missed. The names (the deploy tool, the tracker, the access layer, the distribution) are the ones step 0 of the skill read from the repo's rules file. Examples use `app.example.com`, `signin.example.com` for a sign-in page, and addresses in 192.0.2.0/24.

A line's answer is one of: **pass** (read, and it holds), **missing** (read, and it does not), **refused** or **down** (asked over the network, and turned away or not answered), or **not read** (nobody could read it this run; say why). "Probably fine" is not one of them.

## What these come from

- On 2026-12-01 a test from outside the host asked an app's health path as a client with no browser, and got a redirect to the access layer's sign-in page. The health path was behind sign-in, so nothing but a browser could tell whether the app was up. (Lines 1 and 5.)
- On 2026-12-03 tracker entries for nine apps were added by hand in one sitting. Every one of them read as health unknown until the tracker's next probe; one was expected to read as down because its probe would be refused, not because it was down; two public routes were left that no tracked app claimed. The tracker gained a separate state for a refused probe that same day, because a refusal had been counted as an outage. (Lines 1, 5 and 6.)
- On 2026-12-08 and 2026-12-09 apps that were already running were adopted into the deploy tool one at a time, from commands pasted to the host. When that was done, four of them still had no deploy manifest in their repo, and some were not in the deploy tool's registry at all. (Lines 2 and 7.)

## 1. The app answers a health path before sign-in, with its commit and repo

**Read:** `golive_check.py HEALTH_URL --repo OWNER/REPO`. Then the handler in the repo, to see that the commit comes from the build (a file the installer or the deploy tool writes) and not from a constant.

**Pass:** `1 PASS`: 2xx with no credentials, a commit, and the repo the route should lead to.

**Usually missed by:**
- a health path that sits behind the app's own sign-in, or behind the access layer (`REFUSED`). The tracker's probe and the deploy tool's post-deploy check are clients with no browser, so they see a refusal where the app is fine;
- an answer with a status and no commit (`MISSING ... no commit`): `deploy-check` then prints `NO_COMMIT` on every later deploy, and nothing can say whether the app is current;
- an answer with no repo: a route that points at another app on the same host answers 200 and passes everything else;
- a commit that is a constant or the word `unknown` outside a build (a source archive, a test run). Read where the value comes from.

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

**Fix:** host steps for the owner: the route, then its access policy. Never made by the session.

## 6. The tracker entry has the URL, host, port, kind, and probe path

**Read:** the tracker's entry for the app, read only (its interface, its API, or the owner's paste). Compare each field with what step 0 wrote down.

**Pass:** all five present, the probe path is line 1's health path, and the tracker's last probe of it reads up (not unknown, not refused).

**Usually missed by:** an entry with no probe path, so the tracker shows unknown for ever; an entry probing the app's root, which is behind sign-in; a port or host copied from the reference app; a public route that no entry claims, so the route keeps working after the app is gone and nothing notices.

**Fix:** a step for the owner, with every field's value written out. Never made by the session.

## 7. The first deploy went through the deploy tool, and the running commit is the merged one

**Read:** the deploy tool's own record for the app (its status file, its log, its registry: whatever its documentation names), which the owner pastes; then `golive_check.py --expect MERGED_SHA`.

**Pass:** the deploy tool's record shows a deploy of the merged commit, and `7 PASS`.

**Usually missed by:** an app installed by its installer by hand, which is running and current and unknown to the deploy tool: the next merge is not deployed, and nothing rolls it back. A commit that matches is not enough; the record must be the deploy tool's.

**Fix:** a host step for the owner: the deploy tool's first-deploy command, by commit hash.

## 8. A rollback was rehearsed once, including any service that depends on this one

**Read:** the output of one rollback by the deploy tool, which the owner pastes: the commit before and after, and the health answer of this app and of every service that depends on it (a sidecar, a client, a second service from the same repo), read after the rollback.

**Pass:** the rollback finished, this app reports the commit it was rolled back to, and every dependent answers.

**Usually missed by:** a dependent that was not restarted with the app, so it holds the old code or a dead connection; a rollback over a migration (`deploy-check`'s `references/rollback.md` says when not to). On a first deploy there is nothing to roll back to: the line is **missing** until the second release, and the report says so rather than passing it.

**Fix:** a host step for the owner, run once, after the second release if need be.
