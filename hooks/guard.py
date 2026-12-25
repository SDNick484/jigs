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
  - the same things through `gh api`: a merge, a write to the default branch, a tag, a release

What it is not: a sandbox. It reads the command as text: quotes, comments, line ends, loops,
subshells and `$(...)`, `cd DIR`, `git -C DIR`, `bash -c '...'`, and wrappers such as `timeout`. It
misses what is not in the text (a name held in a variable, a command built by `xargs`, a git alias,
a script that calls git itself). It stops the honest mistake, which is the one that has happened. A force
push is not refused: restacking needs one on the run's own branches, and whose branch it is
cannot be read from the command. When the guard itself fails, the call is allowed: a broken
guard must not stop work.

The owner turns it off with JIGS_GUARD=off in the environment Claude Code starts in.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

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
# Programs that run the command after them -> their options that take a value.
WRAPPERS: dict[str, set[str]] = {
    "builtin": set(), "command": set(), "nohup": set(), "setsid": set(), "unbuffer": set(),
    "exec": {"-a"},
    "env": {"-u", "--unset", "-C", "--chdir"},
    "time": {"-f", "--format", "-o", "--output"},
    "timeout": {"-k", "--kill-after", "-s", "--signal"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "--class", "-n", "--classdata"},
    "stdbuf": {"-i", "--input", "-o", "--output", "-e", "--error"},
    "caffeinate": {"-t", "-w"},
    "doas": {"-u", "-C"},
    "sudo": {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-C", "--close-from",
             "-D", "--chdir", "-R", "--chroot", "-T", "--command-timeout", "-U", "--other-user"},
}
# Shell words that stand before a command.
RESERVED = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "}", "fi", "done", "coproc"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}


def run(args: list[str], cwd: str, timeout: float = 5) -> str | None:
    """The command's output, or None when it failed, timed out or could not start."""
    try:
        done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def nearest(cwd: str) -> str:
    """`cwd`, or the closest folder above it that exists: a worktree this command line has yet to
    make is in the checkout it will be made in."""
    path = Path(cwd)
    while not path.is_dir() and path != path.parent:
        path = path.parent
    return str(path)


def in_run(cwd: str) -> bool:
    cwd = nearest(cwd)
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


class Command:
    """One simple command: its words with the quotes taken off, and the here-documents it reads."""

    def __init__(self, words: list[str] | None = None) -> None:
        self.words: list[str] = words or []
        self.heredocs: list[str] = []


OPEN_SUB, CLOSE_SUB = "(", ")"  # a subshell or a substitution starts, and ends


