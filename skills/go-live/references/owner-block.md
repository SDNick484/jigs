# The owner's block

Every step this skill cannot take, in one block, in the order it has to happen. The owner runs it top to bottom and pastes back what each step asks for; the skill then reads the lines again (step 4). Steps whose line already passes are left out.

## The order, and why

1. **Repo changes, merged.** Health path with commit and repo (line 1), deploy manifest and release rehearsal (line 2), installer fixes (line 3), the data path named (line 4). They are pull requests, and they merge before the host sees anything: the first deploy should deploy them, not be followed by a second deploy for them.
2. **Host preparation.** What the deploy tool's documentation says it needs from the host before a first deploy (a user, a directory, a registry entry, an allowance for its helper), and the backup or snapshot extended to the data path (line 4).
3. **The route, then its access policy.** The route first, so the policy has something to attach to; the policy says how a client with no browser is admitted (line 5). A service credential, if one is needed, is made here and handed to the tracker and the deploy tool by the owner; its value never passes through the session.
4. **The first deploy, by the deploy tool**, by commit hash (line 7).
5. **The tracker entry**, with every field written out (line 6). After the first deploy, so its first probe finds the app up and its first reading means something.
6. **The rollback rehearsal**, once there is a release to roll back to (line 8).

## Shape

One fenced block. Each step: a comment saying where it runs (which machine or which web console) and as whom, then the command or the exact setting, then what to paste back. Values are written out in full from what step 0 read; nothing is left as "the usual". Commands use the deploy tool's and the host's own commands from the rules file; the ones below are placeholders for that shape.

```sh
# 1. repo: merge PR #12 (health answer with commit and repo) and PR #13 (deploy manifest)

# 2. on the host, as root: what the deploy tool needs before a first deploy (from its documentation)
<deploy tool's host preparation command for the app>
# 2. on the backup system: add /var/lib/<app> to the backup that covers the host; paste its path list

# 3. in the access provider's console: a route for app.example.com to http://192.0.2.10:<port>
# 3. in the access provider's console: on that route, admit the health path /healthz without sign-in
#    (or: a service credential for the tracker and the deploy tool; give it to both yourself)
# paste: the output of
python3 <skill-dir>/scripts/golive_check.py https://app.example.com/healthz --repo OWNER/REPO

# 4. on the host, as the deploy user: the first deploy, by commit
<deploy tool's first-deploy command> <app> <merged sha>
# paste: the deploy tool's record for the app, and
python3 <skill-dir>/scripts/golive_check.py https://app.example.com/healthz --repo OWNER/REPO --expect <merged sha>

# 5. in the tracker: a new entry
#    url https://app.example.com   host <host, as the rules file names it>   port <port>
#    kind <kind>   probe path /healthz
# paste: the entry, and its first probe result

# 6. after the second release, on the host, as the deploy user: one rollback, then forward again
<deploy tool's rollback command> <app>
# paste: the commit before and after, and the health answer of <app> and of each service that depends on it
```

A step that needs a value nobody has (a port not yet chosen, a kind the tracker does not list) is written as a question at its place in the block, not guessed. A step the owner skips is reported as not done, with the line it leaves missing.
