#!/usr/bin/env python3
"""Tests for the READ-ONLY agent policy (ai_tutor.agent_policy + agents/ai-tutor-voice.md.template) and for the
OpenCode runner (ai_tutor.agent: argv, model allowlist, sessions, fallback, fail-closed).

The permission file is the technical read-only enforcement; these tests evaluate its rules with OpenCode V2
semantics ("the LAST matching rule wins", nothing matching = ask). They do not start OpenCode.

Run:  .venv/bin/python -m unittest tests/test_agent_policy.py -v
"""
from __future__ import annotations

import io
import json
import os
import pty
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import agent as agentmod  # noqa: E402
from ai_tutor import agent_policy as ap  # noqa: E402
from ai_tutor import config  # noqa: E402


def _parse_agent_file(path: Path) -> tuple[dict, list[dict]]:
    """Tiny parser for the frontmatter of agents/ai-tutor-voice.md (no PyYAML needed)."""
    text = path.read_text(encoding="utf-8")
    head = text.split("\n---\n", 1)[0].lstrip("-\n")
    meta, rules, cur = {}, [], None
    for line in head.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = line.strip()
        if m.startswith("- action:"):
            cur = {"action": m.split(":", 1)[1].strip().strip('"')}
            rules.append(cur)
        elif cur is not None and m.startswith(("resource:", "effect:")):
            k, v = m.split(":", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] == '"':       # YAML double-quoted scalar: undo \\ and \"
                v = re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r"}.get(m.group(1), m.group(1)), v[1:-1])
            cur[k] = v
        elif not line.startswith(" "):
            k, _, v = m.partition(":")
            meta[k] = v.strip()
    return meta, rules


def _wild(pattern: str, value: str, shell: bool = False) -> bool:
    import re as _re

    def conv(p: str) -> str:
        return "".join(".*" if c == "*" else "." if c == "?" else _re.escape(c) for c in p)

    if shell and pattern.endswith(" *"):          # "git status *" also matches plain "git status"
        rx = conv(pattern[:-2]) + "(?: .*)?"
    else:
        rx = conv(pattern)
    return _re.fullmatch(rx, value, _re.S) is not None


def effect_for(rules: list[dict], action: str, resource: str) -> str:
    """OpenCode V2 semantics: the LAST matching rule wins; nothing matching = ask."""
    out = "ask"
    for r in rules:
        if _wild(r["action"], action) and _wild(r["resource"], resource, shell=(action == "shell")):
            out = r["effect"]
    return out



class PolicyBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-pol-")).resolve()
        cls.ctx = cls.tmp / "notes"
        (cls.ctx / "prep").mkdir(parents=True)
        (cls.ctx / ".git").mkdir()
        (cls.ctx / "my dir").mkdir()                 # unsafe name: must not appear in the shell allowlist
        (cls.ctx / "linked").symlink_to(cls.tmp)     # symlink: must not appear either
        (cls.ctx / "README.md").write_text("hello\n")
        cls.off_text = ap.render(None)
        cls.on_text = ap.render(cls.ctx)
        cls.meta_off, cls.off = _parse_agent_file_text(cls.off_text)
        cls.meta_on, cls.on = _parse_agent_file_text(cls.on_text)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def rules_for(ctx: Path) -> list[dict]:
        return _parse_agent_file_text(ap.render(ctx))[1]


def _parse_agent_file_text(text: str):
    d = Path(tempfile.mkdtemp())
    try:
        f = d / "a.md"
        f.write_text(text, encoding="utf-8")
        return _parse_agent_file(f)
    finally:
        shutil.rmtree(d, ignore_errors=True)


class RenderTests(PolicyBase):
    def test_no_placeholders_left_and_frontmatter(self):
        for text, meta in ((self.off_text, self.meta_off), (self.on_text, self.meta_on)):
            self.assertNotIn("@@", text)
            self.assertEqual(meta["name"], config.AGENT_NAME)
            self.assertEqual(meta["model"], config.MODEL_SONNET)
            self.assertEqual(meta["mode"], "primary")

    def test_default_agent_name_is_not_the_name_of_any_pre_existing_agent(self):
        self.assertEqual(config.AGENT_NAME, "ai-tutor-voice")

    def test_context_dir_validation(self):
        with self.assertRaises(ap.PolicyError):
            ap.check_context_dir(self.tmp / "does-not-exist")
        spaced = self.tmp / "with space"
        spaced.mkdir()
        with self.assertRaises(ap.PolicyError):
            ap.check_context_dir(spaced)
        with self.assertRaises(ap.PolicyError):
            ap.check_context_dir(Path("/"))
        self.assertEqual(ap.check_context_dir(self.ctx), self.ctx)

    def test_subdirs_listed_only_when_plain_visible_real_directories(self):
        self.assertEqual(ap.context_subdirs(self.ctx), ["prep"])

    def test_install_and_status(self):
        old = config.AGENT_DIR
        config.AGENT_DIR = self.tmp / "agents-out"
        try:
            ok, msg = ap.status(self.ctx)
            self.assertFalse(ok)
            self.assertIn("not installed", msg)
            dst = ap.install(self.ctx)
            self.assertEqual(dst, config.AGENT_DIR / f"{config.AGENT_NAME}.md")
            self.assertEqual(ap.status(self.ctx)[0], True)
            self.assertFalse(ap.status(None)[0])      # configuration changed (context removed) -> stale
        finally:
            config.AGENT_DIR = old


