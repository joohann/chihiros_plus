# Changelog

## v0.8.7 — Rainbow overlay inside the integration

### Summary

The hue-cycling rainbow moved from a Home Assistant script into the
integration as a manual overlay, and the physical button now toggles the lamp
through a single integration call.

### What changed

- **Rainbow overlay:** an internal renderer updates the hue faster than the
  30 s coordinator interval, with persisted period / step / brightness /
  duration parameters. It never changes the selected program, schedule or
  treatment; stopping it (or its duration expiring) returns straight to the
  current schedule.
- **Manual off stays manual:** the button turns a lit lamp off as an overlay
  (schedule keeps running and is not rewritten); pressing it again when dark
  starts the rainbow. A 1 s debounce collapses one press's Z2M event burst.
- **HA interface:** `switch.*_rainbow`, four rainbow `number` entities,
  services `start_rainbow` / `stop_rainbow` / `toggle_rainbow` /
  `toggle_output`, and a Rainbow card in the panel via new websocket commands.
- **Restart behaviour:** an active rainbow resumes with the remaining duration;
  an already-expired run falls back to the schedule.
- **has-pzd cleanup:** the rainbow script, timer and input helpers are gone; a
  minimal automation only forwards the button to `chihiros_plus.toggle_output`.

## v0.8.6 — No more silent stalls when Bluetooth hangs

### Summary

The lamp could stop responding for hours **without any notification**: no
light changes, no Moonlight, no "unreachable" message, even with push
notifications set up.

### The problem

None of the Bluetooth calls (connect, write, disconnect) had a time limit.
When a call **hung** instead of failing (a lamp or Bluetooth proxy that stops
answering without reporting a disconnect), the background task that drives the
lamp never finished. Because only one such task runs at a time, every later
update was skipped. The unreachable check only ran after that task finished,
so no notification was ever sent either. Only a restart of Home Assistant got
things moving again.

### The fix

- **Every Bluetooth call is time-limited** (30 s). A hang now counts as a
  failed attempt: the normal retry/reconnect ladder runs, and the 2 / 10 / 30
  minute unreachable notifications (and your phone push) fire as intended.
- **A stuck update is cancelled after 10 minutes** and a fresh one starts, as
  a safety net for anything else that might hang.
- **The unreachable check runs every 30 seconds**, independently of whether
  an update is still in progress.

## v0.8.5 — Notice a lost lamp, and keep Moonlight on

### Summary

If the lamp dropped off Bluetooth while its output wasn't changing (for
example all night on Moonlight), the integration never noticed: no
notification, the connection still showed "connected", and a lamp that had
power-cycled stayed dark even though Moonlight was enabled.

### The problem

To avoid needless Bluetooth traffic, an unchanged output that the lamp had
already confirmed is not sent again. During a long steady phase nothing was
written at all, so a lost link was only discovered at the next colour change,
and the lamp was never told again what it should be showing.

Separately, the "unreachable" notifications were timed from the last
successful write. After a long quiet period that could jump straight to
"critical" with a misleading duration, and a lamp that was never reached since
Home Assistant started produced no notification at all.

### The fix

- **Health check twice an hour:** every 30 minutes the current output is sent
  again, even if it hasn't changed. This detects a lost link and re-applies the
  desired light (e.g. Moonlight after the lamp reset).
- **Notifications timed from the start of the outage:** the 2 / 10 / 30 minute
  warnings now count from the first failed attempt, and also fire when the lamp
  was never reached since startup.
- **Events for automations:** `chihiros_plus_unreachable` (with `name`,
  `level`, `minutes`) and `chihiros_plus_reconnected` are fired, so you can send
  a phone notification from an automation. The persistent notification is
  dismissed automatically once the lamp is reachable again.
- **Push notifications, set up in the panel:** *Setup → Notifications* lets
  you pick where to send a push (e.g. your phone via the Companion app), after
  how many minutes offline the first message goes out (2 / 10 / 30; later
  thresholds remind you again) and whether to also get a "back online"
  message. A **Send test message** button checks it works. No automation
  needed; the Home Assistant notice is always shown as well.
- **New Moonlight option "When a helper/switch turns on":** Moonlight glows
  from lights-off until the chosen helper (e.g. a *Night mode* that turns the
  whole house off) turns on, then stays off for the rest of the night — also
  when the helper turns off again in the morning before the next lights-on.
  This survives a Home Assistant restart. The existing "Based on a
  helper/switch" option still follows the helper live.

## v0.8.4 — Moonlight no longer stays on all night after a reboot

### Summary

Fixes a bug where the lamp would come back on — and Moonlight would burn all
night — after a Home Assistant restart, even though it had been turned off (or
set to a manual colour) beforehand. The off / manual state is now saved and
restored across restarts, so a reboot no longer silently resumes the program.

### The problem

When you turned the lamp **off** in Home Assistant, or set a **manual colour**,
the integration only changed an in-memory setting on the coordinator
(`self._mode` → `off` / `manual`). That choice was **never written to the
config entry**, so it existed only until the next restart.

On startup the coordinator always initialised the mode back to
`program`. That meant that after any Home Assistant reboot the integration
forgot the lamp had been turned off and immediately resumed the active program.
If that program had Moonlight-at-night enabled in **"all night"** mode, the
Moonlight would then keep glowing until the next lights-on time — every single
night a restart happened.

Because Home Assistant restarts (updates, add-on installs, host reboots, config
reloads) are common, a lamp that was meant to be off could end up **on more
than it was off** over the course of a week.

The light engine itself was correct: Moonlight filling the night is intended
behaviour for the "all night" setting. The defect was purely that the
**off / manual state did not survive a restart**.

### The fix

- The current mode (and the manual colour when in manual/off) is now
  **persisted to the config entry options** whenever it changes, via a new
  `_persist_mode()` helper called from `async_set_manual_rgbw()` and
  `async_emergency_off()`.
- On startup the coordinator **restores that saved mode**, so turning the lamp
  off now survives a reboot instead of falling back to the program. A running
  timed treatment (Blackout / Algae Protection) still takes priority and forces
  program mode, as before.
- Selecting a program (or changing schedule, follow-sun, or Moonlight settings)
  now records `mode = program`, so a previously saved "off" state is cleared and
  cannot reappear on a later restart.

No configuration changes are required. After updating, turning the lamp off will
remain off across Home Assistant restarts.
