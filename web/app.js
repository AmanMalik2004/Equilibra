// Equilibra console. The simulation runs in Python (worker.js); this file plays it back.

const $ = (selector) => document.querySelector(selector);
const SVG = "http://www.w3.org/2000/svg";
const LINE_COLOURS = ["#2f7fd8", "#e07b00", "#2a9d8f"]; // validated for colour-blind contrast
const SEGMENTS = 20;
const LADDER_TOP = 16; // requests in flight shown at the top of the ladder

const worker = new Worker("worker.js", { type: "module" });
const waiting = new Map();
let nextId = 1;

let catalogue = null;
let scenario = "mixed";
let strategy = "learned";
let current = null; // last single run
let frame = 0;
let playing = false;
let playToken = 0;
let comparison = null;
let simToken = 0;
let shown = new Set(["least-connections", "learned", "oracle"]);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

function svg(tag, attributes = {}, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attributes)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

function rpc(command) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    waiting.set(id, { resolve, reject });
    worker.postMessage({ id, command });
  });
}

worker.onmessage = ({ data }) => {
  if (data.ready) { boot(); return; }
  if (data.failed) {
    $("#power-led").className = "led";
    $("#power-text").textContent = "PYTHON FAILED: needs internet the first time";
    return;
  }
  const call = waiting.get(data.id);
  if (!call) return;
  waiting.delete(data.id);
  if (data.reply.ok) call.resolve(data.reply);
  else call.reject(new Error(data.reply.error));
};

const ms = (seconds) => (seconds === null || seconds === undefined ? "----" : `${Math.round(seconds * 1000)}`);
const pct = (x) => `${Math.round(x * 100)}%`;
const scene = () => catalogue.scenarios.find((s) => s.key === scenario);
const labelOf = (key) => catalogue.balancers.find((b) => b.key === key)?.label ?? key;
const sleep = (t) => new Promise((resolve) => setTimeout(resolve, t));

function busy(on, text) {
  $("#power-led").className = on ? "led wait" : "led on";
  $("#power-text").textContent = text ?? (on ? "SIMULATING" : "READY");
  for (const id of ["#play", "#restart", "#compare", "#reroll"]) $(id).disabled = on;
}

// ---------- building the desk ----------

function buildScenes() {
  $("#scenes").replaceChildren(...catalogue.scenarios.map((s) => el("button", {
    class: `push${s.key === scenario ? " lit" : ""}`, text: s.title.toUpperCase(), "aria-pressed": String(s.key === scenario),
    onclick: () => { scenario = s.key; $("#load").value = s.load; changed(true); },
  })));
  $("#story").textContent = scene().story;
}

function buildStrategies() {
  $("#strategies").replaceChildren(...catalogue.balancers.map((b) => el("button", {
    role: "radio", "aria-checked": String(b.key === strategy), text: b.label.replace(/ \(.*\)/, ""),
    class: b.key === "learned" ? "learned" : "", title: b.blurb,
    onclick: () => { strategy = b.key; changed(false); },
  })));
  $("#blurb").textContent = catalogue.balancers.find((b) => b.key === strategy).blurb;
}

function buildStrips() {
  $("#strips").replaceChildren(...scene().servers.map((server, i) => el("div", { class: "strip", "data-server": i },
    el("h3", { text: server.name }),
    el("div", { class: "speed", text: `speed ${server.speed} · ${server.workers} workers` }),
    el("span", { class: "status", text: "NORMAL" }),
    el("div", { class: "meter-row" },
      el("div", { class: "ladder", "aria-label": "requests in flight" }, ...Array.from({ length: SEGMENTS }, () => el("i"))),
      el("div", { class: "fader", "aria-label": "share of traffic" }, el("span", { class: "cap" }))),
    el("div", { class: "meter-labels" }, el("span", { text: "QUEUE" }), el("span", { text: "SHARE" })),
    el("div", { class: "digits", text: "0" }))));
}

// ---------- playing a run back ----------

