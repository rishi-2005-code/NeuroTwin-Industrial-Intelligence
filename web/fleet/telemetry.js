"use strict";

let telemetryHours = 6;
const telemetryTime = (t) => new Date(t * 1000).toISOString().slice(11, 16);
const intervalLabel = (s) => {
  if (s == null) return "—";
  if (s >= 3600) return fmt(s / 3600, 2) + " h";
  if (s >= 60) return fmt(s / 60, 1) + " min";
  return fmt(s, 3) + " s";
};

function qualityStrip(a, packet) {
  const span = (packet.end - packet.start) / 24;
  const items = a.bins.map((b, i) => {
    const ok = (b.valid * 100) / span;
    const missing = (b.missing * 100) / span;
    const label = `${telemetryTime(packet.start + i * span)} UTC · ${fmt(ok)}% valid · ${intervalLabel(b.missing)} missing`;
    return `<i title="${label}" style="background:linear-gradient(to top,var(--teal) ${ok}%,#e9a439 ${ok}% ${100 - missing}%,#ccd7e1 ${100 - missing}%)"></i>`;
  });
  return `<span class="tm-strip" role="img" aria-label="Valid ${intervalLabel(a.seconds.valid)}, missing ${intervalLabel(a.seconds.missing)}, excluded ${intervalLabel(a.seconds.flagged + a.seconds.cadence + a.seconds.other_source)}">${items.join("")}</span>`;
}

const telemetryAdvice = {
  "No cadence": "Review the registered sampling interval before scoring this asset.",
  "No valid data": "Check the paired recorder and the queue. Imports cannot establish recorder coverage.",
  "Stale": "Check when the last valid measurement arrived and review the recorder link.",
  "Coverage": "Compare gaps with the shift log and inspect excluded samples before retraining.",
  "Clock lead": "Compare the recorder clock with the collector clock.",
  "Delivery lag": "Check queue age and network delays. Late data can still cover the full shift.",
  "Missing receipts": "Some older readings have no arrival time. Do not infer a zero delay.",
};

function telemetryDetails(a, packet) {
  const d = a.delivery;
  const s = a.seconds;
  const utc = t => new Date(t * 1000).toISOString().slice(0, 19).replace("T", " ");
  const gap = a.longest_gap;
  const budget = a.budget_s;
  const fields = {
    "Expected interval": intervalLabel(a.cadence_s),
    "Last valid age": intervalLabel(a.age_s),
    "Valid": intervalLabel(s.valid),
    "Missing": intervalLabel(s.missing),
    "Flagged": intervalLabel(s.flagged),
    "Other source": intervalLabel(s.other_source),
    "Outside cadence": intervalLabel(s.cadence),
    [budget < 0 ? "Over budget" : "Budget remaining"]: budget == null ? "—" : intervalLabel(Math.abs(budget)),
    "Median delay": intervalLabel(d.median_s),
    "Worst delay": intervalLabel(d.worst_s),
    "Late / measured": d.measured && a.cadence_s ? `${d.late} / ${d.measured}` : "—",
    "Clock leads / unknown receipts": d.measured + d.unknown + d.clock_ahead ? `${d.clock_ahead} / ${d.unknown}` : "—",
  };
  return `<details class="tm-more">
    <summary>Review ${E(a.id)}</summary>
    <div class="tm-evidence">
      <h3>${a.issues.map(E).join(" · ") || "Within measurement targets"}</h3>
      ${a.issues.map(i => `<p>${E(telemetryAdvice[i])}</p>`).join("")}
      ${s.flagged > 0 ? "<p>Check instrument flags and channel consistency. Flagged time is excluded even when the link is up.</p>" : ""}
      ${lines(fields)}
      <p>${a.gaps} gaps${gap ? ` · Longest gap from ${utc(gap.start)} to ${utc(gap.end)} UTC (${intervalLabel(gap.seconds)})` : ""}</p>
      <p>Time budget is the permitted loss at ${pct(packet.target)} coverage, less excluded and missing time. A positive balance is unused allowance for this window.</p>
    </div></details>`;
}

