"""Heaters are read, never written to; other non-lamps are refused."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_BLUETOOTH, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.chihiros_plus import heater_coordinator
from custom_components.chihiros_plus.config_flow import _looks_like_chihiros
from custom_components.chihiros_plus.const import DOMAIN, UART_SERVICE_UUID
from custom_components.chihiros_plus.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.chihiros_plus.transport import TransportError

ADDRESS = "AA:BB:CC:DD:EE:02"
NAME = "DYHET0001"
MEASUREMENT = "5b060e017b25001e0bff00fa00"          # 25.0 °C, 30 W
STATUS = "5b060e00010a0000cbffffff22050022"          # 203 h, no alarm
LOW_WATER = "5b060e00010a0000cbffffff22050122"       # 203 h, too little water
POWER = "5b011000010b00000000000014000b335022"      # 200 W, 734032 s
ALL = (MEASUREMENT, STATUS, POWER)


class FakeHeater:
    """Answers a status query with whatever ``answers`` holds."""

    def __init__(self) -> None:
        self.answers: tuple[str, ...] = ALL
        self.offline = False
        self.connected = False
        self.connects = 0
        self.sent: list[bytes] = []

    def link(self, _device, _name, *, notify_handler, parser):
        heater = self

        class Link:
            async def connect(self):
                heater.connects += 1
                if heater.offline:
                    raise TransportError("connect failed: AA:BB:CC:DD:EE:02")
                heater.connected = True

            async def disconnect(self):
                heater.connected = False

            async def send(self, frame):
                heater.sent.append(bytes(frame))
                for answer in heater.answers:
                    notify_handler(parser(bytes.fromhex(answer)))

        return Link()


@pytest.fixture
def heater():
    fake = FakeHeater()
    with (
        patch("custom_components.chihiros_plus.bluetooth.HAChihirosTransport", side_effect=fake.link),
        patch("homeassistant.components.bluetooth.async_last_service_info",
              return_value=SimpleNamespace(rssi=-63)),
        patch.object(heater_coordinator, "LISTEN_SECONDS", 0),
    ):
        yield fake


@pytest.fixture
async def add(hass, make_entry):
    async def _add(options=None, model="heater_pro"):
        entry = make_entry({"onboarded": True, **(options or {})}, address=ADDRESS, title=NAME)
        hass.config_entries.async_update_entry(entry, data={**entry.data, "model": model})
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        return entry

    return _add


async def later(hass, freezer, minutes):
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(20):         # the clock stands still: let short waits run out
        await asyncio.sleep(0)


def state(hass, entry, key, platform="sensor"):
    entity = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
    return hass.states.get(entity)


def advert(name):
    return SimpleNamespace(name=name, address=ADDRESS, service_uuids=[UART_SERVICE_UUID])


async def discover(hass, name):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=advert(name)
    )


# -- adding ------------------------------------------------------------------


@pytest.mark.parametrize("name", ["DYDOSE0001", "DYNCO20001", "DYFAN0001", "dymixr0001"])
async def test_other_devices_are_refused(hass, name):
    result = await discover(hass, name)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"
    assert not _looks_like_chihiros(advert(name))


@pytest.mark.parametrize("name", ["DYSL90TEST", "DYWPRO60TEST", "DYCOMTEST", "DYNEWTEST"])
async def test_lamps_are_still_offered(hass, name):
    assert (await discover(hass, name))["type"] is FlowResultType.FORM
    assert _looks_like_chihiros(advert(name))


async def test_a_heater_is_added_as_a_heater(hass, heater, make_entry):
    make_entry({"sidebar": False})          # the user hid the panel before
    form = await discover(hass, NAME)
    result = await hass.config_entries.flow.async_configure(form["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["model"] == "heater_pro"
    assert result["options"] == {"sidebar": False, "gear_panel": True}


async def test_pump_added_by_an_older_version_gets_no_commands(hass, make_entry, transports):
    entry = make_entry({"mode": "off"}, title="DYDOSE0001")
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not transports


@pytest.mark.parametrize("renamed", [False, True])
async def test_heater_added_as_a_lamp_is_repaired(hass, heater, make_entry, _bluetooth, renamed):
    """0.9.1 added it as a WRGB II Slim and switched it to manual."""
    _bluetooth.return_value.name = NAME
    entry = make_entry({"mode": "off", "tank": "Office"}, title="Heater" if renamed else NAME)
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "light", DOMAIN, f"{entry.entry_id}_light", config_entry=entry
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data["model"] == "heater_pro"
    assert entry.options == {"tank": "Office"}
    assert registry.async_get(old.entity_id) is None
    assert state(hass, entry, "water_temperature").state == "25.0"


# -- reading -----------------------------------------------------------------


async def test_readings(hass, heater, add, caplog):
    entry = await add()
    assert state(hass, entry, "water_temperature").state == "25.0"
    assert state(hass, entry, "heater_power").state == "30"
    assert state(hass, entry, "configured_power").state == "200"
    assert state(hass, entry, "hours_since_cleaning").state == "203"
    assert float(state(hass, entry, "heating_time").state) == pytest.approx(203.9, abs=0.1)
    assert state(hass, entry, "heater_alarm", "binary_sensor").state == "off"
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


async def test_only_the_status_query_is_ever_sent(hass, heater, add, freezer):
    entry = await add()
    await later(hass, freezer, 5.1)
    await entry.runtime_data.async_reconnect()
    assert len(heater.sent) == 3
    # 0x5a / 0x04 [1] is "what is your status"; anything else could change it.
    assert {(f[0], f[5], f[6]) for f in heater.sent} == {(0x5A, 0x04, 0x01)}
    domains = {e.domain for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert domains == {"sensor", "binary_sensor", "button"}


async def test_the_link_is_released_after_every_reading(hass, heater, add, freezer):
    await add()
    assert not heater.connected
    heater.answers = ()
    await later(hass, freezer, 5.1)
    assert heater.connects == 2
    assert not heater.connected


async def test_alarm(hass, heater, add, freezer):
    entry = await add()
    heater.answers = (MEASUREMENT, LOW_WATER, POWER)
    await later(hass, freezer, 5.1)
    alarm = state(hass, entry, "heater_alarm", "binary_sensor")
    assert alarm.state == "on"
    assert alarm.attributes["alarms"] == ["insufficient_water"]
    first = entry.runtime_data.snapshot()["alarms"][0]["since"]
    await later(hass, freezer, 5.1)
    assert entry.runtime_data.snapshot()["alarms"][0]["since"] == first
    heater.answers = ALL
    await later(hass, freezer, 5.1)
    assert entry.runtime_data.snapshot()["alarms"] == []


async def test_old_values_are_not_shown_as_current(hass, heater, add, freezer):
    entry = await add()
    heater.offline = True
    await later(hass, freezer, 5.1)
    assert state(hass, entry, "water_temperature").state == "25.0"      # one miss is normal
    assert entry.runtime_data.connection == "reconnecting"
    for _ in range(3):
        await later(hass, freezer, 5.1)
    assert state(hass, entry, "water_temperature").state == "unavailable"
    assert state(hass, entry, "heater_alarm", "binary_sensor").state == "unavailable"
    assert entry.runtime_data.connection == "offline"
    assert entry.runtime_data.snapshot()["temperature"] == 25.0          # panel: "last reading"
    heater.offline = False
    await later(hass, freezer, 5.1)
    assert state(hass, entry, "water_temperature").state == "25.0"


async def test_a_missing_report_does_not_refresh_the_others(hass, heater, add, freezer):
    """Without a new status report, "no alarm" must expire."""
    entry = await add()
    heater.answers = (MEASUREMENT,)
    for _ in range(4):
        await later(hass, freezer, 5.1)
    assert state(hass, entry, "water_temperature").state == "25.0"
    assert state(hass, entry, "heater_alarm", "binary_sensor").state == "unavailable"


async def test_out_of_reach_at_startup(hass, heater, add, _bluetooth):
    _bluetooth.return_value = None
    entry = await add()
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, entry, "water_temperature").state == "unavailable"
    assert await hass.config_entries.async_unload(entry.entry_id)


# -- panel -------------------------------------------------------------------


async def test_panel_api(hass, hass_ws_client, heater, add):
    entry = await add()
    ws = await hass_ws_client(hass)

    async def ask(command, **data):
        await ws.send_json_auto_id({"type": f"{DOMAIN}/{command}", **data})
        return await ws.receive_json()

    result = (await ask("list_devices"))["result"]
    assert result["devices"] == [] and result["waiting"] == 0
    (shown,) = result["heaters"]
    assert shown["temperature"] == 25.0 and shown["model"] == "Heater Pro"
    assert hass.states.get(shown["temperature_entity"]).state == "25.0"

    sent = len(heater.sent)
    for command, data in {
        "set_rgbw": {"r": 1, "g": 1, "b": 1, "w": 1}, "emergency_off": {}, "identify": {},
        "set_maintenance": {"enable": True}, "set_program": {"program": "low_tech"},
        "get_curve": {},
    }.items():
        answer = await ask(command, entry_id=entry.entry_id, **data)
        assert not answer["success"], command
    assert len(heater.sent) == sent

    assert (await ask("set_tank", entry_id=entry.entry_id, tank="Office"))["result"]["tank"] == "Office"
    assert (await ask("reconnect", entry_id=entry.entry_id))["result"]["reconnected"] is True
    await ask("set_sidebar", entry_id=entry.entry_id, enabled=False)
    assert entry.options["sidebar"] is False


async def test_diagnostics_hold_frames_but_no_serial(hass, heater, add):
    heater.answers = (*ALL, "5b060a000136006aeebfd3ff")
    entry = await add()
    heater.offline = True
    await entry.runtime_data.async_reconnect()
    report = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(report)
    assert report["name_prefix"] == "DYHET"
    assert MEASUREMENT in text
    assert any(not f["understood"] for f in report["frames"])
    assert NAME.lower() not in text.lower() and ADDRESS not in text
