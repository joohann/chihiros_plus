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

async function open({ devices = [lamp()], admin = true, language = "en", fail = [], replies = {}, waiting = 0 } = {}) {
  const sent = [];
  const panel = document.createElement("chihiros-panel");
  document.body.append(panel);
  panel._sleep = async () => {};
  panel.hass = {
    language, user: { is_admin: admin }, themes: { darkMode: false },
    connection: { sendMessagePromise: async (msg) => {
      const type = msg.type.split("/")[1];
      sent.push({ ...msg, type });
      if (fail.includes(type)) throw { code: "failed", message: "<img src=x onerror=alert(1)>" };
      if (type === "list_devices") return { app: "Test App", waiting, devices: structuredClone(devices) };
      if (type === "get_curve") return { now_minute: 700, points: [{ m: 0, b: 0, rgbw: [0, 0, 0, 0] }, { m: 1425, b: 50, rgbw: [50, 50, 50, 50] }] };
      if (type === "list_switches") return { switches: [{ entity_id: "switch.co2", name: "CO2" }] };
      if (type === "list_notify_services") return { services: [] };
      return replies[type] || {};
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

test.after(() => setTimeout(() => process.exit(process.exitCode ?? 0), 50));
