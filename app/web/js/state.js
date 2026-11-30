import { api } from "./api.js";

export const state = { settings: {}, voices: [], cloneInstalled: false, music: [], status: null };

export async function loadSettings() { state.settings = await api.get("/api/settings"); return state.settings; }
export async function loadVoices() {
  const r = await api.get("/api/voices");
  state.voices = r.voices; state.cloneInstalled = r.clone_installed;
  return state.voices;
}
export async function loadMusic() { state.music = (await api.get("/api/music")).tracks; return state.music; }
export async function loadStatus() { state.status = await api.get("/api/status"); return state.status; }
export async function saveSettings(patch) { state.settings = await api.put("/api/settings", patch); return state.settings; }

export function voiceName(id) {
  const v = state.voices.find((x) => x.id === id);
  return v ? v.name : (id || "").replace(/^\w+:/, "");
}
export function applyTheme(t) {
  const root = document.documentElement;
  if (t === "light" || t === "dark") root.setAttribute("data-theme", t); else root.removeAttribute("data-theme");
  try { localStorage.setItem("booth.theme", t); } catch (e) { /* ignore */ }
}
