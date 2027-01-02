"""Heaters are read, and changed only on request; other non-lamps are refused."""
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
from pytest_homeassistant.common import (
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.chihiros_plus import heater_coordinator
from custom_components.chihiros_plus.config_flow import _looks_like_chihiros
from custom_components.chihiros_plus.const import DOMAIN, UART_SERVICE_UUID
from custom_components.chihiros_plus.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.chihiros_plus.heater_coordinator import HeaterSetError
from custom_components.chihiros_plus.heater_limits import Limits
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
        self.target = 250               # tenths of a degree, as on its display
        self.break_after: int | None = None     # drop the link after this many frames
        self.on_send = None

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
                if heater.break_after is not None and len(heater.sent) >= heater.break_after:
                    raise TransportError("write failed")
                heater.sent.append(bytes(frame))
                if heater.on_send:
                    heater.on_send()
                if frame[5] == 0x2B:
                    _flag, whole, hundredths, watts = frame[6:10]
                    new = whole * 10 + hundredths // 10
                    if abs(new - heater.target) <= 1:       # larger jumps are ignored
                        heater.target = new
                        raw = bytearray.fromhex(POWER)
                        raw[12] = watts
                        heater.answers = (MEASUREMENT, STATUS, raw.hex())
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
        patch.object(heater_coordinator, "STEP_PAUSE", 0),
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
    assert entry.options == {"tank": "Office", "heater_highest_power": 200}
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


async def test_reading_sends_only_the_status_query(hass, heater, add, freezer):
    entry = await add()
    await later(hass, freezer, 5.1)
    await entry.runtime_data.async_reconnect()
    assert len(heater.sent) == 3
    # 0x5a / 0x04 [1] is "what is your status"; anything else could change it.
    assert {(f[0], f[5], f[6]) for f in heater.sent} == {(0x5A, 0x04, 0x01)}
    domains = {e.domain for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert domains == {"sensor", "binary_sensor", "number", "select", "button"}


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


# -- changing ----------------------------------------------------------------


def targets(heater):
    return [f[7] * 10 + f[8] // 10 for f in heater.sent if f[5] == 0x2B]


async def test_target_goes_in_small_steps(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    with pytest.raises(HeaterSetError, match="heater_target_unknown"):
        await unit.async_set(temperature=25.3)
    assert state(hass, entry, "heater_target", "number").state == "unavailable"
    sent = len(heater.sent)
    unit.async_copy_target(25.0)
    assert len(heater.sent) == sent                     # copying sends nothing
    assert state(hass, entry, "heater_target", "number").state == "25.0"

    number = state(hass, entry, "heater_target", "number").entity_id
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number, "value": 25.3}, blocking=True
    )
    assert targets(heater) == [251, 252, 253]
    assert heater.target == 253
    sets = [f for f in heater.sent if f[5] == 0x2B]
    assert {(f[6], f[9]) for f in sets} == {(0, 20)}     # manual mode, power untouched
    assert state(hass, entry, "heater_target", "number").state == "25.3"
    assert not heater.connected and unit.job is None
    await unit.async_set(temperature=25.1)
    assert heater.target == 251


async def test_target_survives_a_restart(hass, heater, add):
    entry = await add()
    entry.runtime_data.async_copy_target(25.0)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.target == 250


async def test_lost_halfway_forgets_the_target(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(25.0)
    heater.break_after = len(heater.sent) + 1 + 2 * 2    # question, two steps
    with pytest.raises(HeaterSetError, match="heater_lost"):
        await unit.async_set(temperature=26.0)
    assert unit.target is None and "heater_target" not in entry.options
    assert unit.snapshot()["control"]["lost_at"] == 25.2
    assert state(hass, entry, "heater_target", "number").state == "unavailable"
    assert not heater.connected and unit.job is None
    heater.break_after = None
    unit.async_copy_target(25.2)
    assert unit.snapshot()["control"]["lost_at"] is None
    await unit.async_set(temperature=25.4)
    assert heater.target == 254


async def test_target_is_forgotten_before_the_first_write(hass, heater, add):
    """A power cut halfway must not leave a wrong target behind."""
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(25.0)
    seen = []
    heater.on_send = lambda: seen.append(unit.target)
    await unit.async_set(temperature=25.2)
    assert seen == [250, None, None, None, None, 252]


async def test_nothing_changes_when_out_of_reach_or_silent(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(25.0)
    heater.offline = True
    with pytest.raises(HeaterSetError, match="heater_not_reached"):
        await unit.async_set(temperature=25.2)
    heater.offline = False
    heater.answers = (MEASUREMENT, STATUS)              # no power: nothing safe to send
    with pytest.raises(HeaterSetError, match="heater_no_answer"):
        await unit.async_set(temperature=25.2)
    assert unit.target == 250 and not targets(heater)


async def test_link_lost_after_the_last_step_is_still_done(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(25.0)
    heater.break_after = len(heater.sent) + 1 + 2
    await unit.async_set(temperature=25.1)
    assert unit.target == 251


async def test_refused_changes(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    for wrong in (17.9, 32.1, float("nan"), float("inf")):
        with pytest.raises(HeaterSetError, match="heater_out_of_range"):
            unit.async_copy_target(wrong)
    unit.async_copy_target(25.0)
    with pytest.raises(HeaterSetError, match="heater_big_step"):
        await unit.async_set(temperature=27.1)
    with pytest.raises(HeaterSetError, match="heater_power_not_offered"):
        await unit.async_set(power=400)                 # it only ever reported 200
    assert not targets(heater)
    await unit.async_set(temperature=27.1, confirmed=True)
    assert heater.target == 271


async def test_one_change_at_a_time(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(25.0)
    first = hass.async_create_task(unit.async_set(temperature=25.5))
    await asyncio.sleep(0)
    with pytest.raises(HeaterSetError, match="heater_busy"):
        await unit.async_set(temperature=24.0)
    with pytest.raises(HeaterSetError, match="heater_busy"):
        unit.async_copy_target(24.0)
    await first
    assert heater.target == 255


async def test_unloading_stops_a_change(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(25.0)
    heater.on_send = lambda: setattr(unit, "_stopping", len(heater.sent) > 6)
    with pytest.raises(HeaterSetError, match="heater_lost"):
        await unit.async_set(temperature=26.0)
    assert heater.target < 255 and unit.target is None


async def test_power(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(25.0)
    select = state(hass, entry, "heater_power_setting", "select")
    assert select.state == "200 W" and select.attributes["options"] == ["100 W", "200 W"]
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select.entity_id, "option": "100 W"}, blocking=True
    )
    assert targets(heater) == [250]                     # the same target goes along
    assert [f[9] for f in heater.sent if f[5] == 0x2B] == [9]
    after = state(hass, entry, "heater_power_setting", "select")
    assert after.state == "100 W" and after.attributes["options"] == ["100 W", "200 W"]


async def test_power_the_heater_does_not_take(hass, heater, add):
    entry = await add()
    unit = entry.runtime_data
    unit.async_copy_target(26.0)                        # copied wrong: 1 degree off
    with pytest.raises(HeaterSetError, match="heater_power_unconfirmed"):
        await unit.async_set(power=100)
    assert unit.data.power.configured_power == 200


# -- own limits --------------------------------------------------------------


async def test_limits_warn_and_clear(hass, heater, add, freezer):
    entry = await add()
    unit = entry.runtime_data
    assert state(hass, entry, "heater_warning", "binary_sensor").state == "unknown"
    pushes = async_mock_service(hass, "notify", "phone")
    with patch.object(heater_coordinator.persistent_notification, "async_create") as notice:
        await unit.async_set_limits(Limits(23.0, 24.5), "notify.phone")
        await hass.async_block_till_done(wait_background_tasks=True)
        await later(hass, freezer, 5.1)                 # still too warm: no second one
    warning = state(hass, entry, "heater_warning", "binary_sensor")
    assert warning.state == "on" and warning.attributes["warnings"] == ["warm"]
    assert notice.call_count == 1 and len(pushes) == 1
    assert "25.0 °C" in pushes[0].data["message"] and "24.5 °C" in pushes[0].data["message"]
    assert {f[5] for f in heater.sent} == {0x04}        # limits never touch the heater
    await unit.async_set_limits(None, None)
    assert state(hass, entry, "heater_warning", "binary_sensor").state == "unknown"


async def test_limits_warn_when_silent(hass, heater, add, freezer):
    entry = await add()
    await entry.runtime_data.async_set_limits(Limits(23.0, 28.0), None)
    heater.offline = True
    for _ in range(5):
        await later(hass, freezer, 5.1)
    assert entry.runtime_data.warnings == frozenset()
    await later(hass, freezer, 5.1)
    assert entry.runtime_data.warnings == {"silent"}
    heater.offline = False
    await later(hass, freezer, 5.1)
    assert entry.runtime_data.warnings == frozenset()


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

    answer = await ask("heater_set", entry_id=entry.entry_id, temperature=25.1)
    assert answer["error"]["code"] == "heater_target_unknown"
    done = await ask("heater_copy_target", entry_id=entry.entry_id, temperature=25)
    assert done["result"]["control"]["target"] == 25.0
    done = await ask("heater_set", entry_id=entry.entry_id, temperature=25.1)
    assert done["result"]["control"]["target"] == 25.1
    wrong = {"low": 28, "high": 23, "silent": True}
    answer = await ask("heater_limits", entry_id=entry.entry_id, limits=wrong, service=None)
    assert answer["error"]["code"] == "heater_limits_invalid"
    limits = {"low": 23.0, "high": 28.0, "silent": True}
    done = await ask("heater_limits", entry_id=entry.entry_id, limits=limits, service="notify.x")
    assert done["result"]["limits"] == limits and done["result"]["notify_service"] == "notify.x"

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


async def test_lamps_refuse_heater_commands(hass, hass_ws_client, setup):
    entry, *_ = await setup()
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id(
        {"type": f"{DOMAIN}/heater_set", "entry_id": entry.entry_id, "temperature": 25}
    )
    assert not (await ws.receive_json())["success"]
