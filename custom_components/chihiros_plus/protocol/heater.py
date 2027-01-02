"""What a Chihiros heater reports, and how to change its target and power.

Layouts come from TheMicDiet/chihiros-led-control, where they were checked
against captures of a real Heater Pro (DYHET). A user's own setup for a DYH1T
sends the same temperature-and-power command.

These notifications carry no valid checksum, so a frame is recognised by its
header, mode and exact length, and impossible values are ignored.
"""
from __future__ import annotations

from dataclasses import dataclass

from .commands import MessageIdCounter, build_frame, enter_manual_mode
from .models import CommandId

_HEADER = 0x5B
_MEASUREMENT = 0x25
_STATUS = 0x0A
_POWER = 0x0B

MAX_TEMPERATURE = 60.0
MAX_POWER = 2000

# The power settings the My Chihiros app offers. On the wire: watts / 10, except
# that the app sends 9 for its "100 W".
POWER_CHOICES = (100, 200, 400, 600, 800)
_APP_100_WATT = 9

_SET_STATE = 0x2B
_MANUAL = 0  # flag of _SET_STATE: these values are for manual mode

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
        configured = 100 if data[12] == _APP_100_WATT else data[12] * 10
        if configured > MAX_POWER:
            return None
        return HeaterPower(configured, int.from_bytes(data[13:17], "big"))
    return None


def set_state_frames(tenths: int, watts: int, msg_id: MessageIdCounter) -> list[bytes]:
    """Hold this target (tenths of a °C) all day, with this power.

    Target and power always travel together: there is no way to send just one.
    Manual mode comes first, as the app does; a stored schedule is not erased.
    """
    if not 0 < tenths <= MAX_TEMPERATURE * 10:
        raise ValueError(f"target {tenths / 10} °C out of range")
    if not 0 < watts <= MAX_POWER or watts % 10:
        raise ValueError(f"power {watts} W cannot be sent")
    power = _APP_100_WATT if watts == 100 else watts // 10
    whole, tenth = divmod(tenths, 10)
    return [
        enter_manual_mode(msg_id),
        build_frame(
            CommandId.CMD_5A, _SET_STATE, [_MANUAL, whole, tenth * 10, power], msg_id
        ),
    ]


def steps(start: int, target: int) -> list[int]:
    """Every target to send, in tenths of a °C, ending with ``target``.

    The heater ignores larger jumps than about 0.1 °C.
    """
    if start == target:
        return [target]
    way = 1 if target > start else -1
    return list(range(start + way, target + way, way))
