/**
 * The heater card: water temperature, the last 24 hours, power, alarms and the
 * controls (see heater-controls.js). Takes a heater snapshot (see heater_coordinator.py) and returns
 * HTML; it fetches nothing itself.
 */
import { CONTROL_STYLES, heaterControls } from "./heater-controls.js";

export const HEATER_STYLES = `${CONTROL_STYLES}
  .hname { font-weight:600; font-size:14.5px; }
  .hcard.alarm { border:1.5px solid var(--error-color,#d8434f); }
  .beta { font-size:11px; font-weight:700; color:var(--secondary-text-color); border:1px solid var(--divider-color); border-radius:999px; padding:2px 8px; }
  .hstate { display:flex; align-items:center; gap:7px; font-size:13px; font-weight:600; color:var(--secondary-text-color); white-space:nowrap; }
  .hstate i { width:9px; height:9px; border-radius:50%; background:var(--secondary-text-color); }
  .hstate.heat { color:var(--warning-color,#d9971f); } .hstate.heat i { background:var(--warning-color,#d9971f); }
  .halarm { display:flex; gap:12px; margin:0 0 16px; padding:13px 14px; border-radius:12px;
    background:color-mix(in srgb,var(--error-color,#d8434f) 11%,transparent); font-size:13.5px; line-height:1.45; }
  .halarm.mild { background:color-mix(in srgb,var(--warning-color,#d9971f) 13%,transparent); } .halarm.mild > svg { color:var(--warning-color,#d9971f); }
  .halarm + .halarm { margin-top:-8px; }
  .halarm svg { flex:none; color:var(--error-color,#d8434f); } .halarm b { display:block; font-size:15px; }
  .hmain { display:flex; align-items:center; gap:24px; }
  .htemp { flex:none; } .htemp .big { font-size:44px; letter-spacing:-.02em; font-variant-numeric:tabular-nums; }
  .htemp .u { font-size:18px; } .htemp small { display:block; margin-top:6px; font-size:12.5px; color:var(--secondary-text-color); }
  .stale .big { color:var(--secondary-text-color); }
  .hplot { flex:1; min-width:0; position:relative; } .hplot svg { display:block; width:100%; height:84px; overflow:visible; cursor:crosshair; }
  .hax { display:flex; justify-content:space-between; font-size:11.5px; color:var(--secondary-text-color); margin-top:4px; }
  .htiles { display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin-top:18px; }
  .htile { background:var(--secondary-background-color); border-radius:11px; padding:10px 12px; }
  .htile b { display:block; font-size:16px; font-variant-numeric:tabular-nums; } .htile span { font-size:12px; color:var(--secondary-text-color); }
  .hfoot { display:flex; justify-content:space-between; flex-wrap:wrap; gap:4px 12px; margin-top:14px; font-size:12.5px; }
  .hfoot .ok { color:var(--success-color,#0f9d7a); font-weight:600; } .hfoot .bad { color:var(--error-color,#d8434f); font-weight:600; } .hfoot .warn { color:var(--warning-color,#d9971f); font-weight:600; }
  .hnote { margin:12px 0 0; padding-top:12px; border-top:1px solid var(--divider-color); font-size:12.5px; line-height:1.5; color:var(--secondary-text-color); }
  @media (max-width:480px) { .hmain { flex-direction:column; align-items:stretch; gap:14px; } .htile { padding:10px; } }`;

const WARNING_PATH = "M13 14H11V9H13M13 18H11V16H13M1 21H23L12 2L1 21Z";
const DAY = 864e5;
// These can wait; the others move the card to the top.
const CAN_WAIT = ["needs_cleaning", "power_too_low"];

/** An alarm that needs attention now, or water outside the user's own limits. */
export const isUrgent = (h) =>
  (h.warnings || []).length > 0 || !!h.status_fresh && (h.alarms || []).some((a) => !CAN_WAIT.includes(a.key));

/** Home Assistant's history answer for one sensor -> [{at, v}], oldest first. */
export function toPoints(states, now = Date.now()) {
  return (states || [])
    .map((s) => ({ at: Math.max(s.lu * 1000, now - DAY), v: s.s === "" ? NaN : Number(s.s) }))
    .filter((p) => Number.isFinite(p.at));
}

const xOf = (at, now) => ((at - (now - DAY)) / DAY) * 300;