class ReadOnlyPolicyOffTests(PolicyBase):
    """Default configuration: no context project."""

    def test_default_is_deny_everything(self):
        self.assertEqual(self.off[0], {"action": "*", "resource": "*", "effect": "deny"})
        for action in ("edit", "write", "patch", "webfetch", "websearch", "subagent", "skill", "question",
                       "glob", "grep", "execute", "external_directory", "mcp_anything", "generate_image"):
            self.assertEqual(effect_for(self.off, action, "anything"), "deny", action)

    def test_only_date_is_allowed_and_nothing_can_be_read(self):
        allowed = [r for r in self.off if r["effect"] == "allow"]
        self.assertEqual({r["action"] for r in allowed}, {"shell"})
        self.assertEqual({r["resource"] for r in allowed}, {"date", "date +*"})
        for res in ("README.md", "notes/README.md", str(self.ctx / "README.md"), "/etc/hostname", "x"):
            self.assertEqual(effect_for(self.off, "read", res), "deny", res)
        self.assertEqual(effect_for(self.off, "shell", "date +%F"), "allow")
        for cmd in ("ls", "cat /etc/passwd", f"git -C {self.ctx} status", "curl https://example.com", "date -s 2020-01-01"):
            self.assertNotEqual(effect_for(self.off, "shell", cmd), "allow", cmd)


class ReadOnlyPolicyContextTests(PolicyBase):
    """AI_TUTOR_CONTEXT_DIR set: the same rules, confined to that folder."""

    def test_default_is_deny_everything(self):
        self.assertEqual(self.on[0], {"action": "*", "resource": "*", "effect": "deny"})
        for action in ("edit", "write", "patch", "webfetch", "websearch", "subagent", "skill", "question",
                       "glob", "grep", "execute", "external_directory", "mcp_anything"):
            self.assertEqual(effect_for(self.on, action, "anything"), "deny", action)

    def test_no_allow_rule_for_anything_but_read_and_listed_shell(self):
        allowed = {r["action"] for r in self.on if r["effect"] == "allow"}
        self.assertEqual(allowed, {"read", "shell"})          # no glob/grep tools (cannot be confined to a folder)
        for r in self.on:                                      # no blanket allows
            if r["effect"] == "allow":
                self.assertNotIn(r["resource"], ("*", "/*", "~/*"), r)

    def test_reading_is_confined_to_the_context_project(self):
        c = self.ctx.as_posix()
        for ok in ("notes/prep/README.md", f"{c}/prep/diary.md", "notes/cv.json", f"{c}/README.md"):
            self.assertEqual(effect_for(self.on, "read", ok), "allow", ok)
        for no in ("/etc/hostname", "/root/.ssh/id_rsa", f"{self.tmp.as_posix()}/other/file", "notes2/x",
                   f"{c}/.env", f"{c}/x/.env.local", f"{c}/../other/x", "notes/../x",
                   f"{c}/api_token.txt", f"{c}/credentials.json", f"{c}/my_secret.md", f"{c}/id.pem", f"{c}/a.key",
                   "state/voice-call-token", ".config/opencode/service.json"):
            self.assertEqual(effect_for(self.on, "read", no), "deny", no)

    def test_shell_allowlist(self):
        c = self.ctx.as_posix()
        git = ap.git_prefix(c)
        for cmd in (f"{git} status --short", f"{git} status", f"{git} log -5 --date=short --format='%h %ad %s'",
                    f"{git} diff --stat", f"{git} show --stat HEAD", f"{git} ls-files", f"{git} grep --untracked -n word",
                    f"ls -lt --time-style=long-iso {c}", f"ls -lt --time-style=long-iso {c}/prep", "date", "date +%F"):
            self.assertEqual(effect_for(self.on, "shell", cmd), "allow", cmd)
        for cmd in (f"{git} add -A", f"{git} commit -m x", f"{git} push", f"{git} checkout .", f"{git} reset --hard",
                    f"{git} log -1 --output={c}/x", f"{git} diff --output x",
                    f"{git} diff --ext-diff", f"{git} diff --no-index /etc/hostname /etc/passwd",
                    f"{git} grep --no-index x /etc", f"{git} status > {c}/prep/x",
                    f"{git} log $(touch x)", f"{git} log `touch x`", f"{git} show HEAD:../../x",
                    f"git -C {c} status",                       # only the hardened prefix is listed
                    f"git --no-optional-locks -C {c} status",   # the old, unhardened prefix is no longer allowed
                    "git --no-optional-locks -C /srv/other status",
                    f"echo x > {c}/prep/x", f"touch {c}/x", f"sed -i s/a/b/ {c}/README.md", f"rm -rf {c}",
                    "bash -c 'ls'", "cat /etc/passwd", "head -c 60 /etc/passwd", "tail -n 2 /etc/hosts",
                    "wc -c /etc/passwd", "stat /etc/passwd", "ls /etc", "ls -lt --time-style=long-iso /etc",
                    f"ls -lt --time-style=long-iso {c}/my dir", f"ls -lt --time-style=long-iso {c}/linked",
                    f"ls -lt --time-style=long-iso {c} /etc",
                    f"ls -la > {c}/x", "find / -exec rm {} ;", "curl https://example.com",
                    "opencode run hi", "tee x", "date -s 2020-01-01"):
            self.assertNotEqual(effect_for(self.on, "shell", cmd), "allow", cmd)   # unlisted = denied by rule 1


