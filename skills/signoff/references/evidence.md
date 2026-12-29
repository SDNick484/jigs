# What proves a step

A step is a claim nobody has confirmed yet. Evidence is something read now, from the thing itself. The strongest source is the service or device; next is the system that manages it; a record somebody wrote is last, and counts only when it names the thing done.

## By kind of step

| The step says | Read | Proves | Does not prove |
| --- | --- | --- | --- |
| Deploy it | the commit the service reports: `evidence.py contains` | that the change is running | that it works |
| Install, adopt, or register it | the managing tool's own list, or a deploy it has since made | that the tool manages it | a later version |
| Push the tag | `evidence.py tag` | that the tag exists | that the release workflow passed |
| Make these checks required | `evidence.py required` | that a merge waits for them | that they pass |
| Turn on alerts | `evidence.py alerts` | that alerts are on | that one reaches the owner |
| Check that it stops doing X | the log or history over a period in which X would have happened | that X stopped, if that period really had occasions for it | anything, if nothing happened that could have triggered it |
| Check that the notification arrives | the sender's log, then the receiver's | that it was sent; that it arrived | that the owner saw it |
| See that the page is right | a screenshot, and the owner's yes | how it looked, to them | behaviour on a phone |
| Try it on the device | the owner | everything | |

## Ways a step looked done and was not

Each of these came up in the first run.

- **The number means something else now.** A repository was deleted and created again, and its issue numbers started over. Two steps pointed at numbers that now belonged to other issues, and one of those was closed. `evidence.py identity` compares the date the step was recorded with the date the issue was opened. `NOT_MET` means go back to the step's own text, and ignore the link.
- **Half of it was done.** "Push the tag and turn on alerts": the tag existed, the alerts were off. One part met is **Partly done**, with the part that is left named.
- **"Deploy, then ..." was already past its first half.** This is the most common shape. Automatic deploys had shipped eleven pull requests whose steps still began with "deploy". Say the deploy is done, and rewrite what is left as the owner's part only.
- **The evidence covered one of several.** "Runs the new version on every machine" was true on the one machine that could be read. Name what was read and what was not. The step stays open.
- **The absence was not evidence.** "It no longer writes a commit every hour" is proven by many hours in which it ran and wrote none. A quiet hour in which it did not run proves nothing. Find that it ran first.
- **A record was read as the thing.** A log entry saying "deployed" is written by whoever deployed, before anyone checked. Read the service.
- **A refusal was read as an outage.** 401 and 403 mean that something answered. That is `UNKNOWN` for the commit, and not "down".
- **It was not a step.** "Never push a tag from this repository" is a rule. Nothing completes it, so it waits forever. Offer to retire it, and say where the rule belongs.

## Writing the evidence down

One line with the step, in the tracker's own record: what was read, the value, and when.

> Closed on evidence: the running commit 1a2b3c4 includes #41 (from app.example.com, 2026-12-27).

Not "verified" or "confirmed working": those say that somebody was satisfied, and not what they saw. Leave out anything the reader of the record should not see. A public issue gets no address, path, or name from a private service.
