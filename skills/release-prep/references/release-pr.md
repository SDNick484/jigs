# The release PR

One branch, one PR, against the default branch: every stated version, the changelog, and nothing else. A fix found on the way goes in its own PR or is reported; it does not ride in the release commit, because that commit is the one the tag will name.

## 1. Every place a version is stated

Start from `version_state.py`'s `VERSION` lines: each place it lists changes to the new version. Then search for the places it cannot know about:

```sh
git grep -nF 'OLD_VERSION'                  # tracked files, the old number as text
git grep -nE 'v?OLD_MAJOR\.OLD_MINOR'       # a looser net for "0.4" and "v0.4"
```

Decide each hit, and keep the list for the PR description:

- **Change it:** a lock file that records the project's own version (`uv.lock`, `package-lock.json`, `Cargo.lock`), an install snippet that pins this version, a manifest, a packaging file in this repository.
- **Leave it:** older changelog entries, a "since 0.4.0" note, a test fixture about an older version, a dependency that happens to have the same number.
- **Ask:** a hit you cannot place. A guess here is how a file is left saying the old version.

A version the script reads from a module constant (`__version__`) and a package file that reads that constant (`dynamic = ["version"]`) are one place, listed once; change the constant. Do not add a second copy to make a tool happy.

## 2. The changelog

Use the repository's own format (read the newest entry). For a Keep a Changelog file: the entries under `## [Unreleased]` move under a new `## [X.Y.Z] - YYYY-MM-DD` heading, a fresh empty `## [Unreleased]` stays above it, and any link references at the bottom get the new version. The date is today's date from `date +%F`, not from memory.

When the unreleased section is empty and commits exist (the script says so), write the entries from `git log --no-merges TAG..origin/main`: one entry per change a user of the release would notice, in the sections the file already uses, with the behaviour changes marked as the file marks them. Leave out sync commits and internal churn that change nothing a user sees, and list in the PR description what was left out so the owner can overrule it. Do not invent a change: an entry that no commit supports is removed, not softened.

## 3. Check before pushing

Run the repository's own gate. Then:

```sh
python3 <skill-dir>/scripts/version_state.py <checkout> --no-ci
```

It must print `PREPARED`, with every place agreeing on the new version and the changelog's unreleased section empty and expected. `BLOCKED` with "versions disagree" means a place was missed: the `STOP` line names it. (The CI line is read after the PR merges; on a branch, the script's CI answer is about the default branch, not the PR.)

## 4. The PR description

First line: `Release X.Y.Z. The tag is not part of this PR; the owner tags after merging.` Then:

- **Version and why:** the version, the rule it comes from, the commits that decide it (`choosing-the-version.md`).
- **Places changed:** each file and line, and the hits left alone with a reason.
- **Changelog:** what was written from the commits, and what was left out.
- **After the merge:** one line saying the skill will give the tag block and the downstream list once it merges.

Open it the way the repo's rules say. Never merge it.
