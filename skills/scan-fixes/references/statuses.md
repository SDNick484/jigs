# What each status needs as proof

One status per finding, against the default branch at the commit the script printed. A status without its proof is not a status: write `open` and keep looking. The severity is the report's. If the code shows it is wrong, keep the report's and add a line saying so; do not lower it to make the list shorter.

| Status | Proof |
|---|---|
| `open` | The file and line today, and the path from outside to that line: who can reach it, with what. A test that fails comes in step 4 |
| `already fixed` | The commit, that it is on the default branch (`git merge-base --is-ancestor SHA origin/main`), and what in it closes this finding |
| `not reproducible` | What was tried, with the commands or the test, and what happened instead |
| `elsewhere` | The rule, manifest, or lock file that says the file is a copy, and the source repository and path |
| `owner decides` | The choice in one sentence, what each side costs, and a recommendation |
| `fixed in #N, not merged` | A test that failed before the change and passes after it, the gate, the independent review, and CI from `ci_state.py` |
| `open: no fix yet` | Both attempts: what was changed, and what showed it did not hold |

The last two are given in steps 6 and 7. The first five are given before the plan.

## `already fixed`

Start from the commits in the script's `CHANGED` column, and read them: a commit that touched the file is a candidate, not proof. Then look outside the file, because `CHANGED no` only says this file is the same: a check added in a caller, a route removed, or a dependency raised can close a finding without touching the file it names.

Proof is that the finding's path worked at the scanned commit and does not now. Where a test already covers it, name the test. Where none does, say so, and offer the test as its own small PR: a fix without a test can be undone without anyone noticing.

A commit on a branch, or an open PR, has not fixed anything. The status is `open`, with the PR named, and the plan does not start a second fix for it.

## `not reproducible`

It is a statement about what was tried, not that the finding is false. Say which of these it is:

- the code does not do what the finding says, with the line that shows it;
- it does, but nothing outside can reach it, with the callers that were read;
- it could not be tried here (a platform, a service, a device), with what would be needed.

The third is easy to mistake for the first. When it is the third, tell the owner it stays unproven. Do not count it as cleared.

## `elsewhere`

The script marks what it was told with `--copied`, and nothing more. Before editing any file, look for signs the rules did not mention: a "do not edit" header, a lock file that names a commit, or the same file in a sibling repository. Generated files count too: the fix goes in the generator or its input.

The copy stays open until the sync lands. Report it as `elsewhere`, not as fixed, even after the source is fixed.

## `owner decides`

For a finding whose fix changes what the product does: removing a feature, asking for a sign-in where there was none, refusing input that is accepted today, or accepting a risk because of where the service runs. Effort is not a reason for this status: a large fix is still `open`.

Accepting a risk is the owner's sentence to write. If they accept it, report it as `owner decides: accepted`, with their reason.

## One finding or two

A scanner can list one cause several times, and one finding can cover several causes. Keep the report's ids, so the owner can check the table against the report. When several rows have one cause, give them the same PR and say so. When one row has two causes, it is fixed when both are.
