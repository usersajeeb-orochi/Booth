import { api } from "./api.js";
import { h, clear, debounce, pageHead, toast, checkbox } from "./ui.js";

export async function mountPron(view) {
  let entries = (await api.get("/api/pronunciations")).entries;
  const status = h("span", { class: "faint small", text: "Saved" });
  const save = debounce(async () => {
    status.textContent = "Saving…";
    try { entries = (await api.put("/api/pronunciations", { entries })).entries; status.textContent = "Saved"; } catch (e) { status.textContent = ""; toast(e.message, "error"); }
  }, 600);
  const body = h("div");
  const result = h("div", { class: "faint", style: { minHeight: "22px" } });
  const test = h("input", { type: "text", placeholder: "Try a sentence, for example: The CEO of CapCut said AI costs $5 million.", "aria-label": "Test sentence",
    oninput: debounce(async () => {
      if (!test.value.trim()) { result.textContent = ""; return; }
      try { const r = await api.post("/api/analyze", { script: test.value }); clear(result).append(h("span", { class: "faint", text: "Reads as: " }), h("span", { style: { color: "var(--text)" }, text: r.segments.filter((s) => s.kind === "speech").map((s) => s.spoken).join(" ") })); } catch (e) { /* ignore */ }
    }, 300) });
  const add = h("button", { class: "btn", onclick: () => { entries.push({ from: "", to: "", ci: false, on: true }); draw(); body.querySelector(".tr:last-child input")?.focus(); } }, "Add a word");
  clear(view).append(pageHead("Pronunciation", "Tell the voice how to say names, brands and abbreviations. The text is replaced only when it is spoken. Your script and captions keep the original spelling.", status),
    h("div", { class: "panel" }, h("div", { class: "p stack" }, h("label", { class: "f" }, h("span", { class: "lab", text: "Test" }), test), result)),
    h("div", { style: { marginTop: "14px" } }, body), h("div", { class: "row", style: { marginTop: "12px" } }, add), h("div", { class: "view-end" }));

  function draw() {
    clear(body);
    const t = h("div", { class: "table" }, h("div", { class: "tr th cols-pron" }, h("span", { text: "When the script says" }), h("span", { text: "Say it as" }), h("span", { text: "Match case" }), h("span", { text: "On" }), h("span", { text: "" })));
    if (!entries.length) t.append(h("div", { class: "empty", text: "No entries. Add the words your voice gets wrong." }));
    entries.forEach((e, i) => {
      const f = h("input", { type: "text", value: e.from, "aria-label": "Script text", maxLength: 60, oninput: () => { e.from = f.value; save(); } });
      const to = h("input", { type: "text", value: e.to, "aria-label": "Spoken as", maxLength: 120, oninput: () => { e.to = to.value; save(); } });
      t.append(h("div", { class: "tr cols-pron" }, f, to,
        checkbox("", !e.ci, (v) => { e.ci = !v; save(); }),
        checkbox("", e.on !== false, (v) => { e.on = v; save(); }),
        h("button", { class: "btn sm quiet danger", onclick: () => { entries.splice(i, 1); draw(); save(); } }, "Remove")));
    });
    body.append(t);
  }
  draw();
}
