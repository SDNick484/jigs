# Rollback: back to the previous commit, and when not to

The target is the commit `deploy_state.py` reported in step 1 of the skill, before anything changed. If nobody recorded it, the service log or the installer's own record (a version file, the checkout's reflog: `git -C /opt/<app> reflog -n 5`) has it. Never guess it from the default branch's history: the install may have been behind before this deploy too.

## First: did a migration run?

Rolling the code back is only safe when the data is still in the shape the old code expects. Check before anything else:

```sh
git diff --stat RUNNING..DEPLOYED -- <migrations dir> <schema file>    # on your machine: did this deploy carry one?
sqlite3 /var/lib/<app>/<db file> 'PRAGMA user_version;'                # on the host, SQLite with user_version
```

(Or the migration tool's own table: `alembic current`, a `schema_migrations` row, whatever the repo uses.) Compare with the version the old commit expects.

- **No migration in the range**: roll back freely (below).
- **A migration in the range that has not run**: roll back freely; the data never changed.
- **A migration that ran**: do not roll back the code alone. The old code against the new schema is a second outage, and it may write data the new code cannot read back. The choices, for the owner:
  1. **Fix forward**: find the cause with `triage.md` and ship a fix. Usually the right answer: the migration already did the hard part.
  2. **Restore the backup and roll back**: the copy taken in step 3 of the skill, plus the old commit. Anything written since the backup is lost; say how long that window is before the owner decides.
  3. A down-migration, only if the repo has one and its rules say it is supported. Rehearse it on a copy of the data first.

The same holds for a config format change: if the new release rewrote the config (it should not have; see the skill's limits) the old code may refuse it.

## Rolling back

Give the owner one block, in the same shape as step 3 of the skill, with the old commit by hash:

```sh
# on the host, as root
cd /opt/<app> && git checkout <RUNNING sha>                     # or: the previous image tag, the previous package version
./install.sh                                                    # when the deploy ran the installer or changed dependencies
rc-service <app> restart                                        # or: systemctl restart <app>
curl -fsS http://127.0.0.1:<port>/<health path>                 # paste this output back
```

Re-run the installer when the deploy changed dependencies or the service file: a checkout alone leaves the new virtualenv and the new service file in place. Then verify with `deploy_state.py --expect <RUNNING sha>`: after a rollback, `CURRENT` against the default branch is the wrong question, and `--expect` asks the right one.

## After

The default branch still holds the change that failed, so the next "bring it up to main" deploys it again. Say so in the report, and suggest the follow-up: a revert PR, or an issue with what triage found. Neither is opened without the owner.
