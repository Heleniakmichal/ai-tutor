#!/usr/bin/env python3
"""Tests for ai_tutor.speech_text (speech text prep), ai_tutor.tts (voice catalog + engines).

Run:  .venv/bin/python -m unittest tests/test_text_tts.py -v
The "RealSynthesis" tests need the downloaded voices (scripts/setup.sh) and are skipped without them.
"""
from __future__ import annotations

import io
import sys
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import speech_text as vt  # noqa: E402
from ai_tutor import stt as voice_io  # noqa: E402
from ai_tutor import tts as voice_tts  # noqa: E402

P = vt.prepare_for_speech


class NumberWords(unittest.TestCase):
    def test_int_to_words(self):
        for n, w in [(0, "zero"), (7, "seven"), (13, "thirteen"), (21, "twenty one"), (100, "one hundred"),
                     (101, "one hundred one"), (1999, "one thousand nine hundred ninety nine"),
                     (2500000, "two million five hundred thousand"), (-4, "minus four")]:
            self.assertEqual(vt.int_to_words(n), w)

    def test_ordinals(self):
        for n, w in [(1, "first"), (2, "second"), (3, "third"), (5, "fifth"), (9, "ninth"), (12, "twelfth"),
                     (20, "twentieth"), (21, "twenty first"), (100, "one hundredth"), (4, "fourth")]:
            self.assertEqual(vt.ordinal_words(n), w)

    def test_years(self):
        self.assertEqual(vt.year_to_words(1999), "nineteen ninety nine")
        self.assertEqual(vt.year_to_words(1905), "nineteen oh five")
        self.assertEqual(vt.year_to_words(1900), "nineteen hundred")
        self.assertEqual(vt.year_to_words(2005), "two thousand five")
        self.assertEqual(vt.year_to_words(2000), "two thousand")
        self.assertEqual(vt.year_to_words(2024), "twenty twenty four")
        self.assertEqual(vt.year_to_words(2010), "twenty ten")


