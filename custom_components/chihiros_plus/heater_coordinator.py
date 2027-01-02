"""Reads one heater every few minutes, and changes it only when asked to.

A heater accepts one Bluetooth connection, so holding on to it would lock out
the My Chihiros app. Each reading therefore connects, asks for the status,
listens for the answers and lets go again.

The heater never reports its target temperature and ignores large jumps. So the
user copies the target from its display once; from there it goes in small steps.
Whenever we cannot be sure where the heater ended up, the target is forgotten
and has to be copied again: a wrong guess would be worse than none.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import logging

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .const import DOMAIN
from .devices import ChihirosModel
from .heater_limits import SILENT_MINUTES, Limits
from .messages import Messages
from .notify_policy import split_service
from .protocol import MessageIdCounter, query_status
from .protocol.heater import (
    POWER_CHOICES,
    HeaterFrame,
    HeaterMeasurement,
    HeaterPower,
    HeaterStatus,
    parse_heater_frame,
    set_state_frames,
    steps,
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

# The targets offered, in tenths of a °C.
TARGET_MIN = 180
TARGET_MAX = 320
# A larger change than this at once has to be confirmed.
BIG_STEP = 20
# Pause between the steps, and the time one step may take.
STEP_PAUSE = 0.1
STEP_TIMEOUT = 2

Ask = Callable[[set[str]], Awaitable[None]]


class HeaterSetError(HomeAssistantError):
    """A change that was refused or failed; ``key`` says why.

    The key is a text in the integration's ``exceptions`` and, as
    ``heatererr_<key>``, in the panel.
    """

    def __init__(self, key: str) -> None:
        super().__init__(key, translation_domain=DOMAIN, translation_key=key)
        self.key = key


@dataclass(frozen=True, slots=True)
class HeaterJob:
    """A change on its way to the heater, in tenths of a °C."""

    start: int
    reached: int
    target: int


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


# Saved with the entry. The target is absent while it is unknown.
_OPT_TARGET = "heater_target"
_OPT_TARGET_AT = "heater_target_at"
_OPT_HIGHEST_POWER = "heater_highest_power"
_OPT_LIMITS = "heater_limits"
_OPT_NOTIFY = "notify_service"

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
        self.job: HeaterJob | None = None
        # Where the last change broke off, until the target is copied again.
        self.lost_at: int | None = None
        self.last_change: dict[str, object] | None = None
        self.warnings: frozenset[str] = frozenset()
        self._started = dt_util.utcnow()
        self._stopping = False

    # -- reading -------------------------------------------------------------

    async def _async_update_data(self) -> HeaterData:
        """One reading. A failure keeps the old values, which then grow stale."""
        async with self._reading:
            found: dict[str, HeaterFrame] = {}
            error: str | None = None
            try:
                async with asyncio.timeout(READ_TIMEOUT), self._link(found) as (_, ask):
                    await ask(set(_PART.values()))
            except TransportError as err:
                error = str(err)
            except TimeoutError:
                error = "timed out"
            if found:
                if self.failures:
                    _LOGGER.info("%s: reading again", self.name)
                self.failures = 0
                self.last_error = error
                data = self._merge(found)
            else:
                self._failed(error or "connected, but the heater did not answer")
                data = replace(self.data)
            self._check_limits(data)
            return data

    @asynccontextmanager
    async def _link(
        self, found: dict[str, HeaterFrame]
    ) -> AsyncIterator[tuple[object, Ask]]:
        """Connect, collect answers in ``found``, and always let go again."""
        from homeassistant.components import bluetooth

        from .bluetooth import HAChihirosTransport

        address = self.entry.data[CONF_ADDRESS]
        device = bluetooth.async_ble_device_from_address(self.hass, address, connectable=True)
        if device is None:
            raise TransportError("not in range, or in use by the My Chihiros app")
        info = bluetooth.async_last_service_info(self.hass, address, connectable=True)
        self.rssi = info.rssi if info else None

        arrived = asyncio.Event()

        def _received(data: bytes) -> None:
            frame = parse_heater_frame(data)
            self.frames.append((dt_util.utcnow(), data.hex(), frame is not None))
            if frame is not None:
                found[_PART[type(frame)]] = frame
                arrived.set()

        transport = HAChihirosTransport(
            device, self.entry.title, notify_handler=_received, parser=bytes
        )

        async def _ask(parts: set[str]) -> None:
            """Ask for the status until these parts are in, or give up quietly."""
            for _ in range(ASK_TIMES):
                await transport.send(query_status(self._msg_id))
                try:
                    async with asyncio.timeout(LISTEN_SECONDS):
                        while not parts <= found.keys():
                            arrived.clear()
                            await arrived.wait()
                    return
                except TimeoutError:
                    continue

        try:
            await transport.connect()
            yield transport, _ask
        finally:
            await transport.disconnect()

    def _merge(self, found: dict[str, HeaterFrame]) -> HeaterData:
        now = dt_util.utcnow()
        if (power := found.get("power")) is not None:
            highest = self.entry.options.get(_OPT_HIGHEST_POWER, 0)
            if power.configured_power > highest:
                self._save({_OPT_HIGHEST_POWER: power.configured_power})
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

    # -- changing ------------------------------------------------------------

    @property
    def target(self) -> int | None:
        """The target in tenths of a °C: copied by the user or sent by us."""
        value = self.entry.options.get(_OPT_TARGET)
        return value if isinstance(value, int) else None

    @property
    def power_choices(self) -> list[int]:
        """The power settings on offer, up to the highest this heater reported.

        The maximum differs per model and the heater does not tell it.
        """
        current = self.data.power.configured_power if self.data.power else None
        highest = self.entry.options.get(_OPT_HIGHEST_POWER, 0)
        choices = {w for w in POWER_CHOICES if w <= highest}
        return sorted(choices | ({current} if current else set()))

    @callback
    def _save_target(self, tenths: int | None) -> None:
        known = tenths is not None
        self._save({
            _OPT_TARGET: tenths,
            _OPT_TARGET_AT: dt_util.utcnow().isoformat() if known else None,
        })

    @callback
    def async_copy_target(self, temperature: float) -> None:
        """The user read this target from the heater's display. Sends nothing."""
        if self.job is not None:
            raise HeaterSetError("heater_busy")
        self._save_target(_tenths(temperature))
        self.lost_at = None
        self.async_update_listeners()

    async def async_set(
        self,
        temperature: float | None = None,
        power: int | None = None,
        *,
        confirmed: bool = False,
    ) -> None:
        """Change the target and/or the power. Raises HeaterSetError if it fails."""
        if self.job is not None:
            raise HeaterSetError("heater_busy")
        start = self.target
        if start is None:
            raise HeaterSetError("heater_target_unknown")
        target = start if temperature is None else _tenths(temperature)
        if abs(target - start) > BIG_STEP and not confirmed:
            raise HeaterSetError("heater_big_step")
        if power is not None and power not in self.power_choices:
            raise HeaterSetError("heater_power_not_offered")
        self.job = HeaterJob(start, start, target)
        self.last_change = {"from": start / 10, "to": target / 10, "power": power, "result": "busy"}
        self.async_update_listeners()
        result = "interrupted"
        try:
            async with self._reading:
                await self._change(start, target, power)
            result = "ok"
        except HeaterSetError as err:
            result = err.key
            raise
        finally:
            self.last_change["result"] = result
            self.job = None
            self._check_limits(self.data)
            self.async_update_listeners()

    async def _change(self, start: int, target: int, power: int | None) -> None:
        found: dict[str, HeaterFrame] = {}
        way = steps(start, target)
        touched = done = False
        try:
            async with (
                asyncio.timeout(READ_TIMEOUT + len(way) * STEP_TIMEOUT),
                self._link(found) as (transport, ask),
            ):
                # Power travels with every target, so it has to be the real one.
                await ask({"power"})
                watts = found["power"].configured_power if "power" in found else 0
                if not watts:
                    raise HeaterSetError("heater_no_answer")
                watts = power or watts
                # From here on the heater may be anywhere on the way. Forget the
                # target first, so that even a power cut leaves no wrong value.
                touched = True
                self._save_target(None)
                for tenths in way:
                    if self._stopping:
                        raise TransportError("stopped")
                    for frame in set_state_frames(tenths, watts, self._msg_id):
                        await transport.send(frame)
                    self.job = HeaterJob(start, tenths, target)
                    self.async_update_listeners()
                    await asyncio.sleep(STEP_PAUSE)
                self._save_target(target)
                self.lost_at = None
                done = True
                found.pop("power")
                await ask({"power"})
        except (TransportError, TimeoutError) as err:
            self.last_error = str(err) or "timed out"
            if not touched:
                raise HeaterSetError("heater_not_reached") from err
            if not done:
                self.lost_at = self.job.reached
                raise HeaterSetError("heater_lost") from err
            # Everything was sent and acknowledged; only the check is missing.
        finally:
            if found:
                self.async_set_updated_data(self._merge(found))
        if power is None:
            return
        answer = found.get("power")
        if answer is None or answer.configured_power != power:
            raise HeaterSetError("heater_power_unconfirmed")

    # -- the user's own limits -----------------------------------------------

    @property
    def limits(self) -> Limits | None:
        return Limits.load(self.entry.options.get(_OPT_LIMITS))

    async def async_set_limits(self, limits: Limits | None, service: str | None) -> None:
        """Save the limits (None: off) and where a push goes, and check at once."""
        self._save({
            _OPT_LIMITS: limits.as_dict() if limits else None,
            _OPT_NOTIFY: service if split_service(service) else None,
        })
        self._check_limits(self.data)
        self.async_update_listeners()

    @callback
    def _check_limits(self, data: HeaterData) -> None:
        limits, before = self.limits, self.warnings
        temperature = data.measurement.temperature if data.fresh("measurement") else None
        last = data.received.get("measurement", self._started)
        silent_for = (dt_util.utcnow() - last).total_seconds()
        self.warnings = (
            limits.check(temperature, silent_for, before) if limits else frozenset()
        )
        for kind in self.warnings - before:
            self._warn(kind, limits, temperature)
        for kind in before - self.warnings:
            persistent_notification.async_dismiss(self.hass, self._notice_id(kind))

    def _notice_id(self, kind: str) -> str:
        return f"{DOMAIN}_{self.entry.entry_id}_heater_{kind}"

    @callback
    def _warn(self, kind: str, limits: Limits, temperature: float | None) -> None:
        """A notice in Home Assistant, plus a push when a service was chosen."""
        messages: Messages = self.hass.data[DOMAIN]["messages"]
        unit = self.hass.config.units.temperature_unit

        def shown(value: float | None) -> str:
            if value is None:
                return "?"
            value = TemperatureConverter.convert(value, UnitOfTemperature.CELSIUS, unit)
            return f"{value:.1f} {unit}"

        text = messages.msg(
            f"heaterwarn_{kind}",
            name=self.entry.title,
            temperature=shown(temperature),
            limit=shown(limits.low if kind == "cold" else limits.high),
            minutes=SILENT_MINUTES,
        )
        title = messages.msg("alert_title")
        persistent_notification.async_create(
            self.hass, text, title=title, notification_id=self._notice_id(kind)
        )
        target = split_service(self.entry.options.get(_OPT_NOTIFY))
        if target and self.hass.services.has_service(*target):
            self.hass.async_create_background_task(
                self.hass.services.async_call(
                    *target, {"title": title, "message": text}, blocking=False
                ),
                name=f"{self.name}_notify",
            )

    # -- the calls every device of this integration offers -------------------

    async def async_reconnect(self) -> bool:
        """Take a reading now. True when the heater answered."""
        await self.async_refresh()
        return self.failures == 0

    async def async_stop(self) -> None:
        """A running reading is cancelled with the entry; a change stops here."""
        self._stopping = True
        for kind in self.warnings:
            persistent_notification.async_dismiss(self.hass, self._notice_id(kind))

    @callback
    def _save(self, values: dict[str, object]) -> None:
        """Store these options; None removes one."""
        options = {**self.entry.options, **values}
        self.hass.config_entries.async_update_entry(
            self.entry, options={k: v for k, v in options.items() if v is not None}
        )

    async def _set_option(self, key: str, value: object) -> None:
        self._save({key: value})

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
            "control": {
                "target": self.target / 10 if self.target is not None else None,
                "target_at": self.entry.options.get(_OPT_TARGET_AT),
                "min": TARGET_MIN / 10,
                "max": TARGET_MAX / 10,
                "big_step": BIG_STEP / 10,
                "powers": self.power_choices,
                "job": {
                    "start": self.job.start / 10,
                    "reached": self.job.reached / 10,
                    "target": self.job.target / 10,
                } if self.job else None,
                "lost_at": self.lost_at / 10 if self.lost_at is not None else None,
            },
            "limits": self.limits.as_dict() if self.limits else None,
            "warnings": sorted(self.warnings),
            "notify_service": self.entry.options.get(_OPT_NOTIFY),
            "sidebar": bool(self.entry.options.get("sidebar", True)),
            "gear_panel": bool(self.entry.options.get("gear_panel", True)),
            "version": self.hass.data.get(DOMAIN, {}).get("version", ""),
        }


def _tenths(temperature: float) -> int:
    """°C to tenths; refuses what an aquarium should never be set to."""
    if not TARGET_MIN / 10 <= temperature <= TARGET_MAX / 10:       # also refuses NaN
        raise HeaterSetError("heater_out_of_range")
    return round(temperature * 10)
