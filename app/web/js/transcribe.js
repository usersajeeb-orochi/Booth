// Transcribe: audio in, SRT out, then optional automatic reaction tags per cue.
// Perf: rows are plain DOM with content-visibility:auto; typing only mutates the cue object and schedules one save;
// playback highlight touches two class lists per cue change.
import { api, watchJob } from "./api.js";
import { player } from "./player.js";
import { h, clear, fmtTime, fmtDate, fmtDur, pageHead, toast, ask, selectField, segmented, checkbox, debounce, slider } from "./ui.js";
import { handoff, goEdit, isoFromEpoch } from "./handoff.js";
import { setDraft, hasScript } from "./studio.js";

const LAST = "booth.tr.last";
const LANGS = [["en", "English"], ["auto", "Detect automatically"], ["bn", "Bangla"], ["hi", "Hindi"], ["ur", "Urdu"], ["ar", "Arabic"], ["es", "Spanish"], ["fr", "French"],
  ["de", "German"], ["pt", "Portuguese"], ["ru", "Russian"], ["tr", "Turkish"], ["id", "Indonesian"], ["zh", "Chinese"], ["ja", "Japanese"], ["ko", "Korean"]];
const CAP_STYLES = [["standard", "Standard · up to two lines"], ["short", "Short bursts · one to three words"], ["sentence", "Whole sentences · long lines"]];
const AUDIO_ACCEPT = ".wav,.mp3,.m4a,.aac,.flac,.ogg,.oga,.opus,.webm,.mp4,.mov,.mkv,.wma,.aiff,.aif";
const lsGet = (k) => { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } };

const fmtMs = (t) => { t = Math.max(0, t || 0); const m = Math.floor(t / 60); return `${m}:${(t - m * 60).toFixed(2).padStart(5, "0")}`; };
function parseT(txt) {
  const m = String(txt).trim().replace(",", ".").match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/);
  return m ? (m[1] ? +m[1] * 60 : 0) + +m[2] : null;
}

let catalog = null;
async function loadCatalog() { if (!catalog) catalog = await api.get("/api/reactions"); return catalog; }

