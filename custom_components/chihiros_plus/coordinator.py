"""Runtime coordinator: binds the engine, controller and watchdog for one lamp.

One coordinator per config entry (one lamp). It periodically asks the Aquarium
Light Engine for the desired state and pushes it through the Light Controller
(which routes via the Watchdog). Manual control and program switching go
through the same single path — no per-program scheduler, no BLE logic here.

The engine computes desired state even while offline; the controller reports
``confirmed`` only when the lamp acknowledged, so entities can show the honest
desired-vs-confirmed difference. This module is the boundary where Home
Assistant meets the pure layers; the layers below it never import HA.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import timedelta

import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .connection_log import (
    EVENT_DISCONNECTED,
    EVENT_FOUND_DISCONNECTED,
    EVENT_RECONNECT_FAILED,
    EVENT_RECONNECTED,
    ConnectionEvent,
    ConnectionLog,
)
from .const import DOMAIN
from .controller import Calibration, LightController
from .devices import ChihirosModel
from .engine import PRESETS, LightEngine, LightState, Phase, ProgramParameters
from .engine.programs import MOONLIGHT, NATURAL_DAY
from .messages import Messages
from .mode_state import (
    MODE_MANUAL,
    MODE_OFF,
    MODE_PROGRAM,
    persist_mode_options,
    restore_mode,
)
from .moonlight_gate import SWITCH_MODES, moonlight_gate
from .notify_policy import (
    normalize_after,
    push_due,
    split_service,
)
from .protocol import RGBW
from .transport import Transport
from .watchdog import ConnectionState, Watchdog, WatchdogConfig

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=30)
# An unchanged, confirmed output is deduped (no BLE traffic), so a lamp that
# silently drops off the link — or power-cycles and forgets its output — would
# go unnoticed. Twice an hour the current output is re-sent regardless: that
# both detects a lost link (and starts the unreachable notifications) and
# re-asserts the desired light, e.g. moonlight after a lamp reset.
HEALTH_CHECK_INTERVAL = timedelta(minutes=30)
# Safety net: an apply still running after this long is considered stuck and
# is cancelled, so the next tick can start a fresh one. (Every BLE call is
# already bounded by the watchdog's op_timeout; this guards everything else.)
APPLY_STALE_AFTER = timedelta(minutes=10)
# After the link drops on its own we reconnect straight away, but not more
# often than this: a proxy that keeps dropping the link would otherwise be
# hammered. Within this window the next 30 s tick does the reconnect instead.
LINK_LOST_RECONNECT_MIN_GAP = timedelta(seconds=10)
# A preview step only holds for this long. The panel sends one every second, so
# closing the browser halfway hands the lamp back instead of leaving it stuck.
PREVIEW_HOLD_SECONDS = 10
# The connection log lives in .storage so it survives a restart. Writes are
# batched: a burst of drops and reconnects becomes one file write.
CONNECTION_LOG_STORE_VERSION = 1
CONNECTION_LOG_SAVE_DELAY = 10   # seconds

# Default aquarium photoperiod when following the sun and the user hasn't set a
# day length. A real sunrise→sunset day (13–16 h in summer) is far too long for
# an aquarium and promotes algae; 6–8 h is the usual recommendation, so we
# default to a conservative 8 h ending at the real sunset.
DEFAULT_PHOTOPERIOD_MINUTES = 8 * 60



@dataclass(slots=True)
class CoordinatorData:
    """Snapshot entities render from. All values are honest, never fabricated."""

    mode: str
    program_key: str
    program_name: str
    phase: Phase
    desired: RGBW
    confirmed: RGBW | None       # None == UNKNOWN (unacknowledged)
    brightness: int
    connection: ConnectionState
    rssi: int | None
    seconds_since_success: float | None
    is_confirmed: bool
    # Length of the current outage (0 while connected), timed from the real
    # drop or first failure. Not "time since the last write": an idle link
    # sends nothing for up to half an hour.
    seconds_unreachable: float = 0.0


def connection_log_store_key(entry_id: str) -> str:
    """The .storage key that holds one lamp's connection log."""
    return f"{DOMAIN}.connection_log.{entry_id}"


