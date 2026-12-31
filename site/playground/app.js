// Protocol Emulator Playground: runs sw/asm + sw/iss (via runner.py) in Pyodide.
"use strict";

const $ = (id) => document.getElementById(id);
const NS_PER_CLK = 20;
let py = null, runner = null, examples = [], result = null, lastCfg = null;
let view = { t0: 0, t1: 1, cursor: 0, marker: null, rows: [], total: 1 };

// ------------------------------------------------------------------ boot
async function boot() {
  examples = await (await fetch("examples.json")).json();
  const sel = $("example");
  examples.forEach((ex, i) => sel.add(new Option(ex.title, i)));
  sel.onchange = () => loadExample(examples[sel.value]);
  const shared = readHash();
  if (shared) loadCfg(shared, "Shared program"); else loadExample(examples[0]);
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
    setStatus("Ready", "ready");
    $("run").disabled = false; $("share").disabled = false;
    run();
  } catch (err) {
    setStatus("Python failed to load", "busy");
    showError("Could not start Pyodide: " + err);
  }
}

function setStatus(text, cls) { const s = $("status"); s.textContent = text; s.className = "pill " + cls; }
function showError(msg) { const e = $("error"); e.hidden = !msg; e.textContent = msg || ""; }

// ------------------------------------------------------------------ examples / editor
function loadExample(ex) {
  $("blurb").textContent = ex.blurb;
  loadCfg(ex.cfg);
}

function loadCfg(cfg, blurb) {
  if (blurb) $("blurb").textContent = blurb;
  const rest = { ...cfg };
  if (cfg.scenario === "record_replay") {
    $("source").value = "; Record and replay (R37): one change per line, \"cycle value\".\n" +
      "; Values are the GPIO0-" + (cfg.n_pins - 1) + " levels after the change.\n" +
      "; Changes must be at least 16 clks apart. Firmware: sw/programs/record.asm, replay.asm\n" +
      cfg.edges.map(([t, v]) => `${t} ${v}`).join("\n") + "\n";
    delete rest.edges;
  } else {
    $("source").value = cfg.source || "";
    delete rest.source;
  }
  $("cfg").value = JSON.stringify(rest, null, 2);
  syncGutter();
}

function wireEditor() {
  const src = $("source");
  src.addEventListener("input", syncGutter);
  src.addEventListener("scroll", () => { $("gutter").scrollTop = src.scrollTop; });
  src.addEventListener("keydown", (e) => {
    if (e.key === "Tab") { e.preventDefault(); document.execCommand("insertText", false, "    "); }
  });
}
function syncGutter() {
  const n = $("source").value.split("\n").length;
  $("gutter").textContent = Array.from({ length: n }, (_, i) => i + 1).join("\n");
}

function currentCfg() {
  let rest;
  try { rest = JSON.parse($("cfg").value || "{}"); }
  catch (e) { throw new Error("Settings JSON: " + e.message); }
  if (rest.scenario === "record_replay") {
    const edges = $("source").value.split("\n")
      .map((l) => l.replace(/;.*/, "").trim()).filter(Boolean)
      .map((l) => l.split(/\s+/).map(Number));
    return { ...rest, edges };
  }
  return { ...rest, source: $("source").value };
}

// ------------------------------------------------------------------ run
async function run() {
  if (!runner) return;
  let cfg;
  try { cfg = currentCfg(); } catch (e) { showError(e.message); return; }
  showError("");
  setStatus("Running…", "busy");
  $("run").disabled = true;
  await new Promise((r) => setTimeout(r, 20));        // let the status paint
  const t = performance.now();
  try {
    result = JSON.parse(runner.run_json(JSON.stringify(cfg)));
  } catch (err) {
    result = { ok: false, error: String(err) };
  }
  const ms = performance.now() - t;
  $("run").disabled = false;
  setStatus("Ready", "ready");
  lastCfg = cfg;
  if (result.error) showError(result.error);
  if (result.scenario === "record_replay") renderScenario(result, ms);
  else if (result.trace) renderRun(result, cfg, ms);
}

// ------------------------------------------------------------------ rendering: normal run
function bitRow(name, arr, gpio, color) {
  const tr = [[0, (arr[0] >> gpio) & 1]];
  for (let c = 1; c < arr.length; c++) {
    const b = (arr[c] >> gpio) & 1;
    if (b !== tr[tr.length - 1][1]) tr.push([c, b]);
  }
  return { name, kind: "bit", tr, color };
}

