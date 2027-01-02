"""Diagnostics: a full, honest snapshot for troubleshooting."""
from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import ChihirosCoordinator
from .devices import KIND_HEATER
from .heater_coordinator import HeaterCoordinator


_MAC = re.compile(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}")
_REDACTED = "**REDACTED**"


def _redact(value: Any, name: str) -> Any:
    """Remove Bluetooth addresses and the lamp's name (it holds its serial).

    By pattern instead of by key: Bluetooth errors mention both in free text.
    """
    if isinstance(value, dict):
        return {k: _redact(v, name) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v, name) for v in value]
    if isinstance(value, str):
        value = _MAC.sub(_REDACTED, value)
        return value.replace(name, _REDACTED) if name else value
    return value


def _heater_report(heater: HeaterCoordinator) -> dict[str, Any]:
    """Readings plus the raw answers, so an unknown heater can be added."""
    snapshot = heater.snapshot()
    return {
        "model": heater.model.name,
        # The first letters tell the type; the rest is the serial number.
        "name_prefix": heater.entry.title[:5] if heater.entry.title.startswith("DY") else None,
        # The entity id and tank name can hold the serial number in lower case.
        "readings": {
            k: v
            for k, v in snapshot.items()
            if k not in ("name", "entry_id", "temperature_entity", "tank", "notify_service")
        },
        "failures_in_a_row": heater.failures,
        "last_error": heater.last_error,
        "last_change": heater.last_change,
        "frames": [
            {"at": at.isoformat(), "hex": data, "understood": known}
            for at, data, known in heater.frames
        ],
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry
) -> dict[str, Any]:
    if entry.runtime_data.model.kind == KIND_HEATER:
        return _redact(_heater_report(entry.runtime_data), entry.title)
    coordinator: ChihirosCoordinator = entry.runtime_data
    data = coordinator.data
    status = coordinator.watchdog.status
    report = {
        "model": coordinator.model.name,
        "address": entry.data.get("address"),
        "mode": coordinator.mode,
        "program": {"key": data.program_key, "name": data.program_name, "phase": data.phase.value},
        "light": {
            "desired": data.desired.as_tuple(),
            "confirmed": data.confirmed.as_tuple() if data.confirmed else None,
            "is_confirmed": data.is_confirmed,
            "brightness": data.brightness,
        },
        "connection": {
            "state": status.state.value,
            "rssi": status.rssi,
            "retry_count": status.retry_count,
            "consecutive_failures": status.consecutive_failures,
            "last_error": status.last_error,
            "seconds_since_success": data.seconds_since_success,
            "seconds_unreachable": data.seconds_unreachable,
            "source": getattr(coordinator.transport, "source", None),
        },
        # Every link drop / reconnect since Home Assistant started, newest
        # first. The "disconnected" entries show how long the link sat idle
        # before it dropped, which is the first clue to who closed it.
        "connection_log": coordinator.connection_log.recent(),
        "watchdog_config": {
            "max_retries": coordinator.watchdog.config.max_retries,
            "retry_interval": coordinator.watchdog.config.retry_interval,
            "op_timeout": coordinator.watchdog.config.op_timeout,
        },
    }
    return _redact(report, entry.title)