function paint(index) {
  if (!current) return;
  const sample = current.samples[Math.min(index, current.samples.length - 1)];
  const routed = sample.routed.reduce((a, b) => a + b, 0) || 1;
  document.querySelectorAll(".strip").forEach((strip, s) => {
    const lit = Math.min(SEGMENTS, Math.ceil((sample.outstanding[s] / LADDER_TOP) * SEGMENTS));
    strip.querySelectorAll(".ladder i").forEach((led, k) => {
      led.className = k >= lit ? "" : k < SEGMENTS * 0.5 ? "g" : k < SEGMENTS * 0.8 ? "a" : "r";
    });
    strip.querySelector(".cap").style.bottom = `${8 + (sample.routed[s] / routed) * 84}%`;
    const slow = sample.speed[s] < 1;
    const status = strip.querySelector(".status");
    status.textContent = slow ? `SLOW ×${sample.speed[s]}` : "NORMAL";
    status.classList.toggle("slow", slow);
    const digits = strip.querySelector(".digits");
    digits.textContent = `${sample.outstanding[s]} `;
    digits.append(el("small", { text: `in flight · ${pct(sample.routed[s] / routed)}` }));
  });
  $("#r-time").textContent = sample.t.toFixed(1).padStart(5, "0");
  $("#r-p95").textContent = ms(sample.p95);
  $("#r-drop").textContent = current.samples.slice(0, index + 1).reduce((a, x) => a + x.dropped, 0);
  drawScope(index);
}

function drawScope(index) {
  const samples = current.samples;
  const W = 1000, H = 200;
  const values = samples.map((s) => s.p95 ?? 0);
  const top = Math.max(0.5, ...values) * 1.1;
  const x = (i) => (i / (samples.length - 1)) * W;
  const y = (v) => H - (v / top) * (H - 14);
  const nodes = [];
  for (let k = 1; k < 4; k++) nodes.push(svg("line", { class: "grid", x1: 0, x2: W, y1: (H / 4) * k, y2: (H / 4) * k }));
  for (let k = 1; k < 10; k++) nodes.push(svg("line", { class: "grid", x1: (W / 10) * k, x2: (W / 10) * k, y1: 0, y2: H }));
  // shade the windows where any server was slowed
  samples.forEach((s, i) => {
    if (s.speed.some((f) => f < 1)) nodes.push(svg("rect", { class: "band", x: x(Math.max(0, i - 1)), width: W / samples.length + 1, y: 0, height: H }));
  });
  const shownValues = values.slice(0, index + 1);
  nodes.push(svg("path", { class: "trace", d: shownValues.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("") }));
  nodes.push(svg("line", { class: "head", x1: x(index), x2: x(index), y1: 0, y2: H }));
  nodes.push(svg("text", { x: 6, y: 14 }, `${Math.round(top * 1000)} ms`));
  nodes.push(svg("text", { x: 6, y: H - 6 }, "0"));
  $("#scope").replaceChildren(...nodes);
}

function showTotals() {
  const s = current.summary;
  const items = [["requests", s.requests], ["p50", `${ms(s.p50)} ms`], ["p95", `${ms(s.p95)} ms`], ["p99", `${ms(s.p99)} ms`],
    ["dropped", `${s.dropped} (${(s.drop_rate * 100).toFixed(1)}%)`]];
  $("#totals").replaceChildren(el("span", { text: `${labelOf(s.balancer)}, whole run:` }),
    ...items.map(([k, v]) => el("span", {}, `${k} `, el("b", { text: String(v) }))));
}

async function simulate() {
  playToken++;
  playing = false;
  $("#play").textContent = "▶ PLAY";
  busy(true);
  const token = ++simToken;
  try {
    const reply = await rpc({ cmd: "run", scenario, balancer: strategy, seed: Number($("#seed").value) || 0, load: Number($("#load").value) });
    if (token !== simToken) return; // a newer request has been made since
    current = reply;
    frame = 0;
    paint(0);
    showTotals();
  } catch (error) {
    $("#story").textContent = error.message;
  }
  busy(false);
}

async function play() {
  if (!current) return;
  if (playing) { playing = false; $("#play").textContent = "▶ PLAY"; return; }
  if (frame >= current.samples.length - 1) frame = 0;
  playing = true;
  $("#play").textContent = "❚❚ PAUSE";
  const token = ++playToken;
  while (playing && token === playToken && frame < current.samples.length - 1) {
    frame++;
    paint(frame);
    await sleep(100 / Number($("#rate").value));
  }
  if (token === playToken) { playing = false; $("#play").textContent = "▶ PLAY"; }
}

