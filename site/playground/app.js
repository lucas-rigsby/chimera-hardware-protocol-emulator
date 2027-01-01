// Chimera playground: runs sw/asm + sw/iss (via runner.py) in Pyodide.
"use strict";

const $ = (id) => document.getElementById(id);
const NS_PER_CLK = 20;
let py = null, runner = null, examples = [], result = null;
// The engine whose program, registers and timing are on the page. `multi` holds the
// setup and source of every engine when the example runs several.
let engine = 0, multi = null, ran = null;
let live = null;                                         // the run in progress: {stop}
let view = { t0: 0, t1: 1, cursor: 0, marker: null, rows: [], total: 1 };

// ------------------------------------------------------------------ boot
async function boot() {
  examples = await (await fetch("examples.json")).json();
  const sel = $("example");
  examples.forEach((ex, i) => sel.add(new Option(ex.title, i)));
  sel.onchange = async () => { await stopLive(); if (sel.value !== "") { loadCfg(examples[sel.value].cfg); run(); } };
  const shared = readHash();
  if (shared) {
    sel.add(new Option("Shared program", ""), 0); sel.value = "";
    loadCfg(shared);
  } else loadCfg(examples[0].cfg);
  wireEditor();
  wireWave();
  $("run").onclick = run;
  $("share").onclick = share;
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); run(); }
  });
  try {
    py = await loadPyodide();
    const manifest = await (await fetch("py/manifest.json")).json();
    for (const f of manifest) {
      const text = await (await fetch("py/" + f)).text();
      const dir = "/py/" + f.split("/").slice(0, -1).join("/");
      py.FS.mkdirTree(dir);
      py.FS.writeFile("/py/" + f, text);
    }
    py.runPython("import sys; sys.path.insert(0, '/py'); import runner");
    runner = py.pyimport("runner");
    $("share").disabled = false;
    run();
  } catch (err) {
    $("run").textContent = "Run";
    showError("The simulator could not load. Check your connection and reload the page.\n" + err);
  }
}

function showError(msg) { const e = $("error"); e.hidden = !msg; e.textContent = msg || ""; }

// ------------------------------------------------------------------ editor
function loadCfg(cfg) {
  const rest = { ...cfg };
  multi = cfg.engines ? cfg.engines.map((e) => e.source) : null;
  engine = 0; result = null; ran = null;
  ["screenBox", "receivedBox", "rxBox", "timingBox"].forEach((b) => { $(b).hidden = true; });
  $("state").innerHTML = "";
  setView([], 10);
  if (multi) {
    $("source").value = multi[0];
    rest.engines = cfg.engines.map(({ source, ...e }) => e);
  } else if (cfg.scenario === "record_replay") {
    $("source").value = "; cycle  level of GPIO0-" + (cfg.n_pins - 1) + " (edges at least 16 clks apart)\n" +
      cfg.edges.map(([t, v]) => `${String(t).padEnd(7)} ${v}`).join("\n") + "\n";
    delete rest.edges;
  } else {
    $("source").value = cfg.source || "";
    delete rest.source;
  }
  $("cfg").value = JSON.stringify(rest, null, 2);
  programTabs(cfg.engines);
  $("source").scrollTop = $("source").scrollLeft = 0;
  paint();
}

// One Program tab, or one per engine.
function programTabs(engines) {
  $("tabs").querySelectorAll(".prog").forEach((b) => b.remove());
  (engines || [{ title: "Program" }]).forEach((e, i) => {
    const b = document.createElement("button");
    b.className = "prog"; b.role = "tab"; b.textContent = e.title || `Engine ${i}`;
    b.setAttribute("aria-controls", "program");
    b.onclick = () => { selectEngine(i); showTab(i); };
    $("tabs").insertBefore(b, $("tabSetup"));
  });
  showTab(0);
}