export async function mountTranscribe(view) {
  const root = h("div");
  clear(view).append(pageHead("Transcribe", "Turn speech into subtitles, then let Booth suggest reactions such as laughs, sighs and whispers for each line."),
    root, h("div", { class: "view-end" }));
  const offs = [];
  let alive = true;
  const teardown = () => { while (offs.length) { try { offs.pop()(); } catch (e) { /* ignore */ } } };

  // ------------------------------------------------------------------ setup
  async function setup(source = null) {
    teardown(); player.unload(); lsSet(LAST, "");
    let models = { installed: true, models: [] };
    try { models = await api.get("/api/transcribe/models"); } catch (e) { /* shown below */ }
    if (!alive) return;
    let file = null;                      // File chosen here
    let src = source;                     // {edit_id} | {project_id} from another page
    const srcLine = h("div", { class: "faint small", style: { marginTop: "8px" } });
    const paintSrc = () => { srcLine.textContent = file ? `Chosen: ${file.name}` : src ? (src.edit_id ? "Using the audio you are editing." : "Using the voiceover from the Library.") : ""; };
    const input = h("input", { type: "file", accept: AUDIO_ACCEPT, class: "sr", tabindex: -1, onchange: () => { const f = input.files[0]; input.value = ""; if (f) { file = f; src = null; paintSrc(); } } });
    const zone = h("div", { class: "dropzone", tabindex: 0, role: "button", onclick: () => input.click(),
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } },
      ondragover: (e) => { e.preventDefault(); zone.classList.add("over"); }, ondragleave: () => zone.classList.remove("over"),
      ondrop: (e) => { e.preventDefault(); zone.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) { file = f; src = null; paintSrc(); } } },
      "Drop an audio or video file here, or click to choose one", h("div", { class: "faint small", style: { marginTop: "4px" }, text: "WAV, MP3, M4A, FLAC, OGG, MP4, MOV, MKV, WEBM" }));
    paintSrc();

    const modelOpts = models.models.map((m) => ({ value: m.id, label: `${m.label} · ${m.size} · ${m.languages}${m.downloaded ? "" : " · downloads on first use"}` }));
    const model = selectField({ label: "Speech model", options: modelOpts.length ? modelOpts : [{ value: "small.en", label: "Balanced" }], value: models.models.some((m) => m.id === "small.en") ? "small.en" : undefined,
      hint: "Runs on this computer. Bigger models are more accurate and slower." });
    const modelHint = () => { const m = models.models.find((x) => x.id === model.select.value); model.querySelector(".hint").textContent = m ? m.hint + "." : ""; };
    const lang = selectField({ label: "Language", options: LANGS.map((l) => ({ value: l[0], label: l[1] })), value: "en",
      onChange: (v) => { if (v !== "en" && model.select.value.endsWith(".en")) { model.select.value = "small"; modelHint(); toast("Switched to the multilingual model for that language."); } } });
    model.select.addEventListener("change", () => { modelHint(); if (model.select.value.endsWith(".en") && lang.select.value !== "en") lang.select.value = "en"; });
    modelHint();
    const style = selectField({ label: "Caption style", options: CAP_STYLES.map((c) => ({ value: c[0], label: c[1] })), value: "standard" });
    const chars = slider({ label: "Characters per line", min: 20, max: 60, step: 1, value: 42 });
    const lines = segmented([{ value: 1, label: "1 line" }, { value: 2, label: "2 lines" }], 2, (v) => { nLines = v; }, "Lines per caption");
    let nLines = 2;

    const go = h("button", { class: "btn primary", onclick: async () => {
      if (!file && !src) { toast("Choose an audio file first.", "error"); return; }
      const fd = new FormData();
      if (file) fd.append("file", file); else for (const [k, v] of Object.entries(src)) fd.append(k, v);
      fd.append("model", model.select.value); fd.append("language", lang.select.value); fd.append("style", style.select.value);
      fd.append("max_chars", String(chars.querySelector("input").value)); fd.append("max_lines", String(nLines));
      go.disabled = true;
      try { const job = await api.upload("/api/transcribe", fd); running(job); } catch (e) { toast(e.message, "error"); go.disabled = false; }
    } }, "Transcribe");

    const impIn = h("input", { type: "file", accept: ".srt,.vtt", class: "sr", tabindex: -1, onchange: async () => {
      const f = impIn.files[0]; impIn.value = ""; if (!f) return;
      const fd = new FormData(); fd.append("file", f);
      try { const t = await api.upload("/api/transcripts/import", fd); lsSet(LAST, t.id); await editor(t); } catch (e) { toast(e.message, "error"); }
    } });

    const list = h("div");
    clear(root).append(
      ...(models.installed ? [] : [h("div", { class: "callout err", style: { marginBottom: "14px" } }, h("b", { text: "Transcription is not installed. " }), "Run Install.bat again to add it. You can still import an existing SRT or VTT file below.")]),
      h("div", { class: "cols-2" },
        h("div", { class: "panel" }, h("div", { class: "p" }, zone, input, srcLine)),
        h("div", { class: "panel" }, h("div", { class: "p stack" }, model, lang, style, chars, h("div", {}, h("div", { class: "lab" }, h("span", { text: "Lines per caption" })), lines),
          h("div", { class: "row" }, go, h("button", { class: "btn", onclick: () => impIn.click() }, "Import SRT or VTT"), impIn)))),
      h("p", { class: "faint small", style: { margin: "10px 0 18px", maxWidth: "74ch" }, text: "The first run with a model downloads it once. After that everything works offline. Long recordings can take a while on a CPU: a base model is usually faster than the recording itself." }),
      list);
    if (!models.installed) go.disabled = true;

    try {
      const { transcripts } = await api.get("/api/transcripts");
      if (!alive || !transcripts.length) return;
      const table = h("div", { class: "table" }, h("div", { class: "tr th cols-edit" }, h("span", { text: "Recent transcripts" }), h("span", { class: "hide-md", text: "Created" }), h("span", { text: "Cues" }), h("span", { text: "" })));
      for (const t of transcripts) {
        table.append(h("div", { class: "tr hover cols-edit" }, h("span", { style: { fontWeight: "600" }, text: t.title }),
          h("span", { class: "hide-md muted small", text: fmtDate(isoFromEpoch(t.created)) }), h("span", { class: "num", text: `${t.cues}` }),
          h("div", { class: "row", style: { gap: "4px", justifyContent: "flex-end", flexWrap: "nowrap" } },
            h("button", { class: "btn sm", onclick: async () => { try { const full = await api.get(`/api/transcripts/${t.id}`); lsSet(LAST, t.id); await editor(full); } catch (e) { toast(e.message, "error"); } } }, "Open"),
            h("button", { class: "btn sm quiet danger", onclick: async () => {
              if (await ask({ title: "Delete this transcript?", text: `“${t.title}” and its audio copy will be removed.`, confirm: "Delete", danger: true })) { try { await api.del(`/api/transcripts/${t.id}`); setup(); } catch (e) { toast(e.message, "error"); } } } }, "Delete"))));
      }
      list.append(table);
    } catch (e) { /* optional */ }
  }

  // ------------------------------------------------------------------ running
  function running(job) {
    teardown();
    const bar = h("i"), what = document.createTextNode("Starting"), detail = h("span");
    const cancel = h("button", { class: "btn sm", onclick: async () => { try { await api.post(`/api/jobs/${job.id}/cancel`); } catch (e) { /* already over */ } } }, "Cancel");
    clear(root).append(h("div", { class: "panel" }, h("div", { class: "p job" },
      h("div", { class: "what" }, what, detail), cancel, h("div", { class: "progress-line", style: { gridColumn: "1 / -1" } }, bar),
      h("p", { class: "faint small", style: { gridColumn: "1 / -1" }, text: "You can leave this page. The job keeps running and the result appears in Recent transcripts." }))));
    const stop = watchJob(job.id, async (j) => {
      if (!alive) return;
      const w = j.status === "queued" ? "Waiting for the engine" : j.stage || "Working";
      if (what.nodeValue !== w) what.nodeValue = w;
      const d = j.eta != null && j.status === "running" ? `  about ${fmtDur(j.eta)} left` : j.detail ? `  ${j.detail}` : "";
      if (detail.textContent !== d) detail.textContent = d;
      bar.style.transform = `scaleX(${Math.max(0, Math.min(1, j.progress || 0))})`;
      if (j.status === "done" && j.result) {
        stop(); try { const t = await api.get(`/api/transcripts/${j.result.id}`); lsSet(LAST, t.id); await editor(t); } catch (e) { toast(e.message, "error"); setup(); }
      } else if (j.status === "error") { stop(); toast(j.error || "Transcription failed.", "error"); setup(); }
      else if (j.status === "cancelled") { stop(); toast("Cancelled."); setup(); }
    });
    offs.push(stop);
  }

  // ------------------------------------------------------------------ editor
  async function editor(t) {
    teardown();
    try { await loadCatalog(); } catch (e) { toast(e.message, "error"); return; }
    if (!alive) return;
    const id = t.id;
    let cues = t.cues, hasAudio = !!t.has_audio, follow = true, stopAt = null, nowIdx = -1, busy = false;
    const rows = [];
    const saveState = h("span", { class: "faint small", text: "" });

    const save = debounce(async () => {
      saveState.textContent = "Saving…";
      try { await api.put(`/api/transcripts/${id}/cues`, { cues }); saveState.textContent = "Saved"; }
      catch (e) { saveState.textContent = "Not saved"; toast(e.message, "error"); }
    }, 700);
    const touch = () => { saveState.textContent = "Edited"; save(); countReact(); };

    // ---- reactions toolbar
    let density = "normal", useAudio = true, keep = false;
    const dens = segmented([{ value: "low", label: "Light" }, { value: "normal", label: "Normal" }, { value: "high", label: "Lively" }], density, (v) => { density = v; }, "How many reactions");
    const audioChk = checkbox("Also listen to loudness and pace", true, (v) => { useAudio = v; });
    if (!hasAudio) { audioChk.input.checked = false; audioChk.input.disabled = true; useAudio = false; }
    const keepChk = checkbox("Keep reactions I set by hand", false, (v) => { keep = v; });
    const countEl = h("span", { class: "muted small num" });
    function countReact() { const n = cues.filter((c) => c.event || c.style).length; countEl.textContent = n ? `${n} of ${cues.length} lines have a reaction` : "No reactions yet"; }
    const reactBtn = h("button", { class: "btn primary", onclick: async () => {
      if (busy) return; busy = true; reactBtn.disabled = true;
      try {
        const r = await api.post(`/api/transcripts/${id}/react`, { density, use_audio: useAudio, keep_existing: keep });
        cues = r.cues; draw(); countReact(); saveState.textContent = "Saved";
        const n = cues.filter((c) => c.event || c.style).length;
        toast(n ? `Added reactions to ${n} lines. Read through them and change anything that does not fit.` : "Nothing in this text called for a reaction. Try Lively.");
      } catch (e) { toast(e.message, "error"); } finally { busy = false; reactBtn.disabled = false; }
    } }, "Add reactions");
    const clearBtn = h("button", { class: "btn", onclick: async () => {
      if (!cues.some((c) => c.event || c.style)) return;
      if (!(await ask({ title: "Remove all reactions?", text: "The text and timing stay as they are.", confirm: "Remove" }))) return;
      try { const r = await api.post(`/api/transcripts/${id}/clear-reactions`); cues = r.cues; draw(); countReact(); } catch (e) { toast(e.message, "error"); }
    } }, "Remove all");

    // ---- export
    let tagsOn = true;
    const tagsChk = checkbox("Include reaction tags in SRT, VTT and TXT", true, (v) => { tagsOn = v; });
    const dlLink = (label, fmt) => h("button", { class: "btn sm", onclick: async () => {
      await flush();
      const a = h("a", { href: `/api/transcripts/${id}/export?fmt=${fmt}&tags=${tagsOn ? 1 : 0}&gaps=1`, download: "" }); document.body.append(a); a.click(); a.remove(); } }, label);
    async function flush() { if (saveState.textContent === "Edited") { try { await api.put(`/api/transcripts/${id}/cues`, { cues }); saveState.textContent = "Saved"; } catch (e) { /* the export will use the last saved copy */ } } }
    const toStudio = h("button", { class: "btn primary", onclick: async () => {
      await flush();
      try {
        const res = await fetch(`/api/transcripts/${id}/export?fmt=script&tags=1&gaps=1`);
        if (!res.ok) throw new Error("Could not build the script.");
        const text = await res.text();
        if (hasScript() && !(await ask({ title: "Replace the Studio script?", text: "The script in the Studio editor will be replaced with this transcript, reaction tags included.", confirm: "Replace" }))) return;
        setDraft(text, t.title); location.hash = "#/studio";
      } catch (e) { toast(e.message, "error"); }
    } }, "Send to Studio");

    // ---- resegment
    const reseg = hasAudio ? h("button", { class: "btn", onclick: async () => {
      const st = await pickStyle();
      if (!st) return;
      try { const r = await api.post(`/api/transcripts/${id}/resegment`, st); cues = r.cues; draw(); countReact(); toast("Captions re-split. Reactions were cleared."); } catch (e) { toast(e.message, "error"); }
    } }, "Re-split captions") : null;
    function pickStyle() {
      return new Promise((resolve) => {
        const dlg = h("dialog"); let res = null;
        const style = selectField({ label: "Caption style", options: CAP_STYLES.map((c) => ({ value: c[0], label: c[1] })), value: t.opts && t.opts.style || "standard" });
        const chars = slider({ label: "Characters per line", min: 20, max: 60, step: 1, value: (t.opts && t.opts.max_chars) || 42 });
        const form = h("form", { method: "dialog" }, h("h2", { text: "Re-split captions" }),
          h("p", { class: "muted", text: "Builds the lines again from the recognised words. Your text edits and reactions on these lines are replaced." }), style, chars,
          h("div", { class: "actions" }, h("button", { class: "btn quiet", type: "button", onclick: () => dlg.close() }, "Cancel"), h("button", { class: "btn primary", type: "submit" }, "Re-split")));
        form.addEventListener("submit", () => { res = { style: style.select.value, max_chars: +chars.querySelector("input").value, max_lines: (t.opts && t.opts.max_lines) || 2 }; });
        dlg.addEventListener("close", () => { dlg.remove(); resolve(res); });
        dlg.append(form); document.body.append(dlg); dlg.showModal();
      });
    }

    const closeBtn = h("button", { class: "btn quiet", onclick: () => setup() }, "Close");
    const editAudio = hasAudio ? h("button", { class: "btn quiet", onclick: () => goEdit({ transcript_id: id }) }, "Edit audio") : null;

    // ---- the cue list
    const body = h("div", { class: "cues" });
    const evOpts = [{ value: "", label: "No sound" }, ...catalog.events.map((e) => ({ value: e.name, label: e.label }))];
    const stOpts = [{ value: "", label: "Normal delivery" }, ...catalog.styles.map((e) => ({ value: e.name, label: e.label }))];
    const opt = (list) => list.map((o) => h("option", { value: o.value, text: o.label }));

    function rowFor(c, i) {
      const ts = h("input", { type: "text", class: "num t", value: fmtMs(c.start), "aria-label": `Line ${i + 1} start`, onchange: () => {
        const v = parseT(ts.value); if (v == null || v >= c.end) { ts.value = fmtMs(c.start); return; } c.start = v; ts.value = fmtMs(v); touch(); } });
      const te = h("input", { type: "text", class: "num t", value: fmtMs(c.end), "aria-label": `Line ${i + 1} end`, onchange: () => {
        const v = parseT(te.value); if (v == null || v <= c.start) { te.value = fmtMs(c.end); return; } c.end = v; te.value = fmtMs(v); touch(); } });
      const play = h("button", { class: "btn sm quiet", disabled: !hasAudio, onclick: () => { player.seek(c.start); stopAt = c.end; player.play(); } }, "Play");
      const ta = h("textarea", { rows: Math.max(1, Math.min(3, c.text.split("\n").length)), spellcheck: true, "aria-label": `Line ${i + 1} text`, value: c.text, oninput: () => { c.text = ta.value; touch(); } });
      const why = h("div", { class: "faint small", text: c.reason || "" });
      const ev = h("select", { "aria-label": `Line ${i + 1} sound` }, opt(evOpts)); ev.value = c.event || "";
      const st = h("select", { "aria-label": `Line ${i + 1} delivery` }, opt(stOpts)); st.value = c.style || "";
      const manual = () => { c.reason = ""; why.textContent = ""; touch(); };
      ev.addEventListener("change", () => { c.event = ev.value || null; manual(); });
      st.addEventListener("change", () => { c.style = st.value || null; manual(); });
      const split = h("button", { class: "btn sm quiet", onclick: () => {
        const p = ta.selectionStart; if (!p || p >= ta.value.length) { toast("Click inside the text where the line should split, then press Split.", "error"); return; }
        const a = ta.value.slice(0, p).trim(), b = ta.value.slice(p).trim(); if (!a || !b) return;
        const mid = c.start + (c.end - c.start) * (p / ta.value.length);
        cues.splice(i, 1, { ...c, text: a, end: mid, style: c.style }, { start: mid, end: c.end, text: b, event: null, style: c.style, reason: "" });
        touch(); draw();
      } }, "Split");
      const merge = i < cues.length - 1 ? h("button", { class: "btn sm quiet", onclick: () => {
        const n = cues[i + 1]; c.text = `${c.text} ${n.text}`.trim(); c.end = n.end; c.event = c.event || n.event; c.style = c.style || n.style; cues.splice(i + 1, 1); touch(); draw(); } }, "Join next") : null;
      const del = h("button", { class: "btn sm quiet danger", onclick: () => { cues.splice(i, 1); touch(); draw(); } }, "Delete");
      const el = h("div", { class: "cue" },
        h("div", { class: "ct" }, ts, te, play),
        h("div", { class: "cb" }, ta, why, h("div", { class: "row", style: { gap: "2px" } }, split, merge, del)),
        h("div", { class: "cr" }, ev, st));
      el.addEventListener("click", (e) => { if (e.target === el && hasAudio) { player.seek(c.start); } });
      return el;
    }
    function draw() {
      const frag = document.createDocumentFragment();
      rows.length = 0; nowIdx = -1;
      cues.forEach((c, i) => { const el = rowFor(c, i); rows.push(el); frag.append(el); });
      clear(body);
      if (!cues.length) body.append(h("div", { class: "empty" }, h("h2", { text: "No lines" }), h("p", { text: "Nothing was recognised in this audio. Try a bigger model or a different language." })));
      body.append(frag);
    }

    // ---- playback highlight
    function findCue(time) {
      let lo = 0, hi = cues.length - 1, ans = -1;
      while (lo <= hi) { const m = (lo + hi) >> 1; if (cues[m].start <= time) { ans = m; lo = m + 1; } else hi = m - 1; }
      return ans >= 0 && time <= cues[ans].end + 0.15 ? ans : -1;
    }
    if (hasAudio) {
      player.setSource(`/api/transcripts/${id}/audio`, `tr:${id}`);
      offs.push(player.on((time) => {
        if (stopAt != null && time >= stopAt) { player.pause(); stopAt = null; }
        const i = findCue(time);
        if (i === nowIdx) return;
        if (nowIdx >= 0 && rows[nowIdx]) rows[nowIdx].classList.remove("now");
        nowIdx = i;
        if (i >= 0 && rows[i]) { rows[i].classList.add("now"); if (follow && player.playing) rows[i].scrollIntoView({ block: "center" }); }
      }));
      offs.push(() => { player.pause(); player.unload(); });
    }
    const playAll = hasAudio ? h("button", { class: "btn", onclick: () => { stopAt = null; player.toggle(); } }, "Play or pause") : null;
    const followChk = hasAudio ? checkbox("Follow playback", true, (v) => { follow = v; }) : null;

    clear(root).append(
      h("div", { class: "panel" },
        h("div", { class: "panel-head" }, h("div", { style: { minWidth: 0 } }, h("h2", { text: t.title }), h("div", { class: "faint small num", text: `${fmtTime(t.duration || (cues.length ? cues[cues.length - 1].end : 0), false)} · ${cues.length} lines${t.model ? " · " + t.model : ""}` })),
          h("div", { class: "row", style: { gap: "6px" } }, editAudio, closeBtn)),
        h("div", { class: "p stack" },
          h("div", { class: "row", style: { gap: "14px" } }, h("b", { text: "Reactions" }), dens, reactBtn, clearBtn, countEl),
          h("div", { class: "row", style: { gap: "18px" } }, audioChk, keepChk),
          h("p", { class: "faint small", style: { maxWidth: "80ch" }, text: "Reactions are suggestions from keywords, punctuation and, if you allow it, how loud and fast each line was spoken. They are tags like [laughs] or [whispers] that the Studio turns into delivery changes and sounds when you render. Edit any of them below." }))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Export" }), saveState),
        h("div", { class: "p stack" }, h("div", { class: "row", style: { gap: "6px" } }, dlLink("SRT", "srt"), dlLink("VTT", "vtt"), dlLink("TXT", "txt"), dlLink("JSON", "json"), h("span", { class: "grow" }), reseg, toStudio),
          tagsChk, h("p", { class: "faint small", text: "Switch the tags off when the subtitles are only for display. Leave them on if the file will go back through Booth or another tool that understands them." }))),
      h("div", { class: "table", style: { marginTop: "14px" } },
        h("div", { class: "tr th ctoolbar" }, h("span", { class: "grow", text: "Lines" }), playAll, followChk),
        body));
    draw(); countReact();
    offs.push(() => { if (saveState.textContent === "Edited") api.put(`/api/transcripts/${id}/cues`, { cues }).catch(() => {}); });
  }

  // ------------------------------------------------------------------ start
  (async () => {
    if (handoff.transcribe) { const spec = handoff.transcribe; handoff.transcribe = null; await setup(spec); return; }
    const last = lsGet(LAST);
    if (last) { try { const t = await api.get(`/api/transcripts/${last}`); if (alive) { await editor(t); return; } } catch (e) { lsSet(LAST, ""); } }
    if (alive) await setup();
  })();

  return () => { alive = false; teardown(); };
}
