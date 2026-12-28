"""Chihiros aquarium lighting — standalone Home Assistant integration.

Local BLE only; there is no official Chihiros cloud API — "the protocol" here
is the reverse-engineered local Nordic-UART protocol, verified against real
WRGB II Slim hardware.

Home Assistant is imported *inside* the setup functions on purpose (and the
one import at the top is optional): the pure protocol/engine layers under this
package stay importable and unit-testable without HA installed.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .const import DOMAIN, is_known_non_light

try:
    import voluptuous as vol
    from homeassistant.helpers import config_validation as cv
except ImportError:  # the pure layers are tested without Home Assistant
    cv = vol = None

_LOGGER = logging.getLogger(__name__)

CONF_MODEL = "model"

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN) if cv else None

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .coordinator import ChihirosCoordinator

    type ChihirosConfigEntry = ConfigEntry[ChihirosCoordinator]


def _any_enabled(hass: HomeAssistant, option: str) -> bool:
    """True when a lamp that isn't disabled has this panel option on."""
    return any(
        entry.options.get(option, True)
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.disabled_by is None
    )


def sidebar_wanted(hass: HomeAssistant) -> bool:
    """The shared sidebar entry shows unless every lamp has it switched off."""
    return _any_enabled(hass, "sidebar")


def gear_wanted(hass: HomeAssistant) -> bool:
    """The gear opens the panel unless every lamp has that switched off."""
    return _any_enabled(hass, "gear_panel")


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up what belongs to the integration rather than to one lamp.

    Done here so it exists even while no lamp can be reached: the panel, its
    API and the service that switches the panel off are most needed then.
    """
    from homeassistant.helpers.service import async_register_admin_service
    from homeassistant.loader import async_get_integration

    from . import panel
    from .messages import Messages
    from .websocket import async_register as async_register_ws

    integration = await async_get_integration(hass, DOMAIN)
    hass.data[DOMAIN] = {
        "version": str(integration.version or ""),
        "name": integration.name,
        "messages": await hass.async_add_executor_job(
            Messages.load, hass.config.language, integration.name
        ),
    }
    async_register_ws(hass)

    async def _set_panel_enabled(call) -> None:
        """The way back in when the panel itself fails to load.

        With it off, the gear on the integration page opens the options dialog
        again, where the panel can be switched back on.
        """
        for entry in hass.config_entries.async_entries(DOMAIN):
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, "gear_panel": call.data["enabled"]}
            )
        await panel.async_sync_panel(hass)

    async_register_admin_service(
        hass,
        DOMAIN,
        "set_panel_enabled",
        _set_panel_enabled,
        schema=vol.Schema({vol.Required("enabled"): cv.boolean}),
    )
    await panel.async_sync_panel(hass)
    return True


def _platforms():
    from homeassistant.const import Platform

    return [
        Platform.LIGHT,
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.NUMBER,
        Platform.SELECT,
        Platform.BUTTON,
    ]


async def async_setup_entry(hass: HomeAssistant, entry: ChihirosConfigEntry) -> bool:
    """Set up one lamp from a config entry."""
    from homeassistant.components import bluetooth
    from homeassistant.const import CONF_ADDRESS
    from homeassistant.core import callback
    from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

    from .bluetooth import HAChihirosTransport
    from .coordinator import ChihirosCoordinator
    from .devices import get_model

    address: str = entry.data[CONF_ADDRESS]
    model = get_model(entry.data.get(CONF_MODEL, "wrgb_ii_slim"))
    if model is None:
        _LOGGER.error("Unknown Chihiros model for %s", entry.title)
        return False

    ble_device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if ble_device is None:
        raise ConfigEntryNotReady(
            f"Chihiros lamp {address} not currently reachable via Bluetooth"
        )

    # Up to 0.9.1 a heater or pump could be added as a lamp. Stop before the
    # first command goes out; the title may be renamed, so check both names.
    if is_known_non_light(entry.title) or is_known_non_light(str(ble_device.name)):
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="not_a_light",
            translation_placeholders={"name": entry.title},
        )

    transport = HAChihirosTransport(ble_device, entry.title)
    coordinator = ChihirosCoordinator(hass, entry, transport, model)
    entry.runtime_data = coordinator

    @callback
    def _on_advertisement(service_info, change) -> None:
        # Keep the transport's BLEDevice/rssi fresh as advertisements arrive.
        transport.update_ble_device(
            service_info.device, service_info.rssi, service_info.source
        )

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            _on_advertisement,
            {"address": address, "connectable": True},
            bluetooth.BluetoothScanningMode.ACTIVE,
        )
    )

    await coordinator.async_load_connection_log()
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, _platforms())

    # A lamp was added or enabled: its options may bring the panel back.
    from . import panel

    await panel.async_sync_panel(hass)
    # NOTE: intentionally no options-update reload listener. Runtime settings
    # (program, schedule, follow-sun) are persisted via async_update_entry and
    # applied live by the coordinator; reloading on every option change would
    # tear the entry (and the BLE connection) down mid-request.
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ChihirosConfigEntry) -> bool:
    """Unload a config entry and disconnect cleanly."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, _platforms())
    if unloaded:
        await entry.runtime_data.async_stop()

        from . import panel

        # Gone when this was the last enabled lamp. On a plain reload it stays:
        # a panel that disappears throws the user back to the dashboard.
        await panel.async_sync_panel(hass)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ChihirosConfigEntry) -> None:
    """Clean up after a removed lamp: its connection log, maybe the panel."""
    from homeassistant.helpers.storage import Store

    from . import panel
    from .coordinator import CONNECTION_LOG_STORE_VERSION, connection_log_store_key

    await Store(
        hass, CONNECTION_LOG_STORE_VERSION, connection_log_store_key(entry.entry_id)
    ).async_remove()
    await panel.async_sync_panel(hass)