function showTab(i) {                                    // -1: the setup
  $("program").hidden = i < 0; $("cfg").hidden = i >= 0;
  [...$("tabs").children].forEach((b, k, all) =>
    b.setAttribute("aria-selected", i < 0 ? k === all.length - 1 : k === i));
  if (i >= 0) syncScroll();
}

function selectEngine(i) {
  if (!multi || i === engine) return;
  multi[engine] = $("source").value;
  engine = i;
  $("source").value = multi[i];
  $("source").scrollTop = $("source").scrollLeft = 0;
  result = ran ? { ...ran, ...ran.engines[i] } : null;
  paint();
  if (!result) return;
  renderRx(result.rx); renderTiming(result.timing); updateCursor();
}

function wireEditor() {
  const src = $("source");
  src.addEventListener("input", () => { if (result) result.lines = null;
    if (ran) ran.engines[engine].lines = null; paint(); });
  src.addEventListener("scroll", syncScroll);
  src.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !e.shiftKey) { e.preventDefault(); document.execCommand("insertText", false, "    "); }
  });
  $("tabSetup").onclick = () => showTab(-1);
}

function syncScroll() {
  const src = $("source");
  $("gutter").scrollTop = $("paint").scrollTop = src.scrollTop;
  $("paint").scrollLeft = src.scrollLeft;
}

// The textarea's own text is transparent; #paint shows it colored underneath.
// The gutter holds each instruction's address and machine word after a run.
function paint(here = -1) {
  const lines = $("source").value.split("\n");
  const word = new Map();
  (result?.lines || []).forEach((ln, w) => word.set(ln, w));
  $("paint").innerHTML = lines.map((t, i) => {
    const k = t.indexOf(";"), code = k < 0 ? t : t.slice(0, k), note = k < 0 ? "" : t.slice(k);
    const c = escapeHtml(code).replace(/^(\s*)([\w]+:)/, "$1<u>$2</u>").replace(/^(\s*)(\.\w+)/, "$1<s>$2</s>");
    return `<span class="line${i === here ? " here" : ""}">${c}<i>${escapeHtml(note)}</i></span>`;
  }).join("") + "\n\n";
  $("gutter").innerHTML = lines.map((_, i) => {
    const w = word.get(i + 1);
    const t = w === undefined ? "" : `${String(result.origin + w).padStart(3)}<span class="word">  ${(result.words[w] >>> 0).toString(16).padStart(8, "0")}</span>`;
    return `<b${i === here ? ' class="here"' : ""}>${t || " "}</b>`;
  }).join("") + "\n\n";
  syncScroll();
}

function currentCfg() {
  let rest;
  try { rest = JSON.parse($("cfg").value || "{}"); }
  catch (e) { throw new Error("Setup: " + e.message); }
  if (rest.scenario === "record_replay") {
    const edges = $("source").value.split("\n")
      .map((l) => l.replace(/;.*/, "").trim()).filter(Boolean)
      .map((l) => l.split(/\s+/).map(Number));
    return { ...rest, edges };
  }
  if (multi) {
    multi[engine] = $("source").value;
    if (rest.engines?.length !== multi.length) throw new Error(`Setup: "engines" needs ${multi.length} entries`);
    return { ...rest, engines: rest.engines.map((e, i) => ({ ...e, source: multi[i] })) };
  }
  return { ...rest, source: $("source").value };
}

// ------------------------------------------------------------------ run
async function run() {
  if (!runner) return;
  if (live) { stopLive(); return; }
  let cfg;
  try { cfg = currentCfg(); } catch (e) { showError(e.message); return; }
  showError("");
  $("run").disabled = true; $("run").textContent = "Running…";
  await new Promise((r) => setTimeout(r, 20));        // let the status paint
  if (cfg.engines) { await runLive(cfg); return; }
  try {
    result = JSON.parse(runner.run_json(JSON.stringify(cfg)));
  } catch (err) {
    result = { ok: false, error: String(err) };
  }
  $("run").disabled = false; $("run").textContent = "Run";
  if (result.error) showError(result.error);
  if (result.scenario === "record_replay") renderScenario(result);
  else if (result.trace) renderRun(result, cfg);
}