# Table-driven proof of the shell deny list. `effect_for` / `_wild` mirror OpenCode's documented matching
# (https://opencode.ai/docs/permissions/): whole-value match, `*` = any text incl. spaces and `/`, `?` = one character,
# a pattern ending in " *" also matches the bare command, LAST matching rule wins, no match = ask. Fidelity: this is
# the DOCUMENTED semantics, not OpenCode's code, and it assumes the shell scanner hands each sub-command to the rules
# as the raw text typed (quotes kept). Not covered here: how the scanner treats exotic quoting / line continuations.
ALLOWED_GIT = (          # (suffix after the prefix) legitimate tutor use: must stay allowed
    "status", "status --short", "status --porcelain", "status -sb",
    "log --oneline -20", "log -5 --date=short --format='%h %ad %s'", "log -n 20 --stat", "log -S needle --since=2.weeks",
    "log --author=Alice --format=%an", "log -p -- prep/diary.md", "log --no-optional-locks",
    "diff", "diff --stat", "diff HEAD~1 -- README.md", "diff --name-only", "diff --cached --stat",
    "show --stat HEAD", "show HEAD:README.md", "show -s --format=%B HEAD",
    "ls-files", "ls-files prep", "ls-files --others --exclude-standard",
    "grep -n foo -- README.md", "grep --untracked -n word", "grep -i -e hello -- prep", "grep -C 3 foo",
    "grep -n -e Alpha -e beta", "grep -ni needle", "grep -- '$this'", "grep -n --max-count=3 needle",
)
FALSE_POSITIVES = (      # harmless, but the glob language cannot tell them from the attack: DENIED on purpose
    "grep -n Order",                 # a flag cluster, a space, then a capital O looks like `-nO<cmd>`
    "log -c", "grep -c needle",      # `-c` is refused after the sub-command (it is never needed)
    "grep -e 'a|b'", "grep -e 'x<y'", "grep 'a&b'",    # | < & ; are refused anywhere
    "grep -n 'Order'",
    "grep -e 'PATH=$HOME'", "grep -- $this",           # `=$` / ` $` tokens are refused
)
DENIED_GIT = (           # attack / escape attempts (suffix after the allowed prefix)
    # git grep: -O / --open-files-in-pager run a command (verified below with a real git)
    "grep -Oless foo", "grep -n -Oless foo", "grep -nOless foo", "grep -inOless foo", "grep -iInlOless foo",
    "grep -lnOsh foo", "grep -O foo", "grep --open-files-in-pager=sh foo", "grep --open-files-in-pager foo",
    "grep --op=sh foo", "grep --open=sh foo", "grep --open-f=sh foo", "grep -O'sh -c id' foo",
    # code run by diff/show/log/grep drivers, options that write, other repos
    "diff --ext-diff", "log -p --ext-diff", "show --ext-diff HEAD", "diff --textconv", "show --textconv HEAD",
    "grep --textconv foo", "grep --textc foo", "diff --output=x", "log --output x", "show --output=/tmp/x HEAD",
    "log --ou=x", "diff --no-index a b", "diff --no-index /etc/hostname /etc/hosts", "grep --no-index foo",
    "log --git-dir=/x", "log --work-tree=/x", "log --exec-path=/x", "log --config-env=a.b=C", "log -c core.pager=x",
    "status -c core.fsmonitor=x", "diff -C /etc", "log -C ~", "log -C ../x", "grep -C /x foo",
    "grep --no-exclude-standard -n foo", "log --help", "status --help",
    # any path outside the folder (git diff /dev/null /abs/file is an implicit --no-index and prints the file)
    "diff /dev/null /etc/passwd", "diff -- /dev/null /home/x/.ssh/id_rsa", "diff /etc/hostname /etc/hosts",
    "show --format=/etc/passwd", "log -- ~/.ssh/id_rsa", "grep -f /etc/passwd", "grep -f/etc/passwd x",
    "grep --file=/etc/hostname x", "grep --file /etc/hostname x", "diff $HOME/a b", 'diff "$HOME/a" b', "diff x=$HOME/a",
    "show HEAD:../../x", "log ../x", "diff ../../etc/passwd x",
    # shell syntax
    "status ; rm -rf x", "status;rm -rf x", "status && curl x", "status || id", "status | sh", "status > x", "status >> x", "status < x",
    "log $(id)", "log `id`", "log ${IFS}x", "status & id", "log -1;id", "log -1\nid" ,
    # secrets by file name (mirrors the read denies for the extensions)
    "show HEAD:.env", "show HEAD:.env.local", "grep x -- app.env", "show HEAD:keys/id.pem", "grep -n x -- a.key",
)
NOT_GIT_ALLOWED = (     # sub-commands / prefixes that are not on the list at all (denied by the first rule)
    "add -A", "commit -m x", "push", "config core.pager x", "config --list", "checkout .", "reset --hard", "clean -fd",
    "remote -v", "branch -D x", "stash", "worktree add x", "submodule update", "fetch", "gc", "rebase x", "apply x",
    "format-patch HEAD~1", "bundle create x", "difftool", "mergetool", "archive HEAD", "blame README.md", "cat-file -p HEAD",
    "rev-parse HEAD", "var -l", "help", "daemon", "send-email", "request-pull a b", "-c core.pager=x status",
)


