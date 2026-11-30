import { api, watchJob } from "./api.js";
import { player, WaveView } from "./player.js";
import { state, voiceName } from "./state.js";
import { $, $$, h, clear, debounce, fmtTime, fmtDur, toast, ask, slider, selectField, checkbox, group, signed } from "./ui.js";

const SAMPLE = `Welcome to Booth.

Booth turns a script into a finished voiceover on this computer, with no account and no upload. Numbers are read the way a person would say them: in 2024 we paid $5 million for 3 studios, and 80% of the work was done by 4:30 p.m.

[pause 1s]

Need a different voice for one line? [voice George] Switch with a directive, and everything after it changes. [voice default] Then switch back.

// Anything after two slashes is a note to yourself. It is never spoken.`;

const LOUD = [
  { value: "off", label: "Off (leave level as is)" },
  { value: "-14", label: "−14 LUFS, loud streaming" },
  { value: "-16", label: "−16 LUFS, YouTube and podcasts" },
  { value: "-18", label: "−18 LUFS, quieter" },
  { value: "-23", label: "−23 LUFS, broadcast (EBU R128)" },
];

function defaults() {
  const s = state.settings;
  return {
    title: "", script: "", voice: s.voice, speed: s.speed, pause_scale: s.pause_scale, loudness: s.loudness,
    eq: s.eq, leveler: s.leveler, reaction_strength: s.reaction_strength == null ? 1 : s.reaction_strength, ceiling_db: -1, formats: [...s.formats], mp3_kbps: s.mp3_kbps, wav_bits: 16,
    cap_on: false, cap_style: s.caption_style, cap_max_chars: s.caption_max_chars, cap_max_lines: 2, cap_formats: ["srt"],
    music_id: "", music_level: -20, music_duck: 9, music_intro: 1.5, music_outro: 2.5, music_fade: 1.5,
    fit_on: false, fit_text: "1:00",
  };
}

// Persistent across page visits (module scope) and across reloads (localStorage draft).
const S = { p: null, analysis: null, project: null, job: null, pendingOpen: null, stopWatch: null, aborted: false };

function loadDraft() {
  S.p = defaults();
  try {
    const d = JSON.parse(localStorage.getItem("booth.draft") || "null");
    if (d && typeof d === "object") for (const k of Object.keys(S.p)) if (k in d && typeof d[k] === typeof S.p[k]) S.p[k] = d[k];
    if (d && (d.loudness === null || typeof d.loudness === "number")) S.p.loudness = d.loudness;
    if (!Array.isArray(S.p.formats) || !S.p.formats.length) S.p.formats = ["mp3"];
  } catch (e) { /* no draft */ }
}
const saveDraft = debounce(() => { try { localStorage.setItem("booth.draft", JSON.stringify(S.p)); } catch (e) { /* ignore */ } }, 400);

export function useVoice(id) { if (!S.p) loadDraft(); S.p.voice = id; saveDraft(); }
export function openInStudio(id) { S.pendingOpen = id; location.hash = "#/studio"; }
/** Used by Transcribe: put a script (with reaction tags) into the Studio editor. */
export function hasScript() { if (!S.p) loadDraft(); return !!S.p.script.trim(); }
export function setDraft(script, title) {
  if (!S.p) loadDraft();
  S.p.script = script; if (title) S.p.title = title;
  S.project = null; saveDraft();
}

function parseSeconds(text) {
  const m = String(text).trim().match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/);
  if (!m) return null;
  return (m[1] ? +m[1] * 60 : 0) + +m[2];
}

function buildParams() {
  const p = S.p;
  const out = {
    script: p.script, title: p.title.trim(), voice: p.voice, speed: p.speed, pause_scale: p.pause_scale,
    loudness: p.loudness, eq: p.eq, leveler: p.leveler, ceiling_db: p.ceiling_db, formats: p.formats,
    mp3_kbps: p.mp3_kbps, wav_bits: p.wav_bits, captions: null, music: null, target_seconds: null,
    reaction_strength: p.reaction_strength,
  };
  if (p.cap_on) out.captions = { style: p.cap_style, max_chars: p.cap_max_chars, max_lines: p.cap_max_lines, formats: p.cap_formats.length ? p.cap_formats : ["srt"] };
  if (p.music_id) out.music = { id: p.music_id, level_db: p.music_level, duck_db: p.music_duck, intro: p.music_intro, outro: p.music_outro, fade: p.music_fade };
  if (p.fit_on) { const s = parseSeconds(p.fit_text); if (s && s >= 3) out.target_seconds = s; }
  return out;
}

