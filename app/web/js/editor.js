// Edit audio: a non-destructive editor. The server keeps every version; this page is selection, zoom and buttons.
// Frame budget: the waveform is two cached layers (see WaveView). Selection and edges are transform-only DOM nodes,
// so dragging a selection never repaints the canvas.
import { api } from "./api.js";
import { player, WaveView } from "./player.js";
import { h, clear, fmtTime, fmtDate, pageHead, toast, ask, slider, selectField, debounce } from "./ui.js";
import { handoff, goTranscribe, isoFromEpoch } from "./handoff.js";

const LAST = "booth.edit.last";
const LENGTH_OPS = new Set(["trim", "cut", "remove_silence", "insert_silence", "speed"]);
const TONES = [
  ["warm", "Warm", "Adds body to a thin voice"], ["broadcast", "Broadcast", "Fuller low end, present highs"],
  ["clarity", "Clarity", "Lifts the mids so words are easier to follow"], ["bright", "Bright", "More air and sparkle"],
  ["deess", "Soften S sounds", "Tames harsh sibilance"], ["phone", "Phone / radio", "Narrow band, on purpose"],
];
const AUDIO_ACCEPT = ".wav,.mp3,.m4a,.aac,.flac,.ogg,.oga,.opus,.webm,.mp4,.mov,.mkv,.wma,.aiff,.aif";
const lsGet = (k) => { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } };
const clampN = (v, a, b) => Math.max(a, Math.min(b, v));

