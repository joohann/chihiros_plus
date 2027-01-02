/**
 * The part of the heater card that changes things: target, power and the
 * user's own warning limits. Returns HTML from a heater snapshot plus the
 * unsaved choices ("edit"); it sends nothing itself.
 *
 * Temperatures are °C inside; only what is shown follows the user's unit.
 */
export const CONTROL_STYLES = `
  .hset { margin-top:18px; padding-top:16px; border-top:1px solid var(--divider-color); display:grid; gap:14px; }
  .hset h3 { margin:0; font-size:14.5px; } .hset p { margin:0; font-size:13px; line-height:1.5; color:var(--secondary-text-color); }
  .ctlrow { display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px 14px; }
  .ctlrow .lab { flex:1 1 150px; font-size:14px; font-weight:600; } .ctlrow small { display:block; font-weight:400; font-size:12.5px; margin-top:2px; color:var(--secondary-text-color); }
  .step { display:flex; align-items:center; gap:6px; flex:none; }
  .step button { width:44px; height:44px; border-radius:12px; border:1px solid var(--divider-color); background:var(--secondary-background-color); color:var(--primary-text-color); font-family:inherit; font-weight:600; font-size:20px; cursor:pointer; }
  .step input { box-sizing:border-box; width:72px; height:44px; text-align:center; font-family:inherit; font-weight:700; font-size:18px; font-variant-numeric:tabular-nums; color:inherit; background:none; border:1px solid var(--divider-color); border-radius:12px; }
  .step span { font-size:14px; color:var(--secondary-text-color); }
  .hset select { width:auto; height:44px; max-width:100%; padding:0 12px; border-radius:12px; border:1px solid var(--divider-color); background:var(--card-background-color); color:inherit; font-family:inherit; font-weight:600; font-size:15px; }
  .chk { display:flex; align-items:center; gap:10px; font-size:14px; min-height:44px; cursor:pointer; } .chk input { width:20px; height:20px; accent-color:var(--chihiros-accent); }
  .acts { display:flex; justify-content:flex-end; gap:8px; flex-wrap:wrap; }
  .acts button { min-height:44px; padding:0 18px; border-radius:12px; font-family:inherit; font-weight:600; font-size:14px; cursor:pointer; border:1px solid var(--divider-color); background:none; color:var(--primary-text-color); }
  .acts .main { background:#0a7f78; border-color:#0a7f78; color:#fff; } .acts button:disabled { opacity:.45; cursor:default; }
  .hinfo { padding:12px 14px; border-radius:12px; background:color-mix(in srgb,var(--chihiros-accent) 10%,transparent); font-size:13px; line-height:1.5; }
  .hinfo.warn { background:color-mix(in srgb,var(--warning-color,#d9971f) 14%,transparent); } .hinfo.bad { background:color-mix(in srgb,var(--error-color,#d8434f) 11%,transparent); }
  .ctlbar { height:6px; margin:8px 0; border-radius:6px; background:var(--secondary-background-color); overflow:hidden; } .ctlbar i { display:block; height:100%; background:var(--chihiros-accent); }`;

// Shown when warnings are switched on for the first time; the user can change them.
export const FIRST_LIMITS = { low: 23, high: 28, silent: true };
const LIMIT_RANGE = [10, 40];

const tenth = (v) => Math.round(v * 10) / 10;
const toShown = (c, unit) => tenth(unit === "°F" ? c * 1.8 + 32 : c);

/** What was typed, in the user's unit -> °C in tenths; null when no number. */
export function typedToC(text, unit) {
  const v = Number(String(text).trim().replace(",", "."));
  if (!String(text).trim() || !Number.isFinite(v)) return null;
  return tenth(unit === "°F" ? (v - 32) / 1.8 : v);
}

/** The next value of one field after a press or typing, kept within range. */
export function nextValue(h, field, current, change) {
  const limit = field === "low" || field === "high";
  const [min, max] = limit ? LIMIT_RANGE : [h.control.min, h.control.max];
  let v = change.value !== undefined ? change.value : null;
  if (v === null && change.by) {
    // The first press on an empty field starts in the middle of the range.
    v = current == null ? (min + max) / 2 : current + change.by * (limit ? 0.5 : 0.1);
  }
  return v === null ? current ?? null : tenth(Math.min(max, Math.max(min, v)));
}

function stepper(h, field, value, label, ctx) {
  const { esc, t, unit } = ctx;
  const id = `data-heater="${esc(h.entry_id)}" data-field="${field}"`;
  return `<div class="step"><button ${id} data-by="-1" aria-label="${esc(t("heaterset_less", { what: label }))}">−</button>
    <input ${id} type="text" inputmode="decimal" autocomplete="off" aria-label="${esc(`${label} (${unit})`)}" placeholder="–" value="${value == null ? "" : esc(ctx.num(toShown(value, unit)))}">
    <button ${id} data-by="1" aria-label="${esc(t("heaterset_more", { what: label }))}">+</button><span>${esc(unit)}</span></div>`;
}

const row = (label, help, control, esc) =>
  `<div class="ctlrow"><span class="lab">${esc(label)}${help ? `<small>${esc(help)}</small>` : ""}</span>${control}</div>`;

const button = (h, act, label, esc, { main = false, off = false } = {}) =>
  `<button ${main ? 'class="main"' : ""} data-heater="${esc(h.entry_id)}" data-act="${act}" ${off ? "disabled" : ""}>${esc(label)}</button>`;

