"""Backend texts (notifications, pushes) from the panel's language files.

One flat file per language, shared with the panel: frontend/translations/.
English is the source and the fallback, per key. No Home Assistant import, so
it can be unit-tested; loading reads files and belongs in the executor.
"""
from __future__ import annotations

import json
from pathlib import Path

_DIR = Path(__file__).parent / "frontend" / "translations"
_FALLBACK = "en"


class Messages:
    """Texts for one language; missing keys fall back to English."""

    def __init__(self, texts: dict[str, str], app: str = "") -> None:
        self._texts = texts
        self._app = app

    @classmethod
    def load(cls, language: str | None, app: str = "") -> Messages:
        """Read the files. Blocking: call from the executor."""
        texts = _read(_FALLBACK)
        lang = (language or _FALLBACK).lower().replace("_", "-").split("-")[0]
        if lang != _FALLBACK:
            texts |= {k: v for k, v in _read(lang).items() if v}
        return cls(texts, app)

    def msg(self, key: str, **values: object) -> str:
        """The text for ``key`` with its ``{placeholders}`` filled in."""
        text = self._texts.get(key, key)
        for name, value in {"app": self._app, **values}.items():
            text = text.replace(f"{{{name}}}", str(value))
        return text


def _read(language: str) -> dict[str, str]:
    if not language.isalpha():
        return {}
    try:
        return json.loads((_DIR / f"{language}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
