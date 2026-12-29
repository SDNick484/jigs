# What the hand runs taught

Three reports in two weeks, with 11, 11, and 56 findings, each worked from a one-off prompt that wrote the same rules out again. Each run found something the last prompt did not have.

| What happened | The rule it left |
|---|---|
| A finding was in a file copied from a shared repository, and was nearly fixed in the copy | `elsewhere`, and `--copied` |
| A finding was reported as new after an earlier PR had already closed it | Every finding is checked against the default branch today |
| Five findings had no working fix after two attempts | `open: no fix yet` |
| A commit message came close to being a step by step exploit, in a public repository | Word the hardening, not the hole |
| The same rules were written out for each run | This skill |

## A fix in a copy does not last

The next sync writes the source's version over the copy, and the hole is back with nothing in the history that says so. Until then, every other consumer of the file still has it. A scan of one repository cannot say which of its files are copies. So the copied paths are read from the repository's rules before any finding is looked at, and the script marks them in the table.

## A report is about a commit, not about today

Between the scan and the work on it, other changes land, and some of them close findings. A second fix for a closed finding costs a review and can undo the first. So the scanned commit is recorded first, the script says which files changed since, and `already fixed` needs the commit that did it.

It is just as easy to be wrong the other way: a file that changed is not a finding that was fixed. The script reports the file. Only reading the code settles the finding.

## Some findings need somewhere to stand

With only "fixed" and "not fixed yet" to choose from, a finding that resists is pushed towards "fixed": by a narrower test, by a change that covers the reported line only, or by a third attempt much like the second. A limit of two, and a status that is a proper result, let the work stop and say what is known. The owner can then choose: another approach, removing the feature, or accepting the risk.

## A good commit message is the wrong one here

A careful message says what was wrong, how to trigger it, and why the change stops it. For an open hole in a public repository, those are the instructions, published before any install has the fix. It is a habit and not carelessness, so the reviewer is asked about it (`review-brief.md`, question 5), and the text is read once more before the push.

This is also why the findings do not become prompt issues. A good prompt issue explains the problem completely, and it would sit in public for as long as the fix takes.
