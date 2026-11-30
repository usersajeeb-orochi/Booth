import { api } from "./api.js";
import { state, loadVoices, voiceName } from "./state.js";
import { h, clear, pageHead, toast, ask, slider, selectField, segmented } from "./ui.js";
import { useVoice } from "./studio.js";

const SAMPLE = "The quick brown fox jumps over the lazy dog, and then pauses to catch its breath.";
let current = null;

function say(body) {
  if (current) current.pause();
  const a = new Audio(); current = a;
  return api.post("/api/preview", body).then((r) => { a.src = r.url; return a.play(); });
}

export async function mountVoices(view) {
  let filter = "all";
  const list = h("div");
  const filt = segmented([{ value: "all", label: "All" }, { value: "kokoro", label: "Built-in" }, { value: "blend", label: "Blends" }, { value: "clone", label: "Cloned" }], "all", (v) => { filter = v; drawList(); }, "Filter voices");
  const eqPick = () => state.settings.eq || "neutral";

  function drawList() {
    clear(list);
    const t = h("div", { class: "table" }, h("div", { class: "tr th vrow" }, h("span", { text: "Voice" }), h("span", { class: "hide-sm", text: "Accent" }), h("span", { class: "hide-sm", text: "Gender" }), h("span", { class: "hide-sm", text: "Character" }), h("span", { text: "" })));
    for (const v of state.voices.filter((x) => filter === "all" || x.kind === filter)) {
      const hear = h("button", { class: "btn sm", onclick: async () => {
        hear.disabled = true; hear.textContent = "Speaking…";
        try { await say({ text: SAMPLE, voice: v.id, speed: 1, eq: eqPick() }); } catch (e) { toast(e.message, "error"); }
        hear.disabled = false; hear.textContent = "Hear";
      } }, "Hear");
      t.append(h("div", { class: "tr hover vrow" },
        h("div", {}, h("div", { style: { fontWeight: "600" }, text: v.name }), h("div", { class: "faint small", text: v.kind === "kokoro" ? "Built-in" : v.kind === "blend" ? "Blend" : "Cloned" })),
        h("span", { class: "hide-sm muted", text: v.accent || "–" }), h("span", { class: "hide-sm muted", text: v.gender || "–" }),
        h("span", { class: "hide-sm muted", text: v.note }),
        h("div", { class: "row", style: { gap: "4px", flexWrap: "nowrap", justifyContent: "flex-end" } }, hear,
          h("button", { class: "btn sm", onclick: () => { useVoice(v.id); toast(`${v.name} is now the Studio voice.`); } }, "Use"),
          v.kind === "kokoro" ? null : h("button", { class: "btn sm quiet danger", onclick: async () => {
            if (!(await ask({ title: `Delete “${v.name}”?`, text: v.kind === "clone" ? "The reference recording is removed too." : "Scripts that use this voice will need another one.", confirm: "Delete", danger: true }))) return;
            try { await api.del(`/api/voices/${v.id.replace(":", "/")}`); await loadVoices(); drawList(); fillBlendChoices(); } catch (e) { toast(e.message, "error"); } } }, "Delete"))));
    }
    list.append(t);
  }

  // ---- blend maker ----
  const nameIn = h("input", { type: "text", maxLength: 48, placeholder: "For example: Late-night host", "aria-label": "Blend name" });
  const rowsBox = h("div", { class: "stack", style: { gap: "8px" } });
  let parts = [{ id: "af_heart", w: 60 }, { id: "af_nicole", w: 40 }];
  const kokoro = () => state.voices.filter((v) => v.kind === "kokoro");
  function fillBlendChoices() { drawBlend(); }
  function drawBlend() {
    clear(rowsBox);
    const total = parts.reduce((s, p) => s + p.w, 0) || 1;
    parts.forEach((p, i) => {
      const sel = h("select", { "aria-label": "Voice", onchange: () => { p.id = sel.value; } });
      kokoro().forEach((v) => sel.append(h("option", { value: v.id.slice(7), text: `${v.name} (${v.accent}, ${v.gender})` })));
      sel.value = p.id;
      const pct = h("span", { class: "num muted", style: { textAlign: "right" }, text: Math.round((p.w / total) * 100) + "%" });
      const r = h("input", { type: "range", min: 5, max: 100, step: 5, value: p.w, "aria-label": "Weight", oninput: () => { p.w = +r.value; r.style.setProperty("--p", ((p.w - 5) / 95) * 100 + "%"); refreshPct(); } });
      r.style.setProperty("--p", ((p.w - 5) / 95) * 100 + "%");
      p.pct = pct;
      rowsBox.append(h("div", { class: "blend-row" }, sel, r, pct, parts.length > 1 ? h("button", { class: "btn sm quiet", "aria-label": "Remove voice", onclick: () => { parts.splice(i, 1); drawBlend(); } }, "✕") : h("span")));
    });
  }
  function refreshPct() { const t = parts.reduce((s, p) => s + p.w, 0) || 1; parts.forEach((p) => { if (p.pct) p.pct.textContent = Math.round((p.w / t) * 100) + "%"; }); }
  const asParts = () => Object.fromEntries(parts.map((p) => [p.id, (p.w)])); // duplicates merge below
  const mergedParts = () => { const o = {}; parts.forEach((p) => { o[p.id] = (o[p.id] || 0) + p.w; }); return o; };
  const sampleIn = h("input", { type: "text", value: SAMPLE, maxLength: 300, "aria-label": "Audition text" });
  const hearBlend = h("button", { class: "btn", onclick: async () => {
    hearBlend.disabled = true; hearBlend.textContent = "Speaking…";
    try { await say({ text: sampleIn.value || SAMPLE, voice: "kokoro:af_heart", parts: mergedParts(), speed: 1, eq: eqPick() }); } catch (e) { toast(e.message, "error"); }
    hearBlend.disabled = false; hearBlend.textContent = "Hear this blend";
  } }, "Hear this blend");
  const saveBlend = h("button", { class: "btn primary", onclick: async () => {
    try {
      await api.post("/api/voices/blend", { name: nameIn.value.trim(), parts: mergedParts() });
      await loadVoices(); drawList(); toast(`Saved “${nameIn.value.trim()}”`); nameIn.value = "";
    } catch (e) { toast(e.message, "error"); }
  } }, "Save blend");
  void asParts;
  const blend = h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Make a blend" }), h("span", { class: "faint small", text: "Mix up to six built-in voices into a new one" })),
    h("div", { class: "p stack" }, h("label", { class: "f" }, h("span", { class: "lab", text: "Name" }), nameIn), rowsBox,
      h("div", { class: "row" }, h("button", { class: "btn sm", onclick: () => { if (parts.length < 6) { parts.push({ id: "am_adam", w: 30 }); drawBlend(); } else toast("A blend can mix at most 6 voices."); } }, "Add a voice")),
      h("label", { class: "f" }, h("span", { class: "lab", text: "Audition text" }), sampleIn),
      h("div", { class: "row" }, hearBlend, saveBlend)));

  // ---- clone ----
  const clonePanel = h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Clone a voice" }), h("span", { class: "faint small", text: "Optional add-on" })));
  function drawClone() {
    const body = h("div", { class: "p stack" });
    if (!state.cloneInstalled) {
      body.append(h("div", { class: "callout" }, h("b", { text: "Voice cloning is not installed. " }),
        "Run “Install Voice Clone (optional).bat” in the Booth folder. It adds about 3 GB, then restart Booth. Everything else works without it."));
    }
    const name = h("input", { type: "text", maxLength: 48, placeholder: "Name this voice", "aria-label": "Voice name" });
    const file = h("input", { type: "file", accept: ".wav,.mp3,.flac,.ogg", class: "sr", tabindex: -1 });
    const chosen = h("div", { class: "faint small", text: "No recording chosen" });
    file.addEventListener("change", () => { chosen.textContent = file.files[0] ? file.files[0].name : "No recording chosen"; });
    const ex = slider({ label: "Expressiveness", min: 0.25, max: 1.5, step: 0.05, value: 0.5, fmt: (v) => v.toFixed(2), hint: "Higher is more dramatic. 0.5 is neutral." });
    const cfg = slider({ label: "Pacing match", min: 0, max: 1, step: 0.05, value: 0.5, fmt: (v) => v.toFixed(2), hint: "Lower follows the recording’s pace more closely." });
    const add = h("button", { class: "btn primary", disabled: !state.cloneInstalled, onclick: async () => {
      if (!file.files[0]) { toast("Choose a recording first.", "error"); return; }
      const fd = new FormData(); fd.append("name", name.value); fd.append("file", file.files[0]);
      fd.append("exaggeration", ex.querySelector("input").value); fd.append("cfg", cfg.querySelector("input").value);
      add.disabled = true;
      try { const r = await api.upload("/api/voices/clone", fd); await loadVoices(); drawList(); toast(`Added “${r.name}”`); name.value = ""; file.value = ""; chosen.textContent = "No recording chosen"; }
      catch (e) { toast(e.message, "error"); }
      add.disabled = !state.cloneInstalled;
    } }, "Add voice");
    body.append(h("p", { class: "muted", text: "Record 8 to 30 seconds of one person speaking clearly in a quiet room, with no music. Only clone a voice you have permission to use. Cloned audio carries an inaudible watermark." }),
      h("div", { class: "dropzone", tabindex: 0, role: "button", onclick: () => file.click(), onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); file.click(); } } }, "Choose a recording (WAV, MP3, FLAC or OGG)"), file, chosen,
      h("label", { class: "f" }, h("span", { class: "lab", text: "Name" }), name), h("div", { class: "cols-2" }, ex, cfg), h("div", { class: "row" }, add),
      h("p", { class: "faint small", text: "Cloned voices ignore the speed setting and cannot be fitted to a target length." }));
    clonePanel.append(body);
  }

  clear(view).append(pageHead("Voices", "Built-in voices, blends you make, and optional cloned voices. Use one in the Studio, or switch voices mid-script with [voice Name].", filt), list,
    h("div", { class: "cols-2", style: { marginTop: "18px", alignItems: "start" } }, blend, clonePanel), h("div", { class: "view-end" }));
  await loadVoices(); drawList(); drawBlend(); drawClone();
  return () => { if (current) current.pause(); };
}
