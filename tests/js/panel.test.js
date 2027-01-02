// The real panel in a simulated browser, against a fake websocket.
//   cd tests/js && npm install && npm test
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><body></body>", { url: "http://localhost/", pretendToBeVisual: true });
const { window } = dom;
for (const name of ["window", "document", "HTMLElement", "customElements", "CustomEvent", "localStorage",
  "getComputedStyle", "requestAnimationFrame", "cancelAnimationFrame", "history"]) {
  globalThis[name] = name === "window" ? window : window[name];
}
const ctx = new Proxy({}, { get: (_t, k) => (k === "createLinearGradient" ? () => ctx : () => ({ width: 0, addColorStop() {} })), set: () => true });
window.HTMLCanvasElement.prototype.getContext = () => ctx;
window.HTMLElement.prototype.scrollIntoView = () => {};
globalThis.fetch = async (url) => {
  try {
    const text = await readFile(new URL(String(url).split("?")[0]), "utf8");
    return { ok: true, json: async () => JSON.parse(text) };
  } catch { return { ok: false }; }
};
await import("../../custom_components/chihiros_plus/frontend/chihiros-panel.js");

const lamp = (extra) => ({
  entry_id: "lamp1", name: "Lamp 1", tank: "Office", onboarded: true, model: "WRGB II Slim", mode: "program",
  program_key: "plant_growth", program_name: "Plant Growth", phase: "peak", brightness: 62, start_minute: 600,
  day_length_minutes: 480, follow_sun: true, moonlight: false, moonlight_available: true, moonlight_mode: "all_night",
  sidebar: true, gear_panel: true, version: "1.0", maintenance: false, treatment: null,
  co2: { enabled: false, switch: null, before_on: 60, before_off: 60 }, notify: { service: null, after: 2, reconnect: true },
  desired: [1, 2, 3, 4], confirmed: [1, 2, 3, 4], is_confirmed: true, connection: "connected", rssi: -50,
  connection_log: [], ...extra,
});

const ago = (min) => new Date(Date.now() - min * 60000).toISOString();
const heater = (extra) => ({
  entry_id: "heater1", name: "Heater 1", model: "Heater Pro", tank: null, connection: "connected", rssi: -63,
  interval_minutes: 5, temperature: 24.8, temperature_entity: "sensor.water", measured_at: ago(2),
  measurement_fresh: true, status_fresh: true, power: 120, configured_power: 200, hours_since_cleaning: 203,
  alarms: [], sidebar: true, gear_panel: true, version: "1.0", ...extra,
});
const alarm = (key) => ({ key, since: ago(10) });

async function open({ heaters = [], states = {}, devices = [lamp()], admin = true, language = "en", fail = [], replies = {}, waiting = 0 } = {}) {
  const sent = [];
  const panel = document.createElement("chihiros-panel");
  document.body.append(panel);
  panel._sleep = async () => {};
  panel.hass = {
    language, states, user: { is_admin: admin }, themes: { darkMode: false },
    connection: { sendMessagePromise: async (msg) => {
      const type = msg.type.split("/")[1];
      sent.push({ ...msg, type });
      if (fail.includes(type)) throw { code: "failed", message: "<img src=x onerror=alert(1)>" };
      if (type === "list_devices") return { app: "Test App", waiting, devices: structuredClone(devices), heaters: structuredClone(heaters) };
      if (type === "get_curve") return { now_minute: 700, points: [{ m: 0, b: 0, rgbw: [0, 0, 0, 0] }, { m: 1425, b: 50, rgbw: [50, 50, 50, 50] }] };
      if (type === "list_switches") return { switches: [{ entity_id: "switch.co2", name: "CO2" }] };
      if (type === "list_notify_services") return { services: [] };
      const reply = replies[type];
      return (typeof reply === "function" ? reply(msg) : reply) || {};
    } },
  };
  await tick();
  const $ = (sel) => panel.shadowRoot.querySelector(sel);
  return { panel, sent, $, toast: () => $("#toast").className + " " + $("#toast").textContent, done: () => panel.remove() };
}
const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));
const types = (sent) => sent.map((m) => m.type);