class Shell:
    """Reads a command line the way a shell splits it. `events` is every simple command in order,
    with the ones inside `( )`, `$( )` and backquotes between OPEN_SUB and CLOSE_SUB. It expands
    nothing: "$x" and "$(...)" stay in the word as written. ValueError when a quote stays open."""

    def __init__(self, text: str) -> None:
        self.text, self.pos = text, 0
        self.events: list[Command | str] = []
        self.pending: list[tuple[Command, str, bool]] = []  # here-documents whose text is still to come

    def at(self, what: str) -> bool:
        return self.text.startswith(what, self.pos)

    def upto(self, what: str) -> str:
        """The text before the next `what`, which is passed over."""
        end = self.text.find(what, self.pos)
        if end < 0:
            raise ValueError(f"no closing {what}")
        got, self.pos = self.text[self.pos:end], end + len(what)
        return got

    def read(self, nested: bool = False) -> list[Command | str]:
        """Up to the end of the text, or to the `)` that closes the substitution it was called for."""
        now, depth = Command(), 0

        def finish() -> None:
            nonlocal now
            if now.words or now.heredocs:
                self.events.append(now)
            now = Command()

        while self.pos < len(self.text):
            c = self.text[self.pos]
            if self.at("\\\n"):
                self.pos += 2
            elif c == "\n":
                finish()
                self.pos += 1
                self.bodies()
            elif c.isspace():
                self.pos += 1
            elif c == "#":  # a word that starts with it is a comment
                end = self.text.find("\n", self.pos)
                self.pos = len(self.text) if end < 0 else end
            elif c in "<>" and not self.at("<(") and not self.at(">(") or self.at("&>"):
                self.redirect(now)
            elif c in ";&|":
                finish()
                self.pos += 1
            elif c == "(":
                finish()
                self.events.append(OPEN_SUB)
                depth += 1
                self.pos += 1
            elif c == ")":
                finish()
                self.pos += 1
                if depth:
                    self.events.append(CLOSE_SUB)
                    depth -= 1
                elif nested:
                    return self.events
            else:
                word = self.word()
                # `2>file`: the number belongs to the redirection.
                if not (word.isdigit() and self.pos < len(self.text) and self.text[self.pos] in "<>"):
                    now.words.append(word)
        if nested:
            raise ValueError("no closing )")
        finish()
        return self.events

    def redirect(self, now: Command) -> None:
        op = next(o for o in ("<<<", "<<-", "<<", "<>", "<&", "<", "&>>", "&>", ">>", ">&", ">|", ">") if self.at(o))
        self.pos += len(op)
        while self.pos < len(self.text) and self.text[self.pos] in " \t":
            self.pos += 1
        target = self.word()
        if op in ("<<", "<<-"):
            self.pending.append((now, target, op == "<<-"))
        elif op == "<<<":
            now.heredocs.append(target)

    def bodies(self) -> None:
        """The here-documents announced on the line that just ended."""
        pending, self.pending = self.pending, []
        for command, delimiter, tabs in pending:
            lines = []
            while self.pos < len(self.text):
                end = self.text.find("\n", self.pos)
                line = self.text[self.pos:] if end < 0 else self.text[self.pos:end]
                self.pos = len(self.text) if end < 0 else end + 1
                if (line.lstrip("\t") if tabs else line) == delimiter:
                    break
                lines.append(line)
            command.heredocs.append("\n".join(lines))

    def word(self) -> str:
        out: list[str] = []
        while self.pos < len(self.text):
            c = self.text[self.pos]
            if c == "\\":
                if not self.at("\\\n"):
                    out.append(self.text[self.pos + 1:self.pos + 2])
                self.pos += 2
            elif c == "'":
                self.pos += 1
                out.append(self.upto("'"))
            elif self.at("$'"):
                self.pos += 2
                out.append(self.escaped("'"))
            elif c == '"' or self.at('$"'):
                self.pos += 1 if c == '"' else 2
                out.append(self.double())
            elif c in "$`" or self.at("<(") or self.at(">("):
                out.append(self.expansion())
            elif c.isspace() or c in ";&|()<>":
                break
            else:
                out.append(c)
                self.pos += 1
        return "".join(out)

    def escaped(self, quote: str) -> str:
        """The text up to an unescaped `quote`, with a backslash taken off what it stands before."""
        out: list[str] = []
        while self.pos < len(self.text):
            c = self.text[self.pos]
            self.pos += 1
            if c == quote:
                return "".join(out)
            if c == "\\":
                c = self.text[self.pos:self.pos + 1]
                self.pos += 1
            out.append(c)
        raise ValueError(f"no closing {quote}")

    def double(self) -> str:
        out: list[str] = []
        while self.pos < len(self.text):
            c = self.text[self.pos]
            if c == '"':
                self.pos += 1
                return "".join(out)
            if c == "\\" and self.text[self.pos + 1:self.pos + 2] in ("$", "`", '"', "\\", "\n"):
                out.append(self.text[self.pos + 1].replace("\n", ""))
                self.pos += 2
            elif c in "$`":
                out.append(self.expansion())
            else:
                out.append(c)
                self.pos += 1
        raise ValueError("no closing quote")

    def arithmetic(self) -> bool:
        """Pass over a `$(( ))`. False, and nothing passed over, when it is a `$( )` that starts
        with a subshell: its last two brackets do not touch."""
        depth = 2
        for i in range(self.pos + 3, len(self.text)):
            depth += {"(": 1, ")": -1}.get(self.text[i], 0)
            if depth == 0:
                if self.text[i - 1] != ")":
                    return False
                self.pos = i + 1
                return True
        return False

    def expansion(self) -> str:
        """What starts at a `$`, a backquote, `<(` or `>(`, as written. Commands in it are read too."""
        start = self.pos
        if self.at("`"):
            self.pos += 1
            inner = Shell(self.escaped("`"))
            self.events += [OPEN_SUB, *inner.read(), CLOSE_SUB]
        elif self.at("$((") and self.arithmetic():
            pass
        elif self.at("$(") or self.at("<(") or self.at(">("):
            self.pos += 2
            self.events.append(OPEN_SUB)
            self.read(nested=True)
            self.events.append(CLOSE_SUB)
        elif self.at("${"):
            self.upto("}")
        else:
            self.pos += 1
        return self.text[start:self.pos]


