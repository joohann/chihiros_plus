"""Chihiros devices that are not lamps must never be treated as one."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from homeassistant.config_entries import SOURCE_BLUETOOTH, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from custom_components.chihiros_plus.config_flow import _looks_like_chihiros
from custom_components.chihiros_plus.const import DOMAIN, UART_SERVICE_UUID


def advert(name):
    return SimpleNamespace(
        name=name, address="AA:BB:CC:DD:EE:02", service_uuids=[UART_SERVICE_UUID]
    )


@pytest.mark.parametrize("name", ["DYHET0001", "DYH1T0001", "dyhet0001", "DYDOSE0001"])
async def test_not_offered_as_a_lamp(hass, name):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=advert(name)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_a_light"
    assert not _looks_like_chihiros(advert(name))


@pytest.mark.parametrize("name", ["DYSL90TEST", "DYWPRO60TEST", "DYCOMTEST", "DYNEWTEST"])
async def test_lamps_are_still_offered(hass, name):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=advert(name)
    )
    assert result["type"] is FlowResultType.FORM
    assert _looks_like_chihiros(advert(name))


@pytest.mark.parametrize("renamed", [False, True])
async def test_heater_added_by_an_older_version_gets_no_commands(
    hass, make_entry, transports, _bluetooth, renamed
):
    """0.9.1 added a heater as a WRGB II Slim and switched it to manual."""
    _bluetooth.return_value.name = "DYHET0001"
    entry = make_entry({"mode": "off"}, title="Heater" if renamed else "DYHET0001")
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not transports
