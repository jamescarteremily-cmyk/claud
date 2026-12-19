/* Regional OSINT Watch - dashboard front end (no build step, plain JS). */
"use strict";

const COUNTRY_VAR = { IN: "--c-IN", CN: "--c-CN", AF: "--c-AF", IR: "--c-IR" };
const SEV_RANK = { critical: 3, high: 2, medium: 1, low: 0 };
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const cColor = (code) => css(COUNTRY_VAR[code] || "--text-secondary");
const sevColor = (s) => css(`--sev-${s || "low"}`);
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const SVGNS = "http://www.w3.org/2000/svg";

let META = { countries: {}, topics: {}, trackers: {} };
const state = { feedOffset: 0, map: null, mapLayers: null, loaded: {} };

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

function ago(isoStr) {
  const s = (Date.now() - new Date(isoStr).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
const fmtDate = (d) => new Date(d + "T00:00:00Z").toLocaleDateString(undefined, { day: "numeric", month: "short", timeZone: "UTC" });

/* ------------------------------------------------------------ tooltip -- */
const tip = $("#tooltip");
function showTip(html, x, y) {
  tip.innerHTML = html; tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.min(x + 14, innerWidth - w - 8) + "px";
  tip.style.top = Math.max(8, Math.min(y + 14, innerHeight - h - 8)) + "px";
}
const hideTip = () => { tip.hidden = true; };

/* --------------------------------------------------------- item markup -- */
function ctryChip(code) {
  return `<span class="ctry"><span class="dot" style="--cc:${cColor(code)}"></span>${esc(META.countries[code] || code)}</span>`;
}
function itemHTML(i, { summary = true } = {}) {
  const topics = (i.topics || []).slice(0, 4).map((t) => `<span class="tag">${esc(META.topics[t] || t)}</span>`).join("");
  const alerts = (i.alerts || []).map((a) => `<span class="tag alert">⚑ ${esc(a)}</span>`).join("");
  const pak = i.pak_related ? `<span class="tag pak">Pakistan</span>` : "";
  const place = i.place ? `<span>📍 ${esc(i.place)}</span>` : "";
  const lang = i.lang && i.lang !== "en" ? i.lang : "";
  const langTag = !lang ? "" : i.translated_by
    ? `<span class="tag lang" title="Machine-translated by ${esc(i.translated_by)}. Check the original wording.">${lang.toUpperCase()} → EN · machine</span>`
    : `<span class="tag lang untr" title="No translation engine for this language: shown in the original script">${lang.toUpperCase()} · original</span>`;
  // original-script text under a translated headline (dir=auto handles Urdu/Persian/Pashto right-to-left)
  const orig = lang && i.translated_by && i.title_orig
    ? `<details class="orig"><summary>Original (${esc(META.languages?.[lang] || lang)})</summary>
         <div class="orig-text" lang="${esc(lang === "prs" ? "fa" : lang)}" dir="auto">${esc(i.title_orig)}${i.summary_orig ? `<br><span class="muted">${esc(i.summary_orig.slice(0, 400))}</span>` : ""}</div></details>` : "";
  const titleAttrs = lang && !i.translated_by ? ` lang="${esc(lang === "prs" ? "fa" : lang)}" dir="auto"` : "";
  const summaryText = i.summary || (lang && !i.translated_by ? i.summary_orig || "" : "");
  return `<div class="item" data-id="${i.id}">
    <div><div class="score" title="Relevance score">${i.score}</div><span class="sev sev-${i.severity}">${i.severity}</span></div>
    <div>
      <a class="item-title" href="${esc(i.url)}" target="_blank" rel="noopener noreferrer"${titleAttrs}>${esc(i.title)}</a>
      <div class="item-meta">${ctryChip(i.primary_country)}<span>${esc(i.publisher)}</span><span title="${esc(i.published)}">${ago(i.published)}</span>${langTag}${place}${pak}${alerts}${topics}</div>
      ${summary && summaryText ? `<div class="item-summary"${titleAttrs}>${esc(summaryText.slice(0, 280))}${summaryText.length > 280 ? "…" : ""}</div>` : ""}
      ${orig}
    </div>
    <div><button class="star ${i.starred ? "on" : ""}" title="Star (keep beyond retention)" data-star="${i.id}">${i.starred ? "★" : "☆"}</button></div>
  </div>`;
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-star]");
  if (!b) return;
  const on = !b.classList.contains("on");
  await post(`/api/items/${b.dataset.star}/star`, { starred: on });
  b.classList.toggle("on", on); b.textContent = on ? "★" : "☆";
});
const listOrEmpty = (items, msg, opts) => items.length ? items.map((i) => itemHTML(i, opts)).join("") : `<div class="empty">${msg}</div>`;