function copyForm(h, edit, ctx) {
  const { t, esc } = ctx, c = h.control;
  const lost = c.lost_at != null && c.target == null;
  return `<div class="hset">
    ${lost ? `<div class="hinfo bad" role="alert"><b>${esc(t("heaterset_lost", { at: ctx.temp(c.lost_at) }))}</b> ${esc(t("heaterset_lost_help"))}</div>` : ""}
    <h3>${esc(t("heaterset_copy_title"))}</h3><p>${esc(t("heaterset_copy_help"))}</p>
    ${row(t("heaterset_target"), "", stepper(h, "copy", edit.copy, t("heaterset_target"), ctx), esc)}
    <div class="acts">${c.target != null ? button(h, "cancel", t("heaterset_cancel"), esc) : ""}${button(h, "copy", t("heaterset_copy"), esc, { main: true, off: edit.copy == null })}</div></div>`;
}

function setForm(h, edit, ctx) {
  const { t, esc } = ctx, c = h.control;
  if (c.job) {
    const { start, reached, target } = c.job;
    const part = start === target ? 1 : Math.abs((reached - start) / (target - start));
    return `<div class="hset"><h3>${esc(t("heaterset_title"))}</h3><div role="status"><b>${esc(t("heaterset_busy", { reached: ctx.temp(reached), target: ctx.temp(target) }))}</b>
      <div class="ctlbar"><i style="width:${Math.round(part * 100)}%"></i></div><p>${esc(t("heaterset_busy_help"))}</p></div></div>`;
  }
  if (c.target == null || edit.copying) return copyForm(h, edit, ctx);
  const target = edit.target ?? c.target, power = edit.power ?? h.configured_power;
  const change = tenth(target - c.target), big = Math.abs(change) > c.big_step;
  const dirty = change !== 0 || power !== h.configured_power;
  const warmer = ctx.unit === "°F" ? Math.abs(change) * 1.8 : Math.abs(change);
  const size = { n: `${ctx.num(warmer)} ${ctx.unit}` };
  return `<div class="hset"><h3>${esc(t("heaterset_title"))}</h3>
    ${row(t("heaterset_target"), change ? t("heaterset_was", { at: ctx.temp(c.target) }) : t("heaterset_since", { time: ctx.clock(c.target_at) }),
      stepper(h, "target", target, t("heaterset_target"), ctx), esc)}
    ${c.powers.length ? row(t("heaterset_power"), t("heaterset_power_help"),
      `<select data-heater="${esc(h.entry_id)}" data-field="power" aria-label="${esc(t("heaterset_power"))}">${c.powers.map((w) =>
        `<option value="${w}" ${w === power ? "selected" : ""}>${w} W</option>`).join("")}</select>`, esc) : ""}
    ${dirty ? `<div class="hinfo ${big ? "warn" : ""}">${big ? `<b>${esc(t(change > 0 ? "heaterset_big_up" : "heaterset_big_down", size))}</b><br>` : ""}${esc(t("heaterset_manual"))}</div>
      <div class="acts">${button(h, "cancel", t("heaterset_cancel"), esc)}${button(h, "set", t(big ? "heaterset_apply_big" : "heaterset_apply"), esc, { main: true })}</div>`
    : `<div class="acts">${button(h, "recopy", t("heaterset_recopy"), esc)}</div>`}</div>`;
}

/** The saved limits plus the unsaved changes. */
export function shownLimits(h, edit) {
  return {
    on: !!h.limits, ...FIRST_LIMITS, ...(h.limits || {}), service: h.notify_service || "", ...(edit.limits || {}),
  };
}

function limitForm(h, edit, ctx) {
  if (!ctx.admin) return "";
  const { t, esc } = ctx, l = shownLimits(h, edit);
  const id = `data-heater="${esc(h.entry_id)}"`;
  const known = ctx.services.some((s) => s.service === l.service);
  return `<div class="hset"><h3>${esc(t("heaterlimit_title"))}</h3>
    <label class="chk"><input type="checkbox" ${id} data-field="on" ${l.on ? "checked" : ""}> ${esc(t("heaterlimit_on"))}</label>
    ${l.on ? `${row(t("heaterlimit_low"), "", stepper(h, "low", l.low, t("heaterlimit_low"), ctx), esc)}
      ${row(t("heaterlimit_high"), "", stepper(h, "high", l.high, t("heaterlimit_high"), ctx), esc)}
      <label class="chk"><input type="checkbox" ${id} data-field="silent" ${l.silent ? "checked" : ""}> ${esc(t("heaterlimit_also_silent"))}</label>
      ${ctx.services.length || l.service ? row(t("notify_to"), "", `<select ${id} data-field="service" aria-label="${esc(t("notify_to"))}"><option value="">${esc(t("notify_none"))}</option>${
        ctx.services.map((s) => `<option value="${esc(s.service)}" ${s.service === l.service ? "selected" : ""}>${esc(s.name)}</option>`).join("")}${
        l.service && !known ? `<option value="${esc(l.service)}" selected>${esc(l.service)}</option>` : ""}</select>`, esc) : ""}
      <p>${esc(t("heaterlimit_help", { n: h.interval_minutes }))}</p>` : ""}
    ${edit.limits ? `<div class="acts">${button(h, "limits_cancel", t("heaterset_cancel"), esc)}${button(h, "limits", t("heaterlimit_save"), esc, { main: true })}</div>` : ""}</div>`;
}

/** ctx: that of heaterCard, plus edit, admin, services and temp(°C) -> text. */
export function heaterControls(h, ctx) {
  if (!h.control) return "";
  const edit = ctx.edit || {};
  return setForm(h, edit, ctx) + limitForm(h, edit, ctx);
}