async function changed(newScene) {
  if (newScene) { buildScenes(); buildStrips(); comparison = null; resetShootout(); }
  buildStrategies();
  $("#load-out").textContent = pct(Number($("#load").value));
  const token = simToken + 1;
  await simulate();
  if (token === simToken) play();
}

// ---------- shootout ----------

function resetShootout() {
  $("#bars").replaceChildren(el("p", { class: "hint", text: "Runs all eight strategies on exactly the same requests, then ranks them." }));
  $("#lines").hidden = true;
}

function drawBars() {
  const rows = [...comparison.results].sort((a, b) => (a.p95 ?? 1e9) - (b.p95 ?? 1e9));
  const real = rows.filter((r) => r.balancer !== "oracle");
  const best = real[0].balancer;
  // a strategy that collapses would flatten every other bar, so the scale stops at
  // three times the best p99 and longer bars are marked as running off it
  const top = Math.min(Math.max(...rows.map((r) => r.p99 ?? 0)), 3 * Math.min(...rows.map((r) => r.p99 ?? Infinity)));
  const children = rows.map((r) => {
    const bar = el("i", { class: r.balancer === "oracle" ? "oracle" : r.balancer === best ? "best" : r.balancer === "learned" ? "learned" : "" });
    bar.style.width = `${Math.min(1, (r.p95 ?? 0) / top) * 100}%`;
    if ((r.p95 ?? 0) > top) bar.classList.add("over");
    const tick = el("b", { title: "p99" });
    tick.style.left = `${Math.min(1, (r.p99 ?? 0) / top) * 100}%`;
    if ((r.p99 ?? 0) > top) tick.hidden = true;
    const tip = `${labelOf(r.balancer)}\np50 ${ms(r.p50)} ms\np95 ${ms(r.p95)} ms\np99 ${ms(r.p99)} ms\ndropped ${(r.drop_rate * 100).toFixed(1)}%`;
    return el("div", { class: `bar-row${r.balancer === strategy ? " chosen" : ""}`, onmousemove: (e) => tooltip(e, tip), onmouseleave: hideTooltip },
      el("span", { class: "name", text: labelOf(r.balancer) }),
      el("div", { class: "track" }, bar, tick),
      el("span", { class: "value", text: `${ms(r.p95)} ms${r.drop_rate ? ` · ${(r.drop_rate * 100).toFixed(1)}% lost` : ""}` }));
  });
  const learned = rows.find((r) => r.balancer === "learned"), lc = rows.find((r) => r.balancer === "least-connections");
  const change = (1 - learned.p95 / lc.p95) * 100;
  $("#bars").replaceChildren(...children, el("p", { class: "note", text:
    `Bar: 95th-percentile latency. Tick: 99th. ${comparison.requests} requests, seed ${comparison.seed}. `
    + `Best real strategy: ${labelOf(best)}. The learned router is ${Math.abs(change).toFixed(0)}% ${change >= 0 ? "faster" : "slower"} than least connections here (one seed; see the bench results for twenty).` }));
}