/* ---------------------------------------------------------- SVG charts -- */
function el(tag, attrs, parent) {
  const n = document.createElementNS(SVGNS, tag);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(n);
  return n;
}
function niceMax(v) {
  if (v <= 4) return 4;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return v;
}

/** Multi-series line chart with crosshair tooltip. series: [{code,name,values}] */
function lineChart(host, dates, series, { min = 0, max = null, zero = false, fmt = (v) => v } = {}) {
  host.innerHTML = "";
  const W = Math.max(host.clientWidth, 320), H = 230;
  const m = { t: 10, r: 86, b: 26, l: 36 };
  const all = series.flatMap((s) => s.values).filter((v) => v != null);
  const yMax = max ?? niceMax(Math.max(1, ...all));
  const x = (i) => m.l + (dates.length < 2 ? 0 : (i * (W - m.l - m.r)) / (dates.length - 1));
  const y = (v) => m.t + (H - m.t - m.b) * (1 - (v - min) / (yMax - min));
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img" }, host);
  const ax = el("g", { class: "axis" }, svg);
  const ticks = (yMax - min) % 5 === 0 ? 5 : 4; // whole-number ticks for counts
  for (let k = 0; k <= ticks; k++) {
    const v = min + ((yMax - min) * k) / ticks;
    el("line", { class: zero && v === 0 ? "zero" : "gridline", x1: m.l, x2: W - m.r, y1: y(v), y2: y(v) }, ax);
    el("text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end" }, ax).textContent = fmt(+v.toFixed(2));
  }
  const step = Math.ceil(dates.length / 7), last = dates.length - 1;
  dates.forEach((d, i) => {
    // always label the last day; drop the regular tick just before it if they would collide
    if ((i % step === 0 && (i === last || last - i >= step * 0.6)) || i === last)
      el("text", { x: x(i), y: H - 6, "text-anchor": i === last ? "end" : "middle" }, ax).textContent = fmtDate(d);
  });
  // lines (gaps where value is null)
  const ends = [];
  series.forEach((s) => {
    let d = "", pen = false;
    s.values.forEach((v, i) => {
      if (v == null) { pen = false; return; }
      d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`; pen = true;
    });
    if (d) el("path", { class: "series", d, stroke: cColor(s.code) }, svg);
    // a value with no neighbour draws no line segment: mark it with a dot
    s.values.forEach((v, i) => {
      if (v != null && s.values[i - 1] == null && s.values[i + 1] == null)
        el("circle", { cx: x(i), cy: y(v), r: 3, fill: cColor(s.code) }, svg);
    });
    let li = s.values.length - 1;
    while (li >= 0 && s.values[li] == null) li--;
    if (li >= 0) ends.push({ s, yv: y(s.values[li]), xv: x(li) });
  });
  // direct end labels, nudged apart so they don't collide
  ends.sort((a, b) => a.yv - b.yv);
  for (let k = 1; k < ends.length; k++) if (ends[k].yv - ends[k - 1].yv < 13) ends[k].yv = ends[k - 1].yv + 13;
  const floor = H - m.b; // keep labels inside the plot: push up from the bottom if needed
  for (let k = ends.length - 1; k >= 0; k--) {
    const lim = k === ends.length - 1 ? floor : ends[k + 1].yv - 13;
    if (ends[k].yv > lim) ends[k].yv = lim;
  }
  ends.forEach((e) => {
    el("text", { class: "end-label", x: W - m.r + 8, y: e.yv + 4 }, svg).textContent = e.s.name;
  });
  // hover layer
  const cross = el("line", { class: "gridline", y1: m.t, y2: H - m.b, visibility: "hidden", "stroke-dasharray": "3 3" }, svg);
  const dots = series.map((s) => el("circle", { r: 4, fill: cColor(s.code), stroke: css("--surface-1"), "stroke-width": 2, visibility: "hidden" }, svg));
  const hit = el("rect", { x: m.l, y: 0, width: W - m.l - m.r, height: H, fill: "transparent" }, svg);
  hit.addEventListener("mousemove", (ev) => {
    const r = svg.getBoundingClientRect();
    const px = ((ev.clientX - r.left) / r.width) * W;
    const i = Math.max(0, Math.min(dates.length - 1, Math.round(((px - m.l) / (W - m.l - m.r)) * (dates.length - 1))));
    cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
    series.forEach((s, k) => {
      const v = s.values[i];
      if (v == null) return dots[k].setAttribute("visibility", "hidden");
      dots[k].setAttribute("cx", x(i)); dots[k].setAttribute("cy", y(v)); dots[k].setAttribute("visibility", "visible");
    });
    const rows = series.map((s) => `<div class="tt-row"><span><span class="dot" style="--cc:${cColor(s.code)}"></span>${esc(s.name)}</span><strong>${s.values[i] == null ? "-" : fmt(s.values[i])}</strong></div>`).join("");
    showTip(`<div class="muted">${fmtDate(dates[i])}</div>${rows}`, ev.clientX, ev.clientY);
  });
  hit.addEventListener("mouseleave", () => { hideTip(); cross.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden")); });
}

/** Horizontal bar chart, one series (single colour, no legend). rows: [{label,count}] */
function barChart(host, rows, onClick) {
  host.innerHTML = "";
  const W = Math.max(host.clientWidth, 320), rowH = 24, labelW = 150, m = { r: 40 };
  const H = rows.length * rowH + 4;
  const max = Math.max(1, ...rows.map((r) => r.count));
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img" }, host);
  rows.forEach((r, k) => {
    const yy = k * rowH + 2, bw = ((W - labelW - m.r) * r.count) / max;
    const g = el("g", { style: "cursor:pointer" }, svg);
    el("rect", { x: 0, y: yy, width: W, height: rowH, fill: "transparent" }, g);
    el("text", { class: "bar-label", x: labelW - 8, y: yy + 16, "text-anchor": "end" }, g).textContent = r.label;
    if (r.count > 0) el("rect", { x: labelW, y: yy + 5, width: Math.max(bw, 2), height: rowH - 10, rx: 3, fill: css("--accent") }, g);
    el("text", { class: "bar-value", x: labelW + Math.max(bw, 2) + 6, y: yy + 16 }, g).textContent = r.count;
    g.addEventListener("mousemove", (ev) => showTip(`<strong>${esc(r.label)}</strong><div>${r.count} items · click to open in Feed</div>`, ev.clientX, ev.clientY));
    g.addEventListener("mouseleave", hideTip);
    if (onClick) g.addEventListener("click", () => onClick(r));
  });
}

function tableHTML(head, rows) {
  return `<table><thead><tr>${head.map((h, k) => `<th class="${k ? "num" : ""}">${esc(h)}</th>`).join("")}</tr></thead>
  <tbody>${rows.map((r) => `<tr>${r.map((c, k) => `<td class="${k ? "num" : ""}">${esc(c ?? "-")}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-table]");
  if (!b) return;
  const t = $(`#${b.dataset.table}-table`);
  t.hidden = !t.hidden; b.textContent = t.hidden ? "Table" : "Hide table";
});
const legendHTML = (series) => series.map((s) => `<span><span class="dot" style="--cc:${cColor(s.code)}"></span>${esc(s.name)}</span>`).join("");

/* ------------------------------------------------------------ overview -- */
let lastTrends = null, lastOverview = null;
async function loadOverview() {
  const hours = +$("#ov-hours").value;
  const days = Math.max(14, Math.ceil(hours / 24) * 2);
  const [ov, tr] = await Promise.all([api(`/api/overview?hours=${hours}`), api(`/api/trends?days=${days}`)]);
  lastOverview = ov; lastTrends = tr;
  $("#country-tiles").innerHTML = ov.countries.map((c) => {
    const d = c.count - c.prev;
    const delta = c.prev ? `${d >= 0 ? "▲" : "▼"} ${Math.abs(Math.round((100 * d) / c.prev))}% vs previous` : "no previous data";
    const tone = c.tone == null ? "-" : (c.tone > 0 ? "+" : "") + c.tone.toFixed(2);
    return `<div class="tile" style="--cc:${cColor(c.code)}" data-country="${c.code}" title="Open ${esc(c.name)} in Feed">
      <div class="tile-name"><span class="dot"></span>${esc(c.name)}</div>
      <div class="tile-num">${c.count}</div>
      <div class="tile-delta">items · ${delta}</div>
      <div class="tile-row"><span><strong>${c.high}</strong> high/critical</span><span><strong>${c.pak}</strong> mention Pakistan</span><span>tone <strong>${tone}</strong></span></div>
      <div class="tile-topics">${c.top_topics.map((t) => `<span class="tag">${esc(t.label)} ${t.count}</span>`).join("")}</div>
    </div>`;
  }).join("");
  renderOverviewCharts();
  $("#ov-top").innerHTML = listOrEmpty(ov.top.slice(0, 8), "No items yet. The first collection run may still be in progress.", { summary: false });
  $("#ov-alerts").innerHTML = listOrEmpty(ov.alerts.slice(0, 8), "No watchlist hits in this window.", { summary: false });
}
function renderOverviewCharts() {
  if (!lastTrends || !lastOverview) return;
  const tr = lastTrends, ov = lastOverview;
  $("#trend-legend").innerHTML = legendHTML(tr.series);
  lineChart($("#trend-chart"), tr.dates, tr.series);
  $("#trend-table").innerHTML = tableHTML(["Date", ...tr.series.map((s) => s.name)], tr.dates.map((d, i) => [d, ...tr.series.map((s) => s.values[i])]));
  const topics = [...ov.topics].sort((a, b) => b.count - a.count);
  barChart($("#topic-chart"), topics, (r) => { $("#f-topic").value = r.key; $("#f-hours").value = String(Math.max(24, ov.hours)); go("feed"); });
  $("#topic-table").innerHTML = tableHTML(["Topic", "Items"], topics.map((t) => [t.label, t.count]));
  $("#pak-legend").innerHTML = legendHTML(tr.pak_tone);
  lineChart($("#pak-chart"), tr.dates, tr.pak_tone, { min: -1, max: 1, zero: true, fmt: (v) => (v > 0 ? "+" : "") + v });
  $("#pak-table").innerHTML = tableHTML(["Date", ...tr.pak_tone.map((s) => s.name)], tr.dates.map((d, i) => [d, ...tr.pak_tone.map((s) => s.values[i])]));
}
$("#ov-hours").addEventListener("change", loadOverview);
$("#country-tiles").addEventListener("click", (e) => {
  const t = e.target.closest("[data-country]");
  if (!t) return;
  $("#f-country").value = t.dataset.country; $("#f-topic").value = ""; go("feed");
});

/* ---------------------------------------------------------------- feed -- */
function feedParams() {
  const p = new URLSearchParams({
    country: $("#f-country").value, topic: $("#f-topic").value, severity: $("#f-severity").value,
    hours: $("#f-hours").value, order: $("#f-order").value, q: $("#f-q").value.trim(), lang: $("#f-lang").value, limit: 50,
  });
  if ($("#f-pak").checked) p.set("pak", "true");
  if ($("#f-alerts").checked) p.set("alerts", "true");
  if ($("#f-starred").checked) p.set("starred", "true");
  return p;
}
async function loadFeed(append = false) {
  if (!append) state.feedOffset = 0;
  const p = feedParams(); p.set("offset", state.feedOffset);
  const items = await api(`/api/items?${p}`);
  const html = items.map((i) => itemHTML(i)).join("");
  if (append) $("#feed-list").insertAdjacentHTML("beforeend", html);
  else $("#feed-list").innerHTML = html || `<div class="empty">No items match these filters.</div>`;
  state.feedOffset += items.length;
  $("#feed-count").textContent = `${state.feedOffset} item(s) shown`;
  $("#feed-more").hidden = items.length < 50;
}
let qTimer;
["#f-country", "#f-topic", "#f-lang", "#f-severity", "#f-hours", "#f-order", "#f-pak", "#f-alerts", "#f-starred"].forEach((s) => $(s).addEventListener("change", () => loadFeed()));
$("#f-q").addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(() => loadFeed(), 300); });
$("#feed-more").addEventListener("click", () => loadFeed(true));

/* ----------------------------------------------------------------- map -- */
function initMap() {
  const map = L.map("map", { worldCopyJump: true }).setView([30.5, 72], 5);
  L.tileLayer("https://{s}.basemap.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
    maxZoom: 12, subdomains: "abcd",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/">CARTO</a>',
  }).addTo(map);
  const news = L.layerGroup().addTo(map), quakes = L.layerGroup().addTo(map), sites = L.layerGroup().addTo(map);
  L.control.layers(null, { "News items (colour = highest severity)": news, "Earthquakes M4+ (USGS)": quakes, "Reference sites": sites }, { collapsed: false }).addTo(map);
  state.map = map; state.mapLayers = { news, quakes, sites };
}
async function loadMap() {
  if (!state.map) initMap();
  setTimeout(() => state.map.invalidateSize(), 50);
  const p = new URLSearchParams({ hours: $("#m-hours").value, country: $("#m-country").value, severity: $("#m-severity").value });
  const d = await api(`/api/map?${p}`);
  const { news, quakes, sites } = state.mapLayers;
  news.clearLayers(); quakes.clearLayers(); sites.clearLayers();
  // group items at the same place into one marker
  const groups = {};
  d.items.forEach((i) => { (groups[i.place] ||= { place: i.place, lat: i.lat, lon: i.lon, items: [] }).items.push(i); });
  const hot = Object.values(groups).map((g) => {
    g.items.sort((a, b) => b.score - a.score);
    g.top = g.items.reduce((s, i) => (SEV_RANK[i.severity] > SEV_RANK[s] ? i.severity : s), "low");
    return g;
  }).sort((a, b) => b.items.length - a.items.length || SEV_RANK[b.top] - SEV_RANK[a.top]);
  hot.forEach((g) => {
    const mk = L.circleMarker([g.lat, g.lon], {
      radius: 6 + Math.min(16, Math.sqrt(g.items.length) * 3), color: css("--surface-1"), weight: 2,
      fillColor: sevColor(g.top), fillOpacity: 0.85,
    }).addTo(news);
    mk.bindPopup(`<strong>📍 ${esc(g.place)}</strong> · ${g.items.length} item(s) · highest: <span class="sev sev-${g.top}">${g.top}</span><hr style="border:0;border-top:1px solid #e2e7f0">` +
      g.items.slice(0, 8).map((i) => `<div style="margin-bottom:6px"><span class="sev sev-${i.severity}">${i.severity}</span> ${ctryChip(i.primary_country)}<br><a href="${esc(i.url)}" target="_blank" rel="noopener noreferrer">${esc(i.title)}</a><br><span class="muted">${esc(i.publisher)} · ${ago(i.published)}</span></div>`).join("") +
      (g.items.length > 8 ? `<div class="muted">+${g.items.length - 8} more…</div>` : ""), { maxWidth: 340 });
    mk.bindTooltip(`${g.place}: ${g.items.length} item(s), highest ${g.top}`);
    g.marker = mk;
  });
  d.quakes.forEach((q) => {
    L.circleMarker([q.lat, q.lon], { radius: 3 + (q.magnitude || 4), color: "#7c4ddb", weight: 1.5, fillColor: "#7c4ddb", fillOpacity: 0.08, dashArray: "3 3" })
      .bindPopup(`<strong>${esc(q.title)}</strong><br>${new Date(q.time).toUTCString()}<br><a href="${esc(q.url)}" target="_blank" rel="noopener">USGS details</a>`).addTo(quakes);
  });
  d.sites.forEach((s) => {
    L.marker([s.lat, s.lon], { icon: L.divIcon({ className: "", html: `<div style="width:10px;height:10px;transform:rotate(45deg);border:2px solid #16224a;background:#fff"></div>`, iconSize: [10, 10] }) })
      .bindPopup(`<strong>${esc(s.name)}</strong><br>${esc(s.note || "")}`).bindTooltip(s.name).addTo(sites);
  });
  $("#hotspots").innerHTML = hot.length ? hot.slice(0, 30).map((g, k) => `<div class="hot" data-hot="${k}">
      <div class="hot-name"><span>${esc(g.place)}</span><span>${g.items.length}</span></div>
      <div class="small"><span class="sev sev-${g.top}">${g.top}</span> <span class="muted">${esc(g.items[0].title.slice(0, 80))}</span></div></div>`).join("")
    : `<div class="empty">No geolocated items in this window.</div>`;
  $("#hotspots").onclick = (e) => {
    const h = e.target.closest("[data-hot]");
    if (!h) return;
    const g = hot[+h.dataset.hot];
    state.map.setView([g.lat, g.lon], 7); g.marker.openPopup();
  };
}
["#m-hours", "#m-country", "#m-severity"].forEach((s) => $(s).addEventListener("change", loadMap));

