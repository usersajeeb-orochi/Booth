// Updates: the Settings panel, plus a slim bar that appears on every page when an update is ready.
import { api } from "./api.js";
import { state, saveSettings } from "./state.js";
import { h, clear, toast, ask, checkbox, $ } from "./ui.js";

const when = (t) => {
  if (!t) return "not yet";
  const m = Math.round((Date.now() / 1000 - t) / 60);
  return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`;
};

// Close Booth with the "restart" code, then wait for the new one and reload this page.
export async function restartToUpdate(version) {
  const ok = await ask({ title: `Restart and update to ${version}?`, text: "Booth closes for a few seconds and opens again on the new version. Your projects, voices and settings stay as they are.", confirm: "Restart and update" });
  if (!ok) return;
  try { await api.post("/api/update/restart"); } catch (e) { toast(e.message, "error"); return; }
  const cover = h("div", { class: "update-cover", role: "alert" }, h("b", { text: "Updating Booth…" }), h("span", { class: "muted", text: "This page reloads by itself. If the first start of the new version fails, Booth goes back to the old one." }));
  document.body.append(cover);
  let wentDown = false;
  const t0 = Date.now();
  const tick = async () => {
    try {
      const r = await fetch("/api/ping", { cache: "no-store" });
      if (r.ok && wentDown) { location.reload(); return; }
      if (r.ok && Date.now() - t0 > 20000) { cover.remove(); toast("Booth did not restart. Close it and open Start Booth.bat.", "error"); return; }
    } catch (e) { wentDown = true; }
    if (Date.now() - t0 > 240000) { cover.textContent = "Booth did not come back. Open Start Booth.bat to start it."; return; }
    setTimeout(tick, 1000);
  };
  setTimeout(tick, 1200);
}

export function updatePanel() {
  const head = h("div", { class: "panel-head" });
  const body = h("div", { class: "p stack" });
  const panel = h("div", { class: "panel" }, head, body);
  let st = null, timer = null;

  const refresh = async () => { try { st = await api.get("/api/update"); } catch (e) { return; } draw(); };
  const act = async (path) => { try { st = await api.post(path); draw(); } catch (e) { toast(e.message, "error"); } };

  function draw() {
    if (!panel.isConnected && timer) { clearInterval(timer); timer = null; return; }
    clear(head).append(h("h2", { text: "Updates" }), h("span", { class: "faint small", text: `Booth ${st.current}` }));
    const lines = [];
    const btns = [];
    if (st.phase === "downloading") {
      lines.push(h("div", {}, `Downloading ${st.latest || "the update"}… ${Math.round(st.progress * 100)}%`),
        h("div", { class: "meter" }, h("i", { style: { width: `${Math.round(st.progress * 100)}%` } })));
    } else if (st.ready) {
      lines.push(h("div", { class: "ok", text: `Booth ${st.ready} is ready to install.` }));
      if (st.ready_notes) lines.push(h("pre", { class: "relnotes", text: st.ready_notes }));
      btns.push(st.can_restart
        ? h("button", { class: "btn primary", onclick: () => restartToUpdate(st.ready) }, "Restart and update")
        : h("span", { class: "muted", text: "Close Booth and open Start Booth.bat to finish the update." }));
    } else if (st.available) {
      lines.push(h("div", { text: `Booth ${st.latest} is available.` }));
      if (st.notes) lines.push(h("pre", { class: "relnotes", text: st.notes }));
      if (st.latest_failed_before) lines.push(h("div", { class: "faint small", text: "This version failed to start on this computer before, so it is not downloaded automatically." }));
      btns.push(h("button", { class: "btn primary", onclick: () => act("/api/update/download") }, "Download update"));
    } else if (st.latest) {
      lines.push(h("div", { text: "Booth is up to date." }));
    } else if (st.checked && !st.error) {
      lines.push(h("div", { text: "No published version was found." }));
    }
    if (st.error) lines.push(h("div", { class: "callout err", text: st.error }));
    const failed = Object.keys(st.failed || {});
    if (failed.length) lines.push(h("div", { class: "faint small", text: `Went back from ${failed.join(", ")} after it failed to start.` }));
    btns.push(h("button", { class: "btn", disabled: st.phase === "checking" || st.phase === "downloading", onclick: async () => { await act("/api/update/check"); } }, st.phase === "checking" ? "Checking…" : "Check now"));
    clear(body).append(...lines,
      h("div", { class: "row" }, ...btns, h("span", { class: "faint small", text: `Last checked ${when(st.checked)}` })),
      checkbox("Check for updates and download them in the background", st.auto, async (v) => { try { await saveSettings({ auto_update: v }); st.auto = v; } catch (e) { toast(e.message, "error"); } }),
      h("div", { class: "faint small", text: `Updates come from github.com/${st.repo}. Each download is checked against a checksum before use, only Booth's program files are replaced, and nothing happens until you restart.` }));
  }

  clear(head).append(h("h2", { text: "Updates" }));
  clear(body).append(h("div", { class: "muted", text: "Loading…" }));
  refresh();
  timer = setInterval(() => { if (st && (st.phase !== "idle")) refresh(); else if (!panel.isConnected) { clearInterval(timer); timer = null; } }, 1000);
  return panel;
}

// A thin bar under the top of the page when a downloaded update is waiting (or a new one can be downloaded).
export function startUpdateBar() {
  const bar = h("div", { class: "update-bar", hidden: "" });
  document.body.prepend(bar);
  let dismissed = "";
  const draw = async () => {
    let st;
    try { st = await api.get("/api/update"); } catch (e) { return; }
    const key = st.ready || (st.available ? st.latest : "");
    if (!key || dismissed === key) { bar.hidden = true; return; }
    clear(bar).append(
      h("span", { text: st.ready ? `Booth ${st.ready} is ready.` : `Booth ${st.latest} is available.` }),
      st.ready && st.can_restart ? h("button", { class: "btn sm primary", onclick: () => restartToUpdate(st.ready) }, "Restart and update")
        : h("a", { class: "btn sm", href: "#/settings" }, st.ready ? "Details" : "Download in Settings"),
      h("button", { class: "btn sm quiet", "aria-label": "Dismiss", onclick: () => { dismissed = key; bar.hidden = true; } }, "Later"));
    bar.hidden = false;
  };
  draw();
  setInterval(draw, 60000);
  window.addEventListener("hashchange", () => { if (!bar.hidden) return; draw(); });
}