def read_commands(text: str) -> list[Command | str]:
    try:
        return Shell(text).read()
    except (ValueError, RecursionError):  # not a whole command line: each line for itself, by its words
        lines = (line.strip() for line in text.split("\n"))
        return [Command(line.split()) for line in lines if line and not line.startswith("#")]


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


def is_option(arg: str, *names: str) -> bool:
    """`arg` is one of these long options, or a start of one that is long enough to mean it: git
    accepts `--no-verif`."""
    return any(arg == name or (len(arg) >= max(5, len(name) - 3) and name.startswith(arg)) for name in names)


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


ON_DEFAULT = (
    "jigs guard: this {what} '{branch}', the default branch. A queue run reaches the default branch"
    " through a pull request, never by a direct write."
)
API_REPO = r"(?:repos/([^/]+/[^/]+)|repositories/\d+)"
# GraphQL mutations that do what the rules refuse, and which refusal each one gets.
MUTATIONS = (
    (re.compile(r"\b(mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest|mergeBranch)\b"), MERGE),
    (re.compile(r"\bcreatePullRequest\b"), OPEN),
    (re.compile(r"\b(createRelease|updateRelease)\b|refs/tags/"), TAG),
)


def gh_words(args: list[str]) -> tuple[str, str, list[str]]:
    """(group, verb, the rest). -R/--repo may stand before either, and `new` is `create`."""
    lead: list[str] = []
    before: list[str] = []
    i = 0
    while i < len(args) and len(lead) < 2:
        if args[i] in ("-R", "--repo"):
            before += args[i:i + 2]
            i += 1
        elif args[i].startswith("-"):
            before.append(args[i])
        else:
            lead.append(args[i])
            if lead == ["api"]:
                return "api", "", before + args[i + 1:]
        i += 1
    group, verb = (lead + ["", ""])[:2]
    return group, "create" if verb == "new" else verb, before + args[i:]


def gh_rule(args: list[str], cwd: str) -> Verdict | None:
    group, verb, args = gh_words(args)
    if (group, verb) == ("pr", "create"):
        if in_run(cwd):
            return "deny", OPEN + IN_RUN
        opts, _ = options(args, {"-B", "--base", "-R", "--repo", "-H", "--head", "-t", "--title",
                                 "-b", "--body", "-F", "--body-file", "-a", "--assignee", "-l",
                                 "--label", "-m", "--milestone", "-r", "--reviewer", "-T", "--template"})
        return base_verdict(first(opts, "--base", "-B"), first(opts, "--repo", "-R"), cwd)
    if (group, verb) == ("pr", "edit"):
        opts, _ = options(args, PR_EDIT_VALUED)
        return base_verdict(first(opts, "--base", "-B"), first(opts, "--repo", "-R"), cwd, moving=True)
    if (group, verb) == ("pr", "merge"):
        return ("deny", MERGE + IN_RUN) if in_run(cwd) else None
    if group == "release" and (verb == "create" or verb == "edit" and "--draft=false" in args):
        return ("deny", TAG + IN_RUN) if in_run(cwd) else None
    return api_rule(args, cwd) if group == "api" else None


def api_rule(args: list[str], cwd: str) -> Verdict | None:
    opts, rest = options(args, GH_API_VALUED)
    if not rest:
        return None
    endpoint = re.sub(r"^https?://[^/]+/(api/v3/)?", "", rest[0]).split("?")[0].strip("/")
    fields = dict(f.split("=", 1) for name in ("-f", "-F", "--field", "--raw-field")
                  for f in opts.get(name, []) if "=" in f)
    method = (first(opts, "--method", "-X") or ("POST" if fields or "--input" in opts else "GET")).upper()
    if method == "GET":
        return None
    if endpoint in ("graphql", "api/graphql"):
        said = next((reason for pattern, reason in MUTATIONS if pattern.search(fields.get("query", ""))), None)
        return ("deny", said + IN_RUN) if said and in_run(cwd) else None
    found = re.fullmatch(API_REPO + r"/(.+)", endpoint)
    if not found:
        return None
    slug, path = found.groups()
    slug = None if slug and re.search(r"[{$`]", slug) else slug
    if path == "pulls" and method == "POST":
        return ("deny", OPEN + IN_RUN) if in_run(cwd) else base_verdict(fields.get("base"), slug, cwd)
    if re.fullmatch(r"pulls/[^/]+", path) and method == "PATCH":
        return base_verdict(fields.get("base"), slug, cwd, moving=True)
    reason = api_write(method, path, fields, slug, cwd)
    return ("deny", reason + IN_RUN) if reason and in_run(cwd) else None


