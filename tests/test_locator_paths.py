#!/usr/bin/env python3
"""Tests for ai_tutor.opencode_locator (where is `opencode`?) and the validated path settings of ai_tutor.config
(`~name` typos, missing folders ...), including the entry points: they must print ONE clear line and exit non-zero,
never a traceback.

Everything runs in temporary fake homes (fake nvm version folders, fake executables); nothing of the real machine is read.

Run:  .venv/bin/python -m unittest tests/test_locator_paths.py -v
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import config, opencode_locator as loc  # noqa: E402


def make_exe(path: Path, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(mode)
    return path


class TmpHome(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.home = Path(self._td.name).resolve() / "home"
        self.home.mkdir()
        self.empty_bin = Path(self._td.name).resolve() / "emptybin"      # a PATH that has no opencode
        self.empty_bin.mkdir()
        # the system folders are real: point them at temp ones so a machine that has /usr/local/bin/opencode cannot
        # change the outcome (in-process tests only; the subprocess tests run on a machine without it)
        patcher = mock.patch.object(loc, "SYSTEM_DIRS", (Path(self._td.name) / "usr" / "local" / "bin",
                                                         Path(self._td.name) / "opt" / "homebrew" / "bin"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def env(self, **extra) -> dict:
        return {"HOME": str(self.home), "PATH": str(self.empty_bin), **extra}

    def nvm(self, version: str, with_opencode: bool = True, root: Path | None = None) -> Path:
        b = (root or self.home / ".nvm") / "versions" / "node" / version / "bin"
        make_exe(b / "node")
        if with_opencode:
            make_exe(b / "opencode")
        return b


class LocatorOrder(TmpHome):
    def test_explicit_bin_wins_over_everything(self):
        mine = make_exe(self.home / "custom" / "oc")
        make_exe(self.empty_bin / "opencode")
        make_exe(self.home / ".local" / "bin" / "opencode")
        r = loc.locate(str(mine), self.env(), self.home)
        self.assertEqual((r.path, r.method), (str(mine), "AI_TUTOR_OPENCODE_BIN"))
        self.assertEqual(r.message(), f"found via AI_TUTOR_OPENCODE_BIN: {mine}")

    def test_wrong_explicit_bin_is_reported_never_silently_replaced(self):
        found_on_path = make_exe(self.empty_bin / "opencode")
        self.assertTrue(found_on_path.is_file())
        missing = self.home / "nowhere" / "opencode"
        r = loc.locate(str(missing), self.env(), self.home)
        self.assertIsNone(r.path)
        self.assertFalse(r.found)
        self.assertTrue(r.message().startswith(
            f"AI_TUTOR_OPENCODE_BIN points to a missing/non-executable file: {missing}"), r.message())
        # not executable
        noexec = make_exe(self.home / "noexec" / "opencode", 0o644)
        r = loc.locate(str(noexec), self.env(), self.home)
        self.assertIsNone(r.path)
        self.assertIn("points to a missing/non-executable file", r.message())
        self.assertIn("chmod +x", r.message())
        # a folder instead of the file
        r = loc.locate(str(self.home), self.env(), self.home)
        self.assertIsNone(r.path)
        self.assertIn("folder", r.message())

    def test_path_comes_before_the_known_folders(self):
        on_path = make_exe(self.empty_bin / "opencode")
        make_exe(self.home / ".local" / "bin" / "opencode")
        self.nvm("v22.3.0")
        r = loc.locate(None, self.env(), self.home)
        self.assertEqual((r.path, r.method), (str(on_path), "PATH"))
        self.assertEqual(r.message(), f"found via PATH: {on_path}")

    def test_known_folders_in_order(self):
        for rel in (".opencode/bin", ".local/bin", ".volta/bin", ".bun/bin", ".npm-global/bin", ".local/share/pnpm"):
            with self.subTest(rel=rel):
                home = self.home / ("h_" + rel.replace("/", "_"))
                home.mkdir()
                exe = make_exe(home / rel / "opencode")
                r = loc.locate(None, {"HOME": str(home), "PATH": str(self.empty_bin)}, home)
                self.assertEqual((r.path, r.method), (str(exe), "known folder"))
        # earlier entry wins: ~/.opencode/bin before ~/.local/bin
        first = make_exe(self.home / ".opencode" / "bin" / "opencode")
        make_exe(self.home / ".local" / "bin" / "opencode")
        self.assertEqual(loc.locate(None, self.env(), self.home).path, str(first))

    def test_pnpm_home_asdf_and_fnm(self):
        pnpm = make_exe(self.home / "elsewhere" / "pnpm" / "opencode")
        r = loc.locate(None, self.env(PNPM_HOME=str(pnpm.parent)), self.home)
        self.assertEqual(r.path, str(pnpm))
        pnpm.unlink()
        asdf = make_exe(self.home / ".asdf" / "shims" / "opencode")
        r = loc.locate(None, self.env(), self.home)
        self.assertEqual((r.path, r.method), (str(asdf), "asdf"))
        asdf.unlink()
        for v in ("v20.1.0", "v22.3.0"):
            make_exe(self.home / ".local" / "share" / "fnm" / "node-versions" / v / "installation" / "bin" / "opencode")
        r = loc.locate(None, self.env(), self.home)
        self.assertEqual(r.method, "fnm")
        self.assertIn("v22.3.0", r.path)

    def test_nvm_newest_version_first(self):
        old = self.nvm("v20.1.0")
        new = self.nvm("v22.3.0")
        r = loc.locate(None, self.env(), self.home)       # PATH is minimal, nothing loaded nvm
        self.assertEqual((r.path, r.method), (str(new / "opencode"), "nvm"))
        self.assertEqual(r.message(), f"found via nvm: {new / 'opencode'}")
        self.assertNotEqual(r.path, str(old / "opencode"))

    def test_nvm_versions_compare_numerically_not_as_text(self):
        self.nvm("v9.11.2")
        self.nvm("v18.20.4")
        newest = self.nvm("v20.10.0")
        self.nvm("v20.9.0")
        self.assertEqual(loc.locate(None, self.env(), self.home).path, str(newest / "opencode"))

    def test_nvm_skips_newer_versions_without_opencode(self):
        self.nvm("v24.0.0", with_opencode=False)
        older = self.nvm("v20.1.0")
        self.assertEqual(loc.locate(None, self.env(), self.home).path, str(older / "opencode"))

    def test_nvm_bin_of_the_active_shell_comes_first(self):
        self.nvm("v22.3.0")
        active = self.nvm("v18.0.0")
        r = loc.locate(None, self.env(NVM_BIN=str(active)), self.home)
        self.assertEqual(r.path, str(active / "opencode"))

    def test_nvm_dir_is_respected(self):
        custom = Path(self._td.name) / "my-nvm"
        b = self.nvm("v22.3.0", root=custom)
        self.nvm("v24.0.0")                                  # in ~/.nvm: must lose, NVM_DIR is asked first
        r = loc.locate(None, self.env(NVM_DIR=str(custom)), self.home)
        self.assertEqual(r.path, str(b / "opencode"))

    def test_known_folder_beats_nvm(self):
        local = make_exe(self.home / ".local" / "bin" / "opencode")
        self.nvm("v22.3.0")
        self.assertEqual(loc.locate(None, self.env(), self.home).path, str(local))

    def test_not_found_lists_the_places_and_gives_the_fix(self):
        self.nvm("v20.1.0", with_opencode=False)
        self.nvm("v22.3.0", with_opencode=False)
        r = loc.locate(None, self.env(), self.home)
        self.assertIsNone(r.path)
        msg = r.message()
        self.assertTrue(msg.startswith(
            "not found on PATH or in the usual places - set AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode "
            "(find it with `command -v opencode` in a shell where it works)"), msg)
        for place in ("PATH", "~/.opencode/bin", "~/.local/bin", "/usr/local/bin", "/opt/homebrew/bin", "~/.volta/bin",
                      "~/.bun/bin", "~/.npm-global/bin", "~/.local/share/pnpm", "~/.nvm/versions/node/*/bin",
                      "v22.3.0", "v20.1.0", "fnm", "asdf"):
            self.assertIn(place, msg)
        self.assertNotIn(str(self.home), msg)                # the home is shortened to ~

    def test_not_found_with_no_nvm_says_so(self):
        self.assertIn("no versions installed", loc.locate(None, self.env(), self.home).message())

    def test_no_home_at_all_does_not_crash(self):
        with mock.patch.object(Path, "home", side_effect=RuntimeError("Could not determine home directory.")):
            r = loc.locate(None, {"PATH": str(self.empty_bin)})
        self.assertIsNone(r.path)
        self.assertIn("not found on PATH or in the usual places", r.message())


class AgentIntegration(TmpHome):
    def test_agent_functions_use_the_locator(self):
        from ai_tutor import agent
        exe = make_exe(self.home / ".local" / "bin" / "opencode")
        with mock.patch.dict(os.environ, self.env(), clear=True), mock.patch.object(config, "OPENCODE_BIN", None):
            self.assertEqual(agent.opencode_bin(), str(exe))
            self.assertEqual(agent.opencode_lookup().message(), f"found via known folder: {exe}")
        with mock.patch.dict(os.environ, self.env(), clear=True), \
                mock.patch.object(config, "OPENCODE_BIN", str(self.home / "typo" / "opencode")):
            self.assertIsNone(agent.opencode_bin())
            self.assertIn("AI_TUTOR_OPENCODE_BIN points to a missing/non-executable file", agent.opencode_lookup().message())

    def test_run_agent_stream_error_carries_the_search_report(self):
        from ai_tutor import agent
        with mock.patch.dict(os.environ, self.env(), clear=True), mock.patch.object(config, "OPENCODE_BIN", None):
            with self.assertRaises(agent.AgentError) as cm:
                next(agent.run_agent_stream("hi", "chat", agent.SessionStore(self.home / "s.json")))
        self.assertIn("not found on PATH or in the usual places", str(cm.exception))
        self.assertIn("AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode", str(cm.exception))

    def test_cli_prints_where_it_was_found(self):
        exe = make_exe(self.home / ".opencode" / "bin" / "opencode")
        r = run_py(["-m", "ai_tutor.opencode_locator"], self.home, PATH=str(self.empty_bin))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), f"opencode binary: found via known folder: {exe}")
        r = run_py(["-m", "ai_tutor.opencode_locator", "--path"], self.home, PATH=str(self.empty_bin))
        self.assertEqual(r.stdout.strip(), str(exe))
        exe.unlink()
        r = run_py(["-m", "ai_tutor.opencode_locator"], self.home, PATH=str(self.empty_bin))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found on PATH or in the usual places", r.stdout)


# --------------------------------------------------------------------------- path settings

class ParsePath(TmpHome):
    def parse(self, raw, **kw):
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            return config.parse_path("AI_TUTOR_CONTEXT_DIR", raw, **kw)

    def test_tilde_name_typo_gets_one_clear_line_and_a_suggestion(self):
        (self.home / "Projects" / "cv").mkdir(parents=True)
        with self.assertRaises(config.ConfigError) as cm:
            self.parse("~Projects/cv", is_dir=True, must_exist=True)
        self.assertEqual(str(cm.exception),
                         "AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv'): '~Projects' means the home of a "
                         "user called 'Projects', and there is no such user. Did you mean '~/Projects/cv'?")
        self.assertNotIn("\n", str(cm.exception))

    def test_tilde_name_typo_without_a_matching_folder_has_no_false_suggestion(self):
        with self.assertRaises(config.ConfigError) as cm:
            self.parse("~Projects/cv", is_dir=True, must_exist=True)
        self.assertNotIn("Did you mean", str(cm.exception))
        self.assertIn("'~/Projects/cv'", str(cm.exception))

    def test_tilde_slash_and_home_variables_work(self):
        (self.home / "Projects" / "cv").mkdir(parents=True)
        want = self.home / "Projects" / "cv"
        self.assertEqual(self.parse("~/Projects/cv", is_dir=True, must_exist=True, resolve=True), want.resolve())
        self.assertEqual(self.parse("$HOME/Projects/cv", is_dir=True, must_exist=True), want)
        self.assertEqual(self.parse("${HOME}/Projects/cv", is_dir=True, must_exist=True), want)
        self.assertEqual(self.parse("~", is_dir=True), self.home)

    def test_undefined_variable_is_reported(self):
        with self.assertRaises(config.ConfigError) as cm:
            self.parse("$AI_TUTOR_SURELY_UNDEFINED/x")
        self.assertIn("$AI_TUTOR_SURELY_UNDEFINED is not a defined environment variable", str(cm.exception))

    def test_nonexistent_folder(self):
        with self.assertRaises(config.ConfigError) as cm:
            self.parse(str(self.home / "nope"), is_dir=True, must_exist=True)
        self.assertEqual(str(cm.exception), f"AI_TUTOR_CONTEXT_DIR is not a usable path ({str(self.home / 'nope')!r}): "
                                            f"no such folder: {self.home / 'nope'}")

    def test_file_instead_of_folder_and_the_reverse(self):
        f = self.home / "a-file"
        f.write_text("x", encoding="utf-8")
        with self.assertRaises(config.ConfigError) as cm:
            self.parse(str(f), is_dir=True, must_exist=True)
        self.assertIn("is a file, not a folder", str(cm.exception))
        with self.assertRaises(config.ConfigError) as cm:
            self.parse(str(self.home), is_dir=False)
        self.assertIn("is a folder, not a file", str(cm.exception))

    def test_missing_folder_is_fine_when_it_need_not_exist(self):
        self.assertEqual(self.parse(str(self.home / "later"), is_dir=True), self.home / "later")

    def test_a_real_other_user_home_is_accepted(self):
        with mock.patch("os.path.expanduser", side_effect=lambda p: "/home/other" + p[len("~other"):] if p.startswith("~other") else p):
            self.assertEqual(config.parse_path("X", "~other/x"), Path("/home/other/x"))

    def test_env_path_records_the_problem_and_falls_back(self):
        saved = dict(config.CONFIG_PROBLEMS)
        self.addCleanup(lambda: (config.CONFIG_PROBLEMS.clear(), config.CONFIG_PROBLEMS.update(saved)))
        with mock.patch.dict(os.environ, {"AI_TUTOR_TEST_PATH": "~Nobody/x"}):
            got = config.env_path("AI_TUTOR_TEST_PATH", default=Path("/fallback"))
        self.assertEqual(got, Path("/fallback"))
        self.assertIn("AI_TUTOR_TEST_PATH is not a usable path ('~Nobody/x')", config.CONFIG_PROBLEMS["AI_TUTOR_TEST_PATH"])
        with self.assertRaises(config.ConfigError):
            config.ensure_valid()
        config.ensure_valid(("AI_TUTOR_TEST_PATH",))          # ignorable (agent_policy --context-dir override)

    def test_importing_config_without_the_variables_is_unaffected(self):
        self.assertEqual(config.CONFIG_PROBLEMS, {})
        self.assertIsNone(config.CONTEXT_DIR)
        config.ensure_valid()


# --------------------------------------------------------------------------- entry points (subprocess)

def run_py(args: list[str], home: Path, timeout: int = 180, **env_extra) -> subprocess.CompletedProcess:
    env = {
        "HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1",
        "AI_TUTOR_ENV_FILE": os.devnull,
        "AI_TUTOR_STATE_DIR": str(home / "state"), "AI_TUTOR_AGENT_DIR": str(home / "agents-out"),
        "AI_TUTOR_MODELS_DIR": str(home / "models"),
        "XDG_CONFIG_HOME": str(home / ".config"), "XDG_STATE_HOME": str(home / ".state"),
    }
    env.update(env_extra)
    return subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=timeout, cwd=str(home))


class EntryPoints(TmpHome):
    TYPO = "~Projects/cv"

    def assertClean(self, r, rc):
        self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        self.assertNotIn("RuntimeError", r.stdout + r.stderr)

    def test_server_start_aborts_with_one_line(self):
        (self.home / "Projects" / "cv").mkdir(parents=True)
        r = run_py(["-m", "ai_tutor"], self.home, AI_TUTOR_CONTEXT_DIR=self.TYPO)
        self.assertClean(r, 2)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr.strip(),
                         "error: AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv'): '~Projects' means the home "
                         "of a user called 'Projects', and there is no such user. Did you mean '~/Projects/cv'?")
        self.assertFalse((self.home / "state").exists(), "no token / state may be created before the config is valid")

    def test_other_server_commands_refuse_too(self):
        for flag in ("--rotate-token", "--show-link"):
            with self.subTest(flag=flag):
                r = run_py(["-m", "ai_tutor", flag], self.home, AI_TUTOR_CONTEXT_DIR=self.TYPO)
                self.assertClean(r, 2)
                self.assertIn("is not a usable path", r.stderr)
                self.assertFalse((self.home / "state").exists())

    def test_server_start_nonexistent_and_file(self):
        r = run_py(["-m", "ai_tutor"], self.home, AI_TUTOR_CONTEXT_DIR=str(self.home / "nope"))
        self.assertClean(r, 2)
        self.assertIn(f"no such folder: {self.home / 'nope'}", r.stderr)
        f = self.home / "afile"
        f.write_text("x", encoding="utf-8")
        r = run_py(["-m", "ai_tutor"], self.home, AI_TUTOR_CONTEXT_DIR=str(f))
        self.assertClean(r, 2)
        self.assertIn("is a file, not a folder", r.stderr)

    def test_check_shows_a_fail_row_and_still_runs_the_other_checks(self):
        r = run_py(["-m", "ai_tutor", "--check"], self.home, AI_TUTOR_CONTEXT_DIR=self.TYPO,
                   AI_TUTOR_OPENCODE_BIN=str(self.home / "no" / "opencode"))
        self.assertClean(r, 1)
        rows = [ln for ln in r.stdout.splitlines() if ln.startswith("FAIL ")]
        self.assertTrue(any(ln.startswith("FAIL AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv')") for ln in rows), rows)
        self.assertTrue(any(ln.startswith("FAIL opencode binary: AI_TUTOR_OPENCODE_BIN points to a missing/non-executable "
                                          "file:") for ln in rows), rows)
        self.assertIn("speech recognition", r.stdout)                 # the other checks ran
        self.assertNotIn("context project: off", r.stdout)            # ... and it does not claim the feature is just off

    def test_check_reports_where_opencode_was_found(self):
        b = self.nvm("v22.3.0")
        self.nvm("v20.1.0")
        r = run_py(["-m", "ai_tutor", "--check"], self.home)
        self.assertClean(r, 1)                                         # (models / agent are not installed in the fake home)
        self.assertIn(f"ok   opencode binary: found via nvm: {b / 'opencode'}", r.stdout)

    def test_check_not_found_row(self):
        r = run_py(["-m", "ai_tutor", "--check"], self.home)
        row = next(ln for ln in r.stdout.splitlines() if ln.startswith("FAIL opencode binary:"))
        self.assertIn("not found on PATH or in the usual places - set AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode", row)
        self.assertIn("~/.nvm/versions/node/*/bin", row)

    def test_agent_install_aborts_without_writing(self):
        r = run_py(["-m", "ai_tutor.agent_policy", "install"], self.home, AI_TUTOR_CONTEXT_DIR=self.TYPO)
        self.assertClean(r, 2)
        self.assertTrue(r.stderr.startswith("error: AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv')"), r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1)
        self.assertFalse((self.home / "agents-out").exists())

    def test_agent_install_context_dir_option_is_validated_too(self):
        r = run_py(["-m", "ai_tutor.agent_policy", "install", "--context-dir", self.TYPO], self.home)
        self.assertClean(r, 2)
        self.assertIn("--context-dir is not a usable path ('~Projects/cv')", r.stderr)
        self.assertFalse((self.home / "agents-out").exists())

    def test_agent_install_with_a_good_value_still_works(self):
        ctx = self.home / "notes"
        ctx.mkdir()
        # (tmp dir may sit too close to the root for the policy; only require: no config error, no traceback)
        r = run_py(["-m", "ai_tutor.agent_policy", "render"], self.home, AI_TUTOR_CONTEXT_DIR="~/notes")
        self.assertNotIn("Traceback", r.stderr)
        self.assertNotIn("is not a usable path", r.stderr)

    def test_config_module_check(self):
        r = run_py(["-m", "ai_tutor.config"], self.home)
        self.assertClean(r, 0)
        r = run_py(["-m", "ai_tutor.config"], self.home, AI_TUTOR_CONTEXT_DIR=self.TYPO)
        self.assertClean(r, 2)

    def test_the_other_path_settings_share_the_same_parser(self):
        for var in ("AI_TUTOR_MODELS_DIR", "AI_TUTOR_STATE_DIR", "AI_TUTOR_AGENT_DIR", "AI_TUTOR_OPENCODE_BIN",
                    "AI_TUTOR_WEB_DIR", "AI_TUTOR_OPENCODE_SERVICE", "AI_TUTOR_HOME"):
            with self.subTest(var=var):
                r = run_py(["-m", "ai_tutor", "--rotate-token"], self.home, **{var: "~Nobody/x"})
                self.assertClean(r, 2)
                self.assertTrue(r.stderr.startswith(f"error: {var} is not a usable path ('~Nobody/x'): '~Nobody' means "
                                                    "the home of a user called 'Nobody'"), r.stderr)

    def test_legacy_names_are_reported_under_their_own_name(self):
        r = run_py(["-m", "ai_tutor", "--rotate-token"], self.home, AI_TUTOR_MODELS_DIR="", AL_VOICE_MODELS="~Nobody/m")
        self.assertIn("AL_VOICE_MODELS is not a usable path", r.stderr)

    def test_download_models_reports_a_typo_cleanly(self):
        r = run_py([str(ROOT / "scripts" / "download_models.py"), "--models-dir", "~Nobody/m", "--list"], self.home)
        self.assertClean(r, 0)                                         # --list needs no folder
        r = run_py([str(ROOT / "scripts" / "download_models.py"), "--verify"], self.home, AI_TUTOR_MODELS_DIR="~Nobody/m")
        self.assertClean(r, 2)
        self.assertIn("AI_TUTOR_MODELS_DIR is not a usable path ('~Nobody/m')", r.stderr)

    def test_scripts_are_valid_bash(self):
        for s in ("setup.sh", "install-service.sh"):
            r = subprocess.run(["bash", "-n", str(ROOT / "scripts" / s)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


class InstallServiceUnit(TmpHome):
    """scripts/install-service.sh --dry-run: the unit's PATH must contain the folder of the binary that was found
    (also under nvm, in a shell that has not loaded nvm)."""

    def dry_run(self, **extra):
        venv = self.home / "venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "python").symlink_to(os.path.realpath(sys.executable))
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT / "src"),
               "PYTHONDONTWRITEBYTECODE": "1", "AI_TUTOR_ENV_FILE": os.devnull, **extra}
        return subprocess.run(["bash", str(ROOT / "scripts" / "install-service.sh"), "--dry-run", "--venv", str(venv)],
                              env=env, capture_output=True, text=True, timeout=60)

    @staticmethod
    def unit_path(r) -> list[str]:
        line = next(ln for ln in r.stdout.splitlines() if ln.startswith("Environment=PATH="))
        return line.split("=", 2)[2].split(":")

    def test_unit_path_has_the_nvm_folder_newest_version(self):
        self.nvm("v20.1.0")
        new = self.nvm("v22.3.0")
        r = self.dry_run()
        self.assertEqual(r.returncode, 0, r.stderr)
        parts = self.unit_path(r)
        self.assertIn(str(new), parts)
        self.assertNotIn(str(self.home / ".nvm" / "versions" / "node" / "v20.1.0" / "bin"), parts)
        self.assertEqual(r.stderr, "")

    def test_unit_path_has_the_folder_of_an_explicit_bin(self):
        exe = make_exe(self.home / "tools" / "bin" / "opencode")
        r = self.dry_run(AI_TUTOR_OPENCODE_BIN=str(exe))
        self.assertIn(str(exe.parent), self.unit_path(r))

    def test_unit_restarts_on_a_clean_exit_and_has_the_documented_name(self):
        # the page's "Restart server" button exits with code 0; only Restart=always (not on-failure) brings the service back
        r = self.dry_run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"(?m)^Restart=always$")
        self.assertRegex(r.stdout, r"(?m)^RestartSec=\d+$")
        self.assertIn("journalctl --user -u ai-tutor -f", r.stdout)               # default unit name = ai-tutor.service
        self.assertIn("scripts/install-service.sh", (ROOT / "docs" / "operations.md").read_text(encoding="utf-8"))

    def test_not_found_warns_but_still_writes_the_unit(self):
        r = self.dry_run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARNING: opencode not found", r.stderr)
        self.assertIn("ExecStart=", r.stdout)


if __name__ == "__main__":
    unittest.main()