class Prepare(unittest.TestCase):
    def test_plain_text_untouched(self):
        s = "Oh nice, that sounds like a great weekend! What did you do?"
        self.assertEqual(P(s), s)

    def test_numbers_money_percent(self):
        self.assertEqual(P("I have 3 cats and 12 dogs."), "I have three cats and twelve dogs.")
        self.assertEqual(P("It costs $5.50."), "It costs five dollars fifty.")
        self.assertEqual(P("Only $1 and £2 and 3 euros."), "Only one dollar and two pounds and three euros.")
        self.assertEqual(P("About 1,200 people, 50% sure."), "About one thousand two hundred people, fifty percent sure.")
        self.assertEqual(P("Pi is 3.14."), "Pi is three point one four.")
        self.assertEqual(P("Version 1.2.3 is out."), "Version one point two point three is out.")
        self.assertEqual(P("That is 5-10 minutes."), "That is five to ten minutes.")

    def test_time_dates_years(self):
        self.assertEqual(P("Meet at 10:30 or 9:00 pm."), "Meet at ten thirty or nine p m.")
        self.assertEqual(P("At 7:05 sharp, 14:00 too."), "At seven oh five sharp, fourteen o'clock too.")
        self.assertEqual(P("In 2024 I moved. In 1999 too."), "In twenty twenty four I moved. In nineteen ninety nine too.")
        self.assertEqual(P("My 1st, 2nd and 21st try."), "My first, second and twenty first try.")
        self.assertIn("nineteen nineties", P("Music of the 1990s."))
        self.assertIn("two thousand five was", P("2005 was fun."))
        self.assertEqual(P("From 2020-2024."), "From twenty twenty to twenty twenty four.")

    def test_units(self):
        self.assertEqual(P("10 kg and 1 km and 5 km."), "ten kilograms and one kilometer and five kilometers.")
        self.assertEqual(P("It is 25°C."), "It is twenty five degrees Celsius.")
        self.assertEqual(P("About 5-10 km."), "About five to ten kilometers.")

    def test_abbreviations(self):
        self.assertEqual(P("Dr. Smith, e.g. a vet."), "Doctor Smith, for example, a vet.")
        self.assertEqual(P("Apples, etc. are nice."), "Apples, et cetera are nice.")
        self.assertEqual(P("Apples, etc. Then more."), "Apples, et cetera. Then more.")
        self.assertEqual(P("It's the AI of the UK."), "It's the A I of the U K.")
        self.assertEqual(P("Cats vs dogs."), "Cats versus dogs.")

    def test_urls_emails_symbols(self):
        self.assertEqual(P("See https://example.com/a?b=1."), "See a link.")
        self.assertEqual(P("Mail me at jan.k@example.com now."), "Mail me at an email address now.")
        self.assertEqual(P("Open example.com/page please."), "Open example dot com please.")
        self.assertEqual(P("Tom & Jerry"), "Tom and Jerry")
        self.assertEqual(P("2 + 2 = 4"), "two plus two equals four")
        self.assertEqual(P("he/she can"), "he or she can")
        self.assertEqual(P("Open 24/7."), "Open twenty four seven.")
        for sym in "*_#^|\\<>`~":
            self.assertNotIn(sym, P(f"hello {sym} there {sym}world"))

    def test_emoji_and_dashes(self):
        self.assertEqual(P("Great job! 🎉👍 Keep it up."), "Great job! Keep it up.")
        self.assertEqual(P("Well — maybe… not."), "Well, maybe, not.")
        self.assertEqual(P("Heart ❤️ and 👩‍💻 done"), "Heart and done")
        self.assertEqual(P("Wait (really?) ok"), "Wait, really? ok")

    def test_quotes_in_tutor_tips(self):
        self.assertEqual(P("Quick tip: we say 'I went', not 'I goed'."), "Quick tip: we say I went, not I goed.")
        self.assertEqual(P('Say "I went" instead.'), "Say I went instead.")
        self.assertEqual(P("Don't worry, it's fine."), "Don't worry, it's fine.")
        self.assertEqual(P("Curly ‘quotes’ and “this”."), "Curly quotes and this.")

    def test_phone_and_edge_cases(self):
        self.assertTrue(P("Call +48 600 123 456.").startswith("Call plus four eight"))
        self.assertEqual(P("Buy 007 tickets"), "Buy zero zero seven tickets")
        self.assertEqual(P(""), "")
        self.assertEqual(P(None), "")
        self.assertEqual(P("   "), "")
        self.assertEqual(P("?!..."), "?")  # nothing speakable survives; no crash

    def test_never_leaves_digits_or_odd_symbols_in_normal_reply(self):
        s = "Nice! You said 3 things: 1) coffee, 2) tea & 3) water — about 20% of 1,500 ml, at 6:15 am."
        out = P(s)
        self.assertFalse(any(c.isdigit() for c in out), out)
        for sym in "&%)":
            self.assertNotIn(sym, out)


class Catalog(unittest.TestCase):
    def test_ids_unique_and_well_formed(self):
        ids = [v.id for v in voice_tts.CATALOG]
        self.assertEqual(len(ids), len(set(ids)))
        for v in voice_tts.CATALOG:
            self.assertEqual(v.id, f"{v.engine}:{v.name}")
            self.assertIn(v.engine, ("kokoro", "piper", "supertonic"))

    def test_resolve_falls_back(self):
        if not voice_tts.available_voices():
            self.skipTest("no voice installed")
        d = voice_tts.default_voice()
        self.assertTrue(d.installed)
        self.assertEqual(voice_tts.resolve("nope:nope"), d)
        self.assertEqual(voice_tts.resolve(None), d)
        self.assertEqual(voice_tts.resolve("../../etc/passwd"), d)

    def test_fallback_voice_listed_as_option(self):
        if not voice_tts.available_voices():
            self.skipTest("no voice installed (run scripts/setup.sh)")
        ids = [v.id for v in voice_tts.available_voices()]
        self.assertIn(voice_tts.FALLBACK_ID, ids)

    def test_fallback_and_default_are_catalog_voices(self):
        self.assertIn(voice_tts.DEFAULT_ID, [v.id for v in voice_tts.CATALOG])
        self.assertIn(voice_tts.FALLBACK_ID, [v.id for v in voice_tts.CATALOG])


