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

from .const import DOMAIN, is_unsupported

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


def _platforms(entry: ConfigEntry):
    from homeassistant.const import Platform

    if entry.runtime_data.model.kind == "heater":
        return [
            Platform.SENSOR,
            Platform.BINARY_SENSOR,
            Platform.NUMBER,
            Platform.SELECT,
            Platform.BUTTON,
        ]
    return [
        Platform.LIGHT,
        Platform.SENSOR,
        Platform.BINARY_SENSOR,
        Platform.NUMBER,
        Platform.SELECT,
        Platform.BUTTON,
    ]


def _turn_into_heater(hass: HomeAssistant, entry: ConfigEntry, model) -> None:
    """Repair a heater that 0.9.1 or older added as a lamp.

    Its lamp entities go too: they never did anything useful, and a dashboard
    button that sends lamp commands to a heater must not come back.
    """
    from homeassistant.helpers import entity_registry as er

    _LOGGER.warning("%s is a heater, not a lamp; it gets no lamp commands any more", entry.title)
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        registry.async_remove(entity.entity_id)
    kept = {k: v for k, v in entry.options.items() if k in ("sidebar", "gear_panel", "tank")}
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_MODEL: model.key}, options=kept
    )


async def _setup_heater(hass: HomeAssistant, entry: ConfigEntry, model) -> bool:
    """Set up a heater. It loads out of reach too, and reads when it can."""
    from . import panel
    from .heater_coordinator import HeaterCoordinator

    coordinator = HeaterCoordinator(hass, entry, model)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
    # In the background: connecting can take a minute and must not hold up
    # Home Assistant's start.
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{entry.title}_first_reading"
    )
    await panel.async_sync_panel(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ChihirosConfigEntry) -> bool:
    """Set up one lamp or heater from a config entry."""
    from homeassistant.components import bluetooth
    from homeassistant.const import CONF_ADDRESS
    from homeassistant.core import callback
    from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

    from .bluetooth import HAChihirosTransport
    from .coordinator import ChihirosCoordinator
    from .devices import KIND_HEATER, KIND_LIGHT, get_model, model_for_name

    address: str = entry.data[CONF_ADDRESS]
    model = get_model(entry.data.get(CONF_MODEL, "wrgb_ii_slim"))
    if model is None:
        _LOGGER.error("Unknown Chihiros model for %s", entry.title)
        return False

    ble_device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    known = model_for_name(entry.title) or (
        model_for_name(str(ble_device.name)) if ble_device else None
    )
    if model.kind == KIND_LIGHT and known is not None and known.kind == KIND_HEATER:
        _turn_into_heater(hass, entry, known)
        model = known
    if model.kind == KIND_HEATER:
        return await _setup_heater(hass, entry, model)
    if ble_device is None:
        raise ConfigEntryNotReady(
            f"Chihiros lamp {address} not currently reachable via Bluetooth"
        )

    # Up to 0.9.1 a dosing pump and the like could be added as a lamp. Stop before the
    # first command goes out; the title may be renamed, so check both names.
    if is_unsupported(entry.title) or is_unsupported(str(ble_device.name)):
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="not_supported",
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
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))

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
    unloaded = await hass.config_entries.async_unload_platforms(entry, _platforms(entry))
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