function renderRun(r, cfg, ms) {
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
    rows.push(bitRow(`GPIO${g}${useIn ? " in" : ""}`, useIn ? tr.inp : tr.out, g,
                     useIn ? "var(--sig2)" : "var(--sig)"));
  });
  const pcTr = [[0, tr.pc[0]]];
  for (let c = 1; c < n; c++) if (tr.pc[c] !== pcTr[pcTr.length - 1][1]) pcTr.push([c, tr.pc[c]]);
  rows.push({ name: "pc", kind: "bus", tr: pcTr });
  const phTr = [[0, tr.phase[0]]];
  for (let c = 1; c < n; c++) if (tr.phase[c] !== phTr[phTr.length - 1][1]) phTr.push([c, tr.phase[c]]);
  rows.push({ name: "issue", kind: "phase", tr: phTr });
  setView(rows, n);
  $("runInfo").textContent = `${n.toLocaleString()} clks (${fmtTime(n)}) simulated in ${ms.toFixed(0)} ms`;
  renderListing();
  renderRx(r.rx);
  renderTiming(r.timing);
  updateCursor();
}

function renderScenario(r, ms) {
  const rows = [];
  const lastT = Math.max(...r.out_edges.map((e) => e[0]), ...r.in_edges.map((e) => e[0]), 1);
  for (let i = 0; i < r.n_pins; i++) {
    const mk = (edges, name, color) => {
      const tr = [[0, 0]];
      edges.forEach(([t, v]) => { const b = (v >> i) & 1; if (b !== tr[tr.length - 1][1]) tr.push([t, b]); });
      return { name, kind: "bit", tr, color };
    };
    rows.push(mk(r.in_edges, `rec GPIO${i}`, "var(--sig2)"));
  }
  for (let i = 0; i < r.n_pins; i++) {
    const tr = [[0, 0]];
    r.out_edges.forEach(([t, v]) => { const b = (v >> i) & 1; if (b !== tr[tr.length - 1][1]) tr.push([t, b]); });
    rows.push({ name: `replay GPIO${2 + i}`, kind: "bit", tr, color: "var(--sig)" });
  }
  setView(rows, lastT + 200);
  $("runInfo").textContent = `simulated in ${ms.toFixed(0)} ms`;
  const verdict = r.same ? `<span class="ok">same edges, max error ${r.max_error} clk</span>`
                         : `<span class="bad">edge sequence differs</span>`;
  $("state").innerHTML = `<tr><th>Recorded changes</th><td>${r.in_edges.length}</td></tr>
    <tr><th>Replayed changes</th><td>${r.out_edges.length}</td></tr>
    <tr><th>Constant offset</th><td>${r.offset} clks (${fmtTime(r.offset)})</td></tr>
    <tr><th>Result</th><td>${verdict}</td></tr>`;
  $("cursorInfo").textContent = "";
  $("listing").innerHTML = '<div class="muted">record.asm on engine 0, replay.asm on engine 1 ' +
    "(see sw/programs/). Each change is stored as a 32-bit delta plus 19 pin bits in data memory.</div>";
  $("rx").innerHTML = '<div class="muted">Data memory holds the recording; nothing goes to the FIFOs.</div>';
  $("timing").innerHTML = "";
}

function renderListing() {
  const lines = $("source").value.split("\n");
  const byLine = new Map();
  result.lines.forEach((ln, i) => byLine.set(ln, i));
  $("listing").innerHTML = lines.map((text, i) => {
    const w = byLine.get(i + 1);
    const addr = w === undefined ? "        " :
      `${String(result.origin + w).padStart(3, " ")} ${(result.words[w] >>> 0).toString(16).padStart(8, "0")}`;
    return `<div data-line="${i + 1}"><span class="addr">${addr}</span>  ${escapeHtml(text)}</div>`;
  }).join("");
}

function renderRx(words) {
  if (!words || !words.length) { $("rx").innerHTML = '<div class="muted">empty</div>'; return; }
  $("rx").innerHTML = '<table class="kv"><tr><th>#</th><th>hex</th><th>dec</th><th>char</th></tr>' +
    words.map((w, i) => {
      const ch = w >= 32 && w < 127 ? escapeHtml(String.fromCharCode(w)) : "";
      return `<tr><td>${i}</td><td>0x${(w >>> 0).toString(16)}</td><td>${w >>> 0}</td><td>${ch}</td></tr>`;
    }).join("") + "</table>";
}

function renderTiming(t) {
  if (!t || !t.length) { $("timing").innerHTML = '<tr><td class="muted">No <code>.timing</code> annotations in this program.</td></tr>'; return; }
  $("timing").innerHTML = "<tr><th>from → to</th><th>allowed</th><th>seen</th><th></th></tr>" + t.map((a) => {
    const seen = a.count ? `${a.seen_min}–${a.seen_max} (${a.count}×)` : "never reached";
    return `<tr><td>${a.frm} → ${a.to}</td><td>${a.min}–${a.max}</td><td>${seen}</td>` +
      `<td class="${a.ok ? "ok" : "bad"}">${a.ok ? "within" : "outside"}</td></tr>`;
  }).join("");
}