/* ------------------------------------------------------------ trackers -- */
async function loadTrackers() {
  const p = new URLSearchParams({ country: $("#t-country").value, days: $("#t-days").value });
  const d = await api(`/api/trackers?${p}`);
  $("#tracker-grid").innerHTML = Object.entries(d).map(([k, t]) => `<div class="card">
    <div class="card-head"><h2>${esc(t.label)}</h2><span class="muted small">${t.items.length} item(s)</span></div>
    <div class="item-list">${listOrEmpty(t.items, "Nothing logged in this window.", { summary: false })}</div></div>`).join("");
}
["#t-country", "#t-days"].forEach((s) => $(s).addEventListener("change", loadTrackers));

/* --------------------------------------------------------------- brief -- */
async function loadBrief() {
  const p = new URLSearchParams({ country: $("#b-country").value, period: $("#b-period").value });
  $("#b-md").href = `/api/brief.md?${p}`;
  const b = await api(`/api/brief?${p}`);
  const sevs = ["critical", "high", "medium", "low"].map((s) => `<span class="sev sev-${s}">${s}</span> ${b.severity[s] || 0}`).join(" &nbsp; ");
  const trackers = Object.values(b.trackers).map((t) => `<h3>${esc(t.label)} (${t.count})</h3>
    <ul>${t.items.map((i) => `<li><a href="${esc(i.url)}" target="_blank" rel="noopener noreferrer">${esc(i.title)}</a> <span class="muted">(${esc(i.publisher)})</span>${i.lang && i.lang !== "en" ? ` <span class="tag lang">${esc(i.lang.toUpperCase())}${i.translated_by ? " → EN · machine" : " · original"}</span>` : ""}</li>`).join("")}</ul>`).join("");
  $("#brief").innerHTML = `
    <h1>${b.period === "weekly" ? "Weekly" : "Daily"} OSINT brief: ${esc(b.country_name)}</h1>
    <div class="muted small">Generated ${new Date(b.generated).toUTCString()} · window ${esc(b.window_start)} to ${esc(b.window_end)}</div>
    <div class="disclaimer">Machine-generated from open sources. Scores and tone are keyword-based triage aids; verify every item against its source before it goes into a finished assessment.</div>
    <h3>Key points</h3><ul>${b.key_points.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>
    <div class="small">${sevs}</div>
    <h3>Most significant items</h3>
    <div class="item-list">${listOrEmpty(b.top, "No items in this window.", { summary: true })}</div>
    ${trackers ? `<h3 style="margin-top:22px">Tracker entries</h3>${trackers}` : ""}
    ${b.topics.length ? `<h3>Topic breakdown</h3>${tableHTML(["Topic", "This period", "Previous"], b.topics.map((t) => [t.label, t.count, t.prev]))}` : ""}
    ${b.places.length ? `<h3>Locations mentioned</h3>${tableHTML(["Place", "Items"], b.places.map((p) => [p.name, p.count]))}` : ""}
    <h3>Pakistan-related coverage</h3>
    <p>${b.pak_count} item(s) · average tone ${b.pak_tone == null ? "n/a" : (b.pak_tone > 0 ? "+" : "") + b.pak_tone.toFixed(2)} (${esc(b.pak_tone_label)})</p>`;
}
["#b-country", "#b-period"].forEach((s) => $(s).addEventListener("change", loadBrief));
$("#b-print").addEventListener("click", () => window.print());

