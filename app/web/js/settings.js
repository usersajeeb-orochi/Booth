import { api } from "./api.js";
import { state, saveSettings, loadStatus, applyTheme } from "./state.js";
import { accessPanel } from "./access.js";
import { updatePanel } from "./update.js";
import { h, clear, pageHead, toast, ask, segmented, selectField, checkbox, fmtBytes } from "./ui.js";

export async function mountSettings(view) {
  await loadStatus();
  const s = state.settings, st = state.status;
  const set = async (patch) => { try { await saveSettings(patch); } catch (e) { toast(e.message, "error"); } };

  const theme = segmented([{ value: "system", label: "System" }, { value: "light", label: "Light" }, { value: "dark", label: "Dark" }], s.theme, (v) => { applyTheme(v); set({ theme: v }); }, "Theme");
  const device = segmented([{ value: "auto", label: "Automatic" }, { value: "cpu", label: "CPU only" }, { value: "cuda", label: "GPU" }], s.device, async (v) => { await set({ device: v }); toast("Engine device changed. The model reloads on the next render."); }, "Device");
  const fmts = h("div", { class: "row", style: { gap: "16px" } }, ...[["mp3", "MP3"], ["wav", "WAV"], ["flac", "FLAC"]].map(([k, l]) => checkbox(l, s.formats.includes(k), (v) => {
    const n = v ? [...new Set([...state.settings.formats, k])] : state.settings.formats.filter((x) => x !== k);
    if (n.length) set({ formats: n }); else toast("Keep at least one format.", "error");
  })));
  const openBrowser = checkbox("Open Booth in the browser when it starts", s.open_browser, (v) => set({ open_browser: v }));
  const cacheLimit = selectField({ label: "Keep up to", options: [512, 1024, 2048, 5120, 10240].map((m) => ({ value: String(m), label: m >= 1024 ? `${m / 1024} GB` : `${m} MB` })), value: String(s.cache_limit_mb),
    onChange: (v) => set({ cache_limit_mb: +v }) });
  if (![512, 1024, 2048, 5120, 10240].includes(s.cache_limit_mb)) { cacheLimit.fill([{ value: String(s.cache_limit_mb), label: `${s.cache_limit_mb} MB` }]); }
  const cacheText = h("span", { class: "muted", text: `${st.cache.files} sentences, ${fmtBytes(st.cache.bytes)}` });
  const e = st.engine;

  clear(view).append(pageHead("Settings", "Defaults for new work. The Studio keeps its own copy while you edit."),
    h("div", { class: "stack", style: { maxWidth: "760px" } },
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Appearance" })), h("div", { class: "p" }, theme)),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Speech engine" })), h("div", { class: "p stack" },
        h("div", {}, h("div", { class: "lab", text: "Run on" }), device),
        h("div", { class: "muted" }, e.mock ? "Demo engine (test mode)." : e.kokoro_installed ? `Kokoro ${e.kokoro_loaded ? "is loaded" : "loads on the next render"} on ${e.device}.` : "Kokoro is not installed. Run Install.bat.",
          e.cuda ? ` GPU found: ${e.gpu}.` : " No GPU found, so Booth uses the CPU."),
        e.models_downloaded ? h("div", { class: "faint small", text: "Models and all voices are on this computer. Booth works offline." }) : h("div", { class: "faint small", text: "Models are not fully downloaded yet. Booth downloads what it needs on first use." }),
        h("div", { class: "row" }, h("button", { class: "btn", onclick: async () => { try { await api.post("/api/engine/unload"); toast("Model unloaded. Memory is free."); } catch (err) { toast(err.message, "error"); } } }, "Unload model")))),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Defaults" })), h("div", { class: "p stack" }, h("div", {}, h("div", { class: "lab", text: "Audio formats" }), fmts), openBrowser)),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "Sentence cache" }), cacheText), h("div", { class: "p stack" },
        h("p", { class: "muted", text: "Every spoken sentence is remembered, so changing one line re-speaks only that line." }), cacheLimit,
        h("div", { class: "row" }, h("button", { class: "btn", onclick: async () => {
          if (!(await ask({ title: "Clear the cache?", text: "The next render speaks every sentence again.", confirm: "Clear" }))) return;
          try { const r = await api.post("/api/cache/clear"); cacheText.textContent = `${r.cache.files} sentences, ${fmtBytes(r.cache.bytes)}`; toast(`Freed ${fmtBytes(r.freed)}`); } catch (err) { toast(err.message, "error"); } } }, "Clear cache")))),
      accessPanel(),
      updatePanel(),
      h("div", { class: "panel" }, h("div", { class: "panel-head" }, h("h2", { text: "About" })), h("div", { class: "p stack" },
        h("div", { class: "muted" }, `Booth ${st.version} · Python ${st.python} · ${st.platform}`),
        h("div", { class: "muted small" }, "Output folder: ", h("code", { text: st.output_dir })),
        h("div", { class: "row" }, h("button", { class: "btn danger", onclick: async () => {
          if (await ask({ title: "Quit Booth?", text: "The Booth window closes and the page stops working until you start it again.", confirm: "Quit", danger: true })) {
            try { await api.post("/api/quit"); } catch (err) { /* server is going away */ }
            document.body.textContent = "Booth has stopped. You can close this tab.";
          } } }, "Quit Booth"))))));
}
