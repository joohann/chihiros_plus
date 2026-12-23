"""Rainbow overlay helpers: parameters, rendering and remaining time."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from chihiros_plus.rainbow import (
    DEFAULT_BRIGHTNESS,
    DEFAULT_CYCLE_SECONDS,
    DEFAULT_DURATION_MINUTES,
    DEFAULT_STEP_SECONDS,
    RainbowParams,
    params_from_options,
    params_with_changes,
    remaining_seconds,
    render,
)


def test_defaults_match_old_automation():
    params = params_from_options({})
    assert params == RainbowParams(
        cycle_seconds=DEFAULT_CYCLE_SECONDS,
        step_seconds=DEFAULT_STEP_SECONDS,
        brightness=DEFAULT_BRIGHTNESS,
        duration_minutes=DEFAULT_DURATION_MINUTES,
    )


def test_missing_or_broken_options_fall_back_to_defaults():
    params = params_from_options({"rainbow": {"cycle_seconds": "oops", "brightness": None}})
    assert params.cycle_seconds == DEFAULT_CYCLE_SECONDS
    assert params.brightness == DEFAULT_BRIGHTNESS


def test_options_are_clamped():
    params = params_from_options(
        {
            "rainbow": {
                "cycle_seconds": 1,
                "step_seconds": 99,
                "brightness": 0,
                "duration_minutes": 9999,
            }
        }
    )
    assert (params.cycle_seconds, params.step_seconds) == (10, 10)
    assert (params.brightness, params.duration_minutes) == (1, 480)


def test_partial_update_keeps_other_fields():
    base = RainbowParams(cycle_seconds=30, step_seconds=2, brightness=40, duration_minutes=15)
    updated = params_with_changes(base, {"brightness": 80})
    assert updated == RainbowParams(30, 2, 80, 15)


def test_render_starts_at_red_and_cycles():
    params = RainbowParams(cycle_seconds=60, brightness=100)
    assert render(0, params).as_tuple() == (100, 0, 0, 0)
    assert render(30, params).as_tuple() == (0, 100, 100, 0)
    # One full cycle later the hue is back at red; white is never used.
    assert render(120, params) == render(0, params)
    assert render(10, params).w == 0


def test_render_brightness_scales_channels():
    params = RainbowParams(cycle_seconds=60, brightness=50)
    assert render(0, params).as_tuple()[0] == 50
    assert render(30, params).as_tuple() == (0, 50, 50, 0)


def test_render_uses_elapsed_time_not_tick_count():
    params = RainbowParams(cycle_seconds=60)
    # A skipped tick must not freeze or speed up the hue cycle.
    assert render(15, params) != render(0, params)


def test_remaining_seconds_counts_down_and_can_expire():
    start = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    assert remaining_seconds(start, 10, start) == 600
    assert remaining_seconds(start, 10, start + timedelta(minutes=4)) == 360
    assert remaining_seconds(start, 10, start + timedelta(minutes=11)) == -60


def test_remaining_seconds_respects_minimum_duration():
    start = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
    assert remaining_seconds(start, 0, start) == 60