/* ------------------------------------------------------------- sources -- */
async function loadSources() {
  const [s, w, t] = await Promise.all([api("/api/sources"), api("/api/watchlist"), api("/api/translation")]);
  renderWatch(w);
  $("#translation-status").innerHTML = `
    <p><strong>Engine:</strong> ${esc(t.engine)} · <span class="${t.ok ? "ok" : "fail"}">${t.ok ? "✓" : "✗"} ${esc(t.message)}</span></p>
    ${t.languages.length ? `<p class="small muted">Models loaded this session: ${t.languages.map(esc).join(", ")}</p>` : ""}
    ${t.items_by_language.length ? tableHTML(["Language (last 30 days)", "Items", "Machine-translated"],
      t.items_by_language.map((r) => [r.name, r.n, r.lang === "en" ? "-" : r.translated])) : ""}`;
  $("#source-table").innerHTML = s.status.length ? `<div class="table-view"><table>
    <thead><tr><th>Source</th><th>Type</th><th>Lang</th><th>Status</th><th class="num">Fetched</th><th class="num">New</th><th>Last run</th><th>Error</th></tr></thead>
    <tbody>${s.status.map((r) => `<tr><td>${esc(r.name)}</td><td>${esc(r.kind)}</td><td>${esc((r.lang || "en").toUpperCase())}</td>
      <td class="${r.ok ? "ok" : "fail"}">${r.ok ? "✓ OK" : "✗ Failed"}</td><td class="num">${r.fetched}</td><td class="num">${r.added}</td>
      <td>${ago(r.last_run)}</td><td class="muted small">${esc(r.error || "")}</td></tr>`).join("")}</tbody></table></div>`
    : `<div class="empty">No collection run has finished yet.</div>`;
}
function renderWatch(list) {
  $("#watch-list").innerHTML = list.map((w) => `<li>${esc(w.term)}<button title="Remove" data-unwatch="${w.id}">×</button></li>`).join("") || `<li class="muted">No terms yet</li>`;
}
$("#watch-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const term = $("#watch-term").value.trim();
  if (!term) return;
  renderWatch(await post("/api/watchlist", { term }));
  $("#watch-term").value = "";
});
$("#watch-list").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-unwatch]");
  if (b) renderWatch(await api(`/api/watchlist/${b.dataset.unwatch}`, { method: "DELETE" }));
});
$("#reanalyse-btn").addEventListener("click", async () => {
  $("#reanalyse-msg").textContent = "Working…";
  const r = await post("/api/reanalyse");
  $("#reanalyse-msg").textContent = `${r.updated} items re-analysed.`;
});