def api_write(method: str, path: str, fields: dict[str, str], slug: str | None, cwd: str) -> str | None:
    """Why a queue run does not make this call, for the calls that do through the API what the
    rules refuse from git and gh. None for every other call."""
    def is_the_default(branch: str) -> bool:
        default = default_branch(cwd, slug)
        return branch == default if default else branch in ("main", "master")

    if re.fullmatch(r"pulls/[^/]+/merge", path):
        return MERGE
    if re.match(r"releases(/|$)", path) and not re.search(r"/reactions(/|$)|/generate-notes$", path) or path == "git/tags":
        return TAG
    branch = None
    if path == "merges":
        if not fields.get("base") or is_the_default(fields["base"]):
            return MERGE
    elif path == "merge-upstream":
        branch = fields.get("branch")
    elif path.startswith("contents/"):
        branch = fields.get("branch") or default_branch(cwd, slug) or "main"
    elif path == "git/refs" or path.startswith("git/refs/"):
        ref = (fields.get("ref", "") if path == "git/refs" else path.removeprefix("git/")).removeprefix("refs/")
        if ref.startswith("tags/"):
            return TAG
        branch = ref.removeprefix("heads/")
    elif renamed := re.fullmatch(r"branches/(.+)/rename", path):
        branch = renamed.group(1)
    if branch and is_the_default(branch):
        return ON_DEFAULT.format(what="writes to", branch=branch)
    return None


COMMIT_VALUED = {"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message",
                 "-t", "--template", "--author", "--date", "--fixup", "--squash", "--cleanup",
                 "--pathspec-from-file", "--trailer"}
PUSH_VALUED = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


# Letters of a short option that take the rest of the word as their value, or else the next word;
# and letters that take only the rest of the word (-uno, -p1).
SHORT_VALUED = {"commit": ("mFCct", "uS"), "am": ("", "CpS")}


def skips_hooks(sub: str, rest: list[str]) -> bool:
    valued, attached = SHORT_VALUED.get(sub, ("", ""))
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--":
            break
        if is_option(arg, "--no-verify"):
            return True
        if sub == "commit" and arg in COMMIT_VALUED:
            i += 1  # its value is a message or a path, not an option
        elif sub in SHORT_VALUED and re.match(r"-[A-Za-z0-9]", arg):  # -anm 'message'
            letters = arg[1:]
            cut = next((k for k, c in enumerate(letters) if c in valued + attached), None)
            if "n" in (letters if cut is None else letters[:cut]):
                return True
            if cut is not None and letters[cut] in valued and cut == len(letters) - 1:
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


# A refspec written as the branch that is checked out, whatever it is.
CURRENT = re.compile(r"--show-current|--abbrev-ref|symbolic-ref")


def push_rule(rest: list[str], cwd: str) -> Verdict | None:
    opts, plain = options(rest, PUSH_VALUED)
    if any(is_option(o, "--tags", "--follow-tags", "--mirror") for o in opts):
        return "deny", TAG + IN_RUN
    specs = plain[1:]
    targets: list[str] = []
    everything = any(is_option(o, "--all", "--branches") for o in opts)
    for spec in specs:
        if spec == "tag":
            return "deny", TAG + IN_RUN
        spec = spec.lstrip("+")
        if spec.startswith("^"):  # leaves refs out
            continue
        src, colon, dst = spec.partition(":")
        if CURRENT.search(spec):
            targets.append("HEAD")
            continue
        name = dst or src
        if not name:  # ":" pushes every branch both sides have
            everything = True
            continue
        short = name.removeprefix("refs/")
        if short.startswith("tags/"):
            return "deny", TAG + IN_RUN
        if "*" in short and not short.startswith("heads/"):
            everything = True
            continue
        if (name == short and not short.startswith("heads/") and name not in ("HEAD", "@")
                and run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{name}"], cwd)
                and not run(["git", "rev-parse", "-q", "--verify", f"refs/heads/{name}"], cwd)):
            return "deny", TAG + IN_RUN
        targets.append(short.removeprefix("heads/"))
    if not specs and not everything:
        targets = ["HEAD"]
    branches = [current_branch(cwd) if t in ("HEAD", "@") else t for t in targets]
    default = default_branch(cwd) if any(b and "*" in b for b in branches) else None
    branches = [(default or "main") if b and "*" in b and fnmatchcase(default or "main", b) else b for b in branches]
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


