"""Import this FIRST in every test module: it makes the tests independent of the developer's own
configuration (persona, context project, agent name, TTS default ...), which ai_tutor.config reads at import time.

Kept: AI_TUTOR_HOME, AI_TUTOR_MODELS_DIR (so the real-engine tests find the downloaded models), also from `.env`.
"""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_KEEP = {"AI_TUTOR_HOME", "AI_TUTOR_MODELS_DIR", "AL_VOICE_MODELS"}

# 1) models dir may come from the real .env: read just that key
_env_file = Path(os.environ.get("AI_TUTOR_ENV_FILE") or ROOT / ".env")
if _env_file.is_file():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _m = re.match(r"\s*(AI_TUTOR_MODELS_DIR|AI_TUTOR_HOME)\s*=\s*(.*?)\s*$", _line)
        if _m and _m.group(1) not in os.environ:
            os.environ[_m.group(1)] = _m.group(2).strip("\"'")

# 2) drop every other tunable, then stop config from reading .env
for _k in list(os.environ):
    if (_k.startswith("AI_TUTOR_") or _k.startswith("AL_VOICE_")) and _k not in _KEEP:
        del os.environ[_k]
os.environ["AI_TUTOR_ENV_FILE"] = os.devnull