function chart(points, h, ctx) {
  const { t, esc, num, unit } = ctx;
  const now = ctx.now || Date.now();
  const known = points.filter((p) => Number.isFinite(p.v));
  if (known.length < 2) return `<div class="hplot"><p class="muted small">${esc(t("heater_no_history"))}</p></div>`;
  const values = known.map((p) => p.v);
  const low = Math.min(...values), high = Math.max(...values);
  // At least one degree high: 0.1 degree of noise must not look like a swing.
  const span = Math.max(high - low, 1), base = (low + high) / 2 - span / 2;
  const y = (v) => 78 - ((v - base) / span) * 72;
  // Unavailable readings break the line instead of being drawn through.
  const runs = [[]];
  for (const p of points) {
    if (Number.isFinite(p.v)) runs[runs.length - 1].push(p);
    else {
      const last = runs[runs.length - 1];
      if (last.length) { last.push({ at: p.at, v: last[last.length - 1].v }); runs.push([]); }
    }
  }
  // The recorder stores changes only: the last value holds until now.
  const tail = runs[runs.length - 1];
  if (tail.length && h.measurement_fresh) tail.push({ at: now, v: tail[tail.length - 1].v });
  const paths = runs.filter((r) => r.length > 1).map((r) => {
    // Steps, not slopes: a value holds until the next one was read.
    const line = r.map((p, i) => {
      const px = xOf(p.at, now).toFixed(1), py = y(p.v).toFixed(1);
      return i ? `H${px}V${py}` : `M${px} ${py}`;
    }).join("");
    const from = xOf(r[0].at, now).toFixed(1), to = xOf(r[r.length - 1].at, now).toFixed(1);
    return `<path d="${line}L${to} 84L${from} 84Z" fill="var(--chihiros-accent)" opacity=".12"/>
      <path d="${line}" fill="none" stroke="var(--chihiros-accent)" stroke-width="2" vector-effect="non-scaling-stroke"/>`;
  }).join("");
  const range = t("heater_range", { low: num(low), high: num(high), unit });
  return `<div class="hplot"><svg data-heater-chart="${esc(h.entry_id)}" viewBox="0 0 300 84" preserveAspectRatio="none"
      role="img" aria-label="${esc(`${t("heater_title")}, ${range}`)}">${paths}</svg>
    <div class="hovertip" hidden></div>
    <div class="hax"><span>${esc(t("heater_day_ago"))}</span><span>${esc(range)}</span><span>${esc(t("heater_now"))}</span></div></div>`;
}

/** The value at a moment, for the hover bubble; null in a gap. */
export function valueAt(points, at) {
  let found = null;
  for (const p of points) { if (p.at > at) break; found = p; }
  return found && Number.isFinite(found.v) ? found.v : null;
}

/**
 * ctx: { t, esc, num(value), unit, temperature, points, ago(iso), clock(iso), name }
 * name: shown when one aquarium has several heaters.
 */
export function heaterCard(h, ctx) {
  const { t, esc } = ctx;
  const live = !!h.measurement_fresh, status = !!h.status_fresh;
  const alarms = status ? h.alarms || [] : [];
  const warnings = h.limits ? h.warnings || [] : [];
  const state = !live || h.power == null ? ["", "unknown"]
    : h.power > 0 ? ["heat", "heating"] : ["", "idle"];
  const watts = (v) => (v == null ? "–" : `${v} W`);
  const measured = h.measured_at
    ? t(live ? "heater_measured" : "heater_last_reading", { ago: ctx.ago(h.measured_at) })
    : t(h.connection === "unknown" ? "heater_first_reading" : "heater_never_read");
  return `<section class="card hcard ${isUrgent(h) ? "alarm" : ""} ${live ? "" : "stale"}">
    <div class="herotop"><span class="now"><span class="hname">${esc(ctx.name || t("heater_title"))}</span><span class="beta">${esc(t("heater_beta"))}</span></span>
      <span class="hstate ${state[0]}"><i></i>${esc(t(`heaterstate_${state[1]}`))}</span></div>
    ${warnings.map((w) => `<div class="halarm" role="alert"><svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="${WARNING_PATH}"/></svg>
      <span><b>${esc(t(`heaterlimit_${w}`, { limit: ctx.temp(w === "cold" ? h.limits.low : h.limits.high) }))}</b>${esc(t(`heaterlimithelp_${w}`))}</span></div>`).join("")}
    ${alarms.map((a) => `<div class="halarm ${CAN_WAIT.includes(a.key) ? "mild" : ""}" role="alert"><svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="${WARNING_PATH}"/></svg>
      <span><b>${esc(t(`alarm_${a.key}`))}</b>${esc(t(`alarmhelp_${a.key}`))} ${esc(t("heater_alarm_since", { time: ctx.clock(a.since) }))}</span></div>`).join("")}
    <div class="hmain">
      <div class="htemp"><span class="big">${ctx.temperature == null ? "–" : esc(ctx.num(ctx.temperature))}</span><span class="u"> ${esc(ctx.unit)}</span><small>${esc(measured)}</small></div>
      ${chart(ctx.points || [], h, ctx)}
    </div>
    <div class="htiles">
      <div class="htile"><b>${live ? watts(h.power) : "–"}</b><span>${esc(t("heater_power"))}</span></div>
      <div class="htile"><b>${watts(h.configured_power)}</b><span>${esc(t("heater_power_setting"))}</span></div>
      <div class="htile"><b>${h.hours_since_cleaning == null ? "–" : esc(t("heater_hours", { n: h.hours_since_cleaning }))}</b><span>${esc(t("heater_since_cleaning"))}</span></div>
    </div>
    ${alarms.length || warnings.length ? "" : `<div class="hfoot"><span class="${status ? "ok" : "warn"}">${esc(t(status ? "heater_no_alarms" : "heater_alarms_unknown"))}</span></div>`}
    ${heaterControls(h, ctx)}
    <p class="hnote">${esc(t("heater_note", { n: h.interval_minutes }))}</p></section>`;
}
