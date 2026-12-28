"""Reads one heater every few minutes. It never changes anything on it.

A heater accepts one Bluetooth connection, so holding on to it would lock out
the My Chihiros app. Each reading therefore connects, asks for the status,
listens for the answers and lets go again.
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .devices import ChihirosModel
from .protocol import MessageIdCounter, query_status
from .protocol.heater import (
    HeaterFrame,
    HeaterMeasurement,
    HeaterPower,
    HeaterStatus,
    parse_heater_frame,
)
from .transport import TransportError

_LOGGER = logging.getLogger(__name__)

READ_INTERVAL = timedelta(minutes=5)
# One missed reading is normal over Bluetooth; after three, stop trusting it.
MAX_AGE = READ_INTERVAL * 3 + timedelta(minutes=1)
# How long to listen for answers, and how often to ask within one connection.
LISTEN_SECONDS = 15
ASK_TIMES = 2
# Connecting can hang on a busy proxy. Longer than this helps nobody.
READ_TIMEOUT = 100


@dataclass(frozen=True, slots=True)
class HeaterData:
    """The last value of every kind of report, and when each came in."""

    measurement: HeaterMeasurement | None = None
    power: HeaterPower | None = None
    status: HeaterStatus | None = None
    received: dict[str, datetime] = field(default_factory=dict)
    # When each active alarm was first read.
    alarm_since: dict[str, datetime] = field(default_factory=dict)

    def fresh(self, part: str) -> bool:
        """Whether this part is recent enough to present as current."""
        at = self.received.get(part)
        return at is not None and dt_util.utcnow() - at <= MAX_AGE


_PART = {HeaterMeasurement: "measurement", HeaterPower: "power", HeaterStatus: "status"}


class HeaterCoordinator(DataUpdateCoordinator[HeaterData]):
    """Owns the readings of one heater."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, model: ChihirosModel) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=READ_INTERVAL,
        )
        self.entry = entry
        self.model = model
        self.data = HeaterData()
        self.rssi: int | None = None
        self.failures = 0
        self.last_error: str | None = None
        # Raw answers for the diagnostics file: the way to support a heater
        # that reports something we do not know yet.
        self.frames: deque[tuple[datetime, str, bool]] = deque(maxlen=40)
        self._msg_id = MessageIdCounter()
        self._reading = asyncio.Lock()

    # -- reading -------------------------------------------------------------

    async def _async_update_data(self) -> HeaterData:
        """One reading. A failure keeps the old values, which then grow stale."""
        async with self._reading:
            found: dict[str, HeaterFrame] = {}
            error: str | None = None
            try:
                async with asyncio.timeout(READ_TIMEOUT):
                    await self._read(found)
            except TransportError as err:
                error = str(err)
            except TimeoutError:
                error = "timed out"
            if not found:
                self._failed(error or "connected, but the heater did not answer")
                return replace(self.data)
            if self.failures:
                _LOGGER.info("%s: reading again", self.name)
            self.failures = 0
            self.last_error = error
            return self._merge(found)

    async def _read(self, found: dict[str, HeaterFrame]) -> None:
        from homeassistant.components import bluetooth

        from .bluetooth import HAChihirosTransport

        address = self.entry.data[CONF_ADDRESS]
        device = bluetooth.async_ble_device_from_address(self.hass, address, connectable=True)
        if device is None:
            raise TransportError("not in range, or in use by the My Chihiros app")
        info = bluetooth.async_last_service_info(self.hass, address, connectable=True)
        self.rssi = info.rssi if info else None

        complete = asyncio.Event()

        def _received(data: bytes) -> None:
            frame = parse_heater_frame(data)
            self.frames.append((dt_util.utcnow(), data.hex(), frame is not None))
            if frame is not None:
                found[_PART[type(frame)]] = frame
                if len(found) == len(_PART):
                    complete.set()

        transport = HAChihirosTransport(
            device, self.entry.title, notify_handler=_received, parser=bytes
        )
        try:
            await transport.connect()
            for _ in range(ASK_TIMES):
                await transport.send(query_status(self._msg_id))
                try:
                    async with asyncio.timeout(LISTEN_SECONDS):
                        await complete.wait()
                    return
                except TimeoutError:
                    continue
        finally:
            await transport.disconnect()

    def _merge(self, found: dict[str, HeaterFrame]) -> HeaterData:
        now = dt_util.utcnow()
        since = self.data.alarm_since
        if (status := found.get("status")) is not None:
            since = {name: since.get(name, now) for name in status.alarms}
        return replace(
            self.data,
            **found,
            received={**self.data.received, **dict.fromkeys(found, now)},
            alarm_since=since,
        )

    def _failed(self, reason: str) -> None:
        self.failures += 1
        self.last_error = reason
        level = logging.INFO if self.failures == 1 else logging.DEBUG
        _LOGGER.log(level, "%s: no reading: %s", self.name, reason)

    # -- the calls every device of this integration offers -------------------

    async def async_reconnect(self) -> bool:
        """Take a reading now. True when the heater answered."""
        await self.async_refresh()
        return self.failures == 0

    async def async_stop(self) -> None:
        """Nothing to close: a running reading is cancelled with the entry."""

    async def _set_option(self, key: str, value: object) -> None:
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, key: value}
        )

    async def async_set_sidebar(self, enabled: bool) -> None:
        await self._set_option("sidebar", enabled)

    async def async_set_gear_panel(self, enabled: bool) -> None:
        await self._set_option("gear_panel", enabled)

    async def async_set_tank(self, name: str | None) -> None:
        await self._set_option("tank", (name or "").strip() or None)

    # -- for the panel -------------------------------------------------------

    @property
    def connection(self) -> str:
        """In the panel's words: did the last reading work, and if not, for how long."""
        if not self.data.received and not self.failures:
            return "unknown"
        if self.failures == 0:
            return "connected"
        fresh = any(self.data.fresh(part) for part in _PART.values())
        return "reconnecting" if fresh else "offline"

    @callback
    def snapshot(self) -> dict:
        """A JSON-serialisable view of this heater for the panel."""
        d = self.data
        measured = d.received.get("measurement")
        return {
            "entry_id": self.entry.entry_id,
            "name": self.entry.title,
            "model": self.model.name,
            # None: the panel shows it with the only aquarium there is.
            "tank": self.entry.options.get("tank"),
            "connection": self.connection,
            "rssi": self.rssi,
            "interval_minutes": int(READ_INTERVAL.total_seconds() // 60),
            "temperature": d.measurement.temperature if d.measurement else None,
            "temperature_entity": er.async_get(self.hass).async_get_entity_id(
                "sensor", DOMAIN, f"{self.entry.entry_id}_water_temperature"
            ),
            "measured_at": measured.isoformat() if measured else None,
            "measurement_fresh": d.fresh("measurement"),
            "power": d.measurement.power if d.measurement else None,
            "configured_power": d.power.configured_power if d.power else None,
            "hours_since_cleaning": d.status.hours_since_cleaning if d.status else None,
            "status_fresh": d.fresh("status"),
            "alarms": [
                {"key": name, "since": d.alarm_since[name].isoformat()}
                for name in (d.status.alarms if d.status else ())
            ],
            "sidebar": bool(self.entry.options.get("sidebar", True)),
            "gear_panel": bool(self.entry.options.get("gear_panel", True)),
            "version": self.hass.data.get(DOMAIN, {}).get("version", ""),
        }