// ------------------------------------------------------------------ waveform canvas
const LABEL_W = 110, ROW_H = 26, AXIS_H = 22;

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
  // axis
  g.fillStyle = css("--muted"); g.strokeStyle = css("--grid");
  const span = view.t1 - view.t0, step = niceStep(span / 8);
  for (let t = Math.ceil(view.t0 / step) * step; t <= view.t1; t += step) {
    const px = x(t);
    g.beginPath(); g.moveTo(px, AXIS_H - 4); g.lineTo(px, H); g.stroke();
    g.fillText(`${t}`, px + 2, 11); g.fillText(fmtTime(t), px + 2, AXIS_H - 3);
  }
  view.rows.forEach((row, i) => {
    const top = AXIS_H + i * ROW_H, hi = top + 5, lo = top + ROW_H - 6;
    g.fillStyle = css("--ink"); g.fillText(row.name, 6, top + ROW_H / 2 + 4);
    const tr = row.tr;
    const segEnd = (k) => (k + 1 < tr.length ? tr[k + 1][0] : view.total);
    for (let k = 0; k < tr.length; k++) {
      const a = tr[k][0], b = segEnd(k);
      if (b < view.t0 || a > view.t1) continue;
      const xa = Math.max(x(a), LABEL_W), xb = Math.min(x(b), W);
      if (row.kind === "bit") {
        g.strokeStyle = css(row.color); g.lineWidth = 1.5;
        const y = tr[k][1] ? hi : lo;
        g.beginPath(); g.moveTo(xa, y); g.lineTo(xb, y);
        if (k + 1 < tr.length && b <= view.t1) g.lineTo(xb, tr[k + 1][1] ? hi : lo);
        g.stroke();
      } else if (row.kind === "phase") {
        g.fillStyle = css(["--run", "--stall", "--delay"][tr[k][1]]);
        const h = tr[k][1] === 0 ? 3 : 10;
        g.fillRect(xa, top + ROW_H / 2 - h / 2, Math.max(xb - xa, 1), h);
      } else {
        g.strokeStyle = css("--muted"); g.lineWidth = 1;
        g.strokeRect(xa, hi, Math.max(xb - xa, 1), lo - hi);
        const label = String(tr[k][1]);
        if (xb - xa > g.measureText(label).width + 6) { g.fillStyle = css("--ink"); g.fillText(label, xa + 3, lo - 4); }
      }
    }
  });
  const line = (t, color) => {
    if (t === null || t < view.t0 || t > view.t1) return;
    g.strokeStyle = css(color); g.lineWidth = 1.5;
    g.beginPath(); g.moveTo(x(t), AXIS_H); g.lineTo(x(t), H); g.stroke();
  };
  line(view.marker, "--marker"); line(view.cursor, "--cursor");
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
    const t = tAt(e), f = e.deltaY > 0 ? 1.25 : 0.8;
    let a = t - (t - view.t0) * f, b = t + (view.t1 - t) * f;
    if (b - a < 8) return;
    a = Math.max(0, a); b = Math.min(view.total, b);
    view.t0 = a; view.t1 = b; draw();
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
      const t = snap(tAt(e), e);
      if (e.shiftKey) view.marker = t; else view.cursor = t;
      updateCursor();
    }
    drag = null;
  });
  window.addEventListener("resize", draw);
}

function updateCursor() {
  draw();
  const c = view.cursor;
  if (view.marker !== null) {
    const d = Math.abs(view.marker - c);
    $("measure").textContent = `Δ ${d} clks = ${fmtTime(d)}`;
  } else $("measure").textContent = `cursor ${c} (${fmtTime(c)})`;
  if (!result || !result.trace) return;
  const tr = result.trace, i = Math.min(c, result.cycles - 1);
  const hex = (v) => "0x" + (v >>> 0).toString(16).padStart(8, "0");
  const pc = tr.pc[i];
  $("cursorInfo").textContent = `cycle ${i}, ${fmtTime(i)}`;
  const phase = ["issuing", "stalled", "in delay"][tr.phase[i]];
  $("state").innerHTML = [
    ["pc", `${pc}`], ["phase", phase],
    ["X", hex(tr.x[i])], ["Y", hex(tr.y[i])],
    ["ISR", `${hex(tr.isr[i])}  (${tr.isr_count[i]} bits in)`],
    ["OSR", `${hex(tr.osr[i])}  (${tr.osr_count[i]} bits out)`],
    ["D − CYCLE", signed(tr.dl[i])],
    ["TX / RX FIFO", `${tr.txl[i]} / ${tr.rxl[i]} words`],
  ].map(([k, v]) => `<tr><th>${k}</th><td>${v}</td></tr>`).join("");
  const w = pc - result.origin;
  const line = result.lines[w];
  document.querySelectorAll("#listing .cur").forEach((el) => el.classList.remove("cur"));
  const el = document.querySelector(`#listing [data-line="${line}"]`);
  if (el) { el.classList.add("cur"); el.scrollIntoView({ block: "nearest" }); }
}

function signed(v) { const s = v > 0x7fffffff ? v - 0x100000000 : v; return s <= 0 ? `${s} (reached)` : `${s} clks to go`; }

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
  $("runInfo").textContent = "Link copied: the program and settings are in the URL.";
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