// Several engines: run in small steps, so that the page stays alive and a picture
// appears while it is scanned out. The Run button stops it.
function runLive(cfg) {
  live = { stop: false };
  live.ended = (async () => {
    ran = null;
    try {
      const go = JSON.parse(runner.start_json(JSON.stringify(cfg)));
      if (go.error) {
        showError(go.error);
        if (go.engine !== null) { selectEngine(go.engine); showTab(go.engine); }
        return;
      }
      $("run").disabled = false; $("run").textContent = "Stop";
      let lines = 0;
      for (let done = false; !done && !live.stop;) {
        const s = JSON.parse(runner.step_json(3200, lines));
        done = s.done;
        if (s.picture) lines = drawPicture(s.picture, lines);
        $("screenBox").hidden = !s.picture;
        $("measure").textContent = `${fmtTime(s.at)} of ${fmtTime(go.total)}`;
        await new Promise((r) => setTimeout(r, 0));
      }
      ran = JSON.parse(runner.result_json());
      if (ran.error) showError(ran.error);
      renderEngines(ran, cfg);
    } catch (err) { showError(String(err)); }
  })();
  const me = live;
  return live.ended.finally(() => {
    if (live === me) live = null;
    $("run").disabled = false; $("run").textContent = "Run";
  });
}

async function stopLive() {
  if (!live) return;
  live.stop = true;
  const l = live;
  await l.ended;
  if (live === l) live = null;
}

// Each line is 640 pixels as hex digits, drawn as a monitor shows it.
function drawPicture(rows, from) {
  const g = $("screen").getContext("2d");
  if (!from) { g.fillStyle = "#000"; g.fillRect(0, 0, 640, 480); }
  rows.forEach((hex, k) => {
    const line = g.createImageData(640, 1);
    for (let x = 0; x < 640; x++) {
      const lit = (parseInt(hex[x >> 2], 16) >> (3 - (x & 3))) & 1;
      line.data.fill(lit ? 255 : 0, 4 * x, 4 * x + 3); line.data[4 * x + 3] = 255;
    }
    g.putImageData(line, 0, (from + k) % 480);
  });
  return from + rows.length;
}

// ------------------------------------------------------------------ rendering: normal run
function bitRow(name, pin, arr, gpio, color) {
  const tr = [[0, (arr[0] >> gpio) & 1]];
  for (let c = 1; c < arr.length; c++) {
    const b = (arr[c] >> gpio) & 1;
    if (b !== tr[tr.length - 1][1]) tr.push([c, b]);
  }
  return { name: name || pin, pin: name && pin, kind: "bit", tr, color };
}

function renderRun(r, cfg) {
  const tr = r.trace;
  const n = r.cycles;
  const driven = new Set(cfg.own || []);
  const stimPins = new Set((cfg.stimulus || []).map((s) => s.gpio));
  const show = new Set(cfg.show || []);
  for (let g = 0; g < 19; g++) {                       // add any output that toggled
    if (tr.out.some((v) => ((v >> g) & 1) !== ((tr.out[0] >> g) & 1))) show.add(g);
  }
  stimPins.forEach((g) => show.add(g));
  const rows = [];
  [...show].sort((a, b) => a - b).forEach((g) => {
    const useIn = stimPins.has(g) && !driven.has(g);
    rows.push(bitRow(cfg.names?.[g] || "", `GPIO${g}`, useIn ? tr.inp : tr.out, g,
                     useIn ? "--in" : "--ink"));
  });
  const pcTr = [[0, tr.pc[0]]];
  for (let c = 1; c < n; c++) if (tr.pc[c] !== pcTr[pcTr.length - 1][1]) pcTr.push([c, tr.pc[c]]);
  rows.push({ name: "pc", kind: "bus", tr: pcTr });
  const phTr = [[0, tr.phase[0]]];
  for (let c = 1; c < n; c++) if (tr.phase[c] !== phTr[phTr.length - 1][1]) phTr.push([c, tr.phase[c]]);
  rows.push({ name: "engine", kind: "phase", tr: phTr });
  setView(rows, n);
  $("receivedBox").hidden = true;
  renderRx(r.rx);
  renderTiming(r.timing);
  updateCursor();
}