function saveTelemetry(packet, pageNumber) {
  const data = JSON.stringify({...packet, page: pageNumber}, null, 2);
  const file = URL.createObjectURL(new Blob([data], {type: "application/json"}));
  const link = document.createElement("a");
  link.href = file;
  link.download = `telemetry-${packet.synthetic ? "demo" : "site"}-${packet.end}-p${pageNumber}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(file), 1500);
}

async function telemetryPanel(renderId) {
  const host = $("body");
  const filterSite = site;
  let cursors = [""], end, request = 0;
  async function load() {
    const current = ++request;
    host.innerHTML = '<p role="status">Checking measurement coverage…</p>';
    const params = { hours: telemetryHours, site: filterSite, limit: 12, after: cursors.at(-1) };
    if (end) params.end = end;
    let packet;
    try {
      packet = await api("telemetry", params);
    } catch (err) {
      if (renderId === epoch && request === current)
        host.innerHTML = `<section role="alert" class="box">${E(err.message)} · Refresh to retry.</section>`;
      return;
    }
    if (renderId !== epoch || request !== current) return;
    end = packet.end;
    const rows = [...packet.assets].sort((a, b) =>
      Number(!!b.issues.length) - Number(!!a.issues.length) ||
      (a.coverage ?? -1) - (b.coverage ?? -1));
    const review = rows.filter((a) => a.issues.length).length;
    const stale = rows.filter((a) => a.issues.includes("Stale") || a.issues.includes("No valid data")).length;
    const late = rows.filter((a) => a.issues.includes("Delivery lag")).length;
    const row = (a) => `<article class="tm-row">
      <div><b>${E(a.id)}</b><span>${E(a.site)} / ${E(a.line)}</span></div>
      <div>${qualityStrip(a, packet)}</div>
      <div><b>${pct(a.coverage)}</b><span>Valid time</span></div>
      <div><b>${intervalLabel(a.delivery.p95_s)}</b><span>P95 delay</span></div>
      <div class="tm-state ${a.issues.length ? "tm-review" : ""}">${E(a.issues[0] || "On target")}</div>
      ${telemetryDetails(a, packet)}
    </article>`;
    host.innerHTML = `<div class="tm">
      <div class="tm-top">
        <div><small>${packet.synthetic ? "SYNTHETIC" : "SITE"} / UTC</small>
          <h2>${new Date(packet.start * 1000).toISOString().slice(0,10)} · ${telemetryTime(packet.start)} – ${telemetryTime(end)}${Math.floor(end / 86400) !== Math.floor(packet.start / 86400) ? " (+1 day)" : ""}</h2>
          <p>${rows.length} assets on page ${cursors.length} · ${pct(packet.target)} valid time target</p></div>
        ${offline ? "<strong>6 h snapshot</strong>" : `<label>Window <select id="tm-window">${[1,6,12,24].map((h) => `<option value="${h}" ${h === telemetryHours ? "selected" : ""}>${h} h</option>`).join("")}</select></label>`}
      </div>
      <div class="tm-totals">
        <div><b>${rows.length-review}</b>On target</div>
        <div><b>${review}</b>Need review</div>
        <div><b>${stale}</b>Stale or absent</div>
        <div><b>${rows.some(a => a.delivery.measured) ? late : "—"}</b>High P95 delay</div>
      </div>
      <section class="box">
        <div class="row"><h2>Measurement coverage</h2>
          <div class="tm-key"><span>Valid</span><span>Excluded</span><span>Missing</span></div></div>
        <p>Each column spans ${intervalLabel((end - packet.start) / 24)}, oldest first. A dash means no estimate. Only recorder receipts can establish delay.</p>
        ${rows.map(row).join("") || '<p role="status">No registered equipment in this selection.</p>'}
        <div class="row tm-pager">
          <button id="tm-prev" ${cursors.length === 1 ? "disabled" : ""}>Previous</button>
          <button id="tm-export" ${rows.length ? "" : "disabled"}>Export page ${cursors.length}</button>
          <button id="tm-next" ${packet.next_after ? "" : "disabled"}>Next</button>
        </div>
      </section></div>`;
    if (!offline) $("tm-window").onchange = (event) => {
      telemetryHours = Number(event.target.value);
      cursors = [""];
      end = undefined;
      load();
    };
    $("tm-export").onclick = () => saveTelemetry(packet, cursors.length);
    $("tm-prev").onclick = () => { cursors.pop(); load(); };
    $("tm-next").onclick = () => { cursors.push(packet.next_after); load(); };
  }
  await load();
}
