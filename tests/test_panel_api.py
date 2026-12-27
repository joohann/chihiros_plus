"""The panel, its websocket API and who may use it."""
from __future__ import annotations

import json

import pytest
from homeassistant.components.frontend import (
    DATA_PANELS,
    EVENT_PANELS_UPDATED,
    async_panel_exists,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from custom_components.chihiros_plus.connection_log import ConnectionEvent
from custom_components.chihiros_plus.const import DOMAIN
from custom_components.chihiros_plus.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import ADDRESS, PROXY, TITLE

RGBW = {"r": 50, "g": 50, "b": 50, "w": 50}
SETTINGS = {
    "set_schedule": {"day_length_minutes": 300},
    "set_follow_sun": {"enabled": False},
    "set_sidebar": {"enabled": False},
    "set_gear_panel": {"enabled": False},
    "set_tank": {"tank": "Office"},
    "complete_onboarding": {},
    "set_co2": {"switch": "switch.co2"},
    "set_notify": {"service": "notify.phone"},
    "test_notify": {},
    "list_switches": None,
    "list_notify_services": None,
}
CONTROL = {
    "set_program": {"program": "low_tech"},
    "set_moonlight": {"enabled": True},
    "set_maintenance": {"enable": True},
    "start_treatment": {"program": "blackout"},
    "stop_treatment": {},
    "set_rgbw": RGBW,
    "preview": RGBW,
    "preview_stop": {},
    "emergency_off": {},
    "identify": {},
    "reconnect": {},
}


@pytest.fixture
def ask(hass, hass_ws_client):
    """Send one command, optionally as somebody else."""

    async def _ask(entry, command, data=None, token=None):
        ws = await (hass_ws_client(hass, token) if token else hass_ws_client(hass))
        message = {"type": f"{DOMAIN}/{command}"}
        if data is not None:
            message |= {"entry_id": entry.entry_id, **data}
        await ws.send_json_auto_id(message)
        return await ws.receive_json()

    return _ask


@pytest.mark.parametrize("command", [*SETTINGS, *CONTROL])
async def test_administrator_may_do_everything(hass, setup, ask, command, monkeypatch):
    monkeypatch.setattr("custom_components.chihiros_plus.coordinator.asyncio.sleep", _instant)
    entry, _, _ = await setup()
    reply = await ask(entry, command, {**SETTINGS, **CONTROL}[command])
    assert reply["success"], reply


async def _instant(_seconds):
    return None


@pytest.mark.parametrize("command", [*SETTINGS, *CONTROL])
async def test_read_only_user_may_change_nothing(
    setup, ask, hass_read_only_access_token, command
):
    entry, _, _ = await setup()
    before = dict(entry.options)
    data = {**SETTINGS, **CONTROL}[command]
    reply = await ask(entry, command, data, hass_read_only_access_token)
    assert reply["error"]["code"] == "unauthorized"
    assert dict(entry.options) == before


async def test_household_member_controls_but_does_not_configure(
    hass, setup, ask, hass_read_only_user, hass_read_only_access_token
):
    entry, _, _ = await setup()
    group = await hass.auth.async_get_group("system-users")
    await hass.auth.async_update_user(hass_read_only_user, group_ids=[group.id])
    token = hass_read_only_access_token
    assert (await ask(entry, "set_program", {"program": "low_tech"}, token))["success"]
    assert not (await ask(entry, "set_co2", {"switch": "switch.co2"}, token))["success"]


@pytest.mark.parametrize("target", ["lock.front_door", "cover.garage", "nonsense"])
async def test_co2_only_drives_a_switch(setup, ask, target):
    entry, _, _ = await setup()
    assert not (await ask(entry, "set_co2", {"switch": target}))["success"]
    assert "co2_switch" not in entry.options


async def test_settings_survive_a_reload(hass, setup, ask):
    """Every setting is read back from a fresh start, not from memory."""
    entry, _, _ = await setup()
    await ask(entry, "set_tank", {"tank": "Office"})
    await ask(entry, "set_co2", {"switch": "switch.co2", "before_on": 30, "before_off": 45})
    await ask(entry, "set_notify", {"service": "notify.phone", "after": 10, "reconnect": False})
    await ask(entry, "set_moonlight", {"enabled": True, "mode": "duration", "hours": 2.5})
    await ask(entry, "set_schedule", {"start_minute": 600, "day_length_minutes": 300})
    assert await hass.config_entries.async_reload(entry.entry_id)
    lamp = (await ask(entry, "list_devices"))["result"]["devices"][0]
    assert (lamp["tank"], lamp["start_minute"], lamp["day_length_minutes"]) == ("Office", 600, 300)
    assert (lamp["co2"]["switch"], lamp["co2"]["before_on"], lamp["co2"]["before_off"]) == ("switch.co2", 30, 45)
    assert lamp["notify"] == {"service": "notify.phone", "after": 10, "reconnect": False}
    assert (lamp["moonlight_mode"], lamp["moonlight_hours"], lamp["follow_sun"]) == ("duration", 2.5, False)


async def test_failed_test_message_is_reported(hass, setup, ask):
    """It used to say 'sent' without waiting for the result."""

    async def _fail(_call):
        raise HomeAssistantError("phone is gone")

    hass.services.async_register("notify", "phone", _fail)
    entry, _, _ = await setup({"notify_service": "notify.phone"})
    assert (await ask(entry, "test_notify", {}))["result"] == {"sent": False}


@pytest.mark.parametrize("reachable", [True, False])
async def test_off_reports_whether_the_lamp_confirmed(setup, ask, reachable):
    """The snapshot's own ``confirmed`` (a colour) used to hide the answer."""
    entry, c, lamp = await setup()
    c.watchdog._sleep = _instant
    lamp.offline = not reachable
    result = (await ask(entry, "emergency_off", {}))["result"]
    assert result["off_confirmed"] is reachable


async def test_panel_without_a_reachable_lamp(hass, transports, make_entry, ask, _bluetooth):
    """Out of reach at start: panel and escape hatch must still be there."""
    _bluetooth.return_value = None
    entry = make_entry()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert async_panel_exists(hass, DOMAIN)
    assert hass.services.has_service(DOMAIN, "set_panel_enabled")
    result = (await ask(entry, "list_devices"))["result"]
    assert (result["devices"], result["waiting"]) == ([], 1)


async def test_reload_keeps_the_panel(hass, setup):
    """A panel that vanishes throws the user back to the dashboard."""
    entry, _, _ = await setup()
    seen = []
    hass.bus.async_listen(
        EVENT_PANELS_UPDATED, lambda _e: seen.append(async_panel_exists(hass, DOMAIN))
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert False not in seen


async def test_never_locked_out_of_the_settings(hass, setup, hass_read_only_user):
    """Panel off: the options dialog takes over and can switch it back on."""
    entry, _, _ = await setup({"sidebar": False})
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "set_panel_enabled", {"enabled": False}, blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    await hass.services.async_call(
        DOMAIN, "set_panel_enabled", {"enabled": False}, blocking=True
    )
    assert not async_panel_exists(hass, DOMAIN)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    done = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"sidebar": True, "gear_panel": True}
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    panel = hass.data[DATA_PANELS][DOMAIN]
    assert (panel.sidebar_title, panel.config_panel_domain) == ("Chihiros Plus", DOMAIN)


async def test_diagnostics_hide_addresses_and_serial(hass, setup):
    entry, c, _ = await setup()
    c.watchdog.status.last_error = f"connect failed: {TITLE} - {ADDRESS}: timeout"
    c.connection_log.add(ConnectionEvent("disconnected", "x", source=PROXY))
    report = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert not [secret for secret in (ADDRESS, PROXY, TITLE) if secret in report]
    assert "timeout" in report
