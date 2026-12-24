"""Switch platform: the manual rainbow overlay on/off."""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import ChihirosEntity


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([ChihirosRainbowSwitch(entry.runtime_data)])


class ChihirosRainbowSwitch(ChihirosEntity, SwitchEntity):
    """Turns the rainbow overlay on/off without touching the program."""

    _attr_translation_key = "rainbow"
    _attr_icon = "mdi:palette"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = self._uid("rainbow")

    @property
    def is_on(self) -> bool:
        return self.coordinator.rainbow_active

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_start_rainbow()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_stop_rainbow()

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()