function drawLines() {
  const picked = comparison.results.filter((r) => shown.has(r.balancer)).slice(0, 3);
  const W = 1000, H = 240, L = 54, R = 12, T = 10, B = 26;
  const t = comparison.results[0].t;
  const top = Math.max(0.3, ...picked.flatMap((r) => r.p95_over_time.map((v) => v ?? 0))) * 1.08;
  const x = (i) => L + (i / (t.length - 1)) * (W - L - R);
  const y = (v) => T + (1 - v / top) * (H - T - B);
  const chart = svg("svg", { id: "line-chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Latency over time for the selected strategies" });
  for (let k = 0; k <= 4; k++) {
    const v = (top / 4) * k;
    chart.append(svg("line", { class: "grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }), svg("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, `${Math.round(v * 1000)}`));
  }
  chart.append(svg("text", { x: L, y: H - 6 }, "0 s"), svg("text", { x: W - R, y: H - 6, "text-anchor": "end" }, `${t[t.length - 1]} s`));
  picked.forEach((r, k) => {
    const d = r.p95_over_time.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v ?? 0).toFixed(1)}`).join("");
    chart.append(svg("path", { d, stroke: LINE_COLOURS[k], "stroke-dasharray": ["", "6 4", "2 3"][k] }));
  });
  const legend = el("div", { class: "legend" }, ...comparison.results.map((r) => {
    const box = el("input", { type: "checkbox" });
    box.checked = shown.has(r.balancer);
    box.addEventListener("change", () => {
      if (box.checked) shown.add(r.balancer); else shown.delete(r.balancer);
      if ([...shown].filter((k) => comparison.results.some((x) => x.balancer === k)).length > 3) {
        shown.delete([...shown].find((k) => k !== r.balancer));
      }
      drawLines();
    });
    const index = picked.findIndex((p) => p.balancer === r.balancer);
    const swatch = el("i");
    swatch.style.background = index >= 0 ? LINE_COLOURS[index] : "transparent";
    return el("label", {}, box, swatch, labelOf(r.balancer));
  }));
  $("#lines").hidden = false;
  $("#lines").replaceChildren(el("p", { class: "hint", text: "95th-percentile latency over the run, in milliseconds. Tick up to three strategies." }), legend, chart);
}

async function compare() {
  busy(true, "RUNNING ALL EIGHT");
  try {
    comparison = await rpc({ cmd: "compare", scenario, seed: Number($("#seed").value) || 0, load: Number($("#load").value) });
    drawBars();
    drawLines();
  } catch (error) {
    $("#bars").replaceChildren(el("p", { class: "hint", text: error.message }));
  }
  busy(false);
}

// ---------- bench results ----------

async function bench() {
  try {
    const response = await fetch("eval/benchmark.json");
    if (!response.ok) return;
    const data = await response.json();
    const keys = ["round-robin", "least-connections", "power-of-two", "peak-ewma", "learned", "oracle"];
    const names = Object.fromEntries((catalogue?.scenarios ?? []).map((s) => [s.key, s.title]));
    const head = el("tr", {}, el("th", { text: "Scenario" }), ...keys.map((k) => el("th", { class: "num", text: labelOf(k).replace(/ \(.*\)/, "") })));
    const body = [...new Set(data.rows.map((r) => r.scenario))].map((key) => {
      const row = data.rows.filter((r) => r.scenario === key);
      const real = row.filter((r) => r.balancer !== "oracle");
      const best = Math.min(...real.map((r) => r.p95));
      return el("tr", {}, el("td", { text: names[key] ?? key }), ...keys.map((k) => {
        const r = row.find((x) => x.balancer === k);
        return el("td", { class: `num${r.p95 === best ? " win" : ""}`, text: `${ms(r.p95)} ±${ms(r.p95_ci)}`,
          title: `p99 ${ms(r.p99)} ms, mean ${ms(r.mean)} ms, dropped ${(r.drop_rate * 100).toFixed(2)}%` });
      }));
    });
    $("#bench").replaceChildren(
      el("p", { class: "hint", text: `95th-percentile latency in ms, mean over ${data.seeds} seeds with a 95% confidence interval. Each seed gives every strategy identical traffic. Bold: best strategy that does not cheat.` }),
      el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, head), el("tbody", {}, ...body))));
  } catch { /* optional */ }
}

// ---------- tooltip ----------

function tooltip(event, text) {
  const tip = $("#tooltip");
  tip.textContent = text;
  tip.hidden = false;
  tip.style.left = `${Math.min(event.clientX + 14, innerWidth - tip.offsetWidth - 8)}px`;
  tip.style.top = `${event.clientY + 14}px`;
}
function hideTooltip() { $("#tooltip").hidden = true; }

// ---------- wiring ----------

$("#play").addEventListener("click", play);
$("#restart").addEventListener("click", () => { frame = 0; paint(0); });
$("#compare").addEventListener("click", compare);
$("#reroll").addEventListener("click", () => { $("#seed").value = Math.floor(Math.random() * 10000); comparison = null; resetShootout(); changed(false); });
$("#load").addEventListener("input", () => { $("#load-out").textContent = pct(Number($("#load").value)); });
$("#load").addEventListener("change", () => { comparison = null; resetShootout(); changed(false); });
$("#seed").addEventListener("change", () => { comparison = null; resetShootout(); changed(false); });

async function boot() {
  busy(true, "WARMING UP");
  catalogue = await rpc({ cmd: "catalogue" });
  $("#load").value = scene().load;
  buildScenes();
  buildStrips();
  bench();
  await changed(false);
}
