# Triage: a deploy that is not CURRENT

Six questions, always in this order. Each one is cheap, and each answer rules something out, so the order finds the cause before the expensive guesses. Stop at the first answer that explains the verdict, fix that, and verify again with `deploy_state.py`.

The commands are examples for the service managers seen so far (OpenRC, systemd, a container). Use the one the host runs, with the names and paths from step 0 of the skill. The owner runs them on the host and pastes the output unless they asked you to run them.

Where to start, by verdict:

| Verdict | Start at | Why |
|---|---|---|
| `UNREACHABLE` connection refused, timed out, HTTP 502/504/530 | 1 | nothing is answering, or not where it is asked |
| `UNREACHABLE` HTTP 500 | 2 | the service is up and failing: the log has it |
| `UNREACHABLE` redirect, HTTP 401/403/404 | 6 | the request did not reach the service at all |
| `BEHIND` or `MISMATCH` | 1, then 4 | the old process is still running, or the new code is not where the service file looks |
| `NO_COMMIT` | read the health handler | the endpoint answers but reports nothing to compare; a repo gap, not a host problem |

## 1. Is the service running?

```sh
rc-service <app> status                       # OpenRC
systemctl status <app> --no-pager             # systemd
docker ps -a --filter name=<app>              # a container: look at STATUS and the restart count
```

- **Stopped, crashed, or restarting in a loop**: the cause is in the service, not the network. Go to 2.
- **Running**: the process exists. Check when it started (`ps -o lstart= -p <pid>`, or the `Since` line). A start time before the deploy means the restart never happened, and the old code is still in memory: that alone explains `BEHIND`.
- **"crashed" under OpenRC with no process**: the supervisor lost it; the log (2) says why it exited.

## 2. What do the last log lines say?

```sh
tail -n 50 /var/log/<app>.log                 # OpenRC: where output_log / error_log in the service file point
journalctl -u <app> -n 50 --no-pager          # systemd
docker logs --tail 50 <app>                   # a container
```

Read from the bottom up to the first error. What it rules in:

- `ModuleNotFoundError`, `ImportError`, `No such file or directory` for the interpreter: go to 5.
- `Permission denied`, `unable to open database file`, `read-only file system`: go to 4.
- `Address already in use`: another process holds the port (often the old one, never stopped). Go to 3 and look at which PID owns it.
- `KeyError` or a validation error naming a setting: a config key the new release needs and the config does not have (step 1 of the skill should have listed it). The owner adds it; the installer must not.
- A migration or schema error (`no such column`, `relation does not exist`): the migration did not run, or ran against another database file. Read `rollback.md` before doing anything else.
- **No new lines since the restart**: the service writes somewhere else, or it never started. Check the service file's log settings before concluding anything.

## 3. Where is it listening, and is that where the proxy points?

```sh
ss -ltnp | grep -E ':<port>\b'                # the local address, port and owning process
grep -n '<port>' <proxy or tunnel config>     # what the proxy targets
```

Compare the two, character by character: the address, the port and the scheme.

- **Nothing on the port**: the service did not bind. Back to 2; the reason is in the log.
- **Bound to `127.0.0.1` or `::1`, and the proxy runs in a container on a bridge network**: the proxy cannot reach it. Inside that container, `localhost` is the container itself, not the host, so a target of `http://localhost:<port>` reaches nothing. This one has cost the most time, because the service is healthy, `curl` on the host works, and only the public route fails. The fix is one of: the service binds an address the container can reach, or the proxy runs with host networking. Both are changes the owner makes; say which setting and why.
- **Bound to `127.0.0.1`, proxy targets `localhost`**: on a host where `localhost` resolves to `::1` first, the proxy tries IPv6 and is refused. Make the target `127.0.0.1` explicitly, or bind both.
- **Bound to `0.0.0.0`**: reachable from anything that can route to the host, not only the proxy. If the repo's rules say loopback only, say so: it is a finding even when it works.
- **The port differs from the proxy's target**: a default changed in the new release, or config sets one and the service file another. Name both places.

## 4. Ownership and paths in the service file

```sh
cat /etc/init.d/<app>                         # or: systemctl cat <app>
ls -ld /opt/<app> /var/lib/<app> /etc/conf.d/<app>
stat -c '%U:%G %a %n' /var/lib/<app>/*
```

Read the service file for the user it runs as (`command_user`, `User=`), the working directory, the command, and every path it names. Then check each path exists and that user can read it (code, config) or write it (data, logs, the directory of a SQLite database, which needs write access for its journal).

- A path in the service file that the new release moved: the installer should have updated the service file. Rehearse again (skill step 2) once fixed.
- Files owned by root in a data directory a non-root service writes: something ran as root that should not have (a migration, a manual command). The owner fixes ownership; never delete and recreate.
- `BEHIND` with a running, restarted service: the service file runs code from a different directory than the one that was updated (a second checkout, an old install path). The command line in `ps -o args= -p <pid>` shows which.

## 5. The interpreter or virtualenv the service file names

```sh
ls -l /opt/<app>/.venv/bin/python             # the exact path the service file uses
/opt/<app>/.venv/bin/python -c 'import sys, <package>; print(sys.version, <package>.__file__)'
/opt/<app>/.venv/bin/python -m pip show <package>     # the version actually installed
```

- **A dangling symlink**: the distribution upgraded the system Python and the virtualenv still points at the old one. The installer recreates the virtualenv; nothing in the data or config changes.
- **The import works but `__file__` points elsewhere**: the service runs an older install of the package (a stale wheel in the virtualenv, a second site-packages). The installed version from `pip show` says which.
- **Import fails on a new dependency**: the deploy restarted without running the dependency install. Step 1 of the skill should have said "dependencies"; run the installer.

## 6. The public route

From outside the host (your machine, not the host itself, which may resolve the name differently):

```sh
curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' https://app.example.com/<health path>
python3 <skill-dir>/scripts/deploy_state.py https://app.example.com/<health path> OWNER/REPO
```

- **502, 504 or 530 while the host answers locally**: the proxy cannot reach the service. That is step 3, seen from the other end.
- **A redirect to an access login** (`example.cloudflareaccess.com` or similar): the route reaches the access layer, which is working as configured. The script cannot see past it; verify the service on the host, and say in the report that the public check stopped at the login.
- **403 with no redirect**: an access policy refused this client. Whether that is right is the owner's call.
- **404 from the proxy itself** (its own error page, not the app's): the hostname or path is not routed, or routed to another service.
- **`CURRENT` here and on the host**: done. Back to the skill's step 6.

If all six answers look right and the verdict is still not `CURRENT`, stop and report all six outputs. Guessing past this point is how a deploy turns into an afternoon.
