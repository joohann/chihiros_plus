"""Number platform: manual per-channel control and rainbow parameters.

Setting a channel puts the lamp in manual mode and sends the updated RGBW.
These are a convenience alongside the light entity; the light and these
numbers stay in sync via the coordinator's desired state. The rainbow numbers
edit the overlay's persisted parameters and apply live while it is running.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import ChihirosEntity
from .protocol import RGBW


@dataclass(frozen=True, kw_only=True)
class ChannelNumberDescription(NumberEntityDescription):
    get_fn: Callable[[RGBW], int]
    field: str


CHANNELS: tuple[ChannelNumberDescription, ...] = (
    ChannelNumberDescription(key="red", translation_key="red", icon="mdi:palette",
                             field="r", get_fn=lambda c: c.r),
    ChannelNumberDescription(key="green", translation_key="green", icon="mdi:palette",
                             field="g", get_fn=lambda c: c.g),
    ChannelNumberDescription(key="blue", translation_key="blue", icon="mdi:palette",
                             field="b", get_fn=lambda c: c.b),
    ChannelNumberDescription(key="white", translation_key="white", icon="mdi:palette",
                             field="w", get_fn=lambda c: c.w),
)


@dataclass(frozen=True, kw_only=True)
class RainbowNumberDescription(NumberEntityDescription):
    field: str
    min_value: int
    max_value: int
    step: int
    unit: str


RAINBOW_NUMBERS: tuple[RainbowNumberDescription, ...] = (
    RainbowNumberDescription(
        key="rainbow_cycle_seconds", translation_key="rainbow_cycle_seconds",
        icon="mdi:palette-swatch", field="cycle_seconds",
        min_value=10, max_value=600, step=5, unit=UnitOfTime.SECONDS,
    ),
    RainbowNumberDescription(
        key="rainbow_step_seconds", translation_key="rainbow_step_seconds",
        icon="mdi:timer-sand", field="step_seconds",
        min_value=1, max_value=10, step=1, unit=UnitOfTime.SECONDS,
    ),
    RainbowNumberDescription(
        key="rainbow_brightness", translation_key="rainbow_brightness",
        icon="mdi:brightness-6", field="brightness",
        min_value=1, max_value=100, step=1, unit=PERCENTAGE,
    ),
    RainbowNumberDescription(
        key="rainbow_duration_minutes", translation_key="rainbow_duration_minutes",
        icon="mdi:timer-outline", field="duration_minutes",
        min_value=5, max_value=480, step=5, unit=UnitOfTime.MINUTES,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities = [ChihirosChannelNumber(coordinator, desc) for desc in CHANNELS]
    entities += [ChihirosRainbowNumber(coordinator, desc) for desc in RAINBOW_NUMBERS]
    async_add_entities(entities)


class ChihirosChannelNumber(ChihirosEntity, NumberEntity):
    entity_description: ChannelNumberDescription
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, description: ChannelNumberDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = self._uid(f"channel_{description.key}")

    @property
    def native_value(self) -> float:
        return self.entity_description.get_fn(self.coordinator.data.desired)

    async def async_set_native_value(self, value: float) -> None:
        current = self.coordinator.data.desired
        updated = replace(current, **{self.entity_description.field: int(value)})
        await self.coordinator.async_set_manual_rgbw(updated)

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()


class ChihirosRainbowNumber(ChihirosEntity, NumberEntity):
    entity_description: RainbowNumberDescription
    _attr_mode = NumberMode.SLIDER
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, description: RainbowNumberDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = self._uid(description.key)
        self._attr_native_min_value = description.min_value
        self._attr_native_max_value = description.max_value
        self._attr_native_step = description.step
        self._attr_native_unit_of_measurement = description.unit

    @property
    def native_value(self) -> float:
        return float(getattr(self.coordinator.rainbow_params, self.entity_description.field))

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_rainbow_params(
            **{self.entity_description.field: int(value)}
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()