/* ---------------------------------------------------- tabs & status ---- */
const LOADERS = { overview: loadOverview, feed: () => loadFeed(), map: loadMap, trackers: loadTrackers, brief: loadBrief, sources: loadSources };
function go(view) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.view === view));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
  if (location.hash !== `#${view}`) history.replaceState(null, "", `#${view}`);
  LOADERS[view]().catch((e) => console.error(e));
}
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => go(t.dataset.view)));
addEventListener("hashchange", () => { const v = location.hash.slice(1); if (LOADERS[v] && v !== current()) go(v); });
const current = () => document.querySelector(".tab.active").dataset.view;

let wasRunning = false;
async function pollStatus() {
  try {
    const m = await api("/api/meta");
    $("#run-status").textContent = m.running ? "Collecting…" : m.last_run ? `Updated ${ago(m.last_run)}` : "Waiting for first run…";
    if (wasRunning && !m.running) go(current()); // fresh data arrived
    wasRunning = m.running;
  } catch { $("#run-status").textContent = "Server unreachable"; }
}
$("#refresh-btn").addEventListener("click", async () => { await post("/api/refresh"); wasRunning = true; pollStatus(); });
let rTimer;
addEventListener("resize", () => { clearTimeout(rTimer); rTimer = setTimeout(() => current() === "overview" && renderOverviewCharts(), 200); });

(async function init() {
  META = await api("/api/meta");
  const opts = (o) => Object.entries(o).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("");
  ["#f-country", "#m-country", "#t-country", "#b-country"].forEach((s) => $(s).insertAdjacentHTML("beforeend", opts(META.countries)));
  $("#f-topic").insertAdjacentHTML("beforeend", opts(META.topics));
  $("#f-lang").insertAdjacentHTML("beforeend", opts(META.languages));
  const start = location.hash.slice(1);
  go(LOADERS[start] ? start : "overview");
  pollStatus(); setInterval(pollStatus, 15000);
})();