test("a failed save is reported, not shown as saved", async () => {
  const p = await open({ fail: ["set_co2"] });
  await p.panel._setCo2("switch.co2", 60, 60);
  assert.match(p.toast(), /error Couldn't save/);
  p.done();
});

test("'off' without confirmation is an error", async () => {
  const p = await open({ replies: { emergency_off: { ...lamp({ confirmed: null }), off_confirmed: false } } });
  await p.panel._emergencyOff();
  assert.match(p.toast(), /error .*did not confirm/);
  p.done();
  const ok = await open({ replies: { emergency_off: { ...lamp(), off_confirmed: true } } });
  await ok.panel._emergencyOff();
  assert.match(ok.toast(), /ok Lamp is off/);
  ok.done();
});

test("setup with 'follow the sun' does not send a start time", async () => {
  const p = await open({ devices: [lamp({ onboarded: false })] });
  p.panel._wiz.mode = "advanced";
  await p.panel._wizApply();
  const schedule = p.sent.find((m) => m.type === "set_schedule");
  assert.equal("start_minute" in schedule, false);
  assert.equal(schedule.day_length_minutes, 480);
  p.done();
});

test("setup that fails does not claim to be done", async () => {
  const p = await open({ devices: [lamp({ onboarded: false })], fail: ["set_program"] });
  await p.panel._wizApply();
  assert.equal(p.panel._wiz.step, "review");
  assert.equal(types(p.sent).includes("complete_onboarding"), false);
  p.done();
});

test("a preview never touches the stored colour or program", async () => {
  const p = await open();
  p.panel._playOnLamp();
  await tick(80);
  p.panel._stopPlay();
  await tick();
  const seen = types(p.sent);
  assert.ok(seen.includes("preview") && seen.includes("preview_stop"));
  assert.ok(!seen.includes("set_rgbw") && !seen.includes("set_program"));
  p.done();
});

test("only administrators see settings and first-time setup", async () => {
  const user = await open({ admin: false, devices: [lamp({ onboarded: false })] });
  assert.equal(user.$("#open-settings"), null);
  assert.ok(user.$("#off"));
  assert.ok(!types(user.sent).includes("list_switches"));
  user.done();
  const admin = await open();
  assert.ok(admin.$("#open-settings"));
  admin.done();
});

test("error texts and names are escaped", async () => {
  const broken = await open({ fail: ["list_devices"] });
  assert.equal(broken.$("#root img"), null);
  broken.done();
  const evil = "<img src=x>";
  const p = await open({ devices: [lamp({ name: evil, tank: evil })] });
  for (const section of ["aquarium", "schedule", "moonlight", "co2", "notify", "connection", "display", "about"]) {
    p.panel._openSettings(section);
    await tick(10);
    assert.equal(p.$("img"), null, section);
  }
  p.done();
});

test("a lamp that hasn't started is explained", async () => {
  const p = await open({ devices: [], waiting: 1 });
  assert.match(p.$("#root").textContent, /can't be reached/);
  p.done();
});

test("Dutch leaves no English and no bare keys behind", async () => {
  const treatment = { program: "blackout", revert_key: "low_tech", day: 1, total_days: 3, progress: 0.2 };
  const p = await open({ language: "nl", devices: [lamp({ treatment, program_key: "blackout" })] });
  const main = p.$("#root").textContent;
  for (const word of ["Programma", "Onderhoud", "Uitzetten", "Verduistering-kuur actief", "vol licht"]) assert.ok(main.includes(word), word);
  assert.doesNotMatch(main, /\b(Maintenance|Turn off|Connected|confirmed|Program|Day \d)\b|[a-z]+_[a-z_]+/);
  p.done();
  const w = await open({ language: "nl", devices: [lamp({ onboarded: false })] });
  w.panel._wiz.mode = "advanced";
  for (const step of ["pick", "intro", "tank", "program", "schedule", "co2", "review", "applying", "done"]) {
    w.panel._wizGo(step);
    assert.doesNotMatch(w.$("#root").textContent, /\b(Next|Back|Review|Step|Tank|Setup|Manual)\b|(wiz|program)_[a-z_]+|\{\w+\}/, step);
  }
  w.done();
});

const history = { "sensor.water": [
  { s: "24.4", lu: Date.now() / 1000 - 80000 }, { s: "unavailable", lu: Date.now() / 1000 - 50000 },
  { s: "25.1", lu: Date.now() / 1000 - 40000 }, { s: "24.8", lu: Date.now() / 1000 - 300 },
] };
const text = (p) => p.$("#root").textContent.replace(/\s+/g, " ");

test("a heater is shown with the only aquarium, below the lamp", async () => {
  const p = await open({ heaters: [heater()], replies: { history_during_period: history } });
  assert.match(text(p), /24\.8 °C.*120 W.*200 W.*203 h.*No alarms/);
  assert.match(text(p), /24\.4 to 25\.1 °C/);
  // The hour it was unavailable is a gap, not a line drawn through it.
  const paths = [...p.panel.shadowRoot.querySelectorAll(".hplot path")].map((x) => x.getAttribute("d"));
  assert.equal(paths.length, 4);
  assert.ok(paths.every((d) => /^M[\d.]+ [\d.]+(H[\d.]+V[\d.]+)+/.test(d)), "steps, no slopes");
  const cards = [...p.panel.shadowRoot.querySelectorAll(".hero, .hcard")];
  assert.ok(cards[0].classList.contains("hero"));
  assert.ok(p.$("#off"));
  p.done();
});

test("an urgent alarm moves the heater to the top, cleaning does not", async () => {
  const first = (p) => p.$(".hero, .hcard").className;
  const urgent = await open({ heaters: [heater({ alarms: [alarm("water_overheat")] })] });
  assert.match(first(urgent), /hcard alarm/);
  assert.match(text(urgent), /Water too warm/);
  assert.doesNotMatch(text(urgent), /No alarms/);
  urgent.done();
  const mild = await open({ heaters: [heater({ alarms: [alarm("needs_cleaning")] })] });
  assert.match(first(mild), /hero/);
  assert.match(text(mild), /Needs cleaning/);
  mild.done();
});

test("old readings are not presented as current", async () => {
  const p = await open({ heaters: [heater({ connection: "offline", measurement_fresh: false, status_fresh: false,
    measured_at: ago(43), alarms: [alarm("water_overheat")] })] });
  assert.match(text(p), /Last reading, 43 min ago/);
  assert.match(text(p), /Alarms unknown/);
  assert.doesNotMatch(text(p), /No alarms|Not heating|120 W|Water too warm/);
  p.done();
});

test("an aquarium with only a heater works, settings included", async () => {
  const p = await open({ devices: [], heaters: [heater()], replies: { reconnect: { reconnected: false } } });
  assert.match(text(p), /Heater 1.*24\.8 °C/);
  assert.equal(p.$("#off"), null);
  assert.ok(!types(p.sent).includes("get_curve"));
  p.panel._openSettings("co2");
  await tick(10);
  assert.deepEqual([...p.panel.shadowRoot.querySelectorAll("[data-section]")].map((b) => b.dataset.section),
    ["aquarium", "display", "about"]);
  for (const section of ["aquarium", "display", "about"]) {
    p.panel._openSettings(section);
    await tick(10);
    assert.doesNotMatch(p.$("#pane").textContent, /undefined|\{\w+\}/, section);
  }
  await p.panel._setSidebar(false);
  assert.ok(p.sent.some((m) => m.type === "set_sidebar" && m.entry_id === "heater1"));
  await p.panel._readHeaters();
  assert.match(p.toast(), /error Couldn't read the heater/);
  p.done();
});

test("lamp commands never go to a heater", async () => {
  const p = await open({ heaters: [heater()] });
  await p.panel._setMaintenance(true);
  await p.panel._emergencyOff();
  await p.panel._setCo2("switch.co2", 60, 60);
  await p.panel._reconnect();
  assert.ok(!p.sent.some((m) => m.entry_id === "heater1"));
  p.done();
});

test("the heater follows the unit of the sensor", async () => {
  const p = await open({ heaters: [heater({ temperature: 25 })],
    states: { "sensor.water": { attributes: { unit_of_measurement: "°F" } } } });
  assert.match(text(p), /77\.0 °F/);
  p.done();
});

test("the heater card is translated and escaped", async () => {
  const keys = ["insufficient_water", "power_too_low", "water_overheat", "needs_cleaning",
    "exceeds_protection_temperature", "heating_failure", "sensor_failure", "unknown"];
  const evil = "<img src=x>";
  const p = await open({ language: "nl", heaters: [heater({ name: evil, alarms: keys.map(alarm) }), heater({ entry_id: "h2" })],
    replies: { history_during_period: history } });
  assert.equal(p.$("#root img"), null);
  assert.match(text(p), /24,8 °C/);
  assert.doesNotMatch(text(p), /[a-z]+_[a-z_]+|\{\w+\}|undefined|\b(Heating|Measured|Read-only)\b/);
  p.done();
});

test.after(() => setTimeout(() => process.exit(process.exitCode ?? 0), 50));

// -- changing the heater -----------------------------------------------------

const control = (extra) => ({ target: 25, target_at: ago(5), min: 18, max: 32, big_step: 2, powers: [100, 200], job: null, lost_at: null, ...extra });
const pick = (p, attrs) => p.$(`[data-heater="heater1"]${attrs}`);
const press = (p, attrs, times = 1) => { for (let i = 0; i < times; i++) pick(p, attrs).click(); };
const type = (p, field, value) => { const el = p.$(`input[data-heater][data-field="${field}"]`); el.value = value; el.dispatchEvent(new window.Event("change")); };
const UP = '[data-field="target"][data-by="1"]';

test("the target has to be copied first, and is never guessed", async () => {
  const p = await open({ heaters: [heater({ control: control({ target: null }) })] });
  assert.equal(pick(p, '[data-act="copy"]').disabled, true);
  assert.equal(pick(p, '[data-act="set"]'), null);
  type(p, "copy", "25,7");
  assert.equal(pick(p, '[data-act="copy"]').disabled, false);
  press(p, '[data-act="copy"]');
  await tick();
  assert.equal(p.sent.find((m) => m.type === "heater_copy_target").temperature, 25.7);
  assert.equal(types(p.sent).includes("heater_set"), false);
  p.done();
});

test("nothing is sent until Set is pressed", async () => {
  const p = await open({ heaters: [heater({ control: control() })] });
  press(p, UP, 3);
  assert.match(p.$("#root").textContent, /Now 25\.0 °C/);
  assert.equal(types(p.sent).includes("heater_set"), false);
  press(p, '[data-act="cancel"]');
  assert.equal(pick(p, '[data-act="set"]'), null);
  press(p, UP, 3);
  press(p, '[data-act="set"]');
  await tick();
  const sent = p.sent.find((m) => m.type === "heater_set");
  assert.equal(sent.temperature, 25.3);
  assert.equal("confirmed" in sent || "power" in sent, false);
  assert.match(p.toast(), /ok Sent/);
  p.done();
});

test("a change above 2 degrees warns and is confirmed explicitly", async () => {
  const p = await open({ heaters: [heater({ control: control() })] });
  press(p, UP, 20);
  assert.doesNotMatch(p.$("#root").textContent, /Are you sure/);
  press(p, UP);
  assert.match(p.$("#root").textContent, /2\.1 °C warmer than now.*Are you sure/);
  press(p, '[data-act="set"]');
  await tick();
  assert.equal(p.sent.find((m) => m.type === "heater_set").confirmed, true);
  p.done();
});

test("a failed change says why and drops the unsent choice", async () => {
  const shown = heater({ control: control() });
  const p = await open({ heaters: [shown], replies: { heater_set: () => {
    Object.assign(shown.control, { target: null, lost_at: 25.2 });
    throw { code: "heater_lost", message: "x" };
  } } });
  press(p, UP, 5);
  press(p, '[data-act="set"]');
  await tick();
  assert.match(p.toast(), /error The connection was lost halfway/);
  assert.match(p.$("#root").textContent, /lost around 25\.2 °C/);
  assert.ok(pick(p, '[data-act="copy"]').disabled);
  p.done();
});

test("fahrenheit is converted both ways", async () => {
  const p = await open({ heaters: [heater({ control: control({ target: null }) })],
    states: { "sensor.water": { attributes: { unit_of_measurement: "°F" } } } });
  type(p, "copy", "77");
  press(p, '[data-act="copy"]');
  await tick();
  assert.equal(p.sent.find((m) => m.type === "heater_copy_target").temperature, 25);
  p.done();
});

test("warnings are off until the user saves limits", async () => {
  const p = await open({ heaters: [heater({ control: control(), limits: null })] });
  assert.equal(pick(p, '[data-field="low"]'), null);
  const on = pick(p, '[data-field="on"]');
  on.checked = true;
  on.dispatchEvent(new window.Event("change"));
  press(p, '[data-field="high"][data-by="-1"]');
  press(p, '[data-act="limits"]');
  await tick();
  const sent = p.sent.find((m) => m.type === "heater_limits");
  assert.deepEqual(sent.limits, { low: 23, high: 27.5, silent: true });
  assert.equal(sent.service, null);
  p.done();
});

test("water outside the limits moves the heater to the top", async () => {
  const p = await open({ heaters: [heater({ control: control(), limits: { low: 23, high: 24.5, silent: true }, warnings: ["warm"] })] });
  assert.ok(p.$("#root .card").classList.contains("hcard"));
  assert.match(p.$(".halarm").textContent, /Water warmer than 24\.5 °C/);
  p.done();
});

test("a household member can set the target but not the limits", async () => {
  const p = await open({ admin: false, heaters: [heater({ control: control(), limits: null })] });
  assert.ok(pick(p, UP));
  assert.equal(pick(p, '[data-field="on"]'), null);
  p.done();
});