function changes(pins, g) {
  const tr = [];
  pins.forEach(([c, v]) => {
    const b = (v >> g) & 1;
    if (!tr.length || b !== tr[tr.length - 1][1]) tr.push([c, b]);
  });
  return tr;
}

// Every engine's pins, and what the device on each set of wires received.
function renderEngines(r, cfg) {
  const rows = [];
  cfg.engines.forEach((e, i) => (e.own || []).forEach((g) =>
    rows.push({ name: e.names?.[g] || `GPIO${g}`, pin: e.names?.[g] && `GPIO${g}`, kind: "bit",
                tr: changes(r.pins, g), engine: i })));
  result = { ...r, ...r.engines[engine] };
  setView(rows, r.cycles);
  const seen = result.trace.pc.length;
  if (seen && seen < r.cycles) {                         // a long run: open on the recorded part
    view.t0 = view.cursor = r.first; view.t1 = r.first + seen;
  }
  renderRx(result.rx); renderTiming(result.timing);
  $("receivedBox").hidden = !r.received.length;
  $("received").innerHTML = table(r.received.map((d) => {
    const got = d.colors
      ? d.colors.map((c) => `<span class="led" style="background:${c}" title="${c}"></span>`).join("")
      : escapeHtml(d.text || "");
    const bad = d.errors.length ? `<span class="bad">${escapeHtml(d.errors[0])}</span>` : "";
    return [escapeHtml(d.title), (got || (bad ? "" : "nothing")) + (got && bad ? "<br>" : "") + bad];
  }));
  updateCursor();
}

function renderScenario(r) {
  const lastT = Math.max(...r.out_edges.map((e) => e[0]), ...r.in_edges.map((e) => e[0]), 1);
  const row = (edges, i, name, color) => {
    const tr = [[0, 0]];
    edges.forEach(([t, v]) => { const b = (v >> i) & 1; if (b !== tr[tr.length - 1][1]) tr.push([t, b]); });
    return { name, kind: "bit", tr, color };
  };
  const pins = [...Array(r.n_pins).keys()];
  setView([...pins.map((i) => row(r.in_edges, i, `GPIO${i} rec`, "--in")),
           ...pins.map((i) => row(r.out_edges, i, `GPIO${2 + i} play`, "--ink"))], lastT + 200);
  $("stateTitle").textContent = "Replay";
  $("state").innerHTML = table([
    ["Edges", `${r.out_edges.length} of ${r.in_edges.length}`],
    ["Offset", fmtTime(r.offset)],
    ["Largest error", r.same ? fmtTime(r.max_error) : '<span class="bad">edges differ</span>'],
  ]);
  $("rxBox").hidden = $("timingBox").hidden = $("receivedBox").hidden = true;
  updateCursor();
}

const table = (rows) => rows.map(([k, v]) => `<tr><th scope="row">${k}</th><td>${v}</td></tr>`).join("");

function renderRx(words) {
  $("rxBox").hidden = !words?.length;
  $("rx").innerHTML = (words || []).map((w) => {
    const ch = w > 32 && w < 127 ? ` <span>${escapeHtml(String.fromCharCode(w))}</span>` : "";
    return `<li>${(w >>> 0).toString(16).padStart(2, "0")}${ch}</li>`;
  }).join("");
}

