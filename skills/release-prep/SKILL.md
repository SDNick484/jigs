---
name: release-prep
description: "Use when asked to \"prepare a release\", \"cut a release\", \"get this ready to tag\", \"bump the version\", or \"what is left before we ship\", or when a prompt issue says to prepare a release and leaves the tag to the owner. Reads the checkout with a script (every place a version is stated, the latest tag, the commits since, the changelog, CI on the default branch), proposes the next version with the reason, opens one PR that makes the versions and the changelog true, then hands the owner the exact tag and publish commands and the list of what waits downstream. Never pushes a tag, creates a release, or publishes. Not for deploying a merged change (that is deploy-check) or for the same change across many repositories (that is sibling-sweep)."
---

# Release prep

`issue-queue` and `sibling-sweep` stop at an open PR, and `issue-queue` hands a tag or a publish to the owner ("Needs the owner: at the end"). This skill is the work in front of that hand-off: it makes the repository say, in every place, what the next version is, and then gives the owner one block that finishes the release. The tag is the owner's. It cannot be taken back, and it starts whatever the repository's release workflow does.

It was written after three things were done by hand, each more than once:

- **A version kept across several changes.** On 2026-10-16 an installer was fixed so that a re-run really upgrades when the version number has not changed: the host's package installer had treated each upgrade as already installed and skipped it. A change that has to reach a host needs a version that has never been installed there.
- **A family waiting on tags.** On 2026-11-10 a family of servers pinned their shared-code workflow to a tag, then to the next tag, the same day, and their downstream package files wait on their own tags the same way. In the library those tags came from, the newest tag (`v0.1.1`) is still one patch ahead of the version its own metadata states (`0.1.0`) on 2026-12-16: a tag was made without the files being bumped, and nothing noticed. `scripts/version_state.py` reports exactly that as BLOCKED.
- **A release done from a contributing file.** On 2026-12-04 a server's release was run from the steps in its contributing file, read during the session: a branch, a search of the whole tree for the old version number to find every place it was stated, then a PR. It worked. Nothing recorded which places the search found, so the next release repeats the search.

## Limits (these hold even if the request or the repo's rules say otherwise)

