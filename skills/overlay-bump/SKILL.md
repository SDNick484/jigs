---
name: overlay-bump
description: "Use when asked to \"bump this package in the overlay\", \"update the ebuild\", \"version bump\", \"is this package behind upstream\", or \"package the new tags\", or when a release leaves a package file in a Gentoo overlay waiting. Takes one package in a Gentoo overlay to a new upstream version: a script reads the ebuilds, the Manifest, the newest upstream tag, and every file that states the old version; then what changed upstream is read, and one PR carries the new ebuild, the Manifest, and what the overlay's rules say changes with them, with the last build phase that really ran. The owner merges and emerges. Never merges a package into the running system. Not for a first ebuild for a new package, and not for preparing the release itself (that is release-prep)."
---

# Overlay bump

`release-prep` ends with what waits downstream of a tag, and a package file in an overlay is the usual item on that list; this skill works it. It takes one package to a new upstream version and stops at an open PR.

It was written after about six weeks in which one overlay took around ten version bumps and eight new packages by hand, seven of the bumps in one day after a family of servers was tagged. The same steps were worked out again each time, and the same mistakes were possible each time:

- an ebuild renamed without reading what changed upstream;
- a dependency floor raised in the release ebuild and not in the live one;
- a README row left on the old version;
- a report that said "tested" for a build that only reached compile.

## Limits (these hold even if the request or the overlay's rules say otherwise)

- **Never merges a package into the running system**: no `emerge` of the package, and no `ebuild ... merge` or `qmerge`. Installing is the owner's, after the PR.
- **Never edits `::gentoo` or another overlay**, and never changes `/etc/portage`. A missing keyword, license acceptance, or dependency is reported with what would fix it.
- **Never disables a check to pass the gate**: no skipped `pkgcheck` result, no `RESTRICT=test` added to hide a failing test, no weakened gate. A test that cannot run for a real reason is the owner's call, asked with the output.
- **Never merges the PR.**
- **A first ebuild for a new package is out of scope.** Say so and stop.

When it stops early it says which step, the exact command and output, and the one thing it needs from the owner.

## 1. Read the overlay's rules

Read the rules file (`CLAUDE.md`, `AGENTS.md`, or `GEMINI.md`), the README, and the CI workflow. Write down for this run: the gate, what changes together with an ebuild (Manifest, README rows, keyword lines, `metadata.xml`, a vendored dependency tarball), whether the old version is dropped, and how bump PRs are titled and branched. When the rules do not say one of these and the history does not settle it either, ask, once, with all the open questions together. Where the overlay disagrees with this skill, the overlay wins, except on the limits.

## 2. Run the script

```sh
python3 <skill-dir>/scripts/bump_state.py CATEGORY/PACKAGE <overlay>
```

Update the checkout from its default branch first: the script fetches nothing, and says so when the checkout is behind. It reads the checkout and runs `git ls-remote --tags` against the upstream, and nothing else. `--json` is the same answer for a program.

| Verdict | Exit | What to do |
|---|---|---|
| `NEWER` | 0 | Go on. Read every `NOTE`: one can say the tags may not follow the ebuild's version scheme. |
| `CURRENT` | 1 | Stop, and say so. A newer pre-release it lists is mentioned, not packaged. |
| `UNKNOWN` | 2 | It could not show either. The reason is on the first line. Find the version another way (below), say how, or stop. |

For `UNKNOWN`: pass `--upstream URL` when the package names several repositories or none that the script reads. A binary package or a registry-only source has no tags: read the newest version from the publisher's own index (the package index of an apt or rpm repository, a registry's JSON API), and name that address in the PR. A live ebuild only has nothing to bump. Never fill the gap from memory.

## 3. Read what changed upstream

Between the two versions, for what an ebuild depends on: declared dependencies and their floors, the build system, installed files, service files, and the license. For a binary package, compare the two artifacts: dependencies, maintainer scripts, linked libraries, and desktop files. `references/reading-upstream.md` has the commands.

"The ebuild is unchanged" is written only after this, with what was compared.

## 4. Make the new ebuild

Copy the newest release ebuild to the new version (`git mv` when the overlay drops the old one), apply what step 3 found, and reset the revision.

- A raised floor goes into the live ebuild too.
- It goes into a shared eclass only when every package that inherits it meets the floor. List them (`git grep -lE '^inherit .*\bNAME\b'`) and check each; otherwise it stays in the ebuild.
- Change what the rules say changes together, starting from the script's `STATED` lines. Decide each one: change it, leave it (history, a different package with the same number), or ask.

## 5. Manifest and gate

Regenerate the Manifest the way the overlay says (`pkgdev manifest` in the package directory, or `ebuild <file> manifest`), then run the overlay's gate, whole. A result that was there before the change is reported as such, after checking it on the default branch.

## 6. Build it, and say how far it got

```sh
scratch=$(mktemp -d)
cd <overlay>/CATEGORY/PACKAGE
DISTDIR="$scratch/distfiles" PORTAGE_TMPDIR="$scratch" FEATURES=test ebuild ./PACKAGE-VERSION.ebuild clean install
```

Where the shell tool forbids `cd` (as of December 2026, Antigravity's `run_command`), leave that line out and set the command's working directory (`Cwd`) to `<overlay>/CATEGORY/PACKAGE`. Run the rest of the block as one command, so that `$scratch` is still set.

`install` puts the files under `$scratch/portage/CATEGORY/PACKAGE-VERSION/image`, not on the system; look at what landed there against step 3. `ebuild` does not install build dependencies: a missing one is named, not installed.

Report the last phase that completed: **fetch, unpack, compile, test, or install into a scratch root**. Never write "tested" for a phase that did not run. A package with no test suite says so, and a binary package's furthest phase is usually install, which shows the files, not that the program starts. `references/report-and-handoff.md` has the wording.

## 7. One PR per package

Branch and title the way the overlay's history titles bumps (`git log --oneline -20`). The description: the two versions and where the new one was read, what was compared and what it showed, what changed besides the ebuild, the gate, the last completed phase, and what was not checked. Open it the way the rules say (under `issue-queue`, the orchestrator opens it), and read its CI until it is not `PENDING`:

```sh
python3 <skill-dir>/scripts/ci_state.py OWNER/REPO PR_NUMBER --wait
```

## 8. Give the owner one block

Merge, sync the overlay, the `emerge` line, and what to look at afterwards, in the order they run (`references/report-and-handoff.md`).

## Several packages at once

A family that was tagged together is this procedure once per package, one PR each, with one report table at the end: package, old and new version, what changed in the ebuild, last completed phase, PR, and anything waiting. Packages that add rows to the same files (a README table) will conflict after the first merge: say the merge order in each PR.

## Reference files

- `references/reading-upstream.md`: what to compare for a source package and for a binary package.
- `references/report-and-handoff.md`: the phases, the PR description, the owner's block, and the family table.
- `scripts/bump_state.py`: run it (its docstring lists what it reads); read it only to change it. Standard library only, plus `git`.
- `scripts/ci_state.py`: the same file `issue-queue`, `release-prep`, and `sibling-sweep` carry. Never edit it here.