class ChihirosCoordinator(DataUpdateCoordinator[CoordinatorData]):
    """Drives one lamp on an interval, and on demand."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        transport: Transport,
        model: ChihirosModel,
        *,
        calibration: Calibration | None = None,
        watchdog_config: WatchdogConfig | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}:{entry.title}",
            update_interval=UPDATE_INTERVAL,
        )
        self.entry = entry
        self.model = model
        self._stopped = False
        # Texts for notifications, in Home Assistant's language.
        self.messages: Messages = (
            hass.data.get(DOMAIN, {}).get("messages") or Messages({})
        )
        self.transport = transport
        self.watchdog = Watchdog(transport, watchdog_config or WatchdogConfig())
        # History of link drops and reconnects, for diagnostics and the panel.
        self.connection_log = ConnectionLog()
        self._log_store: Store[dict] = Store(
            hass,
            CONNECTION_LOG_STORE_VERSION,
            connection_log_store_key(entry.entry_id),
        )
        self._outage_started: float | None = None   # monotonic, while in an outage
        self._outage_failure_logged = False
        self._last_link_lost_reconnect: float = 0.0
        if hasattr(transport, "on_link_lost"):
            transport.on_link_lost = self._on_link_lost
        self.controller = LightController(
            entry.title, self.watchdog, calibration=calibration
        )
        # Restore the last selected program from the entry options so a reload
        # or restart keeps it (BLE can't read the program back from the lamp).
        self._program_key = entry.options.get("program", "natural_day")
        # User overrides (start_minute / day_length_minutes) applied on top of
        # whichever preset is selected; persisted in the config entry options.
        self._overrides: dict[str, int] = dict(entry.options.get("overrides", {}))
        # Follow the real local sunrise/sunset by default; manual start/length
        # edits switch this off ("deviate"). Persisted in the entry options.
        self._follow_sun: bool = bool(entry.options.get("follow_sun", True))
        # Optional add-on: run Moonlight through the night on top of a day
        # program (instead of the lamp going fully off). Persisted in options.
        self._moonlight: bool = bool(entry.options.get("moonlight", False))
        # How moonlight ends: "all_night" (until next lights-on), "duration"
        # (moonlight_hours after lights-off), "time" (a clock end time) or
        # "switch" (only while a chosen entity is on/off) or "until_switch"
        # (until a chosen entity turns on, then off for the rest of the night).
        # Persisted in options.
        self._moonlight_mode: str = entry.options.get("moonlight_mode", "all_night")
        self._moonlight_hours: float = float(entry.options.get("moonlight_hours", 3))
        self._moonlight_off_minute: int = int(entry.options.get("moonlight_off_minute", 1380))
        self._moonlight_switch: str | None = entry.options.get("moonlight_switch")
        self._moonlight_invert: bool = bool(entry.options.get("moonlight_invert", False))
        # "until_switch": the helper already turned on this night. Persisted so
        # a restart before the next lights-on doesn't bring moonlight back.
        self._moonlight_latched: bool = bool(entry.options.get("moonlight_latched", False))
        self._program: ProgramParameters = NATURAL_DAY
        self._rebuild_engine()
        self._previous_program_key: str | None = None
        self._mode = MODE_PROGRAM
        self._manual = RGBW(0, 0, 0, 0)
        self._revert_cancel = None
        self._apply_task = None
        self._apply_started: float = 0.0   # monotonic seconds
        self._last_health_check: float | None = None   # monotonic seconds
        self._unreachable_notified = False
        # Optional push notification (Setup -> Notifications): a notify service
        # such as the user's phone, and after how many minutes to push first.
        self._notify_service: str | None = entry.options.get("notify_service")
        self._notify_after: int = normalize_after(entry.options.get("notify_after"))
        self._notify_reconnect: bool = bool(entry.options.get("notify_reconnect", True))
        self._pushed = False   # a push went out for the current outage
        self._identifying = False       # true while blinking for identify
        # Temporary overlays on top of the current mode. The mode, program and
        # any treatment stay as they are, so ending one simply uncovers them.
        self._maintenance = False       # full white for cleaning
        self._preview: RGBW | None = None
        self._preview_cancel = None
        self._pending: tuple[Phase, RGBW] = (Phase.NIGHT, RGBW(0, 0, 0, 0))
        # Active timed treatment (Blackout / Algae Protection for N days), if
        # any. Persisted in options so it survives restarts.
        self._treatment: dict | None = entry.options.get("treatment")
        if self._treatment:
            self._restore_treatment()
        # Restore the last mode (manual colour / off) so a restart doesn't
        # silently resume the program. Without this, turning the lamp off is
        # forgotten on reboot and the program — including its all-night
        # moonlight — comes back on, burning all night.
        self._mode, manual = restore_mode(
            entry.options.get("mode"),
            entry.options.get("manual"),
        )
        if manual is not None:
            self._manual = RGBW(*manual)
        # Optional CO₂ coupling: a user-chosen switch driven ON before lights on
        # and OFF before lights off, following the active program's photoperiod.
        self._co2_switch: str | None = entry.options.get("co2_switch")
        self._co2_before_on: int = int(entry.options.get("co2_before_on", 60))
        self._co2_before_off: int = int(entry.options.get("co2_before_off", 60))

    # -- program / mode control ---------------------------------------------

    def _persist_mode(self) -> None:
        """Persist the current mode (and manual colour) so a restart restores
        it instead of silently falling back to the program."""
        opts = persist_mode_options(
            self.entry.options, self._mode, self._manual.as_tuple()
        )
        self.hass.config_entries.async_update_entry(self.entry, options=opts)

    @property
    def program_key(self) -> str:
        return self._program_key

    @property
    def mode(self) -> str:
        return self._mode

    def _sun_times(self) -> dict[str, int] | None:
        """Today's real sunrise/sunset in local minutes, or None if unavailable."""
        from homeassistant.helpers.sun import get_astral_event_date

        today = dt_util.now().date()
        rise = get_astral_event_date(self.hass, "sunrise", today)
        set_ = get_astral_event_date(self.hass, "sunset", today)
        if rise is None or set_ is None:
            return None
        rise = dt_util.as_local(rise)
        set_ = dt_util.as_local(set_)
        return {
            "sunrise": rise.hour * 60 + rise.minute,
            "sunset": set_.hour * 60 + set_.minute,
        }

    def _apply_overrides(self, program: ProgramParameters) -> ProgramParameters:
        if self._follow_sun:
            sun = self._sun_times()
            if sun is not None:
                # Anchor the END to the real sunset; the day length is the
                # user's if set (adjust from the front), else the natural
                # sunrise->sunset span. Start = sunset - length.
                length = self._overrides.get("day_length_minutes") or DEFAULT_PHOTOPERIOD_MINUTES
                length = max(1, min(1440, int(length)))
                start = sun["sunset"] - length
                if start < 0:
                    start += 1440
                return program.with_overrides(
                    start_minute=start % 1440, day_length_minutes=length
                )
            # fall through to manual/preset if the sun schedule is unavailable
        ov = {k: v for k, v in self._overrides.items() if v is not None}
        return program.with_overrides(**ov) if ov else program

    # Programs that are themselves dark/night — the moonlight add-on doesn't
    # apply to these.
    _NO_MOONLIGHT = ("moonlight", "blackout")

    def _rebuild_engine(self) -> None:
        base = PRESETS.get(self._program_key, NATURAL_DAY)
        program = self._apply_overrides(base)
        if self._moonlight and self._program_key not in self._NO_MOONLIGHT:
            # How long moonlight runs after lights-off. "all_night"/"switch"
            # fill the whole night (switch is then gated live in _desired_state);
            # "duration" caps to N hours; "time" ends at a clock time.
            night = max(0, 1440 - program.day_length_minutes)
            minutes = night
            if self._moonlight_mode == "duration":
                minutes = min(night, max(0, round(self._moonlight_hours * 60)))
            elif self._moonlight_mode == "time":
                day_end_clock = (program.start_minute + program.day_length_minutes) % 1440
                delta = (self._moonlight_off_minute - day_end_clock) % 1440
                minutes = min(night, delta)
            night = minutes
            if night > 0:
                intensity = program.moonlight_intensity or MOONLIGHT.moonlight_intensity
                color = (
                    program.moonlight_color
                    if program.moonlight_intensity
                    else MOONLIGHT.moonlight_color
                )
                program = program.with_overrides(
                    moonlight_minutes=night,
                    moonlight_intensity=intensity,
                    moonlight_color=color,
                )
        self._program = program
        self._engine = LightEngine(self._program)

    # -- immediate refresh and shutdown --------------------------------------

    async def _refresh_now(self) -> None:
        """Recompute and send right away.

        ``async_request_refresh`` holds back a second call for ten seconds. For
        a lamp that means "off" pressed shortly after another change is late.
        Recomputing is cheap; the Bluetooth work runs in the background.
        """
        if not self._stopped:
            await self.async_refresh()

    async def _cancel_apply(self) -> None:
        """Stop the write in flight, so what follows can't be overwritten."""
        task, self._apply_task = self._apply_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def async_stop(self) -> None:
        """Release everything: called when the entry unloads."""
        self._stopped = True
        self.watchdog.close()
        self._cancel_revert()
        self._end_preview()
        await self._cancel_apply()
        await self._release_co2()
        await self.transport.disconnect()
        await self.async_save_connection_log()

    async def async_set_program(self, key: str) -> None:
        if key not in PRESETS:
            raise ValueError(f"unknown program '{key}'")
        self._clear_overlays()
        # Choosing another program ends a treatment. Choosing the treatment's
        # own program resumes it: dropping the countdown here would leave the
        # lamp in, say, Blackout for good.
        if self._treatment and self._treatment["program"] != key:
            self._cancel_revert()
            self._treatment = None
        self._program_key = key
        self._rebuild_engine()
        self._mode = MODE_PROGRAM
        opts = {**self.entry.options, "program": key, "mode": MODE_PROGRAM}
        if not self._treatment:
            opts.pop("treatment", None)
        self.hass.config_entries.async_update_entry(self.entry, options=opts)
        await self._refresh_now()

    async def async_set_schedule(
        self, start_minute: int | None, day_length_minutes: int | None
    ) -> None:
        """Set start time / day length overrides and persist them.

        Applied on top of the current program so the same override follows the
        user across preset changes. Persisted to the config entry options so it
        survives restarts.
        """
        if start_minute is not None:
            self._overrides["start_minute"] = max(0, min(1439, int(start_minute)))
            # Setting an explicit start means fully manual (stop following sun).
            self._follow_sun = False
        if day_length_minutes is not None:
            self._overrides["day_length_minutes"] = max(1, min(1440, int(day_length_minutes)))
            # Day length is honoured in BOTH modes: in follow-sun it adjusts the
            # start (front) while the sunset stays anchored to the real sun.
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={
                **self.entry.options,
                # A copy: Home Assistant only saves options that differ from
                # the ones it holds, and it would be holding this very dict.
                "overrides": dict(self._overrides),
                "follow_sun": self._follow_sun,
                "mode": MODE_PROGRAM,
            },
        )
        self._rebuild_engine()
        self._mode = MODE_PROGRAM
        await self._refresh_now()

    async def async_set_tank(self, name: str | None) -> None:
        """Assign this lamp to a tank/aquarium group (or clear it)."""
        name = (name or "").strip()
        opts = {**self.entry.options}
        if name:
            opts["tank"] = name
        else:
            opts.pop("tank", None)
        self.hass.config_entries.async_update_entry(self.entry, options=opts)
        await self._refresh_now()

    async def async_complete_onboarding(self) -> None:
        """Mark first-time setup as finished so the panel shows the controls."""
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, "onboarded": True}
        )
        await self._refresh_now()

    async def async_set_sidebar(self, enabled: bool) -> None:
        """Persist whether the custom panel shows in the sidebar (per entry)."""
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, "sidebar": bool(enabled)}
        )

    async def async_set_gear_panel(self, enabled: bool) -> None:
        """Persist whether the integration's gear opens the panel (per entry)."""
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, "gear_panel": bool(enabled)}
        )

    async def async_set_moonlight(
        self,
        enabled: bool,
        mode: str | None = None,
        hours: float | None = None,
        off_minute: int | None = None,
        switch: str | None = None,
        invert: bool | None = None,
    ) -> None:
        """Configure Moonlight-at-night: on/off, how it ends (all night / a set
        duration / a clock time / a switch), and the switch state that gates it."""
        self._moonlight = bool(enabled)
        if mode in ("all_night", "duration", "time", *SWITCH_MODES):
            self._moonlight_mode = mode
        if hours is not None:
            self._moonlight_hours = max(0.5, min(12, float(hours)))
        if off_minute is not None:
            self._moonlight_off_minute = max(0, min(1439, int(off_minute)))
        self._moonlight_switch = switch or None
        if invert is not None:
            self._moonlight_invert = bool(invert)
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={
                **self.entry.options,
                "moonlight": self._moonlight,
                "moonlight_mode": self._moonlight_mode,
                "moonlight_hours": self._moonlight_hours,
                "moonlight_off_minute": self._moonlight_off_minute,
                "moonlight_switch": self._moonlight_switch,
                "moonlight_invert": self._moonlight_invert,
                "mode": MODE_PROGRAM,
            },
        )
        self._rebuild_engine()
        self._mode = MODE_PROGRAM
        await self._refresh_now()

    async def async_set_follow_sun(self, enabled: bool) -> None:
        """Toggle following the real sunrise/sunset."""
        self._follow_sun = bool(enabled)
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={
                **self.entry.options,
                "follow_sun": self._follow_sun,
                "mode": MODE_PROGRAM,
            },
        )
        self._rebuild_engine()
        self._mode = MODE_PROGRAM
        await self._refresh_now()

    async def async_apply_custom_program(
        self, key: str, program: ProgramParameters
    ) -> None:
        """Apply a program built from user parameters (options/UI/services)."""
        self._cancel_revert()
        self._program_key = key
        self._program = program
        self._engine = LightEngine(program)
        self._mode = MODE_PROGRAM
        self._persist_mode()
        await self._refresh_now()

    async def async_start_temporary_program(self, key: str, days: float) -> None:
        """Run a program as a timed treatment, then auto-revert.

        Used by Blackout / Algae Protection: activate for N days then
        automatically restore the program that was active before. The treatment
        (program, start time, duration, revert target) is persisted in the entry
        options, so the countdown and auto-revert survive a restart.
        """
        if key not in PRESETS:
            raise ValueError(f"unknown program '{key}'")
        revert_to = (
            self._treatment["revert_to"]
            if self._treatment
            else (self._program_key if self._mode == MODE_PROGRAM else "natural_day")
        )
        self._treatment = {
            "program": key,
            "started": dt_util.utcnow().isoformat(),
            "days": float(days),
            "revert_to": revert_to,
        }
        self._clear_overlays()
        self._program_key = key
        self._rebuild_engine()
        self._mode = MODE_PROGRAM
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={
                **self.entry.options,
                "program": key,
                "treatment": self._treatment,
                "mode": MODE_PROGRAM,
            },
        )
        self._schedule_revert(days * 86400)
        await self._refresh_now()

    def _schedule_revert(self, seconds: float) -> None:
        self._cancel_revert()

        @callback
        def _revert(_now) -> None:
            self._revert_cancel = None
            self.hass.async_create_task(self.async_stop_treatment())

        self._revert_cancel = async_call_later(self.hass, max(1.0, seconds), _revert)

    def _restore_treatment(self) -> None:
        """After a restart, resume the countdown (or revert if already over)."""
        started = dt_util.parse_datetime(self._treatment.get("started", ""))
        if started is None:
            self._treatment = None
            return
        remaining = self._treatment["days"] * 86400 - (
            dt_util.utcnow() - started
        ).total_seconds()
        self._program_key = self._treatment["program"]
        if remaining <= 0:
            self.hass.async_create_task(self.async_stop_treatment())
        else:
            self._schedule_revert(remaining)

    async def async_stop_treatment(self) -> None:
        """End the treatment now and revert to the remembered program.

        A lamp that was switched off or set by hand meanwhile stays that way;
        only the program it will resume with changes.
        """
        if not self._treatment:
            return
        revert_to = self._treatment.get("revert_to", "natural_day")
        self._treatment = None
        self._cancel_revert()
        self._program_key = revert_to if revert_to in PRESETS else "natural_day"
        self._rebuild_engine()
        opts = {**self.entry.options, "program": self._program_key}
        opts.pop("treatment", None)
        self.hass.config_entries.async_update_entry(self.entry, options=opts)
        await self._refresh_now()

    def _cancel_revert(self) -> None:
        if self._revert_cancel is not None:
            self._revert_cancel()
            self._revert_cancel = None

    async def async_set_maintenance(self, enable: bool) -> None:
        """Cover the current mode with full white for cleaning, or uncover it."""
        self._clear_overlays()
        self._maintenance = bool(enable)
        await self._refresh_now()

    async def async_preview(self, color: RGBW | None) -> None:
        """Show one preview step, or end the preview (None). Never persisted."""
        self._end_preview()
        if color is not None:
            self._preview = color

            @callback
            def _expired(_now) -> None:
                self._preview_cancel = None
                self._preview = None
                self.hass.async_create_task(self._refresh_now())

            self._preview_cancel = async_call_later(
                self.hass, PREVIEW_HOLD_SECONDS, _expired
            )
        await self._refresh_now()

    def _end_preview(self) -> None:
        self._preview = None
        if self._preview_cancel is not None:
            self._preview_cancel()
            self._preview_cancel = None

    def _clear_overlays(self) -> None:
        self._maintenance = False
        self._end_preview()

    async def async_set_manual_rgbw(self, color: RGBW) -> None:
        self._clear_overlays()
        self._manual = color
        self._mode = MODE_OFF if color == RGBW(0, 0, 0, 0) else MODE_MANUAL
        self._persist_mode()
        await self._refresh_now()

    async def async_emergency_off(self) -> bool:
        self._clear_overlays()
        self._mode = MODE_OFF
        self._manual = RGBW(0, 0, 0, 0)
        self._persist_mode()
        # Don't queue behind a write that may be retrying for two minutes, and
        # don't let it finish after us with the old colour.
        await self._cancel_apply()
        ok = await self.controller.emergency_off()
        await self._refresh_now()
        return ok

    async def async_identify(self, cycles: int = 4) -> bool:
        """Blink the lamp a few times so the user can spot which physical unit
        this entry is, then restore the normal output. Uses full brightness on
        every channel and forces both states so nothing is deduped/skipped, and
        pauses the background apply loop so it can't overwrite the blink."""
        self._identifying = True
        ok = True
        full, dark = RGBW(100, 100, 100, 100), RGBW(0, 0, 0, 0)
        try:
            for _ in range(max(1, cycles)):
                ok = await self.controller.apply_rgbw(full, force=True) and ok
                await asyncio.sleep(0.55)
                await self.controller.apply_rgbw(dark, force=True)
                await asyncio.sleep(0.55)
        finally:
            self._identifying = False
        await self._refresh_now()   # back to the real desired output
        return ok

    async def async_sync_time(self) -> bool:
        return await self.controller.sync_time(dt_util.now())

    async def async_reconnect(self) -> bool:
        await self._cancel_apply()
        await self.transport.disconnect()
        ok = await self.watchdog.execute([])  # empty -> just (re)connect
        self._track_outage()
        self._last_health_check = None        # and send the output again
        await self._refresh_now()             # entities show the outcome now
        return ok

    # -- connection log persistence -----------------------------------------

    async def async_load_connection_log(self) -> None:
        """Restore the log from .storage. Called once, before the first refresh."""
        try:
            stored = await self._log_store.async_load()
        except Exception:  # pragma: no cover - a corrupt file must not block setup
            _LOGGER.warning("%s: could not read the stored connection log", self.name)
            return
        if isinstance(stored, dict):
            self.connection_log.load(stored.get("events"))

    async def async_save_connection_log(self) -> None:
        """Write the log now (on unload), instead of waiting for the delay."""
        await self._log_store.async_save(self._log_data())

    def _log_data(self) -> dict:
        return {"events": self.connection_log.to_list()}

    def _log_event(self, event: ConnectionEvent) -> None:
        self.connection_log.add(event)
        self._log_store.async_delay_save(self._log_data, CONNECTION_LOG_SAVE_DELAY)

    # -- link loss -----------------------------------------------------------

    def _on_link_lost(self) -> None:
        """Called by the transport when the link drops without us asking.

        Bleak may call this outside the event loop, so hop onto it first.
        """
        self.hass.loop.call_soon_threadsafe(self._handle_link_lost)

    @callback
    def _handle_link_lost(self) -> None:
        if self._stopped:
            return
        idle = self.watchdog.seconds_since_success()
        self.watchdog.mark_link_lost()
        if self._outage_started is None:
            self._outage_started = time.monotonic()
            self._outage_failure_logged = False
        self._log_event(
            ConnectionEvent(
                kind=EVENT_DISCONNECTED,
                at=self._now_iso(),
                rssi=self._rssi(),
                source=self._source(),
                seconds=idle,
            )
        )
        _LOGGER.info(
            "%s: Bluetooth link dropped (idle %s s, rssi %s, via %s); reconnecting",
            self.name,
            round(idle) if idle is not None else "?",
            self._rssi(),
            self._source(),
        )
        # Show "reconnecting" right away instead of a stale "connected".
        phase, desired = self._pending
        self.async_set_updated_data(self._build_snapshot(phase, desired))
        now = time.monotonic()
        if now - self._last_link_lost_reconnect >= LINK_LOST_RECONNECT_MIN_GAP.total_seconds():
            self._last_link_lost_reconnect = now
            self._schedule_apply()

    def _detect_silent_drop(self) -> None:
        """Log a link that is gone although no drop was reported.

        Without this, a proxy that never calls back would leave no trace at
        all: the next write simply reconnects as if nothing happened.
        """
        if (
            self.transport.is_connected
            or self._outage_started is not None
            or self.watchdog.status.state is not ConnectionState.CONNECTED
        ):
            return
        idle = self.watchdog.seconds_since_success()
        self.watchdog.mark_link_lost()
        self._outage_started = time.monotonic()
        self._outage_failure_logged = False
        self._log_event(
            ConnectionEvent(
                kind=EVENT_FOUND_DISCONNECTED,
                at=self._now_iso(),
                rssi=self._rssi(),
                source=self._source(),
                seconds=idle,
            )
        )
        _LOGGER.info(
            "%s: Bluetooth link found down without a drop report (idle %s s, via %s)",
            self.name,
            round(idle) if idle is not None else "?",
            self._source(),
        )

    def _track_outage(self) -> None:
        """Log the end of an outage, or the first failed reconnect within one."""
        st = self.watchdog.status
        if st.state is ConnectionState.CONNECTED:
            if self._outage_started is not None:
                self._log_event(
                    ConnectionEvent(
                        kind=EVENT_RECONNECTED,
                        at=self._now_iso(),
                        rssi=self._rssi(),
                        source=self._source(),
                        seconds=time.monotonic() - self._outage_started,
                    )
                )
                self._outage_started = None
                self._outage_failure_logged = False
            return
        if self._outage_started is None:
            # An outage that began with a failed write, not a reported drop.
            self._outage_started = time.monotonic() - self.watchdog.seconds_unreachable()
        if (
            st.state in (ConnectionState.OFFLINE, ConnectionState.ERROR)
            and not self._outage_failure_logged
        ):
            self._outage_failure_logged = True
            self._log_event(
                ConnectionEvent(
                    kind=EVENT_RECONNECT_FAILED,
                    at=self._now_iso(),
                    rssi=self._rssi(),
                    source=self._source(),
                    seconds=time.monotonic() - self._outage_started,
                    detail=st.last_error,
                )
            )

    @staticmethod
    def _now_iso() -> str:
        return dt_util.now().isoformat(timespec="seconds")

    def _rssi(self) -> int | None:
        return getattr(self.transport, "rssi", None)

    def _source(self) -> str | None:
        return getattr(self.transport, "source", None)

    def _source_name(self) -> str | None:
        """Friendly name of the adapter / proxy, e.g. "Aquarium BT Proxy"."""
        source = self._source()
        if not source:
            return None
        try:
            from homeassistant.components import bluetooth

            scanner = bluetooth.async_scanner_by_source(self.hass, source)
        except Exception:  # pragma: no cover - older HA or bluetooth not loaded
            return None
        return getattr(scanner, "name", None) if scanner else None

    # -- the single apply path ----------------------------------------------

    def _desired_state(self) -> tuple[Phase, RGBW]:
        if self._preview is not None:
            return Phase.PEAK, self._preview
        if self._maintenance:
            return Phase.PEAK, RGBW(100, 100, 100, 100)
        if self._mode == MODE_PROGRAM:
            state: LightState = self._engine.get_state(dt_util.now())
            # Helper-gated moonlight ("switch" / "until_switch").
            if (
                self._moonlight
                and self._moonlight_mode in SWITCH_MODES
                and self._moonlight_switch
            ):
                st = self.hass.states.get(self._moonlight_switch)
                glow, latched = moonlight_gate(
                    self._moonlight_mode,
                    in_moonlight=state.phase == Phase.MOONLIGHT,
                    helper_on=st is not None and st.state == "on",
                    invert=self._moonlight_invert,
                    latched=self._moonlight_latched,
                )
                if latched != self._moonlight_latched:
                    self._moonlight_latched = latched
                    self.hass.config_entries.async_update_entry(
                        self.entry,
                        options={**self.entry.options, "moonlight_latched": latched},
                    )
                if not glow:
                    return Phase.NIGHT, RGBW(0, 0, 0, 0)
            return state.phase, state.rgbw
        # manual / off: hold the user's colour, no phase from the engine
        return Phase.NIGHT if self._mode == MODE_OFF else Phase.PEAK, self._manual

    async def _async_update_data(self) -> CoordinatorData:
        """Return a snapshot immediately; do BLE work in the background.

        This MUST NOT await BLE I/O: async_config_entry_first_refresh() calls
        it during setup, and a slow connect here would block the whole entry
        from finishing (the "stuck Initialising" bug). The actual write runs in
        a background task and pushes a fresh snapshot when it completes.
        """
        # When following the sun, refresh the schedule each tick so it tracks
        # today's real sunrise/sunset (and drifts with the seasons). Cheap.
        if self._mode == MODE_PROGRAM and self._follow_sun:
            self._rebuild_engine()
        phase, desired = self._desired_state()
        self._pending = (phase, desired)
        self._schedule_apply()
        # Also check every tick, not only after an apply finishes, so an
        # outage is reported even while a (slow) apply is still in flight.
        self._check_notifications()
        return self._build_snapshot(phase, desired)

    def _schedule_apply(self) -> None:
        if self._stopped:
            return
        if self._identifying:
            return  # don't fight the identify blink; it restores state when done
        if self._apply_task is not None and not self._apply_task.done():
            running = time.monotonic() - self._apply_started
            if running < APPLY_STALE_AFTER.total_seconds():
                return  # one apply in flight; it will pick up the latest _pending
            _LOGGER.warning(
                "%s: apply stuck for %d s, cancelling and retrying",
                self.name, running,
            )
            self._apply_task.cancel()
        self._apply_started = time.monotonic()
        self._apply_task = self.hass.async_create_background_task(
            self._run_apply(), name=f"{self.name}_apply"
        )

    async def _run_apply(self) -> None:
        """Send the pending output, and again if it changed while sending."""
        while True:
            sent = self._pending
            self._apply_started = time.monotonic()
            await self._apply_once(*sent)
            if self._pending == sent or self._stopped or self._identifying:
                return

    async def _apply_once(self, phase: Phase, desired: RGBW) -> None:
        self._detect_silent_drop()
        now = time.monotonic()
        health_check = (
            self._last_health_check is None
            or now - self._last_health_check >= HEALTH_CHECK_INTERVAL.total_seconds()
        )
        if health_check:
            self._last_health_check = now
        try:
            await self.controller.apply_rgbw(desired, force=health_check)
        except Exception:  # pragma: no cover - watchdog already handles retries
            _LOGGER.debug("%s: apply failed", self.name, exc_info=True)
        try:
            await self._apply_co2()
        except Exception:  # pragma: no cover - never let CO₂ break the update
            _LOGGER.debug("%s: CO2 apply failed", self.name, exc_info=True)
        self._track_outage()
        self._check_notifications()
        # Push the post-apply state (now with confirmation) to entities without
        # re-entering the update loop.
        self.async_set_updated_data(self._build_snapshot(phase, desired))

    @callback
    def _check_notifications(self) -> None:
        event = self.watchdog.poll_notification()
        if event is not None:
            self._notify_unreachable(
                event.level, event.elapsed_seconds, event.threshold_seconds
            )
        elif (
            self._unreachable_notified
            and self.watchdog.status.state is ConnectionState.CONNECTED
        ):
            self._notify_reconnected()

    def _build_snapshot(self, phase: Phase, desired: RGBW) -> CoordinatorData:
        st = self.watchdog.status
        return CoordinatorData(
            mode=self._mode,
            program_key=self._program_key,
            program_name=self._program.name,
            phase=phase,
            desired=self.controller.desired or desired,
            confirmed=self.controller.confirmed,
            brightness=max(desired.as_tuple()),
            connection=st.state,
            rssi=st.rssi,
            seconds_since_success=self.watchdog.seconds_since_success(),
            is_confirmed=self.controller.is_confirmed,
            seconds_unreachable=self.watchdog.seconds_unreachable(),
        )

    # -- serialisation for the custom panel / websocket API -----------------

    @callback
    def snapshot(self) -> dict:
        """A JSON-serialisable view of this lamp for the panel."""
        d = self.data
        return {
            "entry_id": self.entry.entry_id,
            "name": self.entry.title,
            # Tank/aquarium group: lamps sharing a tank name are controlled
            # together by the panel. Unset -> the lamp is its own tank.
            "tank": self.entry.options.get("tank") or self.entry.title,
            # First-time setup: freshly added lamps (options set by the config
            # flow) start False so the panel offers a wizard. Existing entries
            # have no such key -> treated as already onboarded.
            "onboarded": bool(self.entry.options.get("onboarded", True)),
            "model": self.model.name,
            "mode": d.mode,
            "program_key": d.program_key,
            "program_name": d.program_name,
            "phase": d.phase.value,
            "brightness": d.brightness,
            "start_minute": self._program.start_minute,
            "day_length_minutes": self._program.day_length_minutes,
            "follow_sun": self._follow_sun,
            "moonlight": self._moonlight,
            "moonlight_available": self._program_key not in self._NO_MOONLIGHT,
            "moonlight_mode": self._moonlight_mode,
            "moonlight_hours": self._moonlight_hours,
            "moonlight_off_minute": self._moonlight_off_minute,
            "moonlight_switch": self._moonlight_switch,
            "moonlight_invert": self._moonlight_invert,
            "sidebar": bool(self.entry.options.get("sidebar", True)),
            "gear_panel": bool(self.entry.options.get("gear_panel", True)),
            "version": self.hass.data.get(DOMAIN, {}).get("version", ""),
            "maintenance": self._maintenance,
            "treatment": self._treatment_snapshot(),
            "co2": self._co2_snapshot(),
            "notify": self._notify_snapshot(),
            "desired": list(d.desired.as_tuple()),
            "confirmed": list(d.confirmed.as_tuple()) if d.confirmed else None,
            "is_confirmed": d.is_confirmed,
            "connection": d.connection.value,
            "rssi": d.rssi,
            "seconds_since_success": d.seconds_since_success,
            "seconds_unreachable": round(d.seconds_unreachable),
            "connection_source": self._source(),
            "connection_source_name": self._source_name(),
            "connection_log": self.connection_log.recent(20),
        }

    @callback
    def _treatment_snapshot(self) -> dict | None:
        """Timed-treatment status for the panel: which day of how many."""
        if not self._treatment:
            return None
        started = dt_util.parse_datetime(self._treatment.get("started", ""))
        total = float(self._treatment["days"])
        elapsed_days = (
            (dt_util.utcnow() - started).total_seconds() / 86400 if started else 0.0
        )
        program = PRESETS.get(self._treatment["program"])
        revert = PRESETS.get(self._treatment.get("revert_to", "natural_day"), NATURAL_DAY)
        return {
            "program": self._treatment["program"],
            "revert_key": self._treatment.get("revert_to", "natural_day"),
            "name": program.name if program else self._treatment["program"],
            "day": min(int(total) if total >= 1 else 1, int(elapsed_days) + 1),
            "total_days": total,
            "revert_to": revert.name,
            "progress": max(0.0, min(1.0, elapsed_days / total)) if total else 1.0,
        }

    # -- optional CO₂ coupling ----------------------------------------------

    def _co2_window(self) -> tuple[int, int] | None:
        """(on, off) minute-of-day for CO₂, or None if it must not run now."""
        if self._mode != MODE_PROGRAM or self._maintenance:
            return None
        p = self._program
        if p.max_intensity <= 0 or p.day_length_minutes < 60:
            return None  # Blackout / Moonlight: no real photoperiod
        on = (self._engine.light_on_minute - self._co2_before_on) % 1440
        off = (self._engine.light_off_minute - self._co2_before_off) % 1440
        return on, off

    @staticmethod
    def _in_window(now: int, start: int, end: int) -> bool:
        if start == end:
            return False
        return start <= now < end if start < end else (now >= start or now < end)

    def _co2_desired(self) -> bool | None:
        if not self._co2_switch:
            return None
        window = self._co2_window()
        if window is None:
            return False
        now = dt_util.now()
        return self._in_window(now.hour * 60 + now.minute, *window)

    async def _apply_co2(self) -> None:
        want = self._co2_desired()
        if want is None:
            return
        state = self.hass.states.get(self._co2_switch)
        if state is None:
            return  # entity gone/unavailable — don't guess
        is_on = state.state == "on"
        service = "turn_on" if want and not is_on else "turn_off" if not want and is_on else None
        if service:
            await self.hass.services.async_call(
                "homeassistant", service, {"entity_id": self._co2_switch}, blocking=False)

    async def _release_co2(self) -> None:
        """Close the CO₂ switch if we are the one keeping it open.

        For when nobody will close it later: another switch is chosen, or the
        lamp is unloaded, disabled or removed.
        """
        if not self._co2_desired():
            return
        state = self.hass.states.get(self._co2_switch)
        if state is not None and state.state == "on":
            await self.hass.services.async_call(
                "homeassistant", "turn_off", {"entity_id": self._co2_switch}, blocking=False)

    async def async_set_co2(self, switch, before_on, before_off) -> None:
        if (switch or None) != self._co2_switch:
            await self._release_co2()
        self._co2_switch = switch or None
        self._co2_before_on = max(0, min(360, int(before_on)))
        self._co2_before_off = max(0, min(360, int(before_off)))
        opts = {
            **self.entry.options,
            "co2_before_on": self._co2_before_on,
            "co2_before_off": self._co2_before_off,
        }
        if self._co2_switch:
            opts["co2_switch"] = self._co2_switch
        else:
            opts.pop("co2_switch", None)
        self.hass.config_entries.async_update_entry(self.entry, options=opts)
        await self._refresh_now()

    @callback
    def _co2_snapshot(self) -> dict:
        window = self._co2_window() if self._co2_switch else None
        fmt = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
        return {
            "enabled": bool(self._co2_switch),
            "switch": self._co2_switch,
            "before_on": self._co2_before_on,
            "before_off": self._co2_before_off,
            "on": self._co2_desired(),
            "on_at": fmt(window[0]) if window else None,
            "off_at": fmt(window[1]) if window else None,
        }

    @callback
    def sample_day(self, step_minutes: int = 15) -> dict:
        """Sample the current program across 24h for the panel's curve.

        Uses the engine directly (pure computation) — this reflects the
        program even while the lamp is offline.
        """
        from datetime import datetime, time

        base = dt_util.now().replace(second=0, microsecond=0)
        points = []
        for minute in range(0, 1440, step_minutes):
            dt = datetime.combine(base.date(), time(minute // 60, minute % 60), base.tzinfo)
            st = self._engine.get_state(dt)
            points.append(
                {"m": minute, "b": st.brightness, "rgbw": [st.r, st.g, st.b, st.w]}
            )
        now = dt_util.now()
        return {
            "program_key": self._program_key,
            "program_name": self._program.name,
            "now_minute": now.hour * 60 + now.minute,
            "points": points,
        }

    @callback
    def _notify_unreachable(
        self, level: str, elapsed: float, threshold: float = 0.0
    ) -> None:
        minutes = int(elapsed // 60)
        text = self.messages.msg(
            "alert_unreachable_critical" if level == "critical" else "alert_unreachable",
            name=self.entry.title,
            minutes=minutes,
        )
        persistent_notification.async_create(
            self.hass,
            text,
            title=self.messages.msg("alert_title"),
            notification_id=f"{DOMAIN}_{self.entry.entry_id}_unreachable",
        )
        self._unreachable_notified = True
        if push_due(threshold, self._notify_after):
            self._push(text)
        # Also fire an event so users can route it anywhere (e.g. a phone push
        # via an automation on `chihiros_plus_unreachable`).
        self.hass.bus.async_fire(
            f"{DOMAIN}_unreachable",
            {
                "entry_id": self.entry.entry_id,
                "name": self.entry.title,
                "level": level,
                "minutes": minutes,
            },
        )

    @callback
    def _notify_reconnected(self) -> None:
        self._unreachable_notified = False
        if self._pushed and self._notify_reconnect:
            self._push(self.messages.msg("alert_back", name=self.entry.title))
        self._pushed = False
        persistent_notification.async_dismiss(
            self.hass, f"{DOMAIN}_{self.entry.entry_id}_unreachable"
        )
        self.hass.bus.async_fire(
            f"{DOMAIN}_reconnected",
            {"entry_id": self.entry.entry_id, "name": self.entry.title},
        )

    @callback
    def _push(self, message: str) -> None:
        """Send a push via the chosen notify service, if there is one."""
        target = split_service(self._notify_service)
        if target is None or not self.hass.services.has_service(*target):
            return
        self._pushed = True
        self.hass.async_create_background_task(
            self.hass.services.async_call(
                *target, self._push_data(message), blocking=False
            ),
            name=f"{self.name}_notify",
        )

    def _push_data(self, message: str) -> dict[str, str]:
        return {"title": self.messages.msg("alert_title"), "message": message}

    async def async_set_notify(
        self, service: str | None, after: int | None, reconnect: bool | None
    ) -> None:
        """Choose where (and after how long) unreachable pushes go."""
        self._notify_service = service if split_service(service) else None
        if after is not None:
            self._notify_after = normalize_after(after)
        if reconnect is not None:
            self._notify_reconnect = bool(reconnect)
        opts = {
            **self.entry.options,
            "notify_after": self._notify_after,
            "notify_reconnect": self._notify_reconnect,
        }
        if self._notify_service:
            opts["notify_service"] = self._notify_service
        else:
            opts.pop("notify_service", None)
        self.hass.config_entries.async_update_entry(self.entry, options=opts)

    async def async_test_notify(self) -> bool:
        """Send a test and wait for it. False when it could not be sent."""
        target = split_service(self._notify_service)
        if target is None or not self.hass.services.has_service(*target):
            return False
        message = self.messages.msg("alert_test", name=self.entry.title)
        try:
            await self.hass.services.async_call(
                *target, self._push_data(message), blocking=True
            )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("%s: test notification failed: %s", self.name, err)
            return False
        return True

    @callback
    def _notify_snapshot(self) -> dict:
        return {
            "service": self._notify_service,
            "after": self._notify_after,
            "reconnect": self._notify_reconnect,
        }
