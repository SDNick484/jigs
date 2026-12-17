# After the merge: the tag, the publish, and what waits

Run `version_state.py` again after fetching. It must say `PREPARED` (the files are ahead of the tag, everything agrees). `BLOCKED` now means the merge changed something the PR did not: report it, do not tag.

## The block

The skill gives it; the owner runs it, on their own machine. Fill in the version and the sha of the merged release PR, and read the repo's rules for what the tag triggers.

```sh
# on the owner's machine, in a clean checkout of the repository
git fetch origin
git rev-parse origin/main                 # must print SHA (the merge commit of the release PR); if not, stop and say so
git tag -a vX.Y.Z SHA -m "Release X.Y.Z"
git push origin vX.Y.Z                    # this starts the release workflow, if the repo has one
```

Name the commit in the `git tag` line, not `HEAD`, so a later commit on the default branch cannot be tagged by accident. A tag with the version tied to a different sha than the merged PR is the first thing step 5 checks.

Then, only what the repository's rules say a tag does not already do, each as its own commented line with where it runs: a registry upload, a container image push, release notes, a package file for a distribution. If the repository has a release workflow, say which of these it covers (read the workflow file) so the owner does not do them twice. If it has none, say that, and give the repository's own documented steps.

## What waits downstream

Search a listing of the owner's repositories made now (`gh repo list OWNER --limit 200`), and the checkouts on the machine, for this repository's name and for its old version. List each hit as repository, file, line, and what it is waiting for:

- a package file for a distribution that names the version or the source archive of the tag;
- a pin in a consumer: a workflow `uses: OWNER/REPO@vX`, a lock file or manifest naming a tag or commit, a requirements line;
- an install on a host that deploys by version (`deploy-check` is the step after the tag).

For each, say whether it can start before the tag exists (no: it names a tag) and whether it is a one-line change or a sweep. When several repositories are waiting on the same change, that is a `sibling-sweep`, started after step 5, not part of this skill. Edit none of them.

## Step 5: what was published matches the tag

Read-only commands, run when the owner says the tag is pushed:

```sh
git ls-remote --tags origin 'vX.Y.Z*'                       # the tag exists on the remote; an annotated tag also lists vX.Y.Z^{}, the commit
gh api repos/OWNER/REPO/commits/vX.Y.Z --jq .sha            # the commit the tag names: it must equal SHA
python3 <skill-dir>/scripts/ci_state.py OWNER/REPO ref:vX.Y.Z   # CI on the tagged commit
gh run list --repo OWNER/REPO --workflow release.yml --limit 3  # the release workflow for this tag (name from the repo)
gh release view vX.Y.Z --repo OWNER/REPO --json tagName,isDraft,targetCommitish   # if the workflow makes a release
```

And the registry, where there is one: its own read-only API for the version (for a Python package, `https://pypi.org/pypi/PACKAGE/X.Y.Z/json` answers 200 with the file list, and `pip download PACKAGE==X.Y.Z --no-deps -d <empty dir>` fetches what an installer would). Compare the version the published artifact reports (for a wheel, its `METADATA`) with the tag, not only that something exists under the name.

Where a running install exists, `deploy-check`'s `deploy_state.py` says whether it reports the tagged commit; that is its job, not this skill's.

Report once: the tag and its commit, the workflow's result, the registry's answer, and any step not checked with the reason. A mismatch (a tag on another commit, a workflow that failed, a version missing from the registry) is reported with the command and its output. The skill never deletes or moves a tag, never re-runs a publish, and never edits the release: the owner decides, because a version that reached a registry cannot be unpublished.