function fromParams(m) {
  const r = m.params, p = defaults();
  Object.assign(p, { title: m.title && m.title !== r.title ? m.title : (r.title || ""), script: r.script, voice: r.voice, speed: r.speed,
    pause_scale: r.pause_scale, loudness: r.loudness, eq: r.eq, leveler: r.leveler, ceiling_db: r.ceiling_db,
    formats: r.formats, mp3_kbps: r.mp3_kbps, wav_bits: r.wav_bits,
    reaction_strength: r.reaction_strength == null ? 1 : r.reaction_strength });
  if (r.captions) Object.assign(p, { cap_on: true, cap_style: r.captions.style, cap_max_chars: r.captions.max_chars, cap_max_lines: r.captions.max_lines, cap_formats: r.captions.formats });
  if (r.music) Object.assign(p, { music_id: r.music.id, music_level: r.music.level_db, music_duck: r.music.duck_db, music_intro: r.music.intro, music_outro: r.music.outro, music_fade: r.music.fade });
  if (r.target_seconds) Object.assign(p, { fit_on: true, fit_text: fmtTime(r.target_seconds, false) });
  return p;
}

// ------------------------------------------------------------------------------------------------
export async function mountStudio(view) {
  if (!S.p) loadDraft();
  S.aborted = false;
  const cleanups = [];
  const refs = {};

  // ---------- header ----------
  refs.title = h("input", { type: "text", class: "title-input", placeholder: "Untitled voiceover", maxLength: 120, "aria-label": "Title", value: S.p.title,
    oninput: () => { S.p.title = refs.title.value; saveDraft(); } });
  refs.renderBtn = h("button", { class: "btn primary", onclick: () => toggleRender() }, "Render voiceover");
  const head = h("div", { class: "page-head" }, h("div", { class: "grow" }, refs.title), h("div", { class: "row" },
    h("span", { class: "faint small", id: "render-hint" }, h("span", { class: "kbd", text: "Ctrl" }), " ", h("span", { class: "kbd", text: "Enter" })), refs.renderBtn));

  // ---------- editor ----------
  refs.script = h("textarea", { id: "script", spellcheck: true, placeholder: "Type or paste your script here.", rows: 12, "aria-label": "Script", value: S.p.script,
    oninput: () => { S.p.script = refs.script.value; saveDraft(); analyseSoon(); drawFootNow(); renderRundown(); } });
  const insert = (text) => {
    const t = refs.script, a = t.selectionStart, b = t.selectionEnd;
    t.setRangeText(text, a, b, "end"); t.focus(); t.dispatchEvent(new Event("input"));
  };
  const voiceInsert = selectField({ label: "Insert voice change", options: [{ value: "", label: "Voice change…" }], onChange: (v) => { if (v) insert(`[voice ${v}] `); voiceInsert.select.value = ""; } });
  voiceInsert.querySelector(".lab").className = "sr";
  voiceInsert.className = "";
  refs.voiceInsert = voiceInsert;
  const reactInsert = selectField({ label: "Insert reaction", options: [{ value: "", label: "Reaction…" }], onChange: (v) => { if (v) insert(`[${v}] `); reactInsert.select.value = ""; } });
  reactInsert.querySelector(".lab").className = "sr";
  reactInsert.className = "";
  api.get("/api/reactions").then((c) => reactInsert.fill([{ value: "", label: "Reaction…" },
    { group: "Sounds", items: c.events.map((e) => ({ value: e.name, label: e.label })) },
    { group: "Delivery, lasts until [normal]", items: [...c.styles.map((e) => ({ value: e.name, label: e.label })), { value: "normal", label: "Back to normal" }] }])).catch(() => {});
  const fileIn = h("input", { type: "file", accept: ".txt,.md,.markdown,.docx,.srt,.vtt,.html,.htm", class: "sr", tabindex: -1,
    onchange: async () => {
      const f = fileIn.files[0]; fileIn.value = ""; if (!f) return;
      const fd = new FormData(); fd.append("file", f);
      try {
        const r = await api.upload("/api/import", fd);
        if (S.p.script.trim() && !(await ask({ title: "Replace the script?", text: `Importing “${f.name}” replaces what is in the editor.`, confirm: "Replace" }))) return;
        setScript(r.text); if (!S.p.title) { S.p.title = f.name.replace(/\.[^.]+$/, ""); refs.title.value = S.p.title; }
        toast(`Imported ${f.name}`);
      } catch (e) { toast(e.message, "error"); }
    } });
  const bar = h("div", { class: "editor-bar" },
    h("button", { class: "btn sm", onclick: () => fileIn.click() }, "Import file"), fileIn,
    h("button", { class: "btn sm quiet", onclick: () => insert("[pause 1s]") }, "Add pause"),
    refs.voiceInsert, reactInsert,
    h("span", { class: "sep" }),
    h("button", { class: "btn sm quiet", onclick: async () => { if (!S.p.script.trim() || await ask({ title: "Load the sample script?", text: "This replaces what is in the editor.", confirm: "Replace" })) setScript(SAMPLE); } }, "Sample"),
    h("button", { class: "btn sm quiet", onclick: async () => { if (S.p.script.trim() && await ask({ title: "Clear the script?", confirm: "Clear", danger: true })) setScript(""); } }, "Clear"));
  refs.foot = h("div", { class: "editor-foot" });
  refs.notes = h("ul", { class: "notes", hidden: true });
  const editor = h("div", { class: "panel" }, bar, refs.script, refs.foot, refs.notes);
  refs.rundownBody = h("div", { class: "rundown" });
  refs.rundownNote = h("span", { class: "faint small" });
  const rundown = h("div", { class: "panel", style: { marginTop: "14px" } },
    h("div", { class: "panel-head" }, h("h2", { text: "Rundown" }), refs.rundownNote), refs.rundownBody);

  // ---------- settings panel ----------
  const side = buildSettings(refs);
  const left = h("div", {}, editor, rundown);
  const grid = h("div", { class: "studio" }, left, side);
  refs.transport = h("div", { class: "transport", hidden: true });
  clear(view).append(head, grid, refs.transport, h("div", { class: "view-end" }));

  // ---------- behaviours ----------
  function setScript(t) { S.p.script = t; refs.script.value = t; saveDraft(); analyseSoon(); drawFootNow(); renderRundown(); }
  refs.setScript = setScript;

  const analyse = async () => {
    const script = S.p.script;
    try {
      S.analysis = await api.post("/api/analyze", { script });
      if (S.p.script === script) { drawFootNow(); renderNotes(); renderRundown(); updateFitHint(); }
    } catch (e) { /* offline: keep the last analysis */ }
  };
  const analyseSoon = debounce(analyse, 320);
  refs.analyseSoon = analyseSoon;

  function drawFootNow() {
    const a = S.analysis, words = (S.p.script.match(/\S+/g) || []).length;
    const est = a ? estimate() : 0;
    clear(refs.foot).append(
      h("span", {}, h("b", { class: "num", text: words.toLocaleString() }), " words"),
      h("span", {}, h("b", { class: "num", text: a ? a.sentences : 0 }), " sentences"),
      h("span", {}, "about ", h("b", { class: "num", text: est ? fmtTime(est, false) : "0:00" }), " spoken"));
    const hint = S.p.script.trim() ? "" : "";
    void hint;
  }
  function estimate() {
    const a = S.analysis; if (!a) return 0;
    let t = 0.12;
    for (const s of a.segments) {
      if (s.kind === "speech") t += s.dur / S.p.speed + s.pause * S.p.pause_scale;
      else if (s.kind === "event") t += 1 + s.pause;
      else t += s.pause;
    }
    return t + 0.35;
  }
  function renderNotes() {
    const a = S.analysis, ws = a ? a.warnings.filter((w) => w.message !== "Nothing to speak yet.") : [];
    refs.notes.hidden = !ws.length;
    clear(refs.notes);
    for (const w of ws) refs.notes.append(h("li", { class: w.level }, w.line ? h("b", { text: `Line ${w.line}. ` }) : null, w.message));
  }
  function updateFitHint() {
    if (refs.fitHint) refs.fitHint.textContent = S.analysis ? `At this speed the script runs about ${fmtTime(estimate(), false)}.` : "";
  }
  refs.updateFitHint = updateFitHint;

  // ---------- rundown ----------
  let rows = [], active = -1, wordIdx = -1;
  const rendered = () => S.project && S.project.meta.params.script === S.p.script;
  function renderRundown() {
    const body = clear(refs.rundownBody);
    rows = []; active = -1; wordIdx = -1;
    if (!S.p.script.trim()) {
      body.append(h("div", { class: "empty" }, h("h2", { text: "Nothing to read yet" }),
        h("p", { text: "Paste or type a script, or import a .txt, .md or .docx file. Each sentence appears here with its time." }),
        h("button", { class: "btn", onclick: () => setScript(SAMPLE) }, "Try the sample script")));
      refs.rundownNote.textContent = "";
      return;
    }
    if (rendered()) {
      refs.rundownNote.textContent = "Click a sentence to play from there.";
      const words = {};
      for (const w of S.project.timeline.words) (words[w.i] = words[w.i] || []).push(w);
      const segs = S.project.timeline.segments, show = segs.slice(0, 700);
      for (const s of show) {
        if (s.kind === "pause") { body.append(rowEl(s.start, [h("span", { text: `Pause ${(s.end - s.start).toFixed(1)} s` })], "pause", null)); continue; }
        if (s.kind === "event") {
          const el = rowEl(s.start, [h("span", { class: "tagchip", text: `[${s.name}]` }), h("span", { class: "faint", text: " reaction sound" })], "playable event", () => { player.seek(s.start); player.play(); });
          rows.push({ el, start: s.start, end: s.end, ws: [], spans: [] }); body.append(el); continue;
        }
        const ws = words[s.i] || [], spans = ws.map((w) => h("span", { class: "w", text: w.w + " " }));
        const who = s.voice && s.voice !== S.project.meta.params.voice ? h("span", { class: "who", text: voiceName(s.voice) }) : null;
        const sty = s.style ? h("span", { class: "tagchip", text: `[${s.style}]` }) : null;
        const el = rowEl(s.start, [who, sty, ...spans], "playable", () => { player.seek(s.start); player.play(); });
        rows.push({ el, start: s.start, end: s.end, ws, spans });
        body.append(el);
      }
      if (segs.length > show.length) body.append(h("div", { class: "rd-more", text: `…and ${segs.length - show.length} more` }));
      return;
    }
    const a = S.analysis;
    if (!a) { body.append(h("div", { class: "rd-more", text: "Reading your script…" })); return; }
    refs.rundownNote.textContent = S.project ? "Script changed since the last render. Times are estimates." : "Times are estimates until you render.";
    let t = 0.12;
    const show = a.segments.slice(0, 500);
    for (const s of a.segments) {
      if (s.kind === "pause") {
        if (show.includes(s)) body.append(rowEl(t, [h("span", { text: `Pause ${s.pause.toFixed(1)} s` })], "pause", null));
        t += s.pause; continue;
      }
      if (s.kind === "event") {
        if (show.includes(s)) body.append(rowEl(t, [h("span", { class: "tagchip", text: `[${s.text}]` }), h("span", { class: "faint", text: " reaction sound" })], "event", null));
        t += 1 + s.pause; continue;
      }
      if (show.includes(s)) {
        const same = (s.spoken || "").replace(/[^a-z0-9]/gi, "").toLowerCase() === s.text.replace(/[^a-z0-9]/gi, "").toLowerCase();
        body.append(rowEl(t, [s.voice ? h("span", { class: "who", text: s.voice }) : null, s.style ? h("span", { class: "tagchip", text: `[${s.style}]` }) : null, s.text,
          !same && s.spoken ? h("div", { class: "says", text: "Reads as: " + s.spoken }) : null], "", null));
      }
      t += s.dur / S.p.speed + s.pause * S.p.pause_scale;
    }
    if (a.segments.length > show.length) body.append(h("div", { class: "rd-more", text: `…and ${a.segments.length - show.length} more` }));
  }
  function rowEl(t, kids, cls, onclick) {
    return h("div", { class: "rd-row " + cls, onclick }, h("div", { class: "rd-t", text: fmtTime(t) }), h("div", { class: "rd-b" }, kids));
  }

  function karaoke(t) {
    if (!rows.length) return;
    let lo = 0, hi = rows.length - 1, idx = -1;
    while (lo <= hi) { const mid = (lo + hi) >> 1; if (rows[mid].start <= t + 0.02) { idx = mid; lo = mid + 1; } else hi = mid - 1; }
    if (idx >= 0 && t > rows[idx].end + 0.6) idx = -1;           // in a long pause: nothing is "now"
    if (idx !== active) {
      if (active >= 0 && rows[active]) { rows[active].el.classList.remove("now"); rows[active].spans.forEach((s) => s.classList.remove("on", "done")); }
      active = idx; wordIdx = -1;
      if (active >= 0) {
        rows[active].el.classList.add("now");
        if (player.playing) rows[active].el.scrollIntoView({ block: "center", behavior: "smooth" });
      }
    }
    if (active < 0) return;
    const r = rows[active]; let wi = -1;
    for (let i = 0; i < r.ws.length; i++) { if (r.ws[i].s <= t + 0.02) wi = i; else break; }
    if (wi !== wordIdx) {
      wordIdx = wi;
      r.spans.forEach((s, i) => { s.classList.toggle("on", i === wi); s.classList.toggle("done", i < wi); });
    }
  }

  // ---------- transport ----------
  const T = {};
  function drawWaveNow() {
    if (!T.wave || !S.project) return;
    T.wave.setProgress(Math.min(1, player.time / (S.project.meta.stats.duration || 1)));
  }
  function renderTransport() {
    const job = S.job, running = job && (job.status === "queued" || job.status === "running");
    const patch = running && T.jobId === job.id && T.bar && T.bar.isConnected;
    const box = patch ? refs.transport : clear(refs.transport);
    refs.transport.hidden = !(running || S.project);
    refs.renderBtn.textContent = running ? "Cancel render" : "Render voiceover";
    refs.renderBtn.classList.toggle("primary", !running);
    $("#tally")?.classList.toggle("live", !!running);
    if (running) {
      const eta = job.eta != null && job.eta > 1 ? `about ${fmtDur(job.eta)} left` : "";
      const what = job.status === "queued" ? `Waiting in line (${job.queue_pos})` : job.stage;
      const detail = [job.detail, eta].filter(Boolean).join(" · ");
      // Same job already on screen: patch the three changing values instead of rebuilding the bar.
      if (T.jobId === job.id && T.bar && T.bar.isConnected) {
        if (T.whatText.nodeValue !== what) T.whatText.nodeValue = what;
        if (T.detail.textContent !== detail) T.detail.textContent = detail;
        T.bar.style.transform = `scaleX(${Math.max(0, Math.min(1, job.progress))})`;
        return;
      }
      T.jobId = job.id;
      T.bar = h("i"); T.whatText = document.createTextNode(what); T.detail = h("span", { text: detail });
      box.append(h("div", { class: "job" },
        h("div", { class: "what" }, T.whatText, T.detail),
        h("button", { class: "btn sm", onclick: () => toggleRender() }, "Cancel"),
        h("div", { class: "progress-line", style: { gridColumn: "1 / -1" } }, T.bar)));
      T.bar.style.transform = `scaleX(${Math.max(0, Math.min(1, job.progress))})`;
      return;
    }
    T.jobId = null;
    if (!S.project) return;
    const m = S.project.meta, st = m.stats;
    T.play = h("button", { class: "btn square", "aria-label": "Play or pause", onclick: () => player.toggle() }, "▶");
    T.time = h("div", { class: "time" });
    if (T.wave) T.wave.destroy();
    T.canvas = h("canvas", { role: "img", "aria-label": "Waveform. Click to seek." });
    const wave = h("div", { class: "wave", onclick: (e) => {
      const r = wave.getBoundingClientRect(); player.seek(((e.clientX - r.left) / r.width) * (player.duration || st.duration)); } }, T.canvas);
    const stale = !rendered();
    const ro = h("div", { class: "readout" },
      h("div", {}, h("b", { text: st.lufs == null ? "–" : signed(st.lufs) }), h("span", { text: "LUFS" })),
      h("div", {}, h("b", { text: signed(st.true_peak) }), h("span", { text: "dBTP" })),
      h("div", {}, h("b", { text: String(st.wpm) }), h("span", { text: "words/min" })));
    const pop = h("div", { class: "pop", hidden: true });
    const base = `/api/projects/${m.id}`;
    const link = (label, file, note) => h("a", { href: `${base}/file/${file}?download=1`, download: "" }, h("div", { text: label }), h("span", { text: note }));
    for (const f of Object.values(m.files)) pop.append(link(`Audio · ${f.split(".")[1].toUpperCase()}`, f, "Download"));
    for (const f of Object.values(m.captions || {})) pop.append(link(`Captions · ${f}`, f, "Download"));
    pop.append(link("Script", "script.txt", "Download"), h("a", { href: `${base}/zip` }, h("div", { text: "Everything" }), h("span", { text: ".zip" })),
      h("button", { class: "item", onclick: async () => { try { await api.post(`${base}/open-folder`); } catch (e) { toast(e.message, "error"); } } }, h("div", { text: "Show in folder" }), h("span", { text: "Open" })));
    const filesBtn = h("button", { class: "btn", onclick: (e) => { e.stopPropagation(); pop.hidden = !pop.hidden; } }, "Files");
    const closePop = (e) => { if (!pop.contains(e.target)) pop.hidden = true; };
    document.addEventListener("click", closePop);
    cleanups.push(() => document.removeEventListener("click", closePop));
    box.append(h("div", { class: "row" }, T.play, T.time), wave,
      h("div", { class: "row", style: { justifyContent: "flex-end", gap: "18px" } }, ro,
        h("div", { class: "relwrap" }, filesBtn, pop)));
    if (stale) box.append(h("div", { class: "faint small", style: { gridColumn: "1 / -1" }, text: "This audio is from an earlier version of the script. Render again to update it." }));
    T.wave = new WaveView(T.canvas); T.wave.setPeaks(m.peaks);
    T.timeNow = null; T.timeTotal = null; T.playIcon = null;
    paintTime(player.time);
  }
  // Runs every frame while playing: touch the DOM only when the visible text actually changes.
  function paintTime(t) {
    if (!T.time || !S.project) return;
    if (!T.timeNow) {
      clear(T.time);
      T.timeNow = h("b"); T.timeNow.textContent = ""; T.timeShown = "";
      T.time.append(T.timeNow, " / " + fmtTime(S.project.meta.stats.duration));
    }
    const label = fmtTime(t);
    if (label !== T.timeShown) { T.timeShown = label; T.timeNow.textContent = label; }
    const icon = player.playing ? "❚❚" : "▶";
    if (T.play && T.playIcon !== icon) { T.playIcon = icon; T.play.textContent = icon; }
    drawWaveNow();
  }

  const off = player.on((t, type) => { karaoke(t); paintTime(t); void type; });
  cleanups.push(off);
  cleanups.push(() => { if (T.wave) T.wave.destroy(); });
  const onResize = () => drawWaveNow();
  window.addEventListener("resize", onResize);
  cleanups.push(() => window.removeEventListener("resize", onResize));

  // ---------- jobs ----------
  async function toggleRender() {
    const running = S.job && (S.job.status === "queued" || S.job.status === "running");
    if (running) { try { await api.post(`/api/jobs/${S.job.id}/cancel`); } catch (e) { toast(e.message, "error"); } return; }
    if (!S.p.script.trim()) { toast("Write or import a script first.", "error"); refs.script.focus(); return; }
    if (S.p.fit_on && !(parseSeconds(S.p.fit_text) >= 3)) { toast("Enter the target length as minutes:seconds, for example 1:30.", "error"); return; }
    try {
      S.job = await api.post("/api/jobs", buildParams());
    } catch (e) { toast(e.message, "error"); return; }
    watch(S.job.id);
    renderTransport();
  }
  function watch(id) {
    if (S.stopWatch) S.stopWatch();
    S.stopWatch = watchJob(id, async (snap) => {
      S.job = snap;
      if (snap.status === "done") {
        try { await openProject(snap.result.id); toast(`Rendered in ${fmtDur(snap.result.stats.render_seconds)}`); } catch (e) { toast(e.message, "error"); }
        (snap.result.warnings || []).forEach((w) => toast(w, "info", 9000));
        S.job = null; renderTransport();
      } else if (snap.status === "error") { toast(snap.error, "error"); S.job = null; renderTransport(); }
      else if (snap.status === "cancelled") { toast("Render cancelled."); S.job = null; renderTransport(); }
      else if (!S.aborted) renderTransport();
    });
  }
  async function openProject(id) {
    S.project = await api.get(`/api/projects/${id}`);
    player.load(S.project.meta);
    if (!S.aborted) { renderRundown(); renderTransport(); }
  }
  refs.openProject = openProject;

  // ---------- keyboard ----------
  const onKey = (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); toggleRender(); }
    else if (e.code === "Space" && !/^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(document.activeElement.tagName) && S.project) { e.preventDefault(); player.toggle(); }
  };
  document.addEventListener("keydown", onKey);
  cleanups.push(() => document.removeEventListener("keydown", onKey));

  // ---------- initial paint ----------
  fillVoiceInsert(refs);
  drawFootNow(); renderRundown(); renderTransport(); analyse();
  if (S.job && (S.job.status === "running" || S.job.status === "queued")) watch(S.job.id);
  if (S.pendingOpen) {
    const id = S.pendingOpen; S.pendingOpen = null;
    try {
      const data = await api.get(`/api/projects/${id}`);
      S.p = fromParams(data.meta); saveDraft();
      S.project = data; player.load(data.meta);
      cleanups.forEach((f) => f());
      return mountStudio(view);        // rebuild the form from the loaded settings
    } catch (e) { toast(e.message, "error"); }
  }
  return () => { S.aborted = true; cleanups.forEach((f) => f()); };
}