def program(words: list[str], cwd: str) -> tuple[list[str], str]:
    """(the command itself, the folder it runs in): without the shell words, assignments and
    wrappers before it. An empty list when nothing is left."""
    while words:
        name = os.path.basename(words[0])
        if words[0] in RESERVED or re.match(r"[A-Za-z_]\w*\+?=", words[0]):
            words = words[1:]
        elif words[0] == "function":
            words = words[2:]
        elif name in WRAPPERS:
            valued, i = WRAPPERS[name], 1
            while i < len(words) and words[i].startswith("-"):
                arg = words[i]
                i += 1
                if arg == "--":
                    break
                value = arg.split("=", 1)[1] if "=" in arg else None
                if arg in valued and i < len(words):
                    value = words[i]
                    i += 1
                if value and (arg.startswith("--chdir") or name == "env" and arg == "-C"):
                    cwd = resolve(cwd, value)
            if name == "timeout":
                i += 1  # how long
            words = words[i:]
        else:
            break
    return words, cwd


def shell_text(args: list[str], heredocs: list[str]) -> str | None:
    """The commands a shell is given: after -c (also in -lc, -euxc), or on its input."""
    has_c, i = False, 0
    while i < len(args) and args[i][:1] in ("-", "+") and len(args[i]) > 1:
        arg = args[i]
        if arg == "--":
            i += 1
            break
        if arg in ("--rcfile", "--init-file"):
            i += 1
        elif not arg.startswith("--"):
            has_c = has_c or (arg[0] == "-" and "c" in arg)
            i += len(re.findall("[oO]", arg))  # -o pipefail
        i += 1
    if has_c:
        return args[i] if i < len(args) else None
    return "\n".join(heredocs) if heredocs and i >= len(args) else None


class Place(NamedTuple):
    """Where the shell is, and where `cd -` and `popd` go back to."""

    cwd: str
    last: str | None = None
    stack: tuple[str, ...] = ()

    def move(self, prog: str, args: list[str]) -> Place:
        args = [a for a in args if a == "-" or not re.match(r"[-+]", a)]
        if prog == "popd":
            return Place(self.stack[-1], self.cwd, self.stack[:-1]) if self.stack else self
        if not args:
            if prog == "cd":
                return Place(os.path.expanduser("~"), self.cwd, self.stack)
            if not self.stack:
                return self
            return Place(self.stack[-1], self.cwd, (*self.stack[:-1], self.cwd))  # pushd swaps the two
        to = (self.last or self.cwd) if args[0] == "-" else resolve(self.cwd, args[0])
        return Place(to, self.cwd, (*self.stack, self.cwd) if prog == "pushd" else self.stack)


def check(command: str, cwd: str, depth: int = 0) -> Verdict | None:
    """The first rule a command line breaks, or None."""
    here = Place(cwd)
    outer: list[Place] = []
    for event in read_commands(command):
        if event == OPEN_SUB:
            outer.append(here)
            continue
        if event == CLOSE_SUB:
            here = outer.pop()
            continue
        assert isinstance(event, Command)
        seg, where = program(event.words, here.cwd)
        if not seg:
            continue
        prog = os.path.basename(seg[0])
        verdict = None
        if (prog == PROBE or prog.startswith("python")) and PROBE in (os.path.basename(w) for w in seg[:4]):
            return "deny", PRESENT.format(path=Path(__file__).resolve())
        if prog in ("cd", "pushd", "popd"):
            here = here.move(prog, seg[1:])
        elif prog in SHELLS or prog == "eval":
            text = " ".join(seg[1:]) if prog == "eval" else shell_text(seg[1:], event.heredocs)
            if text and depth < 5:
                verdict = check(text, where, depth + 1)
        elif prog == "git":
            verdict = git_rule(seg[1:], where)
        elif prog == "gh":
            verdict = gh_rule(seg[1:], where)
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
