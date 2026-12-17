#!/usr/bin/env python3
"""Refuse the shell commands that issue-queue's rules say a run never makes, before they run.

A Claude Code PreToolUse hook for the Bash tool (hooks/hooks.json). It reads the hook's JSON on
stdin, and prints a decision only when a rule applies; otherwise it prints nothing and the call
goes on as it would have.

One rule holds everywhere, whether or not a skill is loaded:

  a pull request opened with a base that is not the default branch (`gh pr create --base X`, or
  `gh api repos/O/R/pulls -f base=X`), or moved to one (`gh pr edit --base X`, or
  `gh api -X PATCH repos/O/R/pulls/N -f base=X`), is put to the owner to approve. Such a pull
  request merges into that branch and stops there, and GitHub still shows it as merged. Moving a
  base to the default branch is never asked about.

It also answers one probe: `python3 .../guard_probe.py` (issue-queue's scripts/) is stopped with
a reason that starts `jigs guard: PRESENT`. That is how a session tells the hook is registered:
the script itself only runs, and says the guard is absent, when nothing stopped it.

The rest hold only during a queue run, and are refused outright. A run is recognised by what it
leaves on disk: a `.queue/` folder in the checkout the command runs in, or in any worktree under
its `.worktrees/`.

  - opening a pull request by hand (scripts/open_pr.py does it, and takes no base)
  - merging one by hand (scripts/merge_pr.py does it, when the owner chose that)
  - --no-verify, or a changed core.hooksPath
  - a commit on the default branch, or a push to it (allowed in a repository with no commits:
    the seeding commit)
  - pushing a tag, or creating a release

What it is not: a sandbox. It reads the command as text, follows `cd DIR &&`, `git -C DIR` and
`bash -c '...'`, and misses what it cannot see (a command built by `eval` or `xargs`, a script
that calls git itself). It stops the honest mistake, which is the one that has happened. A force
push is not refused: restacking needs one on the run's own branches, and whose branch it is
cannot be read from the command. When the guard itself fails, the call is allowed: a broken
guard must not stop work.

The owner turns it off with JIGS_GUARD=off in the environment Claude Code starts in.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "skills" / "issue-queue" / "scripts"
Verdict = tuple[str, str]  # ("deny" | "ask", reason)

IN_RUN = (
    " (This checkout has a queue run in progress: a .queue/ folder here or under .worktrees/."
    " The owner can turn this guard off with JIGS_GUARD=off.)"
)
OPEN = (
    "jigs guard: a queue run opens every pull request with open_pr.py, which reads the default"
    " branch and takes no base:\n"
    f"  python3 {SCRIPTS / 'open_pr.py'} OWNER/REPO --head BRANCH --title TITLE --body-file PATH\n"
)
MERGE = (
    "jigs guard: a queue run merges only through merge_pr.py, and only when the owner chose at"
    " the start to have green pull requests merged:\n"
    f"  python3 {SCRIPTS / 'merge_pr.py'} OWNER/REPO PR --head BRANCH [--apply]\n"
)
HOOKS = (
    "jigs guard: --no-verify or a changed core.hooksPath goes around the repository's hooks, and"
    " a commit that went around them has not passed the gate. Fix what the hook reports."
)
TAG = (
    "jigs guard: a queue run never pushes a tag or creates a release: neither can be taken"
    " back. Leave it to the owner and name it in the report."
)
PROBE = "guard_probe.py"
PRESENT = (
    "jigs guard: PRESENT. This hook ({path}) read the command before it ran and stopped it: it stops"
    " this probe on purpose, and nothing else was refused. So the guard is registered in this"
    " session and reads its shell commands. Write 'Guard: present' in the plan and go on. This says"
    " the hook runs here; it does not say this copy of it is the current one, or that another"
    " session or machine has it."
)
INSTEAD = (
    " Use '{default}' instead: a branch that starts from another branch does not need that branch"
    " as its base. Its pull request shows the commits below it until they merge, and its"
    " description starts with the merge order."
)
WRAPPERS = {"sudo", "command", "env", "time", "nohup", "exec"}
SHELLS = {"bash", "sh", "zsh", "dash"}


def run(args: list[str], cwd: str, timeout: float = 5) -> str | None:
    """The command's output, or None when it failed, timed out or could not start."""
    try:
        done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def in_run(cwd: str) -> bool:
    out = run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"], cwd)
    if not out or "\n" not in out:
        return False
    common, top = out.split("\n", 1)
    return Path(top, ".queue").is_dir() or any(Path(common).parent.glob(".worktrees/*/.queue"))


