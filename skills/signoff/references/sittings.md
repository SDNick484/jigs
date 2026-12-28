# Sittings, and the report

## Grouping

- **By place first.** Everything that needs the same screen, terminal, or device goes together, whichever project it came from. The first run had 90 steps left over in 29 projects, and 12 sittings.
- **A sitting has a length.** Give a rough one in minutes. If it is more than about half an hour, split it where the owner could stop.
- **Order inside a sitting** is the order that saves trips: what unlocks something else first, then what is quick, then what takes watching.
- **Shortest sitting first** in the report, since that is the one that gets done.
- **Hosts:** one block to paste, built from each repository's own docs as they are on the default branch today. Say for each command what it changes. Never write one from memory: installers change. End the block with a command that shows whether it worked.
- **Devices:** say what to do, then what to look for. If the repository has a numbered checklist, give the numbers and use its own procedure for the run.
- **Settings pages:** the address, the name of the setting as the page shows it, and the value.
- **Decisions:** one question each, with the options and what each one frees. A decision that several gates wait for is asked once.

## The layout

```markdown
**Signoff: 34 steps, 6 closed, 28 left in 5 sittings.**

**Closed on evidence (6)**
- shopping-list #41, deploy it: the running commit 1a2b3c4 includes #41 (app.example.com)
- ...

**Your eyes (2)**
- shopping-list #44: do the prices line up with the shelf labels? [phone picture] [desktop picture]
- ...

**Sitting 1: at your phone, 5 minutes (4 steps)**
1. Open https://app.example.com/list and pull down. The list should refresh without a flash. (#45)
2. ...

**Sitting 2: at the host, 10 minutes (3 steps)**
<one block to paste, and what each line changes>

**Gates (3)**
- Which host gets the second copy? Your answer frees #12, #13, and #17. Draft edit for each: ...

**Not steps (1)**
- #2 "never push a tag": a rule. Retire it here, and keep it in the repository's agent rules file.

**Could not read (1)**
- camera-feed: its health address answered 403 to this session.
```

A heading with nothing under it is left out, except **Could not read**: when everything was read, say so in one line. That line is how the owner knows that a missing step was settled and not skipped.