function fillVoiceInsert(refs) {
  const names = state.voices.filter((v) => v.kind !== "clone" || true).map((v) => ({ value: v.name, label: v.name }));
  refs.voiceInsert.fill([{ value: "", label: "Voice change…" }, ...names]);
}

// ------------------------------------------------------------------------------------------------
function voiceOptions() {
  const by = (f) => state.voices.filter(f).map((v) => ({ value: v.id, label: v.name }));
  const groups = [
    { group: "Blends", items: by((v) => v.kind === "blend") },
    { group: "US English, female", items: by((v) => v.kind === "kokoro" && v.accent === "US" && v.gender === "female") },
    { group: "US English, male", items: by((v) => v.kind === "kokoro" && v.accent === "US" && v.gender === "male") },
    { group: "British English, female", items: by((v) => v.kind === "kokoro" && v.accent === "UK" && v.gender === "female") },
    { group: "British English, male", items: by((v) => v.kind === "kokoro" && v.accent === "UK" && v.gender === "male") },
    { group: "Cloned voices", items: by((v) => v.kind === "clone") },
  ];
  return groups.filter((g) => g.items.length);
}

function buildSettings(refs) {
  const p = S.p, sums = {};
  const sum = (k, text) => { if (sums[k]) sums[k].textContent = text; };
  const changed = () => { saveDraft(); refs.updateFitHint && refs.updateFitHint(); };
  const redraw = () => { refs.analyseSoon(); };

  // ---- voice ----
  const voiceSel = selectField({ label: "Voice", options: voiceOptions(), value: p.voice, onChange: (v) => { p.voice = v; updVoice(); changed(); } });
  if (![...voiceSel.select.options].some((o) => o.value === p.voice)) { p.voice = state.settings.voice; voiceSel.select.value = p.voice; }
  const hear = h("button", { class: "btn sm", onclick: async () => {
    const sel = refs.script.value.substring(refs.script.selectionStart, refs.script.selectionEnd).trim();
    const first = (p.script.replace(/\[[^\]]*\]|\/\/.*$/gm, "").match(/[^.!?\n]+[.!?]?/) || [""])[0].trim();
    const text = (sel || first || "This is how the voice sounds with your current settings.").slice(0, 400);
    hear.disabled = true; hear.textContent = "Speaking…";
    try {
      const r = await api.post("/api/preview", { text, voice: p.voice, speed: p.speed, eq: p.eq, reaction_strength: p.reaction_strength });
      const a = new Audio(r.url); a.play();
    } catch (e) { toast(e.message, "error"); }
    hear.disabled = false; hear.textContent = "Hear it";
  } }, "Hear it");
  const speed = slider({ label: "Speed", min: 0.6, max: 1.5, step: 0.01, value: p.speed, fmt: (v) => v.toFixed(2) + "×", onInput: (v) => { p.speed = v; updVoice(); changed(); refs.analyseSoon(); } });
  const pauses = slider({ label: "Pauses between sentences", min: 0, max: 2, step: 0.05, value: p.pause_scale, fmt: (v) => v === 1 ? "Natural" : v === 0 ? "None" : v.toFixed(2) + "×", onInput: (v) => { p.pause_scale = v; changed(); refs.analyseSoon(); },
    hint: "[pause] directives in the script are never scaled." });
  const updVoice = () => sum("voice", `${voiceName(p.voice)} · ${p.speed.toFixed(2)}×`);
  const gVoice = group("Voice", "", [h("div", { class: "row" }, h("div", { class: "grow" }, voiceSel), h("div", { style: { paddingTop: "22px" } }, hear)), speed, pauses], true);

  // ---- length ----
  const fitHint = h("span", { class: "hint" });
  refs.fitHint = fitHint;
  const fitText = h("input", { type: "text", value: p.fit_text, "aria-label": "Target length (minutes:seconds)", placeholder: "1:30", disabled: !p.fit_on, oninput: () => { p.fit_text = fitText.value; changed(); updLen(); } });
  const fitBox = checkbox("Fit to a target length", p.fit_on, (v) => { p.fit_on = v; fitText.disabled = !v; changed(); updLen(); });
  const updLen = () => sum("len", p.fit_on ? p.fit_text : "Off");
  const gLen = group("Length", "", [fitBox, h("label", { class: "f" }, h("span", { class: "lab", text: "Target length (m:ss)" }), fitText, fitHint,
    h("span", { class: "hint", text: "Booth adjusts the speaking speed within a natural range, then reports what it reached." }))]);
  const gLength = gLen;

  // ---- sound ----
  const eqSel = selectField({ label: "Tone", options: state.status ? state.status.eq_presets.map((e) => ({ value: e.id, label: `${e.label}. ${e.note}` })) : [{ value: "neutral", label: "Neutral" }], value: p.eq,
    onChange: (v) => { p.eq = v; updSound(); changed(); } });
  const lev = slider({ label: "Level evening", min: 0, max: 1, step: 0.05, value: p.leveler, fmt: (v) => v === 0 ? "Off" : Math.round(v * 100) + "%", onInput: (v) => { p.leveler = v; changed(); },
    hint: "Raises quiet sentences and calms loud ones." });
  const loud = selectField({ label: "Loudness target", options: LOUD, value: p.loudness == null ? "off" : String(p.loudness), onChange: (v) => { p.loudness = v === "off" ? null : +v; updSound(); changed(); } });
  if (!LOUD.some((o) => o.value === String(p.loudness)) && p.loudness != null) loud.fill([...LOUD, { value: String(p.loudness), label: `${p.loudness} LUFS` }]), loud.select.value = String(p.loudness);
  const ceil = selectField({ label: "True-peak ceiling", options: [{ value: "-1", label: "−1.0 dBTP, safe for streaming" }, { value: "-1.5", label: "−1.5 dBTP" }, { value: "-2", label: "−2.0 dBTP, extra headroom" }, { value: "-0.3", label: "−0.3 dBTP, tight" }], value: String(p.ceiling_db),
    onChange: (v) => { p.ceiling_db = +v; changed(); } });
  const updSound = () => sum("sound", `${(state.status?.eq_presets.find((e) => e.id === p.eq) || { label: "Neutral" }).label} · ${p.loudness == null ? "no target" : signed(p.loudness, 0) + " LUFS"}`);
  const react = slider({ label: "Reactions", min: 0, max: 1.5, step: 0.05, value: p.reaction_strength, fmt: (v) => v === 0 ? "Off" : v === 1 ? "Natural" : v < 1 ? `${Math.round(v * 100)}%` : `${Math.round(v * 100)}%, stronger`,
    onInput: (v) => { p.reaction_strength = v; changed(); }, hint: "How strongly tags such as [laughs] or [whisper] change the voice. Off ignores every tag." });
  const gSound = group("Sound", "", [eqSel, lev, loud, ceil, react], true);

  // ---- music ----
  const musicSel = selectField({ label: "Music bed", options: [{ value: "", label: "None" }, ...state.music.map((m) => ({ value: m.id, label: m.label }))], value: p.music_id,
    onChange: (v) => { p.music_id = v; updMusic(); changed(); } });
  if (p.music_id && !state.music.some((m) => m.id === p.music_id)) { p.music_id = ""; musicSel.select.value = ""; }
  const mLevel = slider({ label: "Music level", min: -36, max: -8, step: 1, value: p.music_level, fmt: (v) => v + " dB", onInput: (v) => { p.music_level = v; changed(); } });
  const mDuck = slider({ label: "Dip under speech", min: 0, max: 18, step: 1, value: p.music_duck, fmt: (v) => v ? "−" + v + " dB" : "Off", onInput: (v) => { p.music_duck = v; changed(); } });
  const mIntro = slider({ label: "Music before voice", min: 0, max: 8, step: 0.5, value: p.music_intro, fmt: (v) => v + " s", onInput: (v) => { p.music_intro = v; changed(); } });
  const mOutro = slider({ label: "Music after voice", min: 0, max: 8, step: 0.5, value: p.music_outro, fmt: (v) => v + " s", onInput: (v) => { p.music_outro = v; changed(); } });
  const updMusic = () => sum("music", p.music_id ? (state.music.find((m) => m.id === p.music_id)?.label || "On") : "Off");
  const gMusic = group("Music", "", [musicSel, mLevel, mDuck, mIntro, mOutro]);

  // ---- captions ----
  const capOn = checkbox("Create caption files", p.cap_on, (v) => { p.cap_on = v; updCap(); changed(); });
  const capStyle = selectField({ label: "Style", options: [{ value: "standard", label: "Standard, up to two lines" }, { value: "short", label: "Short, 1 to 3 words (Shorts, Reels)" }, { value: "sentence", label: "Whole sentences" }], value: p.cap_style,
    onChange: (v) => { p.cap_style = v; updCap(); changed(); } });
  const capChars = slider({ label: "Characters per line", min: 20, max: 60, step: 1, value: p.cap_max_chars, fmt: (v) => String(v), onInput: (v) => { p.cap_max_chars = v; changed(); } });
  const capFormats = h("div", { class: "row", style: { gap: "16px" } }, ...[["srt", "SRT"], ["vtt", "VTT"], ["json", "Word timings"], ["txt", "Text"]].map(([k, l]) =>
    checkbox(l, p.cap_formats.includes(k), (v) => { p.cap_formats = v ? [...new Set([...p.cap_formats, k])] : p.cap_formats.filter((x) => x !== k); updCap(); changed(); })));
  const updCap = () => sum("cap", p.cap_on ? `${p.cap_style} · ${p.cap_formats.join(", ").toUpperCase()}` : "Off");
  const gCap = group("Captions", "", [capOn, capStyle, capChars, h("div", {}, h("div", { class: "lab", text: "Files" }), capFormats)]);

  // ---- files ----
  const fmtRow = h("div", { class: "row", style: { gap: "16px" } }, ...[["mp3", "MP3"], ["wav", "WAV"], ["flac", "FLAC"]].map(([k, l]) =>
    checkbox(l, p.formats.includes(k), (v) => { const n = v ? [...new Set([...p.formats, k])] : p.formats.filter((x) => x !== k); if (!n.length) { toast("Keep at least one audio format.", "error"); refreshChecks(); return; } p.formats = n; updFiles(); changed(); })));
  const refreshChecks = () => $$("input", fmtRow).forEach((i, n) => { i.checked = p.formats.includes(["mp3", "wav", "flac"][n]); });
  const kbps = selectField({ label: "MP3 quality", options: [128, 160, 192, 256, 320].map((k) => ({ value: String(k), label: `${k} kbps` })), value: String(p.mp3_kbps), onChange: (v) => { p.mp3_kbps = +v; changed(); } });
  const bits = selectField({ label: "WAV depth", options: [{ value: "16", label: "16-bit" }, { value: "24", label: "24-bit" }], value: String(p.wav_bits), onChange: (v) => { p.wav_bits = +v; changed(); } });
  const updFiles = () => sum("files", p.formats.map((f) => f.toUpperCase()).join(", "));
  const gFiles = group("Files", "", [h("div", {}, h("div", { class: "lab", text: "Audio formats" }), fmtRow), h("div", { class: "cols-2" }, kbps, bits)]);

  const all = [gVoice, gLength, gSound, gMusic, gCap, gFiles];
  const names = ["voice", "len", "sound", "music", "cap", "files"];
  all.forEach((g, i) => { sums[names[i]] = g.querySelector(".sum"); });
  updVoice(); updLen(); updSound(); updMusic(); updCap(); updFiles();
  const reset = h("button", { class: "btn quiet sm", onclick: async () => {
    if (!(await ask({ title: "Reset all settings?", text: "Your script and title stay. Voice, sound, music, captions and file options return to your defaults.", confirm: "Reset" }))) return;
    const keep = { title: p.title, script: p.script }; S.p = Object.assign(defaults(), keep); saveDraft(); location.hash = "#/studio"; location.reload();
  } }, "Reset settings");
  return h("div", {}, h("div", { class: "panel" }, ...all), h("div", { class: "row", style: { marginTop: "10px", justifyContent: "flex-end" } }, reset));
}
