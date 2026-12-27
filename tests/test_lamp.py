"""The lamp's behaviour inside a real Home Assistant."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from custom_components.chihiros_plus.const import DOMAIN
from custom_components.chihiros_plus.connection_log import ConnectionEvent
from custom_components.chihiros_plus.protocol import RGBW

OFF = RGBW(0, 0, 0, 0)


async def settle(hass):
    await hass.async_block_till_done(wait_background_tasks=True)


async def later(hass, **delta):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(**delta))
    await settle(hass)


async def test_setup_is_clean(hass, setup, caplog):
    """Everything loads, with nothing deprecated and no errors."""
    entry, _, lamp = await setup({"mode": "manual", "manual": [10, 20, 30, 40]})
    assert entry.state is ConfigEntryState.LOADED
    assert lamp.output == (10, 20, 30, 40)
    assert hass.states.get("light.dysl_test_0001").state == "on"
    ours = [r.getMessage() for r in caplog.records if DOMAIN in r.getMessage()]
    assert not [m for m in ours if "deprecated" in m or "stop working" in m]
    assert not [r for r in caplog.records if r.levelname == "ERROR" and DOMAIN in r.name]
    assert not [i for i in ir.async_get(hass).issues if i[0] == DOMAIN]


async def test_every_schedule_change_is_saved(hass, setup):
    """The second change used to go unnoticed and was lost after a restart."""
    entry, c, _ = await setup()
    changes = []

    async def _changed(_hass, updated):
        changes.append(dict(updated.options["overrides"]))

    entry.add_update_listener(_changed)
    await c.async_set_schedule(None, 300)
    await c.async_set_schedule(None, 420)
    await settle(hass)
    assert len(changes) == 2
    assert entry.options["overrides"] == {"day_length_minutes": 420}


async def test_second_command_is_not_held_back(hass, setup):
    """Commands within ten seconds of another one used to wait."""
    _, c, lamp = await setup({"mode": "off"})
    await c.async_set_manual_rgbw(RGBW(80, 80, 80, 80))
    await settle(hass)
    await c.async_set_manual_rgbw(RGBW(5, 5, 5, 5))
    await settle(hass)
    assert lamp.output == (5, 5, 5, 5)


async def test_change_during_a_write_is_sent_right_after(hass, setup):
    _, c, lamp = await setup({"mode": "off"})

    async def slow():
        await asyncio.sleep(0.01)

    lamp.before_send = slow
    await c.async_set_manual_rgbw(RGBW(80, 80, 80, 80))
    await asyncio.sleep(0.015)
    await c.async_set_manual_rgbw(RGBW(5, 5, 5, 5))
    await settle(hass)
    assert lamp.output == (5, 5, 5, 5)
    assert lamp.max_concurrent == 1


async def test_off_wins_from_a_write_that_is_retrying(hass, setup):
    """The retry used to switch the lamp back on after a confirmed 'off'."""
    _, c, lamp = await setup({"mode": "off"})
    resume = asyncio.Event()

    async def wait(_seconds):
        await resume.wait()

    c.watchdog._sleep = wait
    lamp.fail_writes = 2
    await c.async_set_manual_rgbw(RGBW(80, 80, 80, 80))
    await asyncio.sleep(0.02)
    assert await c.async_emergency_off()
    resume.set()
    await settle(hass)
    assert lamp.output == (0, 0, 0, 0)
    assert lamp.max_concurrent == 1


async def test_maintenance_does_not_end_a_treatment(hass, setup):
    """Blackout + maintenance used to leave the lamp in Blackout for good."""
    _, c, lamp = await setup({"program": "plant_growth"})
    await c.async_start_temporary_program("blackout", 3)
    await c.async_set_maintenance(True)
    await settle(hass)
    assert lamp.output == (100, 100, 100, 100)
    await c.async_set_maintenance(False)
    await settle(hass)
    assert c.program_key == "blackout"
    assert lamp.output == (0, 0, 0, 0)
    await later(hass, days=3, minutes=1)
    assert c.program_key == "plant_growth"


async def test_choosing_the_running_treatment_keeps_its_end_date(hass, setup):
    entry, c, _ = await setup({"program": "plant_growth"})
    await c.async_start_temporary_program("blackout", 3)
    await c.async_set_program("blackout")
    assert entry.options["treatment"]["revert_to"] == "plant_growth"
    await later(hass, days=3, minutes=1)
    assert c.program_key == "plant_growth"


async def test_maintenance_on_a_lamp_that_was_off(hass, setup):
    _, c, lamp = await setup({"mode": "off"})
    await c.async_set_maintenance(True)
    await c.async_set_maintenance(False)
    await settle(hass)
    assert (c.mode, lamp.output) == ("off", (0, 0, 0, 0))


async def test_off_during_a_treatment_stays_off(hass, setup):
    """Also after a restart, and when the treatment ends."""
    entry, c, lamp = await setup({"program": "plant_growth"})
    await c.async_start_temporary_program("algae_protection_early", 7)
    await c.async_emergency_off()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert entry.runtime_data.mode == "off"
    await later(hass, days=7, minutes=1)
    c = entry.runtime_data
    assert (c.mode, c.program_key) == ("off", "plant_growth")
    assert "treatment" not in entry.options
    assert lamp.output == (0, 0, 0, 0)


async def test_preview_leaves_no_trace(hass, setup):
    """It used to be stored as a manual colour, and stuck if the tab closed."""
    entry, c, lamp = await setup({"mode": "off"})
    before = dict(entry.options)
    await c.async_preview(RGBW(40, 40, 40, 40))
    await settle(hass)
    assert lamp.output == (40, 40, 40, 40)
    assert dict(entry.options) == before
    await later(hass, seconds=11)
    assert (c.mode, lamp.output) == ("off", (0, 0, 0, 0))


async def test_unload_lets_go_of_the_lamp(hass, setup):
    """Timers and writes in flight used to reconnect an unloaded lamp."""
    entry, c, lamp = await setup({"program": "plant_growth"})
    await c.async_start_temporary_program("blackout", 3)
    release = asyncio.Event()
    lamp.before_send = release.wait
    await c.async_set_manual_rgbw(RGBW(50, 50, 50, 50))
    await asyncio.sleep(0.01)
    assert await hass.config_entries.async_unload(entry.entry_id)
    release.set()
    await settle(hass)
    connects = lamp.connect_calls
    await later(hass, days=3, minutes=1)
    assert not lamp.is_connected
    assert lamp.connect_calls == connects
    assert entry.options["program"] == "blackout"


@pytest.mark.parametrize("how", ["unload", "unlink"])
async def test_co2_is_not_left_open(hass, setup, how):
    hass.states.async_set("switch.co2", "on")
    async_mock_service(hass, "homeassistant", "turn_on")
    closed = async_mock_service(hass, "homeassistant", "turn_off")
    entry, c, _ = await setup({"co2_switch": "switch.co2"})
    c._co2_window = lambda: (0, 1439)  # inside the light period, any time of day
    closed.clear()
    if how == "unload":
        assert await hass.config_entries.async_unload(entry.entry_id)
    else:
        await c.async_set_co2(None, 60, 60)
    await settle(hass)
    assert [call.data["entity_id"] for call in closed] == ["switch.co2"]


async def test_reconnect_shows_its_result(hass, setup):
    _, c, lamp = await setup({"mode": "off"})

    async def no_wait(_seconds):
        return None

    c.watchdog._sleep = no_wait
    lamp.offline = True
    assert not await c.async_reconnect()
    await settle(hass)
    assert hass.states.get("sensor.dysl_test_0001_connection").state == "offline"


async def test_alerts_in_the_language_of_home_assistant(hass, setup):
    hass.config.language = "nl"
    pushes = async_mock_service(hass, "notify", "phone")
    _, c, _ = await setup({"notify_service": "notify.phone"})
    c._notify_unreachable("warning", 125, 120)
    c._notify_reconnected()
    await settle(hass)
    assert [p.data["message"] for p in pushes] == [
        "DYSL-TEST-0001 is al 2 minuten niet bereikbaar via Bluetooth.",
        "DYSL-TEST-0001 is weer bereikbaar.",
    ]
    assert {p.data["title"] for p in pushes} == {"Chihiros Plus"}


async def test_log_survives_a_reload_and_goes_with_the_lamp(hass, setup, hass_storage):
    entry, c, _ = await setup()
    c._log_event(ConnectionEvent("disconnected", "x"))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert [e["at"] for e in entry.runtime_data.connection_log.recent()] == ["x"]
    key = f"{DOMAIN}.connection_log.{entry.entry_id}"
    assert key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await settle(hass)
    assert key not in hass_storage


async def test_disabling_the_only_lamp_removes_the_panel(hass, setup):
    from homeassistant.components.frontend import async_panel_exists

    entry, _, _ = await setup()
    assert async_panel_exists(hass, DOMAIN)
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await settle(hass)
    assert not async_panel_exists(hass, DOMAIN)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await settle(hass)
    assert async_panel_exists(hass, DOMAIN)
