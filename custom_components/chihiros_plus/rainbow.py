"""Rainbow manual overlay: pure renderer and parameter helpers.

The rainbow is a manual override like maintenance: while it is active the
coordinator serves its colour instead of the selected program. The program,
schedule and treatment keep running underneath, so stopping the overlay and
expiring its duration both fall straight back to the current schedule.

No Home Assistant imports here, so rendering and persistence are unit-testable.
"""
from __future__ import annotations

import colorsys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .protocol import RGBW

# Current HA-automation defaults: one full hue cycle per minute, a 1 s step,
# full brightness and two hours. Ranges mirror the old input_number helpers.
DEFAULT_CYCLE_SECONDS = 60
DEFAULT_STEP_SECONDS = 1
DEFAULT_BRIGHTNESS = 100
DEFAULT_DURATION_MINUTES = 120

CYCLE_SECONDS_RANGE = (10, 600)
STEP_SECONDS_RANGE = (1, 10)
BRIGHTNESS_RANGE = (1, 100)
DURATION_MINUTES_RANGE = (5, 480)


def _clamp(value: Any, bounds: tuple[int, int], default: int) -> int:
    try:
        number = round(float(value))
    except (TypeError, ValueError):
        return default
    return max(bounds[0], min(bounds[1], number))


@dataclass(frozen=True, slots=True)
class RainbowParams:
    """User-tunable rainbow parameters (persisted in the entry options)."""

    cycle_seconds: int = DEFAULT_CYCLE_SECONDS
    step_seconds: int = DEFAULT_STEP_SECONDS
    brightness: int = DEFAULT_BRIGHTNESS
    duration_minutes: int = DEFAULT_DURATION_MINUTES

    def as_dict(self) -> dict[str, int]:
        return {
            "cycle_seconds": self.cycle_seconds,
            "step_seconds": self.step_seconds,
            "brightness": self.brightness,
            "duration_minutes": self.duration_minutes,
        }


def params_from_options(options: Mapping[str, Any] | None) -> RainbowParams:
    """Read (and clamp) the rainbow key from config-entry options."""
    raw = options if options is not None else {}
    if isinstance(raw, Mapping) and "rainbow" in raw:
        raw = raw.get("rainbow") or {}
    if not isinstance(raw, Mapping):
        raw = {}
    return RainbowParams(
        cycle_seconds=_clamp(
            raw.get("cycle_seconds"), CYCLE_SECONDS_RANGE, DEFAULT_CYCLE_SECONDS
        ),
        step_seconds=_clamp(
            raw.get("step_seconds"), STEP_SECONDS_RANGE, DEFAULT_STEP_SECONDS
        ),
        brightness=_clamp(
            raw.get("brightness"), BRIGHTNESS_RANGE, DEFAULT_BRIGHTNESS
        ),
        duration_minutes=_clamp(
            raw.get("duration_minutes"),
            DURATION_MINUTES_RANGE,
            DEFAULT_DURATION_MINUTES,
        ),
    )


def params_with_changes(params: RainbowParams, changes: Mapping[str, Any]) -> RainbowParams:
    """Return params with only the supplied fields changed and clamped."""
    merged = params.as_dict()
    for key in merged:
        if key in changes and changes[key] is not None:
            merged[key] = changes[key]
    return params_from_options(merged)


def render(elapsed_seconds: float, params: RainbowParams) -> RGBW:
    """Colour for ``elapsed_seconds`` after the rainbow started.

    Uses wall-clock time, not a tick counter, so a slow or skipped timer tick
    does not speed up or freeze the hue cycle. The white channel stays off.
    """
    cycle = max(1, params.cycle_seconds)
    hue = (max(0.0, elapsed_seconds) % cycle) / cycle
    red, green, blue = colorsys.hsv_to_rgb(hue, 1.0, params.brightness / 100)
    return RGBW(
        max(0, min(100, round(red * 100))),
        max(0, min(100, round(green * 100))),
        max(0, min(100, round(blue * 100))),
        0,
    )


def remaining_seconds(
    started: datetime, duration_minutes: int, now: datetime
) -> float:
    """Seconds left before the rainbow returns to the schedule (may be <= 0)."""
    return (
        started + timedelta(minutes=max(1, duration_minutes)) - now
    ).total_seconds()
