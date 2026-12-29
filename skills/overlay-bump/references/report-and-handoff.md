# The report and the hand-off

## Build phases

Name the last one that completed, in these words.

| Phase | It shows | It does not show |
|---|---|---|
| fetch | the sources exist and match the Manifest | that they unpack |
| unpack | the archive has the layout `S` expects (with `prepare`, that patches apply) | that it builds |
| compile | it builds here, with these `USE` flags | that it works |
| test | the package's own tests ran and passed, on this machine | hardware, services, other `USE` flags |
| install into a scratch root | the files land where the ebuild says | that the program starts |

"Tested" means the test phase ran and ran tests. A phase skipped by `RESTRICT`, a missing `FEATURES=test`, or a suite of zero tests did not test anything: say which. `USE` combinations not built are listed as not built.

## The PR description

- **Versions:** old to new, and where the new one was read (the tag, or the publisher's index).
- **Upstream changes:** what was compared, and what it meant for the ebuild.
- **Also changed:** each other file, and each place the old version is still stated on purpose.
- **Checks:** the gate and its result, and the last completed build phase.
- **Not checked:** plainly, with the reason.

Follow the overlay's privacy and prose rules for all of it: an overlay is often public.

## The owner's block

Filled in with the real PR number, repository name, and atom:

```sh
# 1. after reading the PR
gh pr merge NUMBER --repo OWNER/REPO --merge
# 2. on the Gentoo machine, as root
emaint sync -r REPO_NAME                       # from profiles/repo_name
emerge --ask --oneshot =CATEGORY/PACKAGE-VERSION
```

Use the merge method the overlay uses. Then what to look at, specific to this bump: a config file to merge (`dispatch-conf`), a service to restart and the command that shows the version it reports, a new `USE` flag, a keyword line the new dependencies need. Nothing generic.

## The table for several packages

| Package | From | To | Ebuild changes | Last phase | PR | Waiting on |
|---|---|---|---|---|---|---|

One row per package that was asked about, including the ones that were `CURRENT` or `UNKNOWN`, with the reason. Then one owner block with all the `emerge` atoms, after the merge order.