def default_branch(cwd: str, slug: str | None = None) -> str | None:
    """The default branch: from the clone when it knows, else from GitHub. None when neither answers."""
    if slug is None:
        ref = run(["git", "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"], cwd)
        if ref and "/" in ref:
            return ref.split("/", 1)[1]
        slug = "{owner}/{repo}"  # gh fills these in from the checkout
    return run(["gh", "api", f"repos/{slug}", "-q", ".default_branch"], cwd, timeout=10) or None


def current_branch(cwd: str) -> str | None:
    return run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd) or None


def is_default(branch: str | None, cwd: str) -> bool:
    if not branch:
        return False
    default = default_branch(cwd)
    return branch == default if default else branch in ("main", "master")


# --- reading the command -------------------------------------------------------------------------


def words(text: str) -> list[str]:
    lex = shlex.shlex(text, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""  # a '#' is more often an issue number in a title than a comment
    return list(lex)


def segments(command: str) -> list[list[str]]:
    """The simple commands in a command line, in order: split at ; & | ( ) and at line ends."""
    command = command.replace("\\\n", " ")
    try:
        lines = [words(line) for line in command.split("\n")]
    except ValueError:  # a quote that spans lines: a message or a here-document
        try:
            lines = [words(command)]
        except ValueError:
            lines = [command.split()]
    found: list[list[str]] = []
    for tokens in lines:
        current: list[str] = []
        for tok in tokens:
            if tok and all(c in "();<>|&" for c in tok):
                if not any(c in "<>" for c in tok):  # a redirection does not end the command
                    found.append(current)
                    current = []
                continue
            current.append(tok)
        found.append(current)
    return [seg for seg in found if seg]


def resolve(cwd: str, target: str) -> str:
    if "$" in target or "`" in target:  # not knowable from the text: stay where we were
        return cwd
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(target)))


def options(args: list[str], valued: set[str]) -> tuple[dict[str, list[str]], list[str]]:
    """(option -> its values, positional arguments). `valued` names the options that take a value."""
    opts: dict[str, list[str]] = {}
    rest: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            rest += args[i + 1:]
            break
        if arg.startswith("--") and "=" in arg:
            name, value = arg.split("=", 1)
            opts.setdefault(name, []).append(value)
        elif arg in valued and i + 1 < len(args):
            opts.setdefault(arg, []).append(args[i + 1])
            i += 1
        elif arg.startswith("-") and not arg.startswith("--") and arg[:2] in valued and len(arg) > 2:
            opts.setdefault(arg[:2], []).append(arg[2:])  # -XPOST, -Bmain
        elif arg.startswith("-") and len(arg) > 1:
            opts.setdefault(arg, [])
        else:
            rest.append(arg)
        i += 1
    return opts, rest


def first(opts: dict[str, list[str]], *names: str) -> str | None:
    for name in names:
        if opts.get(name):
            return opts[name][-1]
    return None


# --- the rules -----------------------------------------------------------------------------------


def base_verdict(base: str | None, slug: str | None, cwd: str, moving: bool = False) -> Verdict | None:
    """A typed base that is not the default branch goes to the owner, when a pull request is
    opened with it or (`moving`) an open one is moved to it."""
    if not base:
        return None
    default = default_branch(cwd, slug)
    if default is None:
        return "ask", (
            f"jigs guard: this pull request {'would be moved to' if moving else 'names'} the base"
            f" '{base}', and the default branch could not be read to compare. A pull request whose"
            " base is another pull request's branch merges into that branch and stops there."
            + INSTEAD.format(default="the default branch") + " Approve only if the base is right."
        )
    if base != default:
        doing = "be moved to" if moving else "be opened against"
        return "ask", (
            f"jigs guard: this pull request would {doing} '{base}', and the default branch is"
            f" '{default}'. It would merge into '{base}' and stop there, and GitHub would still show"
            " it as merged." + INSTEAD.format(default=default)
            + f" Approve only if you mean '{base}'."
        )
    return None


GH_API_VALUED = {"-X", "--method", "-f", "-F", "--field", "--raw-field", "-H", "--header", "-q", "--jq",
                 "-t", "--template", "--input", "--hostname", "-p", "--preview", "--cache"}