function renderTiming(t) {
  $("timingBox").hidden = !t?.length;
  $("timing").innerHTML = table((t || []).map((a) => {
    const span = (lo, hi) => lo === hi ? `${lo}` : `${lo}–${hi ?? "∞"}`;
    const what = a.frm === a.to ? `one pass of ${a.frm}` : `${a.frm} to ${a.to}`;
    if (a.error) return [escapeHtml(what), `<span class="bad">${escapeHtml(a.error)}</span>`];
    const can = `${span(a.lo, a.hi)} clks`;
    const seen = !a.count || span(a.seen_min, a.seen_max) === span(a.lo, a.hi) ? "" : `, ${span(a.seen_min, a.seen_max)} in this run`;
    return [escapeHtml(what), a.ok ? can + seen : `<span class="bad">${can}, limit ${span(a.min, a.max)}</span>${seen}`];
  }));
}

// ------------------------------------------------------------------ waveform canvas
const LABEL_W = 104, ROW_H = 30, AXIS_H = 20;

function setView(rows, total) {
  view.rows = rows; view.total = Math.max(total, 10);
  view.t0 = 0; view.t1 = view.total; view.cursor = 0; view.marker = null;
  const cv = $("wave");
  cv.style.height = (AXIS_H + rows.length * ROW_H + 6) + "px";
  draw();
}

function css(v) { return getComputedStyle(document.documentElement).getPropertyValue(v.replace(/var\((.*)\)/, "$1")).trim(); }

function draw() {
  const cv = $("wave"), dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight;
  cv.width = W * dpr; cv.height = H * dpr;
  const g = cv.getContext("2d"); g.scale(dpr, dpr);
  g.clearRect(0, 0, W, H);
  const plotW = W - LABEL_W;
  const x = (t) => LABEL_W + ((t - view.t0) / (view.t1 - view.t0)) * plotW;
  g.font = "11px ui-monospace, Menlo, monospace";
  g.textBaseline = "middle";
  g.strokeStyle = css("--grid"); g.lineWidth = 1;
  const step = niceStep((view.t1 - view.t0) / Math.max(3, plotW / 130));
  for (let t = Math.ceil(view.t0 / step) * step; t <= view.t1; t += step) {
    const px = Math.round(x(t)) + 0.5;
    g.beginPath(); g.moveTo(px, 0); g.lineTo(px, H); g.stroke();
    g.fillStyle = css("--dim"); g.fillText(fmtTime(t), px + 4, AXIS_H / 2);
  }
  const PH = ["", "waiting", "delay"];
  view.rows.forEach((row, i) => {
    const top = AXIS_H + i * ROW_H, hi = top + 6, lo = top + ROW_H - 7, mid = (hi + lo) / 2;
    const tr = row.tr, ink = css(row.color || "--ink");
    if (row.engine !== undefined && i && row.engine !== view.rows[i - 1].engine) {
      g.fillStyle = css("--rule"); g.fillRect(0, top, W, 1);
    }
    if (row.engine !== undefined && row.engine === engine) { g.fillStyle = css("--ink"); g.fillRect(0, top + 1, 4, ROW_H - 1); }
    g.fillStyle = ink; g.fillText(row.name, 16, mid);
    if (row.pin) { g.fillStyle = css("--dim"); g.fillText(row.pin, 56, mid); g.fillStyle = ink; }
    g.save(); g.beginPath(); g.rect(LABEL_W, 0, plotW, H); g.clip();
    if (row.kind === "bit") {                            // one continuous trace, highs lightly filled
      g.beginPath();
      let on = false;
      tr.forEach(([a, v], k) => {
        const b = k + 1 < tr.length ? tr[k + 1][0] : view.total;
        if (b < view.t0 || a > view.t1) return;
        const xa = Math.max(x(a), LABEL_W - 2), xb = Math.min(x(b), W + 2), y = v ? hi : lo;
        if (v) { g.globalAlpha = 0.08; g.fillRect(xa, hi, xb - xa, lo - hi); g.globalAlpha = 1; }
        if (on) g.lineTo(xa, y); else g.moveTo(xa, y);
        g.lineTo(xb, y); on = true;
      });
      g.strokeStyle = ink; g.lineWidth = 1.5; g.stroke();
    } else tr.forEach(([a, v], k) => {
      const b = k + 1 < tr.length ? tr[k + 1][0] : view.total;
      if (b < view.t0 || a > view.t1) return;
      const xa = Math.max(x(a), LABEL_W), xb = Math.min(x(b), W), w = xb - xa;
      const label = row.kind === "phase" ? PH[v] : String(v);
      if (row.kind === "phase") {
        if (v) { g.fillStyle = css(v === 1 ? "--stall" : "--delay"); g.fillRect(xa, hi, Math.max(w, 0.5), lo - hi); }
        else { g.fillStyle = ink; g.fillRect(xa, mid - 1, Math.max(w, 0.5), 2); }
      } else {
        g.fillStyle = css("--rule"); g.fillRect(xa, hi, 1, lo - hi);
      }
      if (label && w > g.measureText(label).width + 8) { g.fillStyle = ink; g.fillText(label, xa + 5, mid + 0.5); }
    });
    g.restore();
  });
  const line = (t, dash) => {
    if (t === null || t < view.t0 || t > view.t1) return;
    g.strokeStyle = css("--mark"); g.lineWidth = 1.5; g.setLineDash(dash);
    g.beginPath(); g.moveTo(x(t), AXIS_H); g.lineTo(x(t), H); g.stroke(); g.setLineDash([]);
  };
  line(view.marker, [4, 3]); line(view.cursor, []);
}

