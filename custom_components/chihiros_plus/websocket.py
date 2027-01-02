"""Websocket API — the custom panel talks to the backend through this.

A custom panel (frontend/chihiros-panel.js) has no direct access to config
entries, so all its reads and actions go through these commands, the same
pattern the Nida and NL-Alert panels use. Commands are registered once for
the integration.

Nothing here computes light values — it delegates to the coordinators, which
own the engine/controller. The panel is a view, not a second scheduler.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .coordinator import ChihirosCoordinator
from .devices import KIND_HEATER, KIND_LIGHT
from .heater_coordinator import HeaterCoordinator, HeaterSetError
from .heater_limits import Limits
from .protocol import RGBW

# What list_switches offers. Anything else (a lock, a cover) is refused.
_SWITCH = cv.entity_domain(["switch", "input_boolean"])
_PERCENT = vol.All(int, vol.Range(min=0, max=100))


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_list_devices)
    websocket_api.async_register_command(hass, ws_get_curve)
    websocket_api.async_register_command(hass, ws_set_program)
    websocket_api.async_register_command(hass, ws_set_schedule)
    websocket_api.async_register_command(hass, ws_set_follow_sun)
    websocket_api.async_register_command(hass, ws_set_moonlight)
    websocket_api.async_register_command(hass, ws_set_sidebar)
    websocket_api.async_register_command(hass, ws_set_gear_panel)
    websocket_api.async_register_command(hass, ws_set_maintenance)
    websocket_api.async_register_command(hass, ws_set_tank)
    websocket_api.async_register_command(hass, ws_complete_onboarding)
    websocket_api.async_register_command(hass, ws_start_treatment)
    websocket_api.async_register_command(hass, ws_stop_treatment)
    websocket_api.async_register_command(hass, ws_list_switches)
    websocket_api.async_register_command(hass, ws_set_co2)
    websocket_api.async_register_command(hass, ws_list_notify_services)
    websocket_api.async_register_command(hass, ws_set_notify)
    websocket_api.async_register_command(hass, ws_test_notify)
    websocket_api.async_register_command(hass, ws_set_rgbw)
    websocket_api.async_register_command(hass, ws_preview)
    websocket_api.async_register_command(hass, ws_preview_stop)
    websocket_api.async_register_command(hass, ws_emergency_off)
    websocket_api.async_register_command(hass, ws_reconnect)
    websocket_api.async_register_command(hass, ws_identify)
    websocket_api.async_register_command(hass, ws_heater_copy_target)
    websocket_api.async_register_command(hass, ws_heater_set)
    websocket_api.async_register_command(hass, ws_heater_limits)


def _coordinators(hass: HomeAssistant) -> list[ChihirosCoordinator | HeaterCoordinator]:
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_entries(DOMAIN)
        if getattr(entry, "runtime_data", None) is not None
    ]


def _allowed(hass: HomeAssistant, connection, entry_id: str, policy: str) -> bool:
    """Whether this user may read / control the lamp.

    The panel follows the rights on the lamp's light entity (for a heater: its
    temperature sensor), so it never offers more than the dashboard does.
    Settings are for administrators only.
    """
    if connection.user.is_admin:
        return True
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "light", DOMAIN, f"{entry_id}_light"
    ) or registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_water_temperature"
    )
    return entity_id is not None and connection.user.permissions.check_entity(
        entity_id, policy
    )


def _target(
    hass: HomeAssistant,
    connection,
    msg: dict[str, Any],
    policy: str = POLICY_CONTROL,
    *,
    lamps_only: bool = True,
    heaters_only: bool = False,
) -> ChihirosCoordinator | HeaterCoordinator | None:
    """The device a command is for; answers with an error and None otherwise.

    Heaters are refused unless the command says it can handle them.
    """
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if (
        entry is None
        or entry.domain != DOMAIN
        or getattr(entry, "runtime_data", None) is None
        or (heaters_only and entry.runtime_data.model.kind != KIND_HEATER)
        or (
            lamps_only and not heaters_only
            and entry.runtime_data.model.kind != KIND_LIGHT
        )
    ):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown device")
        return None
    if not _allowed(hass, connection, entry.entry_id, policy):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Unauthorized")
        return None
    return entry.runtime_data


@websocket_api.websocket_command({vol.Required("type"): "chihiros_plus/list_devices"})
@callback
def ws_list_devices(hass, connection, msg: dict[str, Any]) -> None:
    enabled = [
        e for e in hass.config_entries.async_entries(DOMAIN) if e.disabled_by is None
    ]
    loaded = _coordinators(hass)
    visible = [
        c for c in loaded if _allowed(hass, connection, c.entry.entry_id, POLICY_READ)
    ]
    connection.send_result(
        msg["id"],
        {
            "app": hass.data[DOMAIN]["name"],
            "devices": [c.snapshot() for c in visible if c.model.kind == KIND_LIGHT],
            "heaters": [c.snapshot() for c in visible if c.model.kind != KIND_LIGHT],
            # Configured, but not started: usually out of Bluetooth reach.
            "waiting": len(enabled) - len(loaded),
        },
    )


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/get_curve", vol.Required("entry_id"): str}
)
@callback
def ws_get_curve(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg, POLICY_READ)) is None:
        return
    connection.send_result(msg["id"], coordinator.sample_day())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_program",
        vol.Required("entry_id"): str,
        vol.Required("program"): str,
    }
)
@websocket_api.async_response
async def ws_set_program(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    try:
        await coordinator.async_set_program(msg["program"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_program", str(err))
        return
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_schedule",
        vol.Required("entry_id"): str,
        vol.Optional("start_minute"): vol.All(int, vol.Range(min=0, max=1439)),
        vol.Optional("day_length_minutes"): vol.All(int, vol.Range(min=1, max=1440)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_schedule(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_set_schedule(
        msg.get("start_minute"), msg.get("day_length_minutes")
    )
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_follow_sun",
        vol.Required("entry_id"): str,
        vol.Required("enabled"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_follow_sun(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_set_follow_sun(msg["enabled"])
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_sidebar",
        vol.Required("entry_id"): str,
        vol.Required("enabled"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_sidebar(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg, lamps_only=False)) is None:
        return
    # One shared panel: apply the choice to every entry, then add/remove it.
    for c in _coordinators(hass):
        await c.async_set_sidebar(msg["enabled"])
    from . import panel

    await panel.async_sync_panel(hass)
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_gear_panel",
        vol.Required("entry_id"): str,
        vol.Required("enabled"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_gear_panel(hass, connection, msg: dict[str, Any]) -> None:
    """Whether the gear on the integration page opens this panel."""
    if (coordinator := _target(hass, connection, msg, lamps_only=False)) is None:
        return
    for c in _coordinators(hass):
        await c.async_set_gear_panel(msg["enabled"])
    from . import panel

    await panel.async_sync_panel(hass)
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_moonlight",
        vol.Required("entry_id"): str,
        vol.Required("enabled"): bool,
        vol.Optional("mode"): vol.In(["all_night", "duration", "time", "switch", "until_switch"]),
        vol.Optional("hours"): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=12)),
        vol.Optional("off_minute"): vol.All(int, vol.Range(min=0, max=1439)),
        vol.Optional("switch"): vol.Any(None, _SWITCH),
        vol.Optional("invert"): bool,
    }
)
@websocket_api.async_response
async def ws_set_moonlight(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_set_moonlight(
        msg["enabled"], msg.get("mode"), msg.get("hours"),
        msg.get("off_minute"), msg.get("switch"), msg.get("invert"),
    )
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_maintenance",
        vol.Required("entry_id"): str,
        vol.Required("enable"): bool,
    }
)
@websocket_api.async_response
async def ws_set_maintenance(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_set_maintenance(msg["enable"])
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_tank",
        vol.Required("entry_id"): str,
        vol.Required("tank"): vol.All(str, vol.Length(max=64)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_tank(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg, lamps_only=False)) is None:
        return
    await coordinator.async_set_tank(msg["tank"])
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/complete_onboarding", vol.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_complete_onboarding(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_complete_onboarding()
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/start_treatment",
        vol.Required("entry_id"): str,
        vol.Required("program"): str,
        vol.Optional("days", default=3): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=60)),
    }
)
@websocket_api.async_response
async def ws_start_treatment(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    try:
        await coordinator.async_start_temporary_program(msg["program"], msg["days"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_program", str(err))
        return
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/stop_treatment", vol.Required("entry_id"): str}
)
@websocket_api.async_response
async def ws_stop_treatment(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_stop_treatment()
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command({vol.Required("type"): "chihiros_plus/list_switches"})
@websocket_api.require_admin
@callback
def ws_list_switches(hass, connection, msg: dict[str, Any]) -> None:
    """Switchable entities the user can pick as their CO₂ switch."""
    items = [
        {"entity_id": s.entity_id, "name": s.attributes.get("friendly_name", s.entity_id)}
        for s in hass.states.async_all(["switch", "input_boolean"])
    ]
    items.sort(key=lambda x: x["name"].lower())
    connection.send_result(msg["id"], {"switches": items})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_co2",
        vol.Required("entry_id"): str,
        vol.Required("switch"): vol.Any(None, _SWITCH),
        vol.Optional("before_on", default=60): vol.All(int, vol.Range(min=0, max=360)),
        vol.Optional("before_off", default=60): vol.All(int, vol.Range(min=0, max=360)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_co2(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_set_co2(msg["switch"], msg["before_on"], msg["before_off"])
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_rgbw",
        vol.Required("entry_id"): str,
        vol.Required("r"): _PERCENT,
        vol.Required("g"): _PERCENT,
        vol.Required("b"): _PERCENT,
        vol.Required("w"): _PERCENT,
    }
)
@websocket_api.async_response
async def ws_set_rgbw(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_set_manual_rgbw(RGBW(msg["r"], msg["g"], msg["b"], msg["w"]))
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/preview",
        vol.Required("entry_id"): str,
        vol.Required("r"): _PERCENT,
        vol.Required("g"): _PERCENT,
        vol.Required("b"): _PERCENT,
        vol.Required("w"): _PERCENT,
    }
)
@websocket_api.async_response
async def ws_preview(hass, connection, msg: dict[str, Any]) -> None:
    """One step of "preview on lamp"; the lamp resumes when the steps stop."""
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_preview(RGBW(msg["r"], msg["g"], msg["b"], msg["w"]))
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/preview_stop", vol.Required("entry_id"): str}
)
@websocket_api.async_response
async def ws_preview_stop(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_preview(None)
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/emergency_off", vol.Required("entry_id"): str}
)
@websocket_api.async_response
async def ws_emergency_off(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    ok = await coordinator.async_emergency_off()
    connection.send_result(msg["id"], {**coordinator.snapshot(), "off_confirmed": ok})


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/identify", vol.Required("entry_id"): str}
)
@websocket_api.async_response
async def ws_identify(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    ok = await coordinator.async_identify()
    connection.send_result(msg["id"], {"identified": ok, **coordinator.snapshot()})


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/reconnect", vol.Required("entry_id"): str}
)
@websocket_api.async_response
async def ws_reconnect(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg, lamps_only=False)) is None:
        return
    ok = await coordinator.async_reconnect()
    connection.send_result(msg["id"], {"reconnected": ok, **coordinator.snapshot()})


@websocket_api.websocket_command({vol.Required("type"): "chihiros_plus/list_notify_services"})
@websocket_api.require_admin
@callback
def ws_list_notify_services(hass, connection, msg: dict[str, Any]) -> None:
    """Notify services the user can pick for unreachable pushes (e.g. phones)."""
    names = sorted(hass.services.async_services().get("notify", {}))
    items = [
        {"service": f"notify.{n}", "name": n.replace("mobile_app_", "📱 ").replace("_", " ")}
        for n in names
        if n not in ("persistent_notification", "send_message")
    ]
    connection.send_result(msg["id"], {"services": items})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/set_notify",
        vol.Required("entry_id"): str,
        vol.Required("service"): vol.Any(None, str),
        vol.Optional("after"): vol.In([2, 10, 30]),
        vol.Optional("reconnect"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_notify(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    await coordinator.async_set_notify(
        msg["service"], msg.get("after"), msg.get("reconnect")
    )
    connection.send_result(msg["id"], coordinator.snapshot())


@websocket_api.websocket_command(
    {vol.Required("type"): "chihiros_plus/test_notify", vol.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_test_notify(hass, connection, msg: dict[str, Any]) -> None:
    if (coordinator := _target(hass, connection, msg)) is None:
        return
    connection.send_result(msg["id"], {"sent": await coordinator.async_test_notify()})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/heater_copy_target",
        vol.Required("entry_id"): str,
        vol.Required("temperature"): vol.Coerce(float),
    }
)
@callback
def ws_heater_copy_target(hass, connection, msg: dict[str, Any]) -> None:
    """Note the target the user reads on the heater's display; sends nothing."""
    if (heater := _target(hass, connection, msg, heaters_only=True)) is None:
        return
    try:
        heater.async_copy_target(msg["temperature"])
    except HeaterSetError as err:
        connection.send_error(msg["id"], err.key, err.key)
        return
    connection.send_result(msg["id"], heater.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/heater_set",
        vol.Required("entry_id"): str,
        vol.Optional("temperature"): vol.Coerce(float),
        vol.Optional("power"): int,
        vol.Optional("confirmed", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_heater_set(hass, connection, msg: dict[str, Any]) -> None:
    """Change target and/or power. Answers when it is done, or why it failed."""
    if (heater := _target(hass, connection, msg, heaters_only=True)) is None:
        return
    try:
        await heater.async_set(
            msg.get("temperature"), msg.get("power"), confirmed=msg["confirmed"]
        )
    except HeaterSetError as err:
        connection.send_error(msg["id"], err.key, err.key)
        return
    connection.send_result(msg["id"], heater.snapshot())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "chihiros_plus/heater_limits",
        vol.Required("entry_id"): str,
        # None switches the warnings off.
        vol.Required("limits"): vol.Any(
            None,
            {
                vol.Required("low"): vol.Coerce(float),
                vol.Required("high"): vol.Coerce(float),
                vol.Required("silent"): bool,
            },
        ),
        vol.Required("service"): vol.Any(None, str),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_heater_limits(hass, connection, msg: dict[str, Any]) -> None:
    if (heater := _target(hass, connection, msg, heaters_only=True)) is None:
        return
    try:
        limits = Limits(**msg["limits"]) if msg["limits"] else None
    except ValueError as err:
        connection.send_error(msg["id"], "heater_limits_invalid", str(err))
        return
    await heater.async_set_limits(limits, msg["service"])
    connection.send_result(msg["id"], heater.snapshot())