class GitShellRuleTableTests(PolicyBase):
    def eff(self, cmd):
        return effect_for(self.on, "shell", cmd)

    def test_legitimate_git_use_stays_allowed(self):
        git = ap.git_prefix(self.ctx.as_posix())
        for tail in ALLOWED_GIT:
            with self.subTest(tail):
                self.assertEqual(self.eff(f"{git} {tail}"), "allow")

    def test_attacks_are_denied_by_an_explicit_deny_rule(self):
        git = ap.git_prefix(self.ctx.as_posix())
        shell = [r for r in self.on if r["action"] == "shell"]
        allows_only = shell[:max(i for i, r in enumerate(shell) if r["effect"] == "allow") + 1]   # rules before the denies
        for tail in DENIED_GIT:
            with self.subTest(tail):
                # without the deny rules the command WOULD be allowed (so the test cannot pass by a typo in the prefix) ...
                if not tail.startswith("status;"):      # "status;x" does not even match "status *": denied by the first rule
                    self.assertEqual(effect_for(allows_only, "shell", f"{git} {tail}"), "allow")
                # ... and with them it is denied
                self.assertEqual(self.eff(f"{git} {tail}"), "deny")

    def test_known_false_positives_are_denied_not_allowed(self):
        git = ap.git_prefix(self.ctx.as_posix())
        for tail in FALSE_POSITIVES:
            with self.subTest(tail):
                self.assertEqual(self.eff(f"{git} {tail}"), "deny")

    def test_unlisted_subcommands_and_prefixes_are_never_allowed(self):
        c = self.ctx.as_posix()
        git = ap.git_prefix(c)
        for tail in NOT_GIT_ALLOWED:
            with self.subTest(tail):
                self.assertNotEqual(self.eff(f"{git} {tail}"), "allow")
        for cmd in (f"git -C {c} status", f"git --no-optional-locks -C {c} status",
                    f"git --no-optional-locks -c core.pager=evil -C {c} status",
                    f"git -c core.pager=evil --no-optional-locks -c core.fsmonitor=false -c core.pager=cat "
                    f"-c core.hooksPath=/dev/null -C {c} status",
                    f"git --no-optional-locks -c core.fsmonitor=false -c core.pager=cat -c core.hooksPath=/dev/null "
                    f"-C {c}/prep status", f"cd {c} && git status", f"env PAGER=x {ap.git_prefix(c)} status"):
            with self.subTest(cmd):
                self.assertNotEqual(self.eff(cmd), "allow")

    def test_date_cannot_read_files(self):
        for ok in ("date", "date +%F", "date +%H:%M"):
            self.assertEqual(self.eff(ok), "allow", ok)
        for bad in ("date +%F -f /etc/hostname", "date +%F --file=/etc/hostname", "date +%F --fi=/etc/hostname",
                    "date -s 2020-01-01", "date +%F --set=x", "date +%F -r /etc/hostname", "date +%F --reference=/etc/hostname"):
            with self.subTest(bad):
                self.assertEqual(self.eff(bad), "deny")
                self.assertEqual(effect_for(self.off, "shell", bad), "deny")

    def test_deny_rules_come_after_every_allow_rule(self):
        shell = [r for r in self.on if r["action"] == "shell"]
        last_allow = max(i for i, r in enumerate(shell) if r["effect"] == "allow")
        first_deny = min(i for i, r in enumerate(shell) if r["effect"] == "deny")
        self.assertGreater(first_deny, last_allow)

    def test_the_same_denies_apply_without_a_context_project(self):
        for bad in ("date +%F -f /etc/hostname", "date; id", "date +%F > x", "date $(id)"):
            self.assertNotEqual(effect_for(self.off, "shell", bad), "allow", bad)


def _git_ok() -> bool:
    return shutil.which("git") is not None and ap.git_env_supported()


