# Changelog

## v0.10.0b2: set the heater, and your own warnings (beta)

**At your own risk: not tested on a real heater yet.** Keep a separate
thermometer in the tank, stay nearby the first time and start with 0.1 or
0.2 °C.

- **Set the target temperature** (18 to 32 °C) and the maximum power, in the
  panel or with the new *Target temperature* and *Maximum power* entities.
- **Copy the target once first.** The heater does not report its target, so
  nothing can be set until you have entered what its display shows. Copying
  sends nothing.
- **Small steps.** The heater is known to ignore large jumps, so a change is
  sent in steps of 0.1 °C. More than 2 °C at once has to be confirmed in the
  panel, and is refused from automations.
- **No wrong target left behind.** When the connection drops halfway, the target
  becomes unknown until you copy it again.
- **Only power settings this heater has reported.** The maximum differs per
  model. To unlock a higher one, set it once in the My Chihiros app.
- **Setting selects manual mode.** A schedule in the heater stops running; it is
  not erased.
- **Your own limits.** A notice, and if you like a push, when the water gets
  colder or warmer than you want, or when there is no reading for 30 minutes.
  For automations there is the *Temperature warning* sensor. A warning never
  switches the heater off.

## v0.10.0b1: Heater Pro, read-only (beta)

**Not tested on a real heater by us yet.** The protocol comes from
[TheMicDiet/chihiros-led-control](https://github.com/TheMicDiet/chihiros-led-control),
where it was checked on real Heater Pros. Feedback is welcome in
[issue #1](https://github.com/joohann/chihiros_plus/issues/1).

- **Heaters** (`DYHET…`, and `DYH1T…` untested) can be added: water
  temperature, power, power setting, heating time and alarms, plus a card with
  the last 24 hours in the panel.
- **Read-only.** The only thing ever sent is the question "what is your
  status". The target temperature is not shown, because the heater does not
  report it.
- **The My Chihiros app stays usable.** Every 5 minutes there is a short
  connection to read the heater, then it is released. An alarm can therefore
  show up about 5 minutes late. Do not rely on it as your only safeguard.
- Readings older than about 15 minutes become unavailable instead of being
  shown as current.
- The diagnostics file holds the raw answers of the heater, without its serial
  number. Please attach it when something is off.

### Fixed

- **A heater, dosing pump, CO₂ controller, fan or stirrer is no longer added as
  a lamp.** Up to 0.9.1 it was treated as a WRGB II Slim and got lamp commands,
  which can switch a heater to manual mode. A heater that was added that way is
  turned into a read-only heater; its lamp entities are removed. The other
  devices are refused and get no commands.

## v0.9.1 — Audit: treatments, saving, rights and languages

Needs Home Assistant **2026.3** or newer. (0.9.0 already did, but wrongly
claimed 2024.12.)

### Light and safety

- **Maintenance or a preview during a treatment no longer cancels its end
  date.** The lamp used to stay in Blackout or Algae Protection for good.
- **A lamp switched off during a treatment stays off**, also after a restart
  and when the treatment ends. It used to come back on. (This replaces the
  0.8.4 rule that a running treatment wins from "off".)
- **"Off" wins from a write that is still retrying.** The retry could switch
  the lamp back on afterwards. Commands are now sent one at a time.
- **Commands take effect at once.** A second change within ten seconds of
  another one used to wait.
- **The panel says so when the lamp did not confirm "off"**, instead of
  "Turned off".
- **CO₂ is closed** when another switch is chosen or the lamp is reloaded,
  disabled or removed while CO₂ is on.
- **Siesta and Algae Protection no longer jump** from off to full light when
  the midday break runs into the sunset ramp (short winter days).
- Maintenance and preview return to what was on before, "off" included, and a
  preview no longer sticks when the browser is closed halfway.

### Settings

- **Every schedule change is saved.** From the second change on they were lost
  after a restart.
- **Failed saves are reported** instead of shown as saved, in first-time setup
  too. A failed test message is no longer called "sent".
- **First-time setup keeps "follow the sunset"**; it was switched off again
  right away.
- **The panel is there when no lamp can be reached at startup**, and explains
  why it is empty. It also no longer jumps to the dashboard on a reload.
- An unloaded lamp lets go of its Bluetooth connection.

### Rights and privacy

- **Settings are for administrators.** Any user, read-only ones included, could
  change them and even point the CO₂ switch at a lock or cover. Controlling
  the lamp now follows the user's rights on its light entity.
- Diagnostics no longer contain Bluetooth addresses or the lamp's serial.

### Texts

- The whole panel, first-time setup, notifications and the integration's own
  texts are now in English and Dutch.
- The panel claimed the lamp keeps its own schedule as a fallback. It does not:
  while it can't be reached it stays at its last brightness.

## v0.9.0 — Settings in one place, behind the gear

### Summary

All settings now live in one settings window, opened with the gear button at
the top of the panel. The gear on the integration page opens the panel too.

### What changed

- **Gear button and settings window**: a glass dialog with the sections
  Aquarium, Schedule, Moonlight, CO₂, Notifications, Connection, Display and
  About on the left and one section at a time on the right. Changes are saved
  straight away. A section that needs attention (for example a phone that no
  longer exists for notifications) is marked in the list.
- **Connection section**: status, the Bluetooth adapter or proxy by name, a
  reconnect button and the connection log as a readable table.
- **Gear on the integration page opens the panel** instead of the small
  options dialog. Switch this off under Display, or with the new
  `chihiros_plus.set_panel_enabled` service if the panel ever fails to load.
- **Translations**: the settings window follows Home Assistant's language,
  English and Dutch to start with (`frontend/translations`,
  `tools/i18n_check.py` to find missing keys).
- The old "Setup" card on the main screen is gone; its content moved into the
  settings window.

## v0.8.7 — A dropped Bluetooth link is noticed straight away

### Summary

The connection could look fine while the lamp had in fact been unreachable
for a while, and "Unreachable for" kept showing **30 minutes** after every
short reconnect, several times a day.

### The problem

When the light output doesn't change, nothing is sent to the lamp. If the
Bluetooth link dropped in that quiet period (the lamp or Bluetooth proxy
closing it), nobody noticed: the connection stayed "connected" until the
half-hourly health check tried to write, found the link gone and reconnected
in about a second. "Unreachable for" then showed the time since the last
write, which was always about 30 minutes, not the real length of the outage.

### The fix

- **A dropped link is picked up at once**: the connection shows
  "reconnecting" and the lamp is reconnected within seconds, with the current
  output sent again in case the lamp lost it.
- **"Unreachable for" measures the real outage**, from the moment the link
  dropped (or the first failed attempt) until it is back.
- **Connection log**: every drop, reconnect and failed reconnect is recorded
  with the time, signal strength, the Bluetooth adapter or proxy used, and how
  long the link had been idle before it dropped. A link that turns out to be
  gone without the adapter or proxy ever reporting it is logged too
  ("found_disconnected"). It is included in the
  integration's diagnostics download and kept across restarts (the most
  recent 100 events per lamp), so a pattern (for example a proxy that
  restarts, or a lamp that closes quiet links) becomes visible.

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
