# The device's own web interface

Most devices a server talks to also have an admin page: a router's client list, a storage box's shares, a receiver's setup screen. When your tools can open a page in a browser and read it, you can take the readings a step would otherwise ask the person to read out. That is faster for them and more complete: in one run the person was asked five times for readings from the admin page and never had the time, and the record could only say "not compared". In the next, the same kind of comparison was done in the browser for a dozen steps, and it found three tools giving three different counts of the same thing.

This file is for that case. Without a browser tool nothing here applies, and the step's readings are the person's, as before.

As of December 2026, in Antigravity the browser is a `browser` subagent, which the main agent can start (`invoke_subagent(TypeName="browser", ...)`, a form seen in a session and not documented). Give it this file's limits in its task, since it does not have them otherwise.

In a remote session, the browser may not reach a device on the person's network, or may give them no way to sign in. Check before offering. If either is so, don't offer a takeover: the person reads the values out, as before.

## What a page is evidence of

It is the second kind of evidence in step 2 (another source reported it), and never the first. Nobody saw anything happen in the room.

It is also less independent than it looks. The admin page is usually a client of the same interface on the device that the server calls. When the two agree, that confirms the server's *reading*: the parsing, the units, which code means which word, which row belongs where. It does not confirm that the device is telling the truth. In one build session the server and the admin page both said a unit was offline while it was answering and serving clients: they agreed, and both were wrong.

So write down which it was:

- **Same interface**: the page and the server ask the device the same way. Say "confirms the reading". This is the default; assume it unless you can show otherwise.
- **A different path**: the page gets its value another way, or the source does not ask the device at all (another machine's own view of its link, a second device's log, the person's eyes). Say what the path is.

What a page can settle: state it displays. Counts, version strings, which option is selected against the code the server returned, where each row sits.

What it cannot: an effect in the room; anything about what is on the wire; the order the device returned things in, when the page sorts them; a value the page does not show. Record those as not covered and put them to the person.

A disagreement is worth more than an agreement, so do not smooth one over. When the page itself shows two numbers for one thing on two screens, record both, and which one each tool matches. Do not pick the one that makes the server right.

## Plan for it

At step 1, for every step that needs a reading from the admin page, offer to take it in the browser, before handing the person a list. Say what you will open and that you will only read.

Find out, from the repo's notes or by asking, whether the device allows more than one admin session. Some log the browser out when another client signs in, or the other way round. If nobody knows, the first step is one harmless read on each side to see that both still answer.

## What you do not do in the browser

- **You navigate and read. Nothing else.** No Apply, Save, Check, Scan, Reboot, no switch flipped, no field typed into. This is the same limit as the skill's own on the device's configuration, and it holds when a checklist step says "set": a change in the admin page is the person's hands.
- Opening a panel that could be edited, to read it, is fine. Leave it without applying, and say you did.
- **Some pages act when they load** (a firmware page that looks for an update, a diagnostics page that starts a test). Name each one before opening it, say what it may do, and wait for a yes that is about that page.
- **The person signs in.** Never type a credential, never touch a password field, never click through a certificate warning. Whether the certificate is the right one is a checklist step or the person's judgment, and it is done before the first page is read.
- A browser tool often sees only the tabs it opened, not the one the person already has. Open the page in a tab of yours and ask them to sign in there.
- A session ends when it sits idle. After a pause, check that the page is still signed in before reading anything; if it is not, stop and ask. Do not retry, and do not read a sign-in page as if it were an empty result.

## Reading a page

- **Read the server and the page in the same turn**, and take a time from each (the page's clock or uptime, the server's reply time) so the two can be lined up. A device changes between reads: clients come and go. Compare a moving count as a range, and allow for the server's own cache.
- **Ask the page for the thing you need**: a named field's value, the selected option's value and its text, the number of rows. Do not take the whole page's text. An admin page carries a serial number, a setup code and every client's name and address, and a dump puts all of it in the transcript and spends the context the run needs.
- If a page's text comes back empty, it is probably built from components: the content sits in a shadow root or a frame inside one. Try once to reach in. If that fails, take a screenshot and read it. One run spent seven attempts on a list that a screenshot would have shown.
- A screenshot is for reading, not for keeping.

## What is recorded

- The values that matter, as text in the note, under the repo's rule for names: counts and placeholders, not a client list.
- How they were read: "from the device's admin page, by browser, same interface as the server" (or the other path), and the time.
- What the page could not show, as not covered.
- **No screenshot and no page text goes into the repo, a commit or the PR.** `scan_capture.py` cannot read a picture, and neither file went through the repo's scrubber.
- In the report, say which steps were compared in the browser and which were left to the person.

One more question before writing "seen once, not explained" about a change nobody expected: ask whether the person changed something in the admin page themselves. In one run the unexplained pending change was theirs.