PR_EDIT_VALUED = {"-B", "--base", "-R", "--repo", "-t", "--title", "-b", "--body", "-F", "--body-file",
                  "-m", "--milestone", "--add-assignee", "--remove-assignee", "--add-label", "--remove-label",
                  "--add-project", "--remove-project", "--add-reviewer", "--remove-reviewer"}


def gh_rule(args: list[str], cwd: str) -> Verdict | None:
    if args[:2] == ["pr", "create"]:
        if in_run(cwd):
            return "deny", OPEN + IN_RUN
        opts, _ = options(args[2:], {"-B", "--base", "-R", "--repo", "-H", "--head", "-t", "--title",
                                     "-b", "--body", "-F", "--body-file", "-a", "--assignee", "-l",
                                     "--label", "-m", "--milestone", "-r", "--reviewer", "-T", "--template"})
        return base_verdict(first(opts, "--base", "-B"), first(opts, "--repo", "-R"), cwd)
    if args[:2] == ["pr", "edit"]:
        opts, _ = options(args[2:], PR_EDIT_VALUED)
        return base_verdict(first(opts, "--base", "-B"), first(opts, "--repo", "-R"), cwd, moving=True)
    if args[:2] == ["pr", "merge"]:
        return ("deny", MERGE + IN_RUN) if in_run(cwd) else None
    if args[:2] == ["release", "create"]:
        return ("deny", TAG + IN_RUN) if in_run(cwd) else None
    if args[:1] != ["api"]:
        return None
    opts, rest = options(args[1:], GH_API_VALUED)
    if not rest:
        return None
    endpoint = rest[0].lstrip("/")
    fields = dict(f.split("=", 1) for name in ("-f", "-F", "--field", "--raw-field")
                  for f in opts.get(name, []) if "=" in f)
    method = (first(opts, "--method", "-X") or ("POST" if fields or "--input" in opts else "GET")).upper()
    if re.fullmatch(r"repos/[^/]+/[^/]+/pulls/\d+/merge", endpoint) and method == "PUT":
        return ("deny", MERGE + IN_RUN) if in_run(cwd) else None
    created = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls", endpoint)
    if created and method == "POST":
        if in_run(cwd):
            return "deny", OPEN + IN_RUN
        slug = None if "{" in created.group(1) else created.group(1)
        return base_verdict(fields.get("base"), slug, cwd)
    moved = re.fullmatch(r"repos/([^/]+/[^/]+)/pulls/\d+", endpoint)
    if moved and method == "PATCH":
        slug = None if "{" in moved.group(1) else moved.group(1)
        return base_verdict(fields.get("base"), slug, cwd, moving=True)
    return None


COMMIT_VALUED = {"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message",
                 "-t", "--template", "--author", "--date", "--fixup", "--squash", "--cleanup",
                 "--pathspec-from-file", "--trailer"}
PUSH_VALUED = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def skips_hooks(sub: str, rest: list[str]) -> bool:
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--":
            break
        if arg == "--no-verify":
            return True
        if sub == "commit":
            if arg in COMMIT_VALUED:
                i += 1  # its value is a message or a path, not an option
            elif re.fullmatch(r"-[A-Za-z]+", arg):  # -anm 'message': letters up to one that takes a value
                cut = next((k for k, c in enumerate(arg[1:]) if c in "mFCct"), None)
                if "n" in (arg[1:] if cut is None else arg[1:1 + cut]):
                    return True
                if cut is not None and cut == len(arg) - 2:
                    i += 1
        i += 1
    return False


def sets_hooks_path(rest: list[str]) -> bool:
    """`git config` writing core.hooksPath (reading it is fine)."""
    plain = [a for a in rest if not a.startswith("-")]
    verb = plain[0] if plain and plain[0] in ("set", "unset", "get") else None
    names = plain[1:] if verb else plain
    if not names or names[0].lower() != "core.hookspath" or verb == "get":
        return False
    return verb is not None or len(names) > 1 or any(a.startswith("--unset") for a in rest)


