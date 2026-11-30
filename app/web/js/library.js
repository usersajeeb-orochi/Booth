import { api } from "./api.js";
import { player } from "./player.js";
import { state, voiceName } from "./state.js";
import { h, clear, fmtDate, fmtTime, pageHead, toast, ask, debounce, signed } from "./ui.js";
import { openInStudio } from "./studio.js";
import { goEdit, goTranscribe } from "./handoff.js";

export async function mountLibrary(view) {
  let projects = [], q = "";
  const list = h("div");
  const search = h("input", { type: "search", placeholder: "Search by title", "aria-label": "Search projects", style: { maxWidth: "280px" },
    oninput: debounce(() => { q = search.value.trim().toLowerCase(); draw(); }, 120) });
  clear(view).append(pageHead("Library", "Every render is saved to the output folder. Open one to keep editing, or take its files.", search), list, h("div", { class: "view-end" }));

  async function load() { try { projects = (await api.get("/api/projects")).projects; } catch (e) { toast(e.message, "error"); } draw(); }

  function draw() {
    clear(list);
    const rows = projects.filter((p) => !q || p.title.toLowerCase().includes(q));
    if (!projects.length) {
      list.append(h("div", { class: "table" }, h("div", { class: "empty" }, h("h2", { text: "No voiceovers yet" }),
        h("p", { text: "Anything you render in the Studio is saved here, with its script, settings and captions." }),
        h("a", { class: "btn primary", href: "#/studio" }, "Go to the Studio"))));
      return;
    }
        const head = h("div", { class: "tr th cols-lib" }, h("span", { text: "Title" }), h("span", { class: "hide-md", text: "Created" }), h("span", { text: "Length" }),
      h("span", { class: "hide-md", text: "Voice" }), h("span", { class: "hide-md", text: "LUFS" }), h("span", { text: "" }));
    const table = h("div", { class: "table" }, head);
    if (!rows.length) table.append(h("div", { class: "empty", text: "No projects match that search." }));
    for (const p of rows) {
      const playBtn = h("button", { class: "btn sm", onclick: () => {
        if (player.id === p.id) player.toggle(); else { player.load(p); player.play(); } } }, "Play");
      const paint = () => { playBtn.textContent = player.id === p.id && player.playing ? "Pause" : "Play"; };
      player.on(paint);
      const first = Object.values(p.files)[0];
      table.append(h("div", { class: "tr hover cols-lib" },
        h("div", { style: { minWidth: 0 } }, h("a", { href: "#/studio", style: { color: "var(--text)", fontWeight: "600", textDecoration: "none" }, onclick: (e) => { e.preventDefault(); openInStudio(p.id); }, text: p.title }),
          h("div", { class: "faint small", text: `${p.stats.words} words · ${Object.keys(p.files).join(", ").toUpperCase()}${Object.keys(p.captions).length ? " · captions" : ""}${p.music ? " · music" : ""}` })),
        h("span", { class: "hide-md muted small", text: fmtDate(p.created) }),
        h("span", { class: "num", text: fmtTime(p.stats.duration, false) }),
        h("span", { class: "hide-md muted", text: p.voices.map((v) => v.name).join(", ") }),
        h("span", { class: "hide-md num muted", text: p.stats.lufs == null ? "–" : signed(p.stats.lufs) }),
        h("div", { class: "row", style: { gap: "4px", justifyContent: "flex-end", flexWrap: "nowrap" } }, playBtn,
          h("button", { class: "btn sm", onclick: () => openInStudio(p.id) }, "Open"),
          h("button", { class: "btn sm quiet", onclick: () => goEdit({ project_id: p.id }) }, "Edit"),
          h("button", { class: "btn sm quiet", onclick: () => goTranscribe({ project_id: p.id }) }, "Subtitles"),
          first ? h("a", { class: "btn sm quiet", href: `/api/projects/${p.id}/file/${first}?download=1`, download: "" }, "Download") : null,
          h("a", { class: "btn sm quiet", href: `/api/projects/${p.id}/zip` }, ".zip"),
          h("button", { class: "btn sm quiet", onclick: async () => {
            const t = await ask({ title: "Rename", field: "Title", value: p.title, confirm: "Save" });
            if (t) { try { await api.post(`/api/projects/${p.id}/rename`, { title: t }); load(); } catch (e) { toast(e.message, "error"); } } } }, "Rename"),
          h("button", { class: "btn sm quiet danger", onclick: async () => {
            if (await ask({ title: "Delete this voiceover?", text: `“${p.title}” and all of its files will be removed from the output folder.`, confirm: "Delete", danger: true })) {
              try { if (player.id === p.id) player.unload(); await api.del(`/api/projects/${p.id}`); load(); } catch (e) { toast(e.message, "error"); } } } }, "Delete"))));
    }
    list.append(table);
  }
  await load();
}
