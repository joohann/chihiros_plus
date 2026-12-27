"""Backend texts: language choice, fallback and placeholders."""
from __future__ import annotations

from chihiros_plus.messages import Messages


def test_language_with_region_and_placeholders():
    text = Messages.load("nl-NL", "App").msg("alert_unreachable", name="Tank", minutes=10)
    assert text == "Tank is al 10 minuten niet bereikbaar via Bluetooth."


def test_unknown_or_odd_language_falls_back_to_english():
    for language in ("xx", None, "../../secrets"):
        assert Messages.load(language).msg("alert_back", name="Tank") == "Tank is reachable again."


def test_app_name_is_filled_in():
    assert Messages.load("en", "My App").msg("alert_title") == "My App"