class FallbackVoiceSwitch(unittest.TestCase):
    """AI_TUTOR_FALLBACK_VOICE: a Piper voice name or a full id; the default stays en_US-lessac-medium."""

    def cfg(self, **env):
        import os
        import subprocess
        e = {k: v for k, v in os.environ.items() if not k.startswith(("AI_TUTOR_", "AL_VOICE_"))}
        e.update(env, AI_TUTOR_ENV_FILE=os.devnull, PYTHONPATH=str(ROOT / "src"))
        r = subprocess.run([sys.executable, "-c", "from ai_tutor import tts; print(tts.FALLBACK_ID)"],
                           capture_output=True, text=True, env=e)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_default_is_unchanged(self):
        self.assertEqual(self.cfg(), "piper:en_US-lessac-medium")

    def test_bare_name_full_id_and_legacy_name(self):
        self.assertEqual(self.cfg(AI_TUTOR_FALLBACK_VOICE="en_GB-alba-medium"), "piper:en_GB-alba-medium")
        self.assertEqual(self.cfg(AI_TUTOR_FALLBACK_VOICE="piper:en_GB-cori-high"), "piper:en_GB-cori-high")
        self.assertEqual(self.cfg(AI_TUTOR_FALLBACK_TTS="piper:en_GB-alba-medium"), "piper:en_GB-alba-medium")
        self.assertEqual(self.cfg(AI_TUTOR_FALLBACK_VOICE="en_GB-cori-high", AI_TUTOR_FALLBACK_TTS="piper:en_GB-alba-medium"),
                         "piper:en_GB-cori-high")                                   # the new name wins

    def test_junk_falls_back_to_the_default(self):
        for bad in ("../../etc/passwd", "piper:", "x y", "evil:voice;rm", "a" * 100):
            with self.subTest(bad=bad):
                self.assertEqual(self.cfg(AI_TUTOR_FALLBACK_VOICE=bad), "piper:en_US-lessac-medium")

    def test_every_permissive_voice_is_in_catalog_and_manifest(self):
        import json
        m = json.loads((ROOT / "scripts" / "models.manifest.json").read_text(encoding="utf-8"))
        ids = {v.id for v in voice_tts.CATALOG}
        for name in ("en_GB-alba-medium", "en_GB-cori-high"):
            self.assertIn("piper:" + name, ids)
            files = [f for f in m["files"] if f["set"] == "piper:" + name]
            self.assertEqual(len(files), 2)
            for f in files:
                self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(f["url"].startswith("https://huggingface.co/rhasspy/piper-voices/resolve/"))

    def test_download_script_swaps_the_default_piper_set(self):
        import importlib.util
        import json
        spec = importlib.util.spec_from_file_location("dl", ROOT / "scripts" / "download_models.py")
        dl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dl)
        sets = json.loads((ROOT / "scripts" / "models.manifest.json").read_text(encoding="utf-8"))["sets"]
        self.assertEqual(dl.default_sets(sets, None), ["whisper-small.en", "kokoro", "piper:en_US-lessac-medium"])
        self.assertEqual(dl.default_sets(sets, dl.fallback_set("en_GB-alba-medium")),
                         ["whisper-small.en", "kokoro", "piper:en_GB-alba-medium"])
        self.assertEqual(dl.default_sets(sets, "piper:en_GB-cori-high")[-1], "piper:en_GB-cori-high")
        self.assertEqual(dl.fallback_set("piper:x"), "piper:x")


class RealSynthesis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ok, why = voice_tts.available()
        if not ok:
            raise unittest.SkipTest(why)

    def _check(self, voice_id, text="Oh nice, that sounds like a great weekend!"):
        wav, dur = voice_tts.synth_wav(text, voice_id)
        with wave.open(io.BytesIO(wav), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            frames = wf.getnframes() / wf.getframerate()
        self.assertAlmostEqual(frames, dur, places=1)
        self.assertGreater(dur, 1.5)
        self.assertLess(dur, 8)

    def test_piper_voice(self):
        piper = [v.id for v in voice_tts.available_voices() if v.engine == "piper"]
        if not piper:
            self.skipTest("no Piper voice installed")
        self._check(piper[0])

    def test_kokoro_voice(self):
        if "kokoro:af_heart" not in [v.id for v in voice_tts.available_voices()]:
            self.skipTest("kokoro not installed")
        self._check("kokoro:af_heart")
        self._check("kokoro:bf_emma")

    def test_supertonic_voice(self):
        if "supertonic:F1" not in [v.id for v in voice_tts.available_voices()]:
            self.skipTest("supertonic not installed (requirements-optional.txt + model set supertonic-3)")
        self._check("supertonic:F1")

    def test_empty_text_rejected(self):
        with self.assertRaises(voice_io.VoiceError):
            voice_tts.synth_wav("  ")


if __name__ == "__main__":
    unittest.main()