export async function mountEditor(view) {
  const root = h("div");
  clear(view).append(pageHead("Edit audio", "Trim, clean up and level any recording. Every step can be undone, and your original file is never changed."),
    root, h("div", { class: "view-end" }));
  const offs = [];                        // undo-on-leave callbacks
  let s = null;                           // session summary from the server
  let alive = true;

  const teardown = () => { while (offs.length) { try { offs.pop()(); } catch (e) { /* ignore */ } } };

  // ------------------------------------------------------------------ landing
  function pickFile(onFile) {
    const input = h("input", { type: "file", accept: AUDIO_ACCEPT, class: "sr", tabindex: -1, onchange: () => { const f = input.files[0]; input.value = ""; if (f) onFile(f); } });
    const zone = h("div", { class: "dropzone", tabindex: 0, role: "button", onclick: () => input.click(),
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } },
      ondragover: (e) => { e.preventDefault(); zone.classList.add("over"); }, ondragleave: () => zone.classList.remove("over"),
      ondrop: (e) => { e.preventDefault(); zone.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) onFile(f); } },
      "Drop an audio or video file here, or click to choose one", h("div", { class: "faint small", style: { marginTop: "4px" }, text: "WAV, MP3, M4A, FLAC, OGG, MP4, MOV, MKV, WEBM" }));
    return h("div", {}, zone, input);
  }

  async function openFrom(spec) {
    clear(root).append(h("div", { class: "callout" }, h("b", { text: "Opening… " }), "Large files take a few seconds to decode."));
    try {
      let r;
      if (spec instanceof File) { const fd = new FormData(); fd.append("file", spec); r = await api.upload("/api/edit", fd); }
      else { const fd = new FormData(); for (const [k, v] of Object.entries(spec)) fd.append(k, v); r = await api.upload("/api/edit", fd); }
      if (!alive) return;
      s = r; lsSet(LAST, s.id); buildEditor();
    } catch (e) { toast(e.message, "error"); if (alive) landing(); }
  }

  async function landing() {
    teardown(); player.unload(); lsSet(LAST, ""); s = null;
    const list = h("div");
    clear(root).append(pickFile(openFrom),
      h("p", { class: "faint small", style: { margin: "10px 0 18px", maxWidth: "70ch" }, text: "You can also open any voiceover from the Library with its Edit button. Sessions are kept on this computer for 30 days." }),
      list);
    try {
      const { sessions } = await api.get("/api/edit");
      if (!alive || !sessions.length) return;
      const table = h("div", { class: "table" }, h("div", { class: "tr th cols-edit" }, h("span", { text: "Recent edits" }), h("span", { class: "hide-md", text: "Started" }), h("span", { text: "Length" }), h("span", { text: "" })));
      for (const r of sessions) {
        table.append(h("div", { class: "tr hover cols-edit" },
          h("span", { style: { fontWeight: "600" }, text: r.title }),
          h("span", { class: "hide-md muted small", text: fmtDate(isoFromEpoch(r.created)) }),
          h("span", { class: "num", text: fmtTime(r.duration || 0, false) }),
          h("div", { class: "row", style: { gap: "4px", justifyContent: "flex-end", flexWrap: "nowrap" } },
            h("button", { class: "btn sm", onclick: async () => { try { s = await api.get(`/api/edit/${r.id}`); lsSet(LAST, s.id); buildEditor(); } catch (e) { toast(e.message, "error"); } } }, "Open"),
            h("button", { class: "btn sm quiet danger", onclick: async () => {
              if (await ask({ title: "Delete this editing session?", text: `“${r.title}” and its versions will be removed. The original file is not affected.`, confirm: "Delete", danger: true })) {
                try { await api.del(`/api/edit/${r.id}`); landing(); } catch (e) { toast(e.message, "error"); } } } }, "Delete"))));
      }
      list.append(table);
    } catch (e) { /* the list is optional */ }
  }

  // ------------------------------------------------------------------ editor
  function buildEditor() {
    teardown(); clear(root);
    const id = s.id;
    let dur = s.stats.duration || 0;
    let sel = null;                       // {a, b} seconds
    let v0 = 0, v1 = dur;                 // visible window, seconds
    let full = null, detail = null, token = 0, busy = false;
    let lastTime = "", lastSel = "", lastPlayLabel = "", stopAt = null;

    // ---- header
    const titleEl = h("h2", { text: s.title });
    const statEl = h("div", { class: "faint small num" });
    const undoBtn = h("button", { class: "btn sm", onclick: () => move("undo"), title: "Undo (Ctrl+Z)" }, "Undo");
    const redoBtn = h("button", { class: "btn sm", onclick: () => move("redo"), title: "Redo (Ctrl+Shift+Z)" }, "Redo");
    const revertBtn = h("button", { class: "btn sm quiet", onclick: async () => { if (await ask({ title: "Go back to the original?", text: "Your edits stay in the history until you make a new one, so you can still redo them.", confirm: "Go back" })) move("revert"); } }, "Original");
    const fmtSel = h("select", { "aria-label": "Download format", style: { width: "auto", minHeight: "28px", padding: "2px 28px 2px 8px", fontSize: "13px" } },
      h("option", { value: "mp3", text: "MP3" }), h("option", { value: "wav", text: "WAV" }), h("option", { value: "flac", text: "FLAC" }));
    const dl = h("button", { class: "btn sm primary", onclick: () => {
      const a = h("a", { href: `/api/edit/${id}/export?format=${fmtSel.value}`, download: "" }); document.body.append(a); a.click(); a.remove(); } }, "Download");
    const trBtn = h("button", { class: "btn sm", onclick: () => goTranscribe({ edit_id: id }) }, "Make subtitles");
    const closeBtn = h("button", { class: "btn sm quiet", onclick: () => landing() }, "Close");
    const head = h("div", { class: "panel-head" }, h("div", { style: { minWidth: 0 } }, titleEl, statEl),
      h("div", { class: "row", style: { gap: "6px" } }, undoBtn, redoBtn, revertBtn, h("span", { class: "sep-v" }), fmtSel, dl, trBtn, closeBtn));

    // ---- transport + waveform
    const playBtn = h("button", { class: "btn square primary", "aria-label": "Play or pause (Space)", onclick: () => togglePlay() }, "Play");
    const timeEl = h("div", { class: "num etime" });
    const selEl = h("div", { class: "num muted small esel-text" });
    const zin = h("button", { class: "btn sm", onclick: () => zoomBy(0.5), title: "Zoom in" }, "Zoom in");
    const zout = h("button", { class: "btn sm", onclick: () => zoomBy(2), title: "Zoom out" }, "Zoom out");
    const zsel = h("button", { class: "btn sm", "data-needs": "sel", onclick: () => { if (sel) setView(sel.a - (sel.b - sel.a) * 0.08, sel.b + (sel.b - sel.a) * 0.08); } }, "Fit selection");
    const zall = h("button", { class: "btn sm quiet", onclick: () => setView(0, dur) }, "Show all");
    const psel = h("button", { class: "btn sm", "data-needs": "sel", onclick: () => { if (sel) { player.seek(sel.a); stopAt = sel.b; player.play(); } } }, "Play selection");
    const selAll = h("button", { class: "btn sm quiet", onclick: () => { sel = { a: 0, b: dur }; layoutSel(); refreshSel(); } }, "Select all");
    const selNone = h("button", { class: "btn sm quiet", "data-needs": "sel", onclick: () => { sel = null; layoutSel(); refreshSel(); } }, "Clear");

    const canvas = h("canvas", { "aria-label": "Waveform. Drag to select, click to move the playhead." });
    const selFill = h("div", { class: "esel", hidden: true });
    const edgeA = h("div", { class: "eedge", hidden: true }), edgeB = h("div", { class: "eedge", hidden: true });
    const wave = h("div", { class: "ewave", tabindex: 0, role: "application" }, canvas, selFill, edgeA, edgeB);
    const ruler = h("div", { class: "eruler" });
    const wv = new WaveView(canvas);
    offs.push(() => wv.destroy());

    const transport = h("div", { class: "p etransport" },
      h("div", { class: "row", style: { gap: "10px" } }, playBtn, timeEl, h("span", { class: "grow" }), selEl),
      wave, ruler,
      h("div", { class: "row", style: { gap: "6px", marginTop: "10px" } }, selAll, selNone, psel, h("span", { class: "sep-v" }), zin, zout, zsel, zall,
        h("span", { class: "grow" }), h("span", { class: "faint small", text: "Drag to select · Shift+click extends · Ctrl+wheel zooms · Space plays · Delete cuts" })));

    // ---- tools
    const needSel = [];
    const toolBtn = (label, onclick, needs = false, cls = "btn sm") => { const b = h("button", { class: cls, onclick: (e) => { e.currentTarget.blur(); onclick(e); } }, label); if (needs) { b.dataset.needs = "sel"; needSel.push(b); } return b; };
    const tool = (title, hint, ...body) => h("div", { class: "tool" }, h("h3", { text: title }), hint ? h("p", { class: "faint small", text: hint }) : null, ...body);

    const fadeLen = h("input", { type: "number", min: 0.1, max: 30, step: 0.1, value: 1, "aria-label": "Fade length in seconds", style: { width: "84px" } });
    const fade = (kind) => {
      let a, b;
      if (sel) { a = sel.a; b = sel.b; }
      else { const L = clampN(+fadeLen.value || 1, 0.1, dur); [a, b] = kind === "in" ? [0, L] : [Math.max(0, dur - L), dur]; }
      run({ op: "fade", kind, start: a, end: b });
    };
    const selTools = tool("Selection", "Select a stretch of the waveform first.",
      h("div", { class: "row", style: { gap: "6px" } },
        toolBtn("Keep only this", () => run({ op: "trim", start: sel.a, end: sel.b }), true),
        toolBtn("Delete", () => run({ op: "cut", start: sel.a, end: sel.b }), true),
        toolBtn("Mute", () => run({ op: "silence", start: sel.a, end: sel.b }), true),
        toolBtn("Reverse", () => run({ op: "reverse", ...(sel ? { start: sel.a, end: sel.b } : {}) }))),
      h("div", { class: "row", style: { gap: "6px", marginTop: "8px" } }, toolBtn("Fade in", () => fade("in")), toolBtn("Fade out", () => fade("out")), fadeLen, h("span", { class: "faint small", text: "seconds, if nothing is selected" })));

    const gain = slider({ label: "Gain", min: -24, max: 24, step: 0.5, value: 3, fmt: (v) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(1)} dB` });
    const target = selectField({ label: "Loudness target", options: [
      { value: "lufs:-16", label: "−16 LUFS · podcasts and video" }, { value: "lufs:-14", label: "−14 LUFS · streaming" },
      { value: "lufs:-18", label: "−18 LUFS · quieter, more headroom" }, { value: "lufs:-23", label: "−23 LUFS · broadcast (EBU R128)" },
      { value: "peak:-1", label: "Peak at −1 dB · no loudness change" }], value: "lufs:-16" });
    const volume = tool("Volume", "Gain applies to the selection, or to everything if nothing is selected.", gain,
      h("div", { class: "row" }, toolBtn("Apply gain", () => run({ op: "gain", db: +gain.querySelector("input").value, ...(sel ? { start: sel.a, end: sel.b } : {}) }))),
      h("div", { style: { marginTop: "12px" } }, target),
      h("div", { class: "row", style: { marginTop: "8px" } }, toolBtn("Normalize", () => {
        const [k, v] = target.select.value.split(":"); run(k === "lufs" ? { op: "normalize", lufs: +v } : { op: "normalize", peak_db: +v }); })));

    const amount = slider({ label: "Noise reduction", min: 0, max: 100, step: 5, value: 50, fmt: (v) => `${v}%`, hint: "Learns the background hiss from the quietest parts. Higher removes more but can sound watery." });
    const tone = selectField({ label: "Tone", options: TONES.map((t) => ({ value: t[0], label: `${t[1]} · ${t[2]}` })), value: "warm" });
    const clean = tool("Clean up", null, amount,
      h("div", { class: "row" }, toolBtn("Reduce noise", () => run({ op: "denoise", amount: +amount.querySelector("input").value / 100 }))),
      h("div", { style: { marginTop: "12px" } }, tone),
      h("div", { class: "row", style: { marginTop: "8px" } }, toolBtn("Apply tone", () => run({ op: "eq", preset: tone.select.value }))));

    const minMs = slider({ label: "Shorten pauses longer than", min: 200, max: 2000, step: 50, value: 500, fmt: (v) => `${v} ms` });
    const keepMs = slider({ label: "Leave this much of each pause", min: 50, max: 500, step: 10, value: 150, fmt: (v) => `${v} ms` });
    const factor = slider({ label: "Speed", min: 0.5, max: 2, step: 0.05, value: 1, fmt: (v) => `×${v.toFixed(2)}`, hint: "Changes length, not pitch." });
    const pace = tool("Pace", null, minMs, keepMs,
      h("div", { class: "row" }, toolBtn("Remove long pauses", () => run({ op: "remove_silence", min_ms: +minMs.querySelector("input").value, keep_ms: +keepMs.querySelector("input").value }))),
      h("div", { style: { marginTop: "12px" } }, factor),
      h("div", { class: "row" }, toolBtn("Change speed", () => { const f = +factor.querySelector("input").value; if (f === 1) { toast("Move the speed slider away from ×1.00 first.", "error"); return; } run({ op: "speed", factor: f }); })));

    const gap = h("input", { type: "number", min: 0.1, max: 60, step: 0.1, value: 1, "aria-label": "Seconds of silence", style: { width: "84px" } });
    const other = tool("Other", null,
      h("div", { class: "row", style: { gap: "6px" } }, gap, h("span", { class: "muted", text: "seconds of silence" }),
        toolBtn("Insert at playhead", () => run({ op: "insert_silence", at: sel ? sel.a : clampN(player.time, 0, dur), seconds: clampN(+gap.value || 1, 0.05, 60) }))),
      h("div", { class: "row", style: { gap: "6px", marginTop: "10px" } }, toolBtn("Make mono", () => run({ op: "mono" })),
        h("span", { class: "faint small", text: "Mixes both channels into one." })));

    const tools = h("div", { class: "p etools" }, selTools, volume, clean, pace, other);

    // ---- history
    const histEl = h("div", { class: "ehist" });
    const histPanel = h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "History" }), h("span", { class: "faint small", text: "Newest last. Undo and redo step through it." })), histEl);

    root.append(h("div", { class: "panel" }, head, transport), h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Tools" }),
      h("span", { class: "faint small", id: "ebusy", text: "" })), tools), histPanel);
    const busyEl = root.querySelector("#ebusy");

    // ---- state painting
    function paintMeta() {
      titleEl.textContent = s.title;
      const st = s.stats;
      statEl.textContent = `${fmtTime(st.duration || 0)} · ${st.lufs == null ? "–" : st.lufs.toFixed(1)} LUFS · ${st.true_peak == null ? "–" : st.true_peak.toFixed(1)} dB true peak · ${s.sr / 1000} kHz ${s.channels === 1 ? "mono" : "stereo"}`;
      undoBtn.disabled = busy || !s.can_undo; redoBtn.disabled = busy || !s.can_redo; revertBtn.disabled = busy || !s.can_undo;
      clear(histEl);
      s.history.forEach((v, i) => histEl.append(h("div", { class: "hrow" + (i === s.cursor ? " now" : i > s.cursor ? " later" : "") },
        h("span", { class: "num faint", text: String(i) }), h("span", { text: v.label }), h("span", { class: "faint small", text: i === s.cursor ? "current" : i > s.cursor ? "undone" : "" }))));
    }
    function refreshSel() {
      const has = !!sel;
      for (const b of root.querySelectorAll("[data-needs=sel]")) b.disabled = !has || busy;
      const t = has ? `Selection ${fmtTime(sel.a)} to ${fmtTime(sel.b)} · ${(sel.b - sel.a).toFixed(2)} s` : "No selection";
      if (t !== lastSel) { selEl.textContent = t; lastSel = t; }
    }
    function setBusy(b, text = "") {
      busy = b; busyEl.textContent = text;
      for (const btn of tools.querySelectorAll("button")) btn.disabled = b || (btn.dataset.needs === "sel" && !sel);
      paintMeta();
    }

    // ---- view (zoom) maths
    const xToT = (x, r) => v0 + clampN((x - r.left) / Math.max(1, r.width), 0, 1) * (v1 - v0);
    function layoutSel() {
      if (!sel) { selFill.hidden = edgeA.hidden = edgeB.hidden = true; return; }
      const W = wave.clientWidth, span = Math.max(1e-6, v1 - v0);
      const x0 = ((sel.a - v0) / span) * W, x1 = ((sel.b - v0) / span) * W;
      const c0 = clampN(x0, 0, W), c1 = clampN(x1, 0, W);
      const vis = c1 - c0 > 0 || (x1 >= 0 && x0 <= W);
      selFill.hidden = !vis;
      selFill.style.transform = `translateX(${c0}px) scaleX(${Math.max(0, c1 - c0) / Math.max(1, W)})`;
      edgeA.hidden = x0 < 0 || x0 > W; edgeB.hidden = x1 < 0 || x1 > W;
      edgeA.style.transform = `translateX(${x0}px)`; edgeB.style.transform = `translateX(${x1 - 2}px)`;
    }
    function drawRuler() {
      clear(ruler);
      const W = wave.clientWidth || 800, span = v1 - v0;
      const steps = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800];
      const step = steps.find((x) => (x / span) * W >= 84) || steps[steps.length - 1];
      for (let t = Math.ceil(v0 / step) * step; t <= v1 + 1e-9; t += step) {
        const x = ((t - v0) / span) * W;
        const lab = h("span", { class: "tick num", text: step < 0.1 ? `${Math.floor(t / 60)}:${(t % 60).toFixed(2).padStart(5, "0")}` : step < 1 ? fmtTime(t) : fmtTime(t, false) });
        lab.style.transform = `translateX(${x}px)`; ruler.append(lab);
      }
    }
    function useFull() { if (full) { wv.setPeaks(full); wv.setRange(v0 / dur, v1 / dur); } }
    const fetchDetail = debounce(async () => {
      if (!alive || !s || s.id !== id) return;
      const my = ++token, a = v0, b = v1;
      if (b - a >= dur * 0.999) { useFull(); return; }
      try {
        const n = Math.round(wave.clientWidth * (window.devicePixelRatio || 1)) || 1200;
        const r = await api.get(`/api/edit/${id}/peaks?start=${a}&end=${b}&n=${n}`);
        if (my !== token || !alive) return;
        detail = r; wv.setPeaks(r.peaks); wv.setRange(0, 1);
      } catch (e) { /* the coarse waveform stays */ }
    }, 160);
    function setView(a, b) {
      const minSpan = Math.min(dur, 0.25);
      let span = clampN(b - a, minSpan, dur);
      a = clampN(a, 0, dur - span); b = a + span;
      v0 = a; v1 = b; token++; detail = null;
      useFull(); layoutSel(); drawRuler(); paintProgress(player.time); fetchDetail();
    }
    function zoomBy(f, centre) {
      const c = centre != null ? centre : (sel ? (sel.a + sel.b) / 2 : player.time >= v0 && player.time <= v1 ? player.time : (v0 + v1) / 2);
      const span = (v1 - v0) * f, k = (c - v0) / (v1 - v0);
      setView(c - span * k, c + span * (1 - k));
    }
    async function loadFull() {
      const my = ++token;
      const r = await api.get(`/api/edit/${id}/peaks?start=0&end=${dur}&n=4000`);
      if (my !== token || !alive) return;
      full = r.peaks; detail = null; useFull();
    }

    // ---- playback
    function loadAudio(keepTime) {
      const t = keepTime == null ? 0 : keepTime;
      player.setSource(`/api/edit/${id}/audio?v=${s.version}`, `edit:${id}:${s.version}`);
      player.seek(t);
    }
    function togglePlay() { stopAt = null; player.toggle(); }
    function paintProgress(t) {
      const span = v1 - v0;
      wv.playhead = t >= v0 && t <= v1;
      wv.setProgress(span > 0 ? (t - v0) / span : 0);
    }
    const onPlayer = (t, type) => {
      if (stopAt != null && t >= stopAt) { player.pause(); player.seek(stopAt); stopAt = null; }
      if (player.playing && dur && v1 - v0 < dur * 0.98 && (t > v1 || t < v0) && !drag) setView(t - (v1 - v0) * 0.05, t - (v1 - v0) * 0.05 + (v1 - v0));
      paintProgress(t);
      const ts = `${fmtTime(t)} / ${fmtTime(dur)}`;
      if (ts !== lastTime) { timeEl.textContent = ts; lastTime = ts; }
      const pl = player.playing ? "Pause" : "Play";
      if (pl !== lastPlayLabel) { playBtn.textContent = pl; lastPlayLabel = pl; }
    };
    offs.push(player.on(onPlayer));
    offs.push(() => { player.pause(); player.unload(); });

    // ---- pointer: drag selects, click seeks
    let drag = null, layoutQueued = false;
    const queueLayout = () => { if (layoutQueued) return; layoutQueued = true; requestAnimationFrame(() => { layoutQueued = false; layoutSel(); refreshSel(); }); };
    wave.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      wave.setPointerCapture(e.pointerId); wave.focus({ preventScroll: true });
      const r = wave.getBoundingClientRect();
      drag = { x0: e.clientX, t0: xToT(e.clientX, r), r, moved: false };
    });
    wave.addEventListener("pointermove", (e) => {
      if (!drag) return;
      if (!drag.moved && Math.abs(e.clientX - drag.x0) < 4) return;
      drag.moved = true;
      const t1 = xToT(e.clientX, drag.r);
      sel = { a: Math.min(drag.t0, t1), b: Math.max(drag.t0, t1) };
      queueLayout();
    });
    const endDrag = (e) => {
      if (!drag) return;
      const d = drag; drag = null;
      if (!d.moved) {
        if (e.shiftKey && sel) { if (d.t0 < sel.a) sel.a = d.t0; else sel.b = d.t0; }
        else { sel = null; stopAt = null; player.seek(d.t0); paintProgress(d.t0); }
      } else if (sel && sel.b - sel.a < 0.02) sel = null;
      layoutSel(); refreshSel();
    };
    wave.addEventListener("pointerup", endDrag);
    wave.addEventListener("pointercancel", () => { drag = null; });
    wave.addEventListener("wheel", (e) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      zoomBy(e.deltaY > 0 ? 1.25 : 0.8, xToT(e.clientX, wave.getBoundingClientRect()));
    }, { passive: false });
    const ro = new ResizeObserver(() => { layoutSel(); drawRuler(); });
    ro.observe(wave); offs.push(() => ro.disconnect());

    // ---- keyboard
    const onKey = (e) => {
      const t = e.target;
      if (document.querySelector("dialog[open]")) return;
      if (t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)) return;
      const mod = e.ctrlKey || e.metaKey;
      if (e.code === "Space") { e.preventDefault(); togglePlay(); }
      else if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); move(e.shiftKey ? "redo" : "undo"); }
      else if (mod && e.key.toLowerCase() === "y") { e.preventDefault(); move("redo"); }
      else if ((e.key === "Delete" || e.key === "Backspace") && sel) { e.preventDefault(); run({ op: "cut", start: sel.a, end: sel.b }); }
      else if (e.key === "ArrowLeft" || e.key === "ArrowRight") { e.preventDefault(); player.seek(player.time + (e.key === "ArrowLeft" ? -1 : 1) * (e.shiftKey ? 5 : 1)); }
      else if (e.key === "Escape" && sel) { sel = null; layoutSel(); refreshSel(); }
    };
    document.addEventListener("keydown", onKey);
    offs.push(() => document.removeEventListener("keydown", onKey));

    // ---- server calls
    async function afterChange(r, op) {
      const oldT = player.time;
      s = r; dur = s.stats.duration || 0;
      if (op && LENGTH_OPS.has(op)) sel = null;
      sel = sel && sel.a < dur ? { a: sel.a, b: Math.min(sel.b, dur) } : null;
      v0 = 0; v1 = dur; full = null; detail = null;
      loadAudio(Math.min(oldT, Math.max(0, dur - 0.05)));
      paintMeta(); layoutSel(); refreshSel(); drawRuler();
      await loadFull();
      paintProgress(player.time);
    }
    async function run(op) {
      if (busy) return;
      setBusy(true, "Working…");
      try { await afterChange(await api.post(`/api/edit/${id}/op`, op), op.op); }
      catch (e) { toast(e.message, "error"); }
      finally { if (alive) { setBusy(false); refreshSel(); } }
    }
    async function move(where) {
      if (busy) return;
      setBusy(true, "");
      try { await afterChange(await api.post(`/api/edit/${id}/${where}`), null); }
      catch (e) { toast(e.message, "error"); }
      finally { if (alive) { setBusy(false); refreshSel(); } }
    }

    // ---- first paint
    paintMeta(); refreshSel(); drawRuler();
    loadAudio(0);
    loadFull().then(() => { drawRuler(); layoutSel(); }).catch((e) => toast(e.message, "error"));
    onPlayer(0);
  }

  // ------------------------------------------------------------------ start
  (async () => {
    if (handoff.edit) { const spec = handoff.edit; handoff.edit = null; await openFrom(spec); return; }
    const last = lsGet(LAST);
    if (last) { try { s = await api.get(`/api/edit/${last}`); if (alive) { buildEditor(); return; } } catch (e) { lsSet(LAST, ""); } }
    if (alive) landing();
  })();

  return () => { alive = false; teardown(); };
}
