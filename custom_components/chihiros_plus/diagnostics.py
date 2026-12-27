"""Diagnostics: a full, honest snapshot for troubleshooting."""
from __future__ import annotations

import re
from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import ChihirosCoordinator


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


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry
) -> dict[str, Any]:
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
