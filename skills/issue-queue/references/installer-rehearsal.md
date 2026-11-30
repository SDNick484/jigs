# Rehearsing a changed installer

Several repos ship an installer: a script that puts the application on a host, writes a service file, and keeps the data and config that are already there. CI in those repos tests the application, not the installer, so a branch can have every check green and still fail on the first real upgrade. In three queue runs in two weeks that is what happened: the PRs were merged, and the installer broke on the host. This is the one check that would have found it before the merge.

## When

`prepush_check.py` prints a `read:` line when the branch's diff touches a path given with `--installer`:

```text
  read: the diff touches the installer (deploy/install.sh, deploy/app.initd): rehearse it before the push, see references/installer-rehearsal.md
```

It is a `read:` line and not a `FAIL` because the script runs git and nothing else: it cannot start a container, and a branch that changed the installer has not necessarily broken it. Rehearse before the push, and before another branch is started on top of this one.

The paths come from step 0. Write down the installer and the service files (init script, unit file, config template) from the repo's rules file or README, and pass each as an `--installer` glob. A repo that says nothing about its installer has none to rehearse: leave the option out, and say so in the plan.

## What to run

Work from the orchestrator's session, one container at a time, like every other git and network step.

1. **Pick the image from the repo's rules**: the distribution and init system they name for the target host (an Alpine image for a repo that deploys on Alpine, for example). Not the distribution of the machine the run happens on: a script that works on one libc, shell, or package manager and not the other is the failure this exists to find. If the rules name none, say so in the report as unverified for that reason; do not guess one.
2. **Use a throwaway container**, started from a fresh image and removed afterwards. Mount the worktree read-only. Never mount the host's real data or config directories into it, and never run the installer on the host itself to "see if it works": it would touch the very thing the rehearsal protects.
3. **Run 1, clean image.** Run the branch's installer the way the repo's docs say to run it. It must exit 0, and what it installs must be there: the application, the service file, the config and data directories it is meant to create.
4. **Run 2, over an install of the default branch.** In a second fresh container, install the default branch first (`git -C <worktree> archive origin/main | tar -x -C <dir>`, then its installer, even when the branch is stacked: the host has the default branch, not the branch below). Put something recognisable in the data directory and the config file, such as a record and an edited setting, and take a checksum of both. Then run the branch's installer over it.
5. **Check**, after each run:
   - the service file parses with the init system's own check where it has one (`sh -n <script>` for an OpenRC script, `systemd-analyze verify <unit>` for a unit), and the script is executable;
   - after run 2, the data and config checksums are unchanged. An installer must never overwrite existing data or config; a new default belongs in a new file or a documented step, not over the owner's edit;
   - the installer can be run a second time in the same container and still exits 0.
6. **Health**: when the service can be started in the container, start it, wait for it, and ask the health endpoint the repo documents (`curl -fsS http://127.0.0.1:<port>/<path>`). It must answer. When it cannot be started (the container has no init system, or the service needs hardware or a network the sandbox lacks), say "service not started" next to the result: parsing and untouched data were checked, answering was not.

Keep the commands and their output in `<worktree>/.queue/`, not in the PR text: a log can hold paths and addresses from the repo's own setup.

## No container runtime

Look for one (`docker`, `podman`) before the first rehearsal. When there is none, do not install one and do not block the run. Push as usual and name it in the report, per PR, as **not rehearsed: no container runtime**, so the owner knows the installer was never run and rehearses it by hand. The same wording covers an installer that needs the network when the sandbox has none. Not rehearsed is a result to report, not a pass.

## A failure

Treat it like any gate failure. Resume the worker with the command, the container's output, and which run and which check failed (clean, upgrade, service file, data or config changed, health). It fixes the commit and runs the repo's gate. Check the branch again and rehearse again: the fix changed the installer, so the earlier pass says nothing. Never loosen the installer's checks, or skip the upgrade run, to get a pass.

## What the report says

One state per PR whose installer changed, in the report's "Unverified" column:

- `rehearsed: clean and upgrade, service answered`
- `rehearsed: clean and upgrade, service not started` (and why)
- `not rehearsed: no container runtime` (or the reason from step 1)

A PR whose diff did not touch the installer says nothing about it.