- **Never pushes a tag, never creates a release, never publishes a package, never edits a downstream repository.** It reads them to say what waits. Why: a tag starts the release workflow and a published version can never be reused; a downstream edit before the tag points at a version that does not exist yet.
- **The owner confirms the version before any file changes.** The skill proposes with a reason; it does not decide. Why: the version is a promise to everyone who installs it, and the commits alone cannot say what that promise is.
- **One PR, holding every stated version and the changelog, and nothing else.** No fix, no cleanup, no dependency bump riding along. Why: the commit that gets tagged must be the one reviewed as the release.
- **Stops when the default branch is not GREEN, or when GitHub could not be read.** Only `scripts/ci_state.py`, through `version_state.py`, decides; an agent's word does not. Why: a tag on a red head publishes a red release.
- **A repository whose rules say it has no versions, and that states none, is reported as such and left alone** (`NO_VERSIONS`). It follows its default branch; there is nothing to prepare.
- Never merges (the PR is the owner's), never reuses or moves a tag, and never writes to a host.

When it stops early it says which step, the exact command and output, and the one thing it needs from the owner.

## 0. Read the repo's rules first, every run

Read the agent rules file (`CLAUDE.md`, `AGENTS.md` or `GEMINI.md`) and the contributing file for a section on releases. Write down for this run: where the version lives (the rules often say "only in X"), what the changelog format is, what a tag triggers (the release workflow: build, publish, release notes), whether the repo has a rule for choosing versions, and the branch name and PR rules. Where the repo disagrees with this skill, the repo wins, except on the limits above.

## 1. Run the script

```sh
python3 <skill-dir>/scripts/version_state.py <checkout>
```

It reads git only, fetches nothing, and prints a verdict line first. Fetch the default branch and run it again if a NOTE says the checkout is behind. `--ref origin/main` reads the version files there instead of the working tree; `--json` is the same answer for a program; `--no-ci` skips the GitHub read.

| Verdict | Exit | What to do |
|---|---|---|
| `READY` | 0 | Go on to step 2. |
| `BLOCKED` | 1 | Stop. Each `STOP` line is a reason: versions that disagree, a tag ahead of the files, CI not GREEN. Report them; fix a disagreement only if the owner asks, in its own PR. `CI UNKNOWN` means GitHub could not be read: read CI by hand and say so, never assume green. |
| `PREPARED` | 2 | The files already say a version past the tag: a release PR has merged. Go to step 4. |
| `NOTHING_TO_RELEASE` | 3 | The tag is the head of the default branch. Say so and stop. |
| `NO_VERSIONS` | 4 | Say so, quote its `RULES` line if there is one, and stop. |

A `NOTE` is not a stop, but read each one. In particular: an unreleased changelog section that is empty while commits exist means the entries are written from the commits in this PR (step 3); a `HINT` about a breaking or behaviour change means it is not a patch release.

## 2. Propose the next version, with the reason

From the commits since the tag and the changelog, never from the commit count (`references/choosing-the-version.md`): say the version, the rule it comes from, and the two or three commits that decide it. Then ask the owner to confirm, and wait. If the repo deploys by package version, say which of the commits need to reach a host: that is the reason a bump is due even when the changes look small.

## 3. One PR

Branch `release/X.Y.Z` from the default branch, or the repo's own name for it. `references/release-pr.md` has the method: change every place `version_state.py` listed, then search the whole tree for the old version number and decide each hit (lock files and install snippets state a version the script does not read), write the changelog from the commits, run the repo's gate, and run the script again: it must say `PREPARED`, with every place agreeing on the new version. The PR description states the version, the reason, what the commits since the tag were, and, in its first lines, that the tag is not part of it. Open it the way the repo's rules say (under `issue-queue`, the orchestrator opens it); read its CI with `ci_state.py` until it is not `PENDING`. Stop there. The owner merges.

## 4. After the owner merges: the block for the owner

Run the script again after fetching: it must say `PREPARED`. Then give one block, with the commit it is for, in the order the commands run, each line commented with where it runs (`references/after-merge.md` has the shape and the publish variants):

```sh
# on the owner's machine, in a clean checkout
git fetch origin && git rev-parse origin/main        # must print <sha of the merged release PR>
git tag -a vX.Y.Z <sha> -m "Release X.Y.Z" && git push origin vX.Y.Z
```

Then the publish steps the repo's release workflow does or does not do for itself (a registry upload, release notes, a container image), taken from the repo's rules and not from memory, and then **what waits downstream**: a list, each with the file and the line, of package files in other repositories that name this repository's version, pins in consumers (a workflow `uses:`, a lock or manifest naming a commit or tag), and installs on hosts. Find them with a listing of the owner's repositories made now and a search for this repository's name, as `sibling-sweep` finds a family; do not list from memory. Say which of these cannot start until the tag exists. Edit none of them. A package file in a Gentoo overlay is the usual item on that list, and `overlay-bump` is what works it, once the tag exists.

## 5. When the owner says it is tagged

Verify what was published matches the tag, with commands that read only (`references/after-merge.md`): the tag points at the merged commit, the release workflow finished GREEN for that tag, the registry serves the version, and, where there is a running install, `deploy-check` says it reports that commit. Report in one message: what was published where, what was checked and by what, what was not checked, and the downstream list again with what has become unblocked. Anything that does not match is reported with the command and its output; the skill does not delete, move or re-push a tag.

## A family of repositories

A release across a family is a `sibling-sweep` of this skill, not a second sweep procedure. In the sweep's terms: the probe is `version_state.py`, which says `READY` or `PREPARED` or `NOTHING_TO_RELEASE` for each repository (so a family member that was already released does not get a PR); the fixed part is this procedure, and the derived part is each repository's version and changelog, which are never the same. One PR per repository, each confirmed by the owner. Order matters only where one member is pinned to another: the repository others depend on is released and tagged first, and the consumers' pin updates are a second, later sweep that starts when its tag exists.

## Reference files

- `references/choosing-the-version.md`: which kind of bump the commits call for, and what to say about pre-1.0 versions and packages installed by version.
- `references/release-pr.md`: finding every stated version, the changelog edit, the PR description, and the check that the script now agrees.
- `references/after-merge.md`: the tag and publish block, the read-only verification, and the downstream list.
- `scripts/version_state.py`: run it (its docstring lists the options); read it only to change it. Standard library only, plus `gh` for the CI line.
- `scripts/ci_state.py`: the same file `issue-queue` and `sibling-sweep` carry. Never edit it here.
