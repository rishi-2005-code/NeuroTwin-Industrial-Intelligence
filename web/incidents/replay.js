"use strict";
const get = (id) => document.getElementById(id);
const report = JSON.parse(get("data").textContent);
const { start, end, incidents, trace } = report;
const { fields, observed, reference } = trace;
const names = [
  "Wet well",
  "Buffer",
  "Screen",
  "Inlet",
  "Pumps",
  "Cutters",
  "Outlet",
  "Power",
  "Quality",
  "Level switches",
];
const units = ["m³", "m³", "m³", "m³/h", "m³/h", "m³/h", "m³/h", "kW", "", ""];
const pad = (n) => String(n).padStart(2, "0");
const time = (m) =>
  m == null ? "—" : pad(Math.floor(m / 60)) + ":" + pad(m % 60);
const fmt = (n) => Number(n.toFixed(3)).toString();
const node = (tag, text, cls) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
function metric(title, value) {
  const el = node("div", title, "metric");
  el.append(node("strong", value));
  return el;
}
function titleOf(e) {
  return e.assessment.disposition === "Inspect candidate"
    ? e.assessment.hypotheses[0].cause
    : names[fields.indexOf(e.first_signal)] + " departure";
}
const chart = get("chart"),
  minute = get("minute"),
  signal = get("signal");
let selected,
  zoom = false;
const left = 43,
  right = 14;
