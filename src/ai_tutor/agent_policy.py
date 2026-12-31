"""Render + install the OpenCode agent file that gives the voice call its READ-ONLY permissions.

The agent is generated from `agents/ai-tutor-voice.md.template`:

* no context project (default)  -> no `read` allow rule at all; shell allows only `date`;
* AI_TUTOR_CONTEXT_DIR=<dir>    -> `read` of that folder (relative + absolute form) and a tiny exact allowlist
  of read-only shell commands for it (`git ... status|log|diff|show|ls-files|grep`, `ls -lt ...` of the folder
  and of its first-level sub-folders). The deny rules after the allows (env files, tokens, `..`, `>`, `$(`, shell
  metacharacters, git options that execute or write ...) come from the template (static ones) and from
  `shell_deny_rules()` (the ones tied to the context folder). They always apply: the last matching rule wins.

CLI (run with the project venv):
    python -m ai_tutor.agent_policy install     # render + write to the OpenCode agents folder
    python -m ai_tutor.agent_policy render      # print the rendered file
    python -m ai_tutor.agent_policy status      # is the installed copy up to date?
    python -m ai_tutor.agent_policy git-env     # KEY=VALUE lines to put in the OpenCode service environment
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from . import config

# Characters allowed in the context path: the shell allowlist matches command TEXT, so spaces/quotes would
# make quoting ambiguous. Refuse instead of guessing.
_SAFE_PATH = re.compile(r"/[A-Za-z0-9_./+@:=,-]*")
_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+@:=,-]*")


class PolicyError(ValueError):
    pass


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rule(action: str, resource: str, effect: str = "allow") -> str:
    return f"  - action: {action}\n    resource: {_q(resource)}\n    effect: {effect}"


def check_context_dir(ctx: Path) -> Path:
    try:
        ctx = config.parse_path("AI_TUTOR_CONTEXT_DIR", str(ctx), is_dir=True, must_exist=True, resolve=True)
    except config.ConfigError as e:
        raise PolicyError(str(e)) from None
    if ctx == Path(ctx.anchor) or len(ctx.parts) < 3:
        raise PolicyError(f"refusing a context dir this close to the filesystem root: {ctx}")
    if not _SAFE_PATH.fullmatch(ctx.as_posix()):
        raise PolicyError(
            f"context dir path has characters the shell allowlist cannot match safely (spaces, quotes ...): {ctx}. "
            "Use a path made of letters, digits and _ . / + @ : = , - only (a symlink with a plain name works).")
    return ctx


def context_subdirs(ctx: Path) -> list[str]:
    """First-level, non-hidden, non-symlink sub-folders with plain names (listed explicitly in the policy)."""
    out = []
    for p in sorted(ctx.iterdir()):
        if p.name.startswith(".") or p.is_symlink() or not p.is_dir():
            continue
        if _SAFE_NAME.fullmatch(p.name):
            out.append(p.name)
    return out


def read_rules(ctx: Path | None, workdir: Path | None) -> str:
    if ctx is None:
        return ""
    rules = []
    if workdir is not None:
        try:
            rel = ctx.relative_to(workdir).as_posix()
        except ValueError:
            rel = ""
        if rel and rel != ".":
            rules.append(_rule("read", f"{rel}/*"))
    rules.append(_rule("read", f"{ctx.as_posix()}/*"))
    return "\n".join(rules)


GIT_SUBCOMMANDS = ("status", "log", "diff", "show", "ls-files", "grep")

# Config forced on the command line of EVERY allowed git command (`-c` has "command" scope: it beats the repo's own
# .git/config, which could otherwise name a program to run: core.fsmonitor, core.pager, core.hooksPath ...). Because
# the allow rule is an anchored literal prefix, the model cannot drop these, and a `-c` after the sub-command is denied.
GIT_FORCED_CONFIG = (("core.fsmonitor", "false"), ("core.pager", "cat"), ("core.hooksPath", "/dev/null"))


def git_prefix(d: str) -> str:
    """The literal start of every allowed git command (also what the prompt tells the model to type)."""
    forced = " ".join(f"-c {k}={v}" for k, v in GIT_FORCED_CONFIG)
    return f"git --no-optional-locks {forced} -C {d}"


# `?` is exactly one char in the permission wildcard (and may be a space), so "-?O*" .. "-?????????O*" cover the
# short-option clusters `-nO<cmd>`, `-inO<cmd>` ... that git grep accepts. Longer clusters are NOT covered (residual risk
# in docs/security.md); a flag cluster followed by a space and a capital O (`-n Order`) is a false positive.
_GREP_CLUSTER_DEPTH = 10


def shell_rules(ctx: Path | None) -> str:
    if ctx is None:
        return ""
    d = ctx.as_posix()
    rules = []
    for sub in GIT_SUBCOMMANDS:
        rules.append(_rule("shell", f"{git_prefix(d)} {sub} *"))
    ls = "ls -lt --time-style=long-iso"
    rules.append(_rule("shell", f"{ls} {d}"))
    for name in context_subdirs(ctx):
        rules.append(_rule("shell", f"{ls} {d}/{name}"))
    return "\n".join(rules)


def shell_deny_rules(ctx: Path | None) -> str:
    """Deny rules for the allowed git commands, emitted AFTER all allows (last match wins). Patterns are scoped to the
    literal prefix (`<git_prefix> <sub>`), so they cannot match the context path or the forced `-c` options in the prefix.
    The path/option tokens are space-delimited on purpose: `-n 20` or `--no-optional-locks` stay allowed."""
    if ctx is None:
        return ""
    d = ctx.as_posix()
    rules = []
    for sub in GIT_SUBCOMMANDS:
        p = f"{git_prefix(d)} {sub}"
        for tail in (
            " /*", "=/*",          # absolute path argument / `--opt=/abs`: `git diff /dev/null /etc/x` is an implicit --no-index read
            " ~*", "=~*",          # `~` is expanded by the shell before git sees it
            " $*", "=$*", '"$*',   # variable expansion hides a path from the `..` and ` /` checks
            " -c*",                # config on the command line (`git -c` is global-only, but `-c` here is never needed)
            " -C /*", " -C ~*", " -C .*", " -C $*",   # a second -C path (the sub-command's own -C takes a number)
        ):
            rules.append(_rule("shell", f"{p}*{tail}", "deny"))
        if sub == "grep":
            for k in range(1, _GREP_CLUSTER_DEPTH + 1):
                rules.append(_rule("shell", f"{p}* -{'?' * (k - 1)}O*", "deny"))   # -Ocmd, -nOcmd, -inOcmd ...
            for tail in (" -f*", " --file=*", " --file *"):    # patterns from a file: reads any file as an oracle
                rules.append(_rule("shell", f"{p}*{tail}", "deny"))
    return "\n".join(rules)


# --------------------------------------------------------------------------- git environment hardening
# Environment of the `opencode run` child. It reaches the agent's shell tool only when OpenCode runs the tool inside that
# child (`AI_TUTOR_OPENCODE_STANDALONE=1`); with the shared background service the tool runs in the SERVICE process, so
# the same variables must be set there (`git-env` prints them) and `git_prefix()` carries the essential ones anyway.
GIT_ENV_SET = {
    "GIT_CONFIG_NOSYSTEM": "1",          # ignore /etc/gitconfig
    "GIT_CONFIG_GLOBAL": os.devnull,     # ignore ~/.gitconfig and ~/.config/git/config (git >= 2.32)
    "GIT_PAGER": "cat", "PAGER": "cat", "MANPAGER": "cat",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}
# Variables that redirect git to other repos/config/programs: never inherited from the server's environment.
GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_NAMESPACE", "GIT_EXEC_PATH", "GIT_EXTERNAL_DIFF", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
                "GIT_ASKPASS", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PROXY_COMMAND")
# GIT_CONFIG_COUNT/KEY_n/VALUE_n (git >= 2.31): command-scope config, overrides the repo's local config.
# NOT possible by environment: `diff.external=` (an empty value makes `git diff` fail with "cannot run") and
# `diff.<driver>.textconv` (driver names are repo-specific); see docs/security.md.
GIT_ENV_CONFIG = GIT_FORCED_CONFIG


def git_env_pairs() -> dict[str, str]:
    env = dict(GIT_ENV_SET)
    env["GIT_CONFIG_COUNT"] = str(len(GIT_ENV_CONFIG))
    for i, (k, v) in enumerate(GIT_ENV_CONFIG):
        env[f"GIT_CONFIG_KEY_{i}"] = k
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    return env


def hardened_env(base: dict | None = None) -> dict:
    """Copy of `base` (default os.environ) with the git hardening applied."""
    env = dict(os.environ if base is None else base)
    for k in list(env):
        if k in GIT_ENV_DROP or re.fullmatch(r"GIT_CONFIG_(KEY|VALUE)_\d+", k):
            del env[k]
    for secret in ("AI_TUTOR_ANTHROPIC_API_KEY", "AI_TUTOR_DATABASE_URL"):
        env.pop(secret, None)                        # config takes them out of os.environ already; never pass them on
    env.update(git_env_pairs())
    return env


def git_version() -> tuple[int, ...] | None:
    try:
        out = subprocess.run(["git", "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
    return tuple(int(x or 0) for x in m.groups()) if m else None


def git_env_supported() -> bool:
    """GIT_CONFIG_COUNT needs git >= 2.31, GIT_CONFIG_GLOBAL >= 2.32."""
    v = git_version()
    return v is not None and v[:2] >= (2, 32)


# Keys in a repo's own .git/config that make git run a program. Only a hostile/odd config can use them (the agent cannot
# write .git/config, `git clone` never copies it); the ones in GIT_ENV_CONFIG are overridden, the rest are reported.
_RISKY_KEY = re.compile(
    r"core\.(pager|fsmonitor|hookspath|sshcommand|editor|askpass|gitproxy)|diff\.external|diff\..+\.(textconv|command)|"
    r"filter\..+\.(smudge|clean|process)|alias\..+|pager\..+|include\.path|includeif\..+\.path|"
    r"credential\..*helper|merge\..+\.driver|gpg\..*program", re.I)
_OVERRIDDEN = {k.lower() for k, _ in GIT_ENV_CONFIG}


def repo_config_warnings(ctx: Path | None) -> list[str]:
    """Names (never values) of config keys in <ctx>/.git/config that can run a program and that the hardening does NOT
    override (textconv / diff.external / filter / alias ...). Empty list = nothing to report."""
    if ctx is None:
        return []
    cfg = ctx / ".git" / "config"
    if not cfg.is_file():
        return []
    try:
        out = subprocess.run(["git", "config", "--file", str(cfg), "--name-only", "--list"], capture_output=True,
                             text=True, timeout=10, env=hardened_env()).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    keys = sorted({k for k in out.splitlines() if _RISKY_KEY.fullmatch(k) and k.lower() not in _OVERRIDDEN})
    return keys


def workdir_for(ctx: Path | None, state_dir: Path | None = None) -> Path:
    """Directory `opencode run` is started in: the PARENT of the context dir (so relative read paths like
    `<name>/*` work), otherwise an empty private folder under the state dir."""
    if ctx is not None:
        return ctx.parent
    return (state_dir or config.STATE_DIR) / "workdir"


def render(context_dir: Path | None = None, agent_name: str | None = None, model: str | None = None,
           template: Path | None = None, tutor_name: str | None = None, learner_name: str | None = None,
           learner_language: str | None = None) -> str:
    text = (template or config.AGENT_TEMPLATE).read_text(encoding="utf-8")
    ctx = check_context_dir(context_dir) if context_dir else None
    wd = workdir_for(ctx)
    repl = {
        "@@AGENT_NAME@@": agent_name or config.AGENT_NAME,
        "@@MODEL@@": model or config.MODEL_SONNET,
        "@@TUTOR_NAME@@": tutor_name or config.TUTOR_NAME,
        "@@LEARNER_NAME@@": learner_name or config.LEARNER_NAME,
        "@@LEARNER_LANGUAGE@@": learner_language or config.LEARNER_LANGUAGE,
    }
    for k, v in repl.items():
        text = text.replace(k, v)
    for marker, block in (("# @@READ_ALLOW@@\n", read_rules(ctx, wd)), ("# @@SHELL_ALLOW@@\n", shell_rules(ctx)),
                          ("# @@SHELL_DENY@@\n", shell_deny_rules(ctx))):
        if marker not in text:
            raise PolicyError(f"template is missing the {marker.strip()} marker")
        text = text.replace(marker, (block + "\n") if block else "")
    if "@@" in text:
        raise PolicyError("template still contains an unreplaced @@placeholder@@")
    return text


def installed_path(agent_name: str | None = None) -> Path:
    return config.AGENT_DIR / f"{agent_name or config.AGENT_NAME}.md"


def install(context_dir: Path | None = None, **kw) -> Path:
    dst = installed_path(kw.get("agent_name"))
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(render(context_dir, **kw), encoding="utf-8")
    return dst


def status(context_dir: Path | None = None) -> tuple[bool, str]:
    dst = installed_path()
    if not dst.is_file():
        return False, f"not installed: {dst}"
    if dst.read_text(encoding="utf-8") != render(context_dir):
        return False, f"installed copy differs from the template/configuration: {dst} (run: python -m ai_tutor.agent_policy install)"
    return True, f"up to date: {dst}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("install", "render", "status", "git-env"))
    ap.add_argument("--context-dir", default=None, help="override AI_TUTOR_CONTEXT_DIR")
    ap.add_argument("--no-context", action="store_true", help="ignore AI_TUTOR_CONTEXT_DIR (no context project)")
    args = ap.parse_args(argv)
    try:
        # a bad AI_TUTOR_CONTEXT_DIR must stop us (installing "no context project" instead would silently change the
        # permission rules); it is only irrelevant when --context-dir / --no-context replace it
        overridden = args.no_context or bool(args.context_dir)
        config.ensure_valid(("AI_TUTOR_CONTEXT_DIR",) if overridden else ())
        if args.no_context:
            ctx = None
        elif args.context_dir:
            ctx = config.parse_path("--context-dir", args.context_dir, is_dir=True, must_exist=True, resolve=True)
        else:
            ctx = config.CONTEXT_DIR
        if args.cmd == "render":
            sys.stdout.write(render(ctx))
        elif args.cmd == "git-env":
            for k, v in git_env_pairs().items():
                print(f"{k}={v}")
        elif args.cmd == "install":
            dst = install(ctx)
            print(f"installed {dst} ({'context project: ' + str(ctx) if ctx else 'no context project'})")
        else:
            ok, msg = status(ctx)
            print(msg)
            return 0 if ok else 1
    except (PolicyError, config.ConfigError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
