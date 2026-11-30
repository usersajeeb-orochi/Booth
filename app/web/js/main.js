import { api } from "./api.js";
import { state, loadSettings, loadVoices, loadMusic, loadStatus, applyTheme } from "./state.js";
import { $, h, clear, toast } from "./ui.js";
import { mountStudio } from "./studio.js";
import { mountLibrary } from "./library.js";
import { mountVoices } from "./voices.js";
import { mountMusic } from "./music.js";
import { mountEditor } from "./editor.js";
import { mountTranscribe } from "./transcribe.js";
import { mountPron } from "./pron.js";
import { mountSettings } from "./settings.js";
import { mountHelp } from "./help.js";
import { startUpdateBar } from "./update.js";
import "./perf.js";

const ROUTES = [
  { id: "studio", label: "Studio", mount: mountStudio },
  { id: "library", label: "Library", mount: mountLibrary },
  { id: "voices", label: "Voices", mount: mountVoices },
  { id: "edit", label: "Edit audio", mount: mountEditor },
  { id: "transcribe", label: "Transcribe", mount: mountTranscribe },
  { id: "music", label: "Music", mount: mountMusic },
  { id: "pronunciation", label: "Pronunciation", mount: mountPron },
  { id: "settings", label: "Settings", mount: mountSettings },
  { id: "help", label: "Help", mount: mountHelp },
];

let cleanup = null, token = 0;

async function route() {
  const id = (location.hash.replace(/^#\/?/, "") || "studio").split("/")[0];
  const r = ROUTES.find((x) => x.id === id) || ROUTES[0];
  const my = ++token;
  if (cleanup) { try { cleanup(); } catch (e) { /* ignore */ } cleanup = null; }
  for (const a of document.querySelectorAll("#nav a")) a.toggleAttribute("aria-current", a.dataset.id === r.id), a.dataset.id === r.id ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  document.title = `${r.label} · Booth`;
  const view = $("#view");
  view.classList.remove("enter"); void view.offsetWidth; view.classList.add("enter");
  try {
    const c = await r.mount(view);
    if (my !== token) { if (typeof c === "function") c(); return; }
    cleanup = typeof c === "function" ? c : null;
  } catch (e) {
    clear(view).append(h("div", { class: "callout err" }, h("b", { text: "This page could not load. " }), e.message || String(e)));
  }
  window.scrollTo(0, 0);
}

function paintEngine() {
  const el = $("#engine-state"), st = state.status;
  if (!st) return;
  const e = st.engine;
  let line;
  if (e.mock) line = "Demo engine";
  else if (!e.kokoro_installed) line = "Engine not installed";
  else line = e.kokoro_loaded ? "Ready" : "Loading model…";
  clear(el).append(h("div", { class: "state", text: line }), h("div", { text: e.mock ? "Test mode" : `${(e.device || "cpu").toUpperCase()}${e.gpu ? " · " + e.gpu : ""}` }), h("div", { text: `v${st.version}` }));
}

async function boot() {
  const nav = $("#nav");
  for (const r of ROUTES) nav.append(h("a", { href: `#/${r.id}`, "data-id": r.id, text: r.label }));
  try {
    await loadSettings();
    applyTheme(state.settings.theme);
    await Promise.all([loadStatus(), loadVoices(), loadMusic()]);
  } catch (e) {
    clear($("#view")).append(h("div", { class: "callout err" }, h("b", { text: "Cannot reach Booth. " }), "Start it again with Start Booth.bat, then reload this page."));
    return;
  }
  paintEngine();
  startUpdateBar();
  window.addEventListener("hashchange", route);
  await route();
  setInterval(async () => { try { await loadStatus(); paintEngine(); } catch (e) { /* server stopped */ } }, 4000);
}
boot();
