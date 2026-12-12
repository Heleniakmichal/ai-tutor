#!/usr/bin/env python3
"""Tests for ai_tutor.prompts (persona, modes, optional context project) and ai_tutor.config (env handling).

Run:  .venv/bin/python -m unittest tests/test_prompts_config.py -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import config, prompts  # noqa: E402
from ai_tutor.agent_policy import git_prefix  # noqa: E402

CTX = Path("/srv/example-notes")      # only used for text; the prompt builders never touch the disk


class PromptTests(unittest.TestCase):
    def test_default_has_no_context_project(self):
        self.assertIsNone(config.CONTEXT_DIR)
        p = prompts.build_prompt("hi")
        self.assertNotIn("CONTEXT PROJECT", p)
        self.assertNotIn("/srv/", p)

    def test_tutor_style_rules(self):
        p = prompts.build_prompt("hi")
        for needle in ("1-3 short sentences", "ENGLISH", "contractions", "follow-up question", "Oh nice!",
                       "Hmm, interesting", "Polish", "No markdown", "match them", "READ-ONLY"):
            self.assertIn(needle, p)
        self.assertTrue(p.endswith("Learner: hi"))

    def test_modes(self):
        self.assertEqual(prompts.MODES, ("chat", "tutor", "strict", "interview"))
        self.assertEqual(prompts.normalize_mode(None), "tutor")
        self.assertEqual(prompts.normalize_mode("STRICT"), "strict")
        self.assertEqual(prompts.normalize_mode("bogus"), "tutor")
        self.assertEqual(prompts.normalize_mode(None, "0"), "chat")
        self.assertEqual(prompts.normalize_mode(None, "1"), "tutor")
        self.assertEqual(prompts.normalize_mode(False), "chat")
        self.assertIn("MODE: CHAT", prompts.build_prompt("x", "chat"))
        self.assertNotIn("Quick tip", prompts.build_prompt("x", "chat"))
        self.assertIn("MODE: STRICT", prompts.build_prompt("x", "strict"))
        self.assertIn("Quick tip", prompts.build_prompt("x", "tutor"))

    def test_interview_without_context_asks_for_a_pitch(self):
        p = prompts.build_prompt("start", "interview")
        self.assertIn("MODE: INTERVIEW", p)
        self.assertNotIn("MODE: TUTOR", p)
        self.assertIn("one-minute pitch", p)
        for needle in ("ONE question per turn", "CONTENT", "Better:", "1-3 short sentences", "never repeat a topic"):
            self.assertIn(needle, p)

    def test_context_project_is_described_read_only_in_every_mode(self):
        for mode in prompts.MODES:
            p = prompts.build_prompt("hi", mode, context_dir=CTX)
            self.assertIn(CTX.as_posix(), p, mode)
            self.assertIn("NEVER change it", p, mode)
            self.assertIn(f"{git_prefix(CTX.as_posix())} status", p, mode)
            self.assertIn("normal coding session", p, mode)

    def test_interview_with_context_reads_cv_and_prep_files_if_present(self):
        p = prompts.build_prompt("start", "interview", context_dir=CTX)
        self.assertIn("MODE: INTERVIEW", p)
        self.assertIn("CV and interview-preparation files", p)
        self.assertIn("if any", p)
        self.assertNotIn("one-minute pitch", p)
        self.assertIn("ONE question per turn", p)

    def test_context_prompt_off_is_empty(self):
        self.assertEqual(prompts.context_prompt(None), "")


class ConfigTests(unittest.TestCase):
    def test_env_prefers_new_name_then_legacy_then_default(self):
        names = ("AI_TUTOR_TEST_X", "AL_VOICE_TEST_X")
        for n in names:
            os.environ.pop(n, None)
        try:
            self.assertEqual(config.env(*names, default="d"), "d")
            os.environ["AL_VOICE_TEST_X"] = "legacy"
            self.assertEqual(config.env(*names, default="d"), "legacy")
            os.environ["AI_TUTOR_TEST_X"] = "new"
            self.assertEqual(config.env(*names, default="d"), "new")
            os.environ["AI_TUTOR_TEST_X"] = "  "
            self.assertEqual(config.env(*names, default="d"), "legacy")      # blank = unset
        finally:
            for n in names:
                os.environ.pop(n, None)

    def test_env_int_float_fall_back_on_garbage(self):
        os.environ["AI_TUTOR_TEST_N"] = "abc"
        try:
            self.assertEqual(config.env_int("AI_TUTOR_TEST_N", default=7), 7)
            self.assertEqual(config.env_float("AI_TUTOR_TEST_N", default=0.5), 0.5)
            os.environ["AI_TUTOR_TEST_N"] = "12"
            self.assertEqual(config.env_int("AI_TUTOR_TEST_N", default=7), 12)
        finally:
            os.environ.pop("AI_TUTOR_TEST_N", None)

    def test_dotenv_parses_and_never_overrides_the_real_environment(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / ".env"
            f.write_text('# comment\nAI_TUTOR_TEST_A=one\nAI_TUTOR_TEST_B="two words"\nAI_TUTOR_TEST_C=three # note\n'
                         'AI_TUTOR_TEST_D=from-file\nnot a line\nlower=case\n', encoding="utf-8")
            os.environ["AI_TUTOR_TEST_D"] = "from-env"
            try:
                config._load_dotenv(f)
                self.assertEqual(os.environ["AI_TUTOR_TEST_A"], "one")
                self.assertEqual(os.environ["AI_TUTOR_TEST_B"], "two words")
                self.assertEqual(os.environ["AI_TUTOR_TEST_C"], "three")
                self.assertEqual(os.environ["AI_TUTOR_TEST_D"], "from-env")
                self.assertNotIn("lower", os.environ)
            finally:
                for k in ("A", "B", "C", "D"):
                    os.environ.pop(f"AI_TUTOR_TEST_{k}", None)

    def test_model_ids_are_validated_before_they_reach_a_command_line(self):
        self.assertEqual(config._model_id("claude-agent/sonnet", "x"), "claude-agent/sonnet")
        self.assertEqual(config._model_id("provider/model#high", "x"), "provider/model#high")
        for bad in ("--auto", "a b", "a;b", "$(x)", "", None, "-m"):
            self.assertEqual(config._model_id(bad, "fallback"), "fallback", bad)

    def test_defaults_are_repo_relative_and_context_is_off(self):
        self.assertEqual(config.STATE_DIR, config.HOME_DIR / "state")
        self.assertEqual(config.WEB_DIR, config.HOME_DIR / "web")
        self.assertEqual(config.DEFAULT_PORT, 8765)
        self.assertEqual(config.AGENT_NAME, "ai-tutor-voice")
        self.assertEqual(config.TTS_DEFAULT, "kokoro:af_heart")
        self.assertEqual(config.STT_MODEL, "small.en")
        self.assertIsNone(config.CONTEXT_DIR)


if __name__ == "__main__":
    unittest.main()