function zoom(f, t = view.cursor >= view.t0 && view.cursor <= view.t1 ? view.cursor : (view.t0 + view.t1) / 2) {
  let a = t - (t - view.t0) * f, b = t + (view.t1 - t) * f;
  if (b - a < 8) return;
  view.t0 = Math.max(0, a); view.t1 = Math.min(view.total, b); draw();
}

function niceStep(raw) {
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1))));
  for (const m of [1, 2, 5, 10]) if (raw <= m * p) return m * p;
  return 10 * p;
}

function tAt(ev) {
  const cv = $("wave"), r = cv.getBoundingClientRect();
  const px = ev.clientX - r.left;
  return view.t0 + ((px - LABEL_W) / (cv.clientWidth - LABEL_W)) * (view.t1 - view.t0);
}

function snap(t, ev) {
  const cv = $("wave"), pxPerClk = (cv.clientWidth - LABEL_W) / (view.t1 - view.t0);
  let best = Math.round(t), bestD = 6 / pxPerClk;
  view.rows.forEach((row) => row.kind !== "phase" && row.tr.forEach(([c]) => {
    const d = Math.abs(c - t); if (c > 0 && d < bestD) { bestD = d; best = c; }
  }));
  return Math.max(0, Math.min(view.total - 1, best));
}

function wireWave() {
  const cv = $("wave");
  let drag = null;
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    zoom(e.deltaY > 0 ? 1.15 : 1 / 1.15, tAt(e));
  }, { passive: false });
  cv.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, t0: view.t0, t1: view.t1, moved: false }; cv.setPointerCapture(e.pointerId); });
  cv.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x;
    if (Math.abs(dx) > 3) drag.moved = true;
    if (!drag.moved) return;
    const dt = (dx / (cv.clientWidth - LABEL_W)) * (drag.t1 - drag.t0);
    let a = drag.t0 - dt, b = drag.t1 - dt;
    if (a < 0) { b -= a; a = 0; }
    if (b > view.total) { a -= b - view.total; b = view.total; }
    view.t0 = Math.max(0, a); view.t1 = b; draw();
  });
  cv.addEventListener("pointerup", (e) => {
    if (drag && !drag.moved) {
      const row = view.rows[Math.floor((e.offsetY - AXIS_H) / ROW_H)];
      if (row?.engine !== undefined) { selectEngine(row.engine); if ($("cfg").hidden) showTab(row.engine); }
      const t = snap(tAt(e), e);
      if (e.shiftKey) view.marker = t; else view.cursor = t;
      updateCursor();
    }
    drag = null;
  });
  cv.addEventListener("keydown", (e) => {
    const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!d) return;
    e.preventDefault();
    view.cursor = Math.max(0, Math.min(view.total - 1, view.cursor + d));
    updateCursor();
  });
  $("zoomIn").onclick = () => zoom(0.5);
  $("zoomOut").onclick = () => zoom(2);
  $("fit").onclick = () => { view.t0 = 0; view.t1 = view.total; draw(); };
  window.addEventListener("resize", draw);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", draw);
}