function draw() {
  const w = chart.clientWidth,
    h = chart.clientHeight,
    scale = window.devicePixelRatio || 1;
  chart.width = Math.round(w * scale);
  chart.height = Math.round(h * scale);
  const ctx = chart.getContext("2d");
  ctx.scale(scale, scale);
  const top = 31,
    bottom = h - 32,
    lo = +minute.min,
    hi = +minute.max,
    t = +minute.value,
    j = signal.selectedIndex;
  const x = (m) => left + ((m - lo) * (w - left - right)) / (hi - lo);
  const values = [
    ...observed.slice(lo - start, hi - start + 1),
    ...reference.slice(lo - start, hi - start + 1),
  ].map((row) => row[j]);
  const high = Math.max(...values, 1),
    low = Math.min(...values, 0);
  const y = (v) => bottom - ((v - low) * (bottom - top)) / (high - low);
  function path(coords, color, width, dash = []) {
    ctx.beginPath();
    for (const [u, v] of coords) ctx.lineTo(u, v);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.setLineDash(dash);
    ctx.stroke();
  }
  ctx.font = "11px ui-monospace,monospace";
  ctx.textAlign = "right";
  ctx.fillStyle = "#536b77";
  for (let i = 0; i <= 4; i++) {
    const v = low + (i * (high - low)) / 4;
    ctx.fillText(String(+v.toFixed(2)), left - 9, y(v) + 4);
    path(
      [
        [left, y(v)],
        [w - right, y(v)],
      ],
      "#e3e9eb",
      1,
    );
  }
  const ticks = Math.min(hi - lo, w < 280 ? 3 : w < 520 ? 4 : 8);
  for (let i = 0; i <= ticks; i++) {
    const span = hi - lo === 1439 && i !== ticks ? 1440 : hi - lo;
    const at = Math.round(lo + (span * i) / ticks);
    ctx.textAlign = i === ticks ? "right" : i ? "center" : "left";
    ctx.fillText(time(at), x(at), h - 7);
  }
  incidents.forEach((e, i) => {
    if (e.onset > hi || (e.recovered_at ?? end) < lo) return;
    const a = x(Math.max(lo, e.onset)),
      b = x(Math.min(hi, e.recovered_at ?? end));
    ctx.fillStyle = e === selected ? "#ffeddc" : "#edf1f5";
    ctx.fillRect(a, top, Math.max(2, b - a), bottom - top);
    ctx.fillStyle = e === selected ? "#a5441b" : "#587084";
    ctx.fillRect(a, top - 5, Math.max(2, b - a), 3);
    ctx.textAlign = "left";
    if (e === selected || b - a > 34)
      ctx.fillText(pad(i + 1), Math.min(a, w - 23), top - 11);
  });
  for (const series of [reference, observed]) {
    const points = [];
    for (let m = lo; m <= hi; m++) points.push([x(m), y(series[m - start][j])]);
    if (series === reference) path(points, "#7388a7", 1.6, [5, 4]);
    else path(points, "#007b68", 1.8);
  }
  path(
    [
      [x(t), top],
      [x(t), bottom],
    ],
    "#172e37",
    1.25,
    [3, 2],
  );
  for (const series of [reference, observed]) {
    const v = series[t - start][j];
    ctx.beginPath();
    ctx.arc(x(t), y(v), 4, 0, Math.PI * 2);
    ctx.fillStyle = series === observed ? "#007b68" : "#7388a7";
    ctx.fill();
    ctx.strokeStyle = "white";
    ctx.setLineDash([]);
    ctx.lineWidth = 1.5;
    ctx.stroke();
    const id = series === observed ? "observed" : "reference";
    get(id).textContent =
      (id === "observed" ? "Observed " : "Ref ") + fmt(v) + " " + units[j];
  }
  get("clock").textContent = time(t);
  minute.setAttribute(
    "aria-valuetext",
    time(t) +
      ", " +
      get("observed").textContent +
      ", " +
      get("reference").textContent,
  );
}
function range(t) {
  const focus = zoom && selected;
  minute.min = focus ? Math.max(start, selected.onset - 20) : start;
  minute.max = focus ? Math.min(end, selected.onset + 40) : end;
  minute.value = t;
  get("detail").setAttribute("aria-pressed", String(zoom));
  get("all").setAttribute("aria-pressed", String(!zoom));
  draw();
}
function inspect(event) {
  const px = event.clientX - chart.getBoundingClientRect().left;
  const ratio = (px - left) / (chart.clientWidth - left - right);
  minute.value = Math.round(+minute.min + ratio * (minute.max - minute.min));
  draw();
}
chart.onpointerdown = inspect;
chart.onpointermove = (e) => {
  if (e.buttons === 1) inspect(e);
};
minute.oninput = draw;
signal.onchange = draw;
get("all").onclick = () => {
  zoom = false;
  range(+minute.value);
};
get("detail").onclick = () => {
  zoom = true;
  range(selected.onset);
};
names.forEach((n, j) =>
  signal.add(new Option(n + (units[j] ? " · " + units[j] : ""), fields[j])),
);
function selectIncident(e) {
  selected = e;
  Array.from(get("events").children).forEach((b, i) =>
    b.setAttribute("aria-pressed", String(incidents[i] === e)),
  );
  const active = get("events").querySelector('[aria-pressed="true"]');
  get("events").scrollLeft =
    active.getBoundingClientRect().left -
    get("events").getBoundingClientRect().left +
    get("events").scrollLeft -
    8;
  const panel = get("summary"),
    a = e.assessment;
  const top = node("div", null, "row");
  top.append(
    node("h2", titleOf(e)),
    node("span", a.disposition, a.reasons.length ? "badge review" : "badge"),
  );
  const summary = node("div", null, "metrics");
  summary.append(
    metric("Onset", time(e.onset)),
    metric("Confirmed", time(e.detected_at)),
    metric("Evidence cutoff", time(a.available_from)),
    metric("Recovery", time(e.recovered_at)),
  );
  panel.replaceChildren(top, summary);
  if (a.reasons.length)
    panel.append(node("p", a.reasons.join(" · "), "warning"));
  if (a.departures) {
    panel.append(node("h3", "Signals above tolerance"));
    for (const d of a.departures) {
      const j = fields.indexOf(d.signal);
      panel.append(
        node(
          "p",
          names[j] +
            " at " +
            time(d.peak_minute) +
            " — " +
            fmt(d.observed) +
            " vs " +
            fmt(d.reference) +
            " " +
            units[j] +
            " in the reference.",
        ),
      );
    }
  }
  signal.value = a.departures?.[0]?.signal || e.first_signal;
  range(e.onset + Math.min(7, end - e.onset));
}
get("source").textContent = report.source;
const balance = report.balance;
get("stats").append(
  metric("Minutes", report.minutes.toLocaleString("en-US")),
  metric(
    "For review",
    incidents.filter((e) => e.assessment.disposition !== "Inspect candidate")
      .length,
  ),
  metric(
    "Inferred spill",
    balance.observed.inferred_spill_m3 == null
      ? "Withheld"
      : fmt(balance.observed.inferred_spill_m3) + " m³",
  ),
);
if (balance.observed.failed || balance.reference.failed) {
  get("warning").hidden = false;
  get("warning").textContent =
    "Inventory checks failed in " +
    balance.observed.failed +
    " observed and " +
    balance.reference.failed +
    " reference intervals. Check the source readings.";
}
get("rule").textContent =
  "An incident opens after " +
  report.rules.open_after +
  " consecutive departures and clears after " +
  report.rules.clear_after +
  " quiet minutes. Multiple incidents can follow a single fault.";
get("count").textContent = String(report.count);
incidents.forEach((e, i) => {
  const b = node("button"),
    label = node("span", titleOf(e));
  label.append(
    node(
      "span",
      time(e.onset) +
        " – " +
        (e.recovered_at === null ? "Open" : time(e.recovered_at)),
    ),
  );
  b.append(node("span", pad(i + 1), "number"), label);
  b.onclick = () => selectIncident(e);
  get("events").append(b);
});
if (incidents.length) {
  selectIncident(
    incidents.find((e) => e.hindsight?.actual_min != null) || incidents[0],
  );
} else {
  get("detail").disabled = true;
  get("summary").append(
    node("h2", "No persistent departure observed"),
    node("p", "Review the paired signals using the chart above."),
  );
  range(start);
}
new ResizeObserver(draw).observe(chart);
get("export").onclick = () => {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }),
  );
  const a = node("a");
  a.href = url;
  a.download = "neurotwin-replay.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
