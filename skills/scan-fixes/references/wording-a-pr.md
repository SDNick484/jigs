# Wording a fix in public

Write every commit message, branch name, PR, code comment, and test name as if the repository were public, because the push is what publishes it, and the merge, the release, and the update on every install all come later. The diff cannot hide what it changes. The words around it do not have to add how to use it.

**Say what the code now does and how that is tested. Leave out what could be done before.**

| | Write | Not |
|---|---|---|
| Branch | `harden-upload-names` | a branch named for the kind of hole |
| Title | `uploads: accept only plain file names` | a title that names the attack |
| Body | "File names are checked before use. Names with a separator are refused with a 400." | the request to send, the order of steps, what it returns |
| Comment | `# Only a plain name is accepted; see test_upload_names.` | a comment on what happened without it |
| Test | `test_a_name_with_a_separator_is_refused` | a test that walks through the whole attack |

## What never appears

- The report, its file name, a link to it, its finding ids, or text copied from it.
- A severity, a score, or how easy the hole is to use.
- Which versions or which running installs are affected. That is an advisory, and publishing one is the owner's.
- Any finding that is still open, including "part of this is left for later". Leave the gap out of the PR and tell the owner.

## Tests

The test has to be in the repository, and it shows some of what was wrong. Keep it to the smallest input that the code must refuse, assert the refusal, and stop there. It needs no working chain, no real target, and no credential, not even an old one.

## The description

1. What the change makes the code do, in one or two sentences.
2. The behaviour a user or a caller will notice: input now refused, a default changed.
3. The tests added, and the gate that was run.
4. What a merge sets off, and the order when several PRs are open. Say only which PR goes first, not why it is urgent.

Say that the change is a hardening. Do not hide it: a description that calls a fix a refactor misleads the reviewer and the people who install the project. If asked whether it closes a hole, the answer is the owner's to give.

## When the words are not enough

For some findings the diff alone says everything, and many installs are exposed until they update. That is why the plan (step 3) asks before anything is pushed. The code host may offer a private place for a fix, such as a draft security advisory with a private fork; CI may not run there, so the local gate is then the only check, and the report says so. Setting that up is the owner's.

## If something got out

If a message with the steps in it was committed and not pushed, reword the commit. If it was pushed, stop and tell the owner at once: rewriting the branch does not take it back, and closing the hole becomes the urgent part.