@unittest.skipUnless(_git_ok(), "needs git >= 2.32")
class HostileRepoConfigProofTests(unittest.TestCase):
    """A repo whose own .git/config names programs (core.pager, core.fsmonitor, diff.external, textconv ...): the
    allowed commands run them unless the hardening is in place. Everything happens in a temp dir, no network."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-git-")).resolve()
        cls.repo = cls.tmp / "repo"
        cls.base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        cls.base.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", HOME=str(cls.tmp))
        cls.git("init", "-q", str(cls.repo), cwd=cls.tmp)
        (cls.repo / "a.txt").write_text("one\n")
        cls.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "a.txt")
        cls.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
        (cls.repo / "a.txt").write_text("one\ntwo\n")                  # a change, so diff/status have work to do
        for name, body in (("pager", "cat"), ("fsmon", "printf '\\0'"), ("extdiff", ":"), ("grepcmd", "cat >/dev/null")):
            f = cls.tmp / f"{name}.sh"
            f.write_text(f"#!/bin/sh\necho {name} >> {cls.tmp}/marker_{name}\n{body}\n")
            f.chmod(0o755)
        cls.git("config", "core.pager", str(cls.tmp / "pager.sh"))
        cls.git("config", "core.fsmonitor", str(cls.tmp / "fsmon.sh"))
        cls.git("config", "diff.external", str(cls.tmp / "extdiff.sh"))
        cls.git("config", "diff.evil.textconv", str(cls.tmp / "extdiff.sh"))
        cls.git("config", "alias.zz", "!true")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def git(cls, *args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd or cls.repo, env=cls.base, check=True, capture_output=True)

    def markers(self):
        return sorted(p.name[len("marker_"):] for p in self.tmp.glob("marker_*"))

    def clear(self):
        for p in self.tmp.glob("marker_*"):
            p.unlink()

    def run_git(self, args, env, tty=False):
        """Run git in the repo; with tty=True stdout is a pseudo terminal (git only starts a pager on a terminal)."""
        if tty:
            master, slave = pty.openpty()
            try:
                subprocess.run(["git", *args], cwd=self.repo, env=env, stdin=subprocess.DEVNULL, stdout=slave,
                               stderr=slave, timeout=30)
            finally:
                os.close(slave)
                os.close(master)
        else:
            subprocess.run(["git", *args], cwd=self.repo, env=env, capture_output=True, timeout=30)

    def attack(self, env, prefix):
        self.clear()
        self.run_git([*prefix, "status", "--short"], env)
        self.run_git([*prefix, "log", "-1"], env, tty=True)
        return self.markers()

    PLAIN = ["--no-optional-locks"]
    FORCED = ["--no-optional-locks"] + [x for k, v in ap.GIT_FORCED_CONFIG for x in ("-c", f"{k}={v}")]

    def test_without_hardening_the_repo_config_runs_programs(self):
        self.assertEqual(self.attack(self.base, self.PLAIN), ["fsmon", "pager"])

    def test_environment_hardening_stops_pager_and_fsmonitor(self):
        self.assertEqual(self.attack(ap.hardened_env(self.base), self.PLAIN), [])

    def test_forced_c_options_in_the_allowed_prefix_stop_them_without_any_environment(self):
        self.assertEqual(self.attack(self.base, self.FORCED), [])
        self.assertEqual(ap.git_prefix("/d").split(" -C ")[0].split()[1:], self.FORCED)

    def test_hardened_env_overrides_inherited_git_variables(self):
        env = ap.hardened_env({**self.base, "GIT_DIR": "/x", "GIT_EXTERNAL_DIFF": "/bin/evil", "GIT_CONFIG_COUNT": "9",
                               "GIT_CONFIG_KEY_8": "x.y", "GIT_CONFIG_VALUE_8": "z", "GIT_PAGER": "evil", "KEEP": "1"})
        for k in ("GIT_DIR", "GIT_EXTERNAL_DIFF", "GIT_CONFIG_KEY_8", "GIT_CONFIG_VALUE_8"):
            self.assertNotIn(k, env)
        self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_PAGER"], env["KEEP"]), ("3", "cat", "1"))
        for k, v in dict(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, PAGER="cat", GIT_TERMINAL_PROMPT="0",
                         GIT_OPTIONAL_LOCKS="0").items():
            self.assertEqual(env[k], v)

    def test_git_grep_O_executes_a_command_and_the_policy_denies_exactly_that_command(self):
        marker_cmd = f"-Osh {self.tmp}/grepcmd.sh;"        # -O<cmd> is run through the shell with the matched files
        for flag in (marker_cmd, "--open-files-in-pager=" + f"{self.tmp}/grepcmd.sh"):
            self.clear()
            self.run_git([*self.FORCED, "grep", flag, "one"], ap.hardened_env(self.base))   # even fully hardened
            self.assertEqual(self.markers(), ["grepcmd"], flag)                 # the attack is real
        for flag in ("-Osh", "-nOsh", "--open-files-in-pager=sh", "--op=sh"):   # ... and the rules refuse each spelling
            self.assertEqual(effect_for(PolicyBase.rules_for(self.repo), "shell",
                                        f"{ap.git_prefix(self.repo.as_posix())} grep {flag} one"), "deny", flag)

    def test_repo_config_warnings_name_the_keys_that_cannot_be_neutralised(self):
        self.assertEqual(ap.repo_config_warnings(self.repo), ["alias.zz", "diff.evil.textconv", "diff.external"])
        self.assertEqual(ap.repo_config_warnings(None), [])
        self.assertEqual(ap.repo_config_warnings(self.tmp), [])           # not a git repo: nothing to report


class TemplateTests(unittest.TestCase):
    def test_template_has_both_markers_once(self):
        t = config.AGENT_TEMPLATE.read_text(encoding="utf-8")
        self.assertEqual(t.count("# @@READ_ALLOW@@\n"), 1)
        self.assertEqual(t.count("# @@SHELL_ALLOW@@\n"), 1)
        self.assertEqual(t.count("# @@SHELL_DENY@@\n"), 1)
        self.assertGreater(t.index("# @@SHELL_DENY@@\n"), t.index("# @@SHELL_ALLOW@@\n"))

    def test_template_and_package_contain_no_personal_data(self):
        for f in [config.AGENT_TEMPLATE, *Path(config.PACKAGE_DIR).glob("*.py")]:
            text = f.read_text(encoding="utf-8")
            self.assertNotIn("/home/", text, f)
            self.assertNotIn("ts.net", text.replace("<machine>.<tailnet>.ts.net", ""), f)


def _fake_popen_factory(cmds, outputs):
    calls = {"n": 0}

    class FakeProc:
        pid = 0

        def __init__(self, cmd, **kw):
            cmds.append((cmd, kw))
            self.stdout = io.StringIO(outputs[min(calls["n"], len(outputs) - 1)])
            calls["n"] += 1

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    return FakeProc


class RunnerTests(unittest.TestCase):
    TEXT_LINE = '{"type":"text","sessionID":"ses_t1","part":{"text":"Hi!"}}\n'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-run-"))
        self.old = (agentmod.subprocess.Popen, agentmod.opencode_bin, agentmod.AGENT_NAME, agentmod.AGENT_INSTALLED,
                    agentmod.agent_cwd)
        agentmod.opencode_bin = lambda: "/bin/opencode"
        agentmod.AGENT_NAME = "ai-tutor-voice"
        agentmod.AGENT_INSTALLED = lambda name: ROOT / "agents" / "ai-tutor-voice.md.template"   # "installed"
        agentmod.agent_cwd = lambda: self.tmp

    def tearDown(self):
        (agentmod.subprocess.Popen, agentmod.opencode_bin, agentmod.AGENT_NAME, agentmod.AGENT_INSTALLED,
         agentmod.agent_cwd) = self.old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_stream(self, store, model_key=None, outputs=None, text="hello", mode="tutor", info=None, effort=None):
        cmds = []
        agentmod.subprocess.Popen = _fake_popen_factory(cmds, outputs or [self.TEXT_LINE])
        kw = {} if model_key is None else {"model_key": model_key}
        if effort is not None:
            kw["effort"] = effort
        out = list(agentmod.run_agent_stream(text, mode, store, info=info, **kw))
        return out, cmds

    def store(self):
        return agentmod.SessionStore(self.tmp / "s.json")

    def test_fail_closed_when_agent_not_installed(self):
        agentmod.AGENT_INSTALLED = lambda name: Path("/nonexistent/ai-tutor-voice.md")
        self.assertIn("not installed", agentmod.voice_agent_problem())
        with self.assertRaises(agentmod.AgentError) as cm:
            self.run_stream(self.store())
        self.assertIn("not installed", str(cm.exception))
        agentmod.AGENT_NAME = "some-other-agent"       # explicit operator override is respected
        self.assertIsNone(agentmod.voice_agent_problem())

    def test_missing_opencode_is_a_clear_error(self):
        from ai_tutor import opencode_locator
        nothing = opencode_locator.Lookup(searched=["PATH", "~/.local/bin"])       # (the real search: tests/test_locator_paths.py)
        with unittest.mock.patch.object(agentmod, "opencode_lookup", lambda: nothing):
            agentmod.opencode_bin = lambda: None
            with self.assertRaises(agentmod.AgentError) as cm:
                self.run_stream(self.store())
        self.assertEqual(str(cm.exception), "opencode binary: not found on PATH or in the usual places - set "
                         "AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode (find it with `command -v opencode` in a shell "
                         "where it works). Searched: PATH; ~/.local/bin")

    def test_model_flag_comes_from_the_allowlist_only(self):
        store = self.store()
        self.assertEqual(agentmod.MODELS, {"sonnet": "claude-agent/sonnet", "haiku": "claude-agent/haiku"})
        for key, want in (("sonnet", "claude-agent/sonnet"), ("haiku", "claude-agent/haiku"), (None, "claude-agent/sonnet")):
            info = {}
            out, cmds = self.run_stream(store, key, info=info)
            cmd = cmds[0][0]
            self.assertEqual(out, ["Hi!"])
            self.assertEqual(cmd[cmd.index("--model") + 1], want)
            self.assertEqual(info["model"], key or "sonnet")
            self.assertIn("first_text_s", info)
            self.assertIn("total_s", info)
        with self.assertRaises(agentmod.AgentError):
            self.run_stream(store, "claude-agent/opus")      # not a key of the allowlist
        with self.assertRaises(agentmod.AgentError):
            self.run_stream(store, "--auto")

    def test_parse_model(self):
        self.assertEqual(agentmod.parse_model(None), "sonnet")
        self.assertEqual(agentmod.parse_model("  "), "sonnet")
        self.assertEqual(agentmod.parse_model("Haiku"), "haiku")
        self.assertIsNone(agentmod.parse_model("opus"))
        self.assertIsNone(agentmod.parse_model("claude-agent/haiku"))

    def test_parse_effort_and_model_with_effort(self):
        for raw, want in ((None, "default"), ("", "default"), ("  ", "default"), ("default", "default"), ("LOW", "low"),
                          (" medium ", "medium"), ("high", "high")):
            self.assertEqual(agentmod.parse_effort(raw), want, raw)
        for bad in ("xhigh", "max", "none", "low,high", "low; rm -rf /", "../x", "--auto", "#low", "claude-agent/sonnet#low"):
            self.assertIsNone(agentmod.parse_effort(bad), bad)
        self.assertEqual(agentmod.model_with_effort("claude-agent/sonnet", "low"), "claude-agent/sonnet#low")
        self.assertEqual(agentmod.model_with_effort("claude-agent/sonnet", "default"), "claude-agent/sonnet")
        # an explicit effort REPLACES a variant that is already part of the configured id; default leaves it alone
        self.assertEqual(agentmod.model_with_effort("claude-agent/sonnet#max", "medium"), "claude-agent/sonnet#medium")
        self.assertEqual(agentmod.model_with_effort("claude-agent/sonnet#max", "default"), "claude-agent/sonnet#max")
        self.assertEqual(agentmod.model_with_effort("claude-agent/sonnet", "bogus"), "claude-agent/sonnet")

    def test_effort_becomes_a_model_variant_on_the_command_line(self):
        store = self.store()
        for effort, want in ((None, "claude-agent/sonnet"), ("default", "claude-agent/sonnet"), ("low", "claude-agent/sonnet#low"),
                             ("medium", "claude-agent/sonnet#medium"), ("high", "claude-agent/sonnet#high")):
            info = {}
            _, cmds = self.run_stream(store, "sonnet", info=info, effort=effort)
            cmd = cmds[0][0]
            self.assertEqual(cmd[cmd.index("--model") + 1], want, effort)
            self.assertEqual(info["effort"], effort if effort not in (None, "default") else "default")
        _, cmds = self.run_stream(store, "haiku", effort="low")
        self.assertEqual(cmds[0][0][cmds[0][0].index("--model") + 1], "claude-agent/haiku#low")
        for bad in ("xhigh", "max", "--auto", "low;x"):
            with self.assertRaises(agentmod.AgentError):
                self.run_stream(store, "sonnet", effort=bad)

    def test_effort_replaces_a_variant_inside_the_configured_model_id(self):
        store = self.store()
        old = agentmod.MODELS, agentmod.FALLBACK_MODEL
        agentmod.MODELS = {"sonnet": "claude-agent/sonnet#max", "haiku": "claude-agent/haiku"}
        agentmod.FALLBACK_MODEL = "claude-agent/sonnet#max"
        try:
            _, cmds = self.run_stream(store, "sonnet", effort="low")
            self.assertEqual(cmds[0][0][cmds[0][0].index("--model") + 1], "claude-agent/sonnet#low")
            _, cmds = self.run_stream(store, "sonnet")                # no effort: the id's own variant stays
            self.assertEqual(cmds[0][0][cmds[0][0].index("--model") + 1], "claude-agent/sonnet#max")
        finally:
            agentmod.MODELS, agentmod.FALLBACK_MODEL = old

    def test_server_default_effort_applies_to_default_only(self):
        store = self.store()
        old = agentmod.DEFAULT_EFFORT
        agentmod.DEFAULT_EFFORT = "medium"                           # as if AI_TUTOR_EFFORT=medium
        try:
            info = {}
            _, cmds = self.run_stream(store, "sonnet", info=info, effort="default")
            self.assertEqual(cmds[0][0][cmds[0][0].index("--model") + 1], "claude-agent/sonnet#medium")
            self.assertEqual(info["effort"], "medium")
            _, cmds = self.run_stream(store, "sonnet", effort="high")  # an explicit choice wins
            self.assertEqual(cmds[0][0][cmds[0][0].index("--model") + 1], "claude-agent/sonnet#high")
        finally:
            agentmod.DEFAULT_EFFORT = old

    def test_no_route_fallback_keeps_the_effort(self):
        store = self.store()
        no_route = '{"type":"error","error":{"name":"provider.no-route"}}\n'
        info = {}
        out, cmds = self.run_stream(store, "haiku", outputs=[no_route, self.TEXT_LINE], info=info, effort="low")
        self.assertEqual(out, ["Hi!"])
        models = [c[0][c[0].index("--model") + 1] for c in cmds]
        self.assertEqual(models, ["claude-agent/haiku#low", "claude-agent/sonnet#low"])
        self.assertEqual((info["model"], info["effort"], info.get("fallback")), ("sonnet", "low", True))

    def test_abort_all_runs_kills_registered_processes(self):
        killed = []

        class P:
            pid = 0

            def poll(self):
                return None

            def wait(self, timeout=None):
                return 0

        p = P()
        agentmod._LIVE_RUNS.add(p)
        old = agentmod._kill_group
        agentmod._kill_group = lambda proc: killed.append(proc)
        try:
            self.assertEqual(agentmod.abort_all_runs(None), 1)
        finally:
            agentmod._kill_group = old
            agentmod._LIVE_RUNS.discard(p)
        self.assertEqual(killed, [p])
        self.assertEqual(agentmod.abort_all_runs(None), 0)

    def test_runs_are_unregistered_when_finished(self):
        self.run_stream(self.store())
        self.assertEqual(len(agentmod._LIVE_RUNS), 0)

    def test_one_session_serves_both_models_and_existing_session_is_kept(self):
        store = self.store()
        store.set("ses_existing123", str(self.tmp))
        for key in ("sonnet", "haiku", "sonnet"):
            _, cmds = self.run_stream(store, key)
            cmd = cmds[0][0]
            self.assertEqual(cmd[cmd.index("-s") + 1], "ses_existing123")
            self.assertNotIn("--title", cmd)
        self.assertEqual(store.get(), "ses_existing123")

    def test_new_session_is_created_with_the_chosen_model(self):
        store = self.store()
        _, cmds = self.run_stream(store, "haiku")
        cmd = cmds[0][0]
        self.assertNotIn("-s", cmd)
        self.assertIn("--title", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-agent/haiku")
        self.assertEqual(store.get(), "ses_t1")

    def test_no_route_falls_back_to_sonnet_and_reports_it(self):
        store = self.store()
        info = {}
        out, cmds = self.run_stream(store, "haiku", info=info, outputs=[
            '{"type":"error","error":{"name":"provider.no-route"}}\n', self.TEXT_LINE])
        self.assertEqual(out, ["Hi!"])
        self.assertEqual([c[0][c[0].index("--model") + 1] for c in cmds], ["claude-agent/haiku", "claude-agent/sonnet"])
        self.assertEqual(info["model"], "sonnet")
        self.assertTrue(info["fallback"])

    def test_command_line_is_an_argv_list_with_agent_cwd_and_no_auto_flag(self):
        _, cmds = self.run_stream(self.store(), text="hello; rm -rf /", mode="interview")
        cmd, kw = cmds[0]
        self.assertIsInstance(cmd, list)
        self.assertEqual(cmd[cmd.index("--agent") + 1], "ai-tutor-voice")
        self.assertNotIn("--auto", cmd)
        self.assertNotIn("--dangerously-skip-permissions", cmd)
        self.assertIn("MODE: INTERVIEW", cmd[-1])
        self.assertTrue(cmd[-1].endswith("Learner: hello; rm -rf /"))   # user text stays inside ONE argument
        self.assertFalse(kw.get("shell"))
        self.assertEqual(kw["cwd"], str(self.tmp))

    def test_standalone_flag_is_added_only_when_configured(self):
        _, cmds = self.run_stream(self.store())
        self.assertNotIn("--standalone", cmds[0][0])
        old = config.OPENCODE_STANDALONE
        config.OPENCODE_STANDALONE = True
        try:
            _, cmds = self.run_stream(self.store())
        finally:
            config.OPENCODE_STANDALONE = old
        cmd = cmds[0][0]
        self.assertEqual(cmd[:3], ["/bin/opencode", "run", "--standalone"])
        self.assertEqual(cmd[cmd.index("--agent") + 1], "ai-tutor-voice")

    def test_session_is_not_reused_for_another_working_folder(self):
        store = self.store()
        _, cmds = self.run_stream(store)
        self.assertNotIn("-s", cmds[0][0])
        self.assertEqual(json.loads(store.path.read_text())["cwd"], str(self.tmp))
        _, cmds = self.run_stream(store)                      # same folder: continues the session
        self.assertEqual(cmds[0][0][cmds[0][0].index("-s") + 1], "ses_t1")
        other = self.tmp / "elsewhere"
        agentmod.agent_cwd = lambda: other                    # e.g. AI_TUTOR_CONTEXT_DIR changed
        _, cmds = self.run_stream(store)
        self.assertNotIn("-s", cmds[0][0])                    # fresh session, bound to the new folder
        self.assertEqual(json.loads(store.path.read_text())["cwd"], str(other))

    def test_old_session_file_format_is_readable_but_not_reused(self):
        f = self.tmp / "voice-call-session.json"
        f.write_text(json.dumps({"session_id": "ses_d970cbb6effeGw3GB2yz59Fgf1", "updated": 1797057104}))
        self.assertEqual(agentmod.SessionStore(f).get(), "ses_d970cbb6effeGw3GB2yz59Fgf1")
        self.assertIsNone(agentmod.SessionStore(f).get(str(self.tmp)))   # but never reused for a bound folder

    def test_agent_cwd_is_parent_of_context_or_private_workdir(self):
        agentmod.agent_cwd = self.old[-1]
        old_state, old_ctx = config.STATE_DIR, config.CONTEXT_DIR
        try:
            config.STATE_DIR = self.tmp / "st"
            config.CONTEXT_DIR = None
            self.assertEqual(agentmod.agent_cwd(), self.tmp / "st" / "workdir")
            self.assertTrue((self.tmp / "st" / "workdir").is_dir())
            config.CONTEXT_DIR = self.tmp / "notes"
            self.assertEqual(agentmod.agent_cwd(), self.tmp)
        finally:
            config.STATE_DIR, config.CONTEXT_DIR = old_state, old_ctx


if __name__ == "__main__":
    unittest.main()
