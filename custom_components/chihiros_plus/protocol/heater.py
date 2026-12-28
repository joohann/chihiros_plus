"""Read what a Chihiros heater reports. Decoding only: there are no commands.

The one frame that goes to a heater is the shared status query (see
``commands.query_status``). Layouts come from TheMicDiet/chihiros-led-control,
where they were checked against captures of a real Heater Pro (DYHET).

These notifications carry no valid checksum, so a frame is recognised by its
header, mode and exact length, and impossible values are ignored.
"""
from __future__ import annotations

from dataclasses import dataclass

_HEADER = 0x5B
_MEASUREMENT = 0x25
_STATUS = 0x0A
_POWER = 0x0B

MAX_TEMPERATURE = 60.0
MAX_POWER = 2000

# Bit -> alarm. The names double as translation keys (panel: alarm_<name>).
ALARMS: dict[int, str] = {
    0x01: "insufficient_water",
    0x02: "power_too_low",
    0x04: "water_overheat",
    0x08: "needs_cleaning",
    0x10: "exceeds_protection_temperature",
    0x20: "heating_failure",
    0x40: "sensor_failure",
    0x80: "unknown",  # never seen: say so instead of hiding it
}


@dataclass(frozen=True, slots=True)
class HeaterMeasurement:
    """Water temperature (°C) and the power it draws right now (W)."""

    temperature: float
    power: int


@dataclass(frozen=True, slots=True)
class HeaterPower:
    """The power it is set to (W) and how long it has heated in total (s)."""

    configured_power: int
    heating_seconds: int


@dataclass(frozen=True, slots=True)
class HeaterStatus:
    """Hours since the last cleaning reset, and the active alarms."""

    hours_since_cleaning: int
    alarms: tuple[str, ...]


HeaterFrame = HeaterMeasurement | HeaterPower | HeaterStatus


def parse_heater_frame(data: bytes) -> HeaterFrame | None:
    """Decode one notification, or None when it is not one we understand."""
    if len(data) < 7 or data[0] != _HEADER:
        return None
    mode, size = data[5], len(data)
    if mode == _MEASUREMENT and size == 13:
        power = int.from_bytes(data[6:8], "big")
        temperature = int.from_bytes(data[10:12], "big") / 10
        if power > MAX_POWER or not 0 < temperature <= MAX_TEMPERATURE:
            return None
        return HeaterMeasurement(temperature, power)
    if mode == _STATUS and size == 16:
        return HeaterStatus(
            int.from_bytes(data[7:9], "big"),
            tuple(name for bit, name in ALARMS.items() if data[14] & bit),
        )
    if mode == _POWER and size == 18:
        configured = data[12] * 10
        if configured > MAX_POWER:
            return None
        return HeaterPower(configured, int.from_bytes(data[13:17], "big"))
    return None
