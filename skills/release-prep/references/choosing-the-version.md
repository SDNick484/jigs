# Choosing the next version

The skill proposes; the owner confirms. The proposal names the version, the rule it comes from, and the commits that decide it. A commit count decides nothing: thirty sync commits are a patch, one removed tool is not.

## The repo's rule first

If the rules file or the contributing file says how versions are chosen, use it and quote it. Without one, use semantic versioning as below, and say that is what was used.

| What the commits since the tag contain | Bump | Example |
|---|---|---|
| A removed or renamed tool, command, option, config key or environment variable; a changed default; a change callers must adapt to ("behaviour change" in the changelog) | Major, or minor while the version starts with 0 | 0.4.0 to 0.5.0 |
| A new tool, command, option or capability that existing callers can ignore | Minor | 1.2.0 to 1.3.0 |
| Fixes, documentation, internal changes, synced shared files that change no behaviour | Patch | 1.2.0 to 1.2.1 |

When a commit could be read two ways, take the larger bump and say why: a version is cheap and a surprise to an installer is not. `version_state.py` prints a `HINT` when a commit subject or the unreleased text says breaking, behaviour change or incompatible; that is a prompt to read the commits, not a rule.

A version before 1.0 has no stable promise, so a breaking change moves the minor number there. Do not propose 1.0.0 as a reflex: it is a statement that the interface is stable, and only the owner makes it.

## Packages installed by version

If the repository is installed by version (a package registry, a package file on a host, an installer that compares version strings), any change that must reach an install needs a version that install has never seen. The 2026-10-16 case: an installer fixed so a re-run upgrades at the same number, after upgrades had been skipped as already installed. So in the proposal, say which commits are meant to reach a host. If a change is meant to reach one and the repo has no release planned for it, say that too.

## What it never does

- Reuse a version, including one whose tag was deleted. A registry that has served a version keeps it.
- Pick a pre-release suffix (`rc1`, `.dev0`) unless the owner asked for one. The script orders `1.0.0rc1` before `1.0.0`, so a suffix is read correctly, but the choice to ship one is the owner's.
- Treat `PREPARED` as a reason to bump again: the files already say the next version, and the owner either tags it or says it is wrong.