function updateCursor() {
  draw();
  const c = view.cursor, d = Math.abs(view.marker - c);
  $("measure").textContent = view.marker === null ? `${fmtTime(c)}   clk ${c}` : `Δ ${fmtTime(d)}   ${d} clks`;
  if (!result?.trace) return;
  const tr = result.trace, i = Math.min(c, result.cycles - 1) - (result.first || 0);
  if (tr.pc[i] === undefined) {
    $("stateTitle").textContent = "Registers";
    $("state").innerHTML = table([["Recorded", tr.pc.length ? `${fmtTime(result.first)} to ${fmtTime(result.first + tr.pc.length)}` : "not reached"]]);
    paint();
    return;
  }
  const hex = (v) => (v >>> 0).toString(16).padStart(8, "0");
  const left = tr.dl[i] | 0, pc = tr.pc[i];
  $("stateTitle").textContent = "Registers";
  $("state").innerHTML = table([
    ["PC", pc], ["X", hex(tr.x[i])], ["Y", hex(tr.y[i])],
    ["ISR", `${hex(tr.isr[i])} / ${tr.isr_count[i]}`],
    ["OSR", `${hex(tr.osr[i])} / ${tr.osr_count[i]}`],
    ["Deadline", left > 0 ? `in ${left} clks` : "passed"],
    ["TX, RX level", `${tr.txl[i]}, ${tr.rxl[i]}`],
  ]);
  if (!result.lines) return;                             // the source was edited since the run
  const here = result.lines[pc - result.origin] - 1, src = $("source");
  paint(here);
  if (here >= 0 && document.activeElement !== src) {
    const y = here * 20;
    if (y < src.scrollTop || y > src.scrollTop + src.clientHeight - 40) src.scrollTop = y - src.clientHeight / 2;
  }
}

// ------------------------------------------------------------------ share
function share() {
  let cfg;
  try { cfg = currentCfg(); } catch (e) { showError(e.message); return; }
  const bytes = new TextEncoder().encode(JSON.stringify(cfg));
  let bin = ""; bytes.forEach((b) => (bin += String.fromCharCode(b)));
  const b64 = btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const url = location.href.split("#")[0] + "#p=" + b64;
  history.replaceState(null, "", url);
  navigator.clipboard?.writeText(url);
  $("share").textContent = "Copied";
  setTimeout(() => { $("share").textContent = "Copy link"; }, 1500);
}

function readHash() {
  const m = location.hash.match(/^#p=(.+)$/);
  if (!m) return null;
  try {
    const bin = atob(m[1].replace(/-/g, "+").replace(/_/g, "/"));
    return JSON.parse(new TextDecoder().decode(Uint8Array.from(bin, (c) => c.charCodeAt(0))));
  } catch { return null; }
}

// ------------------------------------------------------------------ util
function fmtTime(clks) {
  const ns = clks * NS_PER_CLK;
  if (ns >= 1e6) return (ns / 1e6).toFixed(3).replace(/\.?0+$/, "") + " ms";
  if (ns >= 1e3) return (ns / 1e3).toFixed(2).replace(/\.?0+$/, "") + " µs";
  return ns + " ns";
}
function escapeHtml(s) { return s.replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])); }

boot();
