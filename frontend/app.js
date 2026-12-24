"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
};
const get = async (url, options) => {
  const response = await fetch(url, options);
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || response.statusText);
  return response.json();
};
const ORDER = ["none", "nightly", "6h", "hourly", "15min", "streaming", "hybrid"];
const declines = (s) => s.false_declines_per_1000["0.90"];

function drawChart(result) {
  const chart = $("chart"), rows = ORDER.map((k) => result.schedules[k]);
  chart.replaceChildren();
  const max = Math.ceil(Math.max(...rows.map((s) => declines(s).ci[1])) / 5) * 5;
  const at = (v) => `${(100 * v) / max}%`;
  for (const s of rows) {
    const { value, ci: [low, high] } = declines(s);
    const row = el("div", "row"), plot = el("div", "plot");
    const range = el("div", "range"), dot = el("div", "dot"), label = el("div", "value", value.toFixed(2));
    range.style.left = at(low); range.style.width = at(high - low);
    dot.style.left = at(value); label.style.left = at(high);
    const tip = el("div", "tip", `${value.toFixed(2)} per 1,000 (95% interval ${low.toFixed(2)} to ${high.toFixed(2)})`);
    tip.style.left = value > max / 2 ? "auto" : at(value);
    if (value > max / 2) tip.style.right = "0";
    plot.append(range, dot, label, tip);
    row.append(el("div", "name", s.label), plot);
    chart.append(row);
  }
  const axis = el("div", "axis"), ticks = el("div", "ticks");
  for (let i = 0; i <= 5; i++) {
    const tick = el("span", "", String((max * i) / 5));
    tick.style.left = `${i * 20}%`;
    ticks.append(tick);
  }
  axis.append(el("div"), ticks);
  chart.append(axis);
  chart.setAttribute("aria-label", rows.map((s) => `${s.label}: ${declines(s).value.toFixed(2)}`).join("; "));

  const table = el("table"), head = el("tr");
  for (const h of ["Card history refreshed", "Honest purchases declined per 1,000", "95% interval", "PR-AUC"]) head.append(el("th", "", h));
  table.append(head);
  for (const s of rows) {
    const d = declines(s), tr = el("tr");
    for (const v of [s.label, d.value.toFixed(2), d.ci.map((x) => x.toFixed(2)).join(" to "), s.pr_auc.value.toFixed(3)]) tr.append(el("td", "", v));
    table.append(tr);
  }
  $("table").replaceChildren(table);

  const ratio = result.schedules.nightly.false_declines_relative_to_hourly;
  if (ratio) {
    $("finding").textContent =
      `Overnight data blocks about ${Math.round(ratio.value)} times as many honest purchases as hourly data ` +
      `(95% interval ${ratio.ci[0].toFixed(1)} to ${ratio.ci[1].toFixed(1)}). Refreshing everything faster than hourly made no measurable difference.`;
  }
  const slips = (k) => result.schedules[k].at_threshold.charges_before_caught;
  $("thieves").textContent =
    `Fresher data does not stop thieves sooner here. With thresholds set in advance, about ${slips("nightly").toFixed(1)} stolen ` +
    `charges get through before the first decline on overnight data and ${slips("hourly").toFixed(1)} on hourly data. ` +
    `Overnight models keep up by blocking many more honest people.`;
}

function verdict(view, source) {
  const cell = el("td", "verdict");
  cell.append(el("span", "source", source));
  cell.append(el("span", view.decision, { approve: "Approved", review: "Sent for review", decline: "Declined" }[view.decision]));
  if (view.reasons.length) cell.append(el("span", "why", view.reasons.slice(0, 2).map((r) => r.text).join(". ") + "."));
  return cell;
}

function summarise(kind, steps) {
  const money = (list) => "$" + Math.round(list.reduce((a, s) => a + s.amount, 0)).toLocaleString("en-US");
  if (kind === "honest") {
    const blocked = (m) => steps.filter((s) => s[m].decision === "decline").length;
    const say = (n) => (n === 0 ? "none" : `${n}`);
    return `${steps.length} honest purchases. Declined from overnight data: ${say(blocked("nightly"))}. From live data: ${say(blocked("live"))}.`;
  }
  const stolen = steps.filter((s) => s.stolen);
  const lost = (m) => {
    const first = stolen.findIndex((s) => s[m].decision === "decline");
    return first < 0 ? stolen : stolen.slice(0, first);
  };
  const [night, live] = [lost("nightly"), lost("live")];
  if (!night.length && !live.length) return "Both versions decline the thief's very first charge.";
  return `Before the first decline, the thief got ${night.length} ${night.length === 1 ? "charge" : "charges"} (${money(night)}) through on overnight data and ${live.length} (${money(live)}) on live data.`;
}

let current = 0;
async function replay(card, button) {
  const mine = ++current;
  for (const b of $("cards").children) b.setAttribute("aria-pressed", String(b === button));
  $("summary").textContent = "Running the purchases through the store…";
  try {
    const { steps, kind } = await get(`/api/demo/replay/${card.id}`, { method: "POST" });
    if (mine !== current) return;
    const body = $("steps").tBodies[0];
    body.replaceChildren();
    for (const s of steps) {
      const row = el("tr"), when = new Date(s.ts * 1000);
      const time = when.toLocaleString("en-GB", { timeZone: "UTC", weekday: "short", hour: "2-digit", minute: "2-digit" });
      row.append(
        el("td", "", time),
        el("td", "", s.category_name),
        el("td", "num", "$" + s.amount.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })),
        el("td", s.stolen ? "stolen who" : "approve who", s.stolen ? "Thief" : "Customer"),
        verdict(s.nightly, "Overnight"), verdict(s.live, "Live"),
      );
      body.append(row);
    }
    $("steps").hidden = false;
    $("summary").textContent = summarise(kind, steps);
  } catch (error) {
    if (mine === current) $("summary").textContent = `Could not run the replay: ${error.message}`;
  }
}

get("/api/results").then((results) => {
  drawChart(results.sparkov);
  const d = results.sparkov.data;
  $("lead").textContent =
    `A stolen card is typically used about ${Math.round(d.charges_per_stolen_card)} times in ` +
    `${Math.round(d.median_hours_first_to_last_charge / 24)} days. A bank that only updates card history overnight ` +
    `is judging today's purchases on yesterday's data.`;
  const p = results.paysim;
  if (p && p.recommendation === "none") {
    $("control").textContent =
      `It can say no. On PaySim, another public fraud dataset, ${((1 - p.data.cards_seen_more_than_once) * 100).toFixed(1)}% of accounts appear only once, ` +
      `so the audit reports that card history adds nothing there.`;
  }
}).catch((error) => { $("chart").textContent = `Could not load results: ${error.message}`; });

get("/api/demo/cards").then((cards) => {
  for (const card of cards) {
    const button = el("button");
    button.type = "button";
    button.append(el("strong", "", card.title), el("span", "", card.summary));
    button.addEventListener("click", () => replay(card, button));
    $("cards").append(button);
  }
  if (cards.length) replay(cards[0], $("cards").firstChild);
}).catch((error) => { $("summary").textContent = `Could not load the demo cards: ${error.message}`; });
