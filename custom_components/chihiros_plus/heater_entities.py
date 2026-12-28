"""Entities of a heater. All read-only."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)

from .entity import ChihirosEntity
from .heater_coordinator import HeaterCoordinator, HeaterData


@dataclass(frozen=True, kw_only=True)
class HeaterSensorDescription(SensorEntityDescription):
    part: str  # the report the value comes from (see HeaterData)
    value_fn: Callable[[HeaterData], float | int]


SENSORS: tuple[HeaterSensorDescription, ...] = (
    HeaterSensorDescription(
        key="water_temperature",
        translation_key="water_temperature",
        part="measurement",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda d: d.measurement.temperature,
    ),
    HeaterSensorDescription(
        key="heater_power",
        translation_key="heater_power",
        part="measurement",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.measurement.power,
    ),
    HeaterSensorDescription(
        key="configured_power",
        translation_key="configured_power",
        part="power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.power.configured_power,
    ),
    HeaterSensorDescription(
        key="hours_since_cleaning",
        translation_key="hours_since_cleaning",
        part="status",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.status.hours_since_cleaning,
    ),
    HeaterSensorDescription(
        key="heating_time",
        translation_key="heating_time",
        part="power",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=0,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.power.heating_seconds,
    ),
)


def heater_sensors(coordinator: HeaterCoordinator) -> list[HeaterSensor]:
    return [HeaterSensor(coordinator, desc) for desc in SENSORS]


class HeaterSensor(ChihirosEntity, SensorEntity):
    entity_description: HeaterSensorDescription

    def __init__(self, coordinator, description: HeaterSensorDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = self._uid(description.key)

    @property
    def available(self) -> bool:
        """An old temperature must not look like the current one."""
        return self.coordinator.data.fresh(self.entity_description.part)

    @property
    def native_value(self):
        return self.entity_description.value_fn(self.coordinator.data)


class HeaterAlarmBinarySensor(ChihirosEntity, BinarySensorEntity):
    """On while the heater reports any alarm; which ones are in ``alarms``."""

    _attr_translation_key = "heater_alarm"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = self._uid("heater_alarm")

    @property
    def available(self) -> bool:
        """Unknown is not the same as no alarm."""
        return self.coordinator.data.fresh("status")

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data.status.alarms)

    @property
    def extra_state_attributes(self) -> dict[str, list[str]]:
        return {"alarms": list(self.coordinator.data.status.alarms)}