def push_rule(rest: list[str], cwd: str) -> Verdict | None:
    opts, plain = options(rest, PUSH_VALUED)
    if opts.keys() & {"--tags", "--follow-tags", "--mirror"}:
        return "deny", TAG + IN_RUN
    specs = plain[1:]
    targets: list[str] = []
    for spec in specs:
        if spec == "tag":
            return "deny", TAG + IN_RUN
        src, colon, dst = spec.lstrip("+").partition(":")
        name = dst if colon else src
        if name.startswith("refs/tags/"):
            return "deny", TAG + IN_RUN
        if (not name.startswith("refs/") and name not in ("HEAD", "@")
                and run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{name}"], cwd)
                and not run(["git", "rev-parse", "-q", "--verify", f"refs/heads/{name}"], cwd)):
            return "deny", TAG + IN_RUN
        targets.append(name.removeprefix("refs/heads/"))
    everything = bool(opts.keys() & {"--all", "--branches"})
    if not specs and not everything:
        targets = ["HEAD"]
    branches = [current_branch(cwd) if t in ("HEAD", "@") else t for t in targets]
    hit = next((b for b in branches if is_default(b, cwd)), None)
    if hit or everything:
        return "deny", (
            f"jigs guard: this pushes to {'every branch, the default branch included' if not hit else repr(hit)}"
            f"{', the default branch' if hit else ''}. A queue run reaches the default branch through a"
            " pull request, never by a push." + IN_RUN
        )
    return None


def git_rule(args: list[str], cwd: str) -> Verdict | None:
    hooks = False
    i = 0
    while i < len(args) and args[i].startswith("-"):  # git's own options, before the subcommand
        arg = args[i]
        if arg == "-C" and i + 1 < len(args):
            cwd = resolve(cwd, args[i + 1])
            i += 1
        elif arg == "-c" and i + 1 < len(args):
            hooks = hooks or args[i + 1].lower().startswith("core.hookspath")
            i += 1
        elif arg.lower().startswith("--config-env=core.hookspath"):
            hooks = True
        elif arg in ("--git-dir", "--work-tree", "--namespace", "--config-env"):
            i += 1
        i += 1
    if i >= len(args):
        return None
    sub, rest = args[i], args[i + 1:]
    watched = hooks or sub in ("commit", "push", "config", "merge", "pull", "am", "cherry-pick", "rebase", "revert")
    if not watched or not in_run(cwd):
        return None
    if hooks or skips_hooks(sub, rest) or (sub == "config" and sets_hooks_path(rest)):
        return "deny", HOOKS + IN_RUN
    if sub == "commit":
        seeded = run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd)
        branch = current_branch(cwd)
        if seeded and is_default(branch, cwd):
            return "deny", (
                f"jigs guard: '{branch}' is the default branch. A queue run commits on a worker's"
                " branch in its own worktree under .worktrees/, and reaches the default branch"
                " through a pull request." + IN_RUN
            )
    if sub == "push":
        return push_rule(rest, cwd)
    return None


def check(command: str, cwd: str, depth: int = 0) -> Verdict | None:
    """The first rule a command line breaks, or None."""
    for seg in segments(command):
        while seg and (re.match(r"[A-Za-z_]\w*=", seg[0]) or seg[0] in WRAPPERS):
            seg = seg[1:]
        if not seg:
            continue
        prog = os.path.basename(seg[0])
        verdict = None
        if (prog == PROBE or prog.startswith("python")) and PROBE in (os.path.basename(w) for w in seg[:4]):
            return "deny", PRESENT.format(path=Path(__file__).resolve())
        if prog in ("cd", "pushd") and len(seg) > 1:
            cwd = resolve(cwd, seg[1])
        elif prog in SHELLS and "-c" in seg[1:-1] and depth < 3:
            verdict = check(seg[seg.index("-c", 1) + 1], cwd, depth + 1)
        elif prog == "git":
            verdict = git_rule(seg[1:], cwd)
        elif prog == "gh":
            verdict = gh_rule(seg[1:], cwd)
        if verdict:
            return verdict
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
        if os.environ.get("JIGS_GUARD", "").lower() in ("off", "0", "false", "no"):
            return 0
        command = (event.get("tool_input") or {}).get("command") or ""
        if event.get("tool_name") != "Bash" or not re.search(r"\b(git|gh)\b|" + re.escape(PROBE), command):
            return 0
        verdict = check(command, event.get("cwd") or os.getcwd())
    except Exception:  # noqa: BLE001 - a guard that cannot decide lets the call through
        return 0
    if verdict:
        decision, reason = verdict
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
