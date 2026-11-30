// Tiny DOM helpers. Text is always set with textContent (never innerHTML), so script content can never run as markup.
export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);   // CSP forbids style attributes
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else if (k in el && k !== "list") { try { el[k] = v; } catch (e) { el.setAttribute(k, v); } }
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
export const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
export const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

export function fmtTime(sec, tenths = true) {
  if (!isFinite(sec) || sec < 0) sec = 0;
  const m = Math.floor(sec / 60), s = sec - m * 60;
  return tenths ? `${m}:${s.toFixed(1).padStart(4, "0")}` : `${m}:${String(Math.floor(s)).padStart(2, "0")}`;
}
export function fmtDur(sec) {
  sec = Math.round(sec);
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60), s = sec % 60;
  return s ? `${m}m ${s}s` : `${m}m`;
}
export function fmtBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`;
  return `${(n / 1073741824).toFixed(2)} GB`;
}
export function fmtDate(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) + ", " +
    d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}
export const signed = (n, d = 1) => (n == null ? "–" : (n < 0 ? "−" : n > 0 ? "+" : "") + Math.abs(n).toFixed(d));

// ---- toasts ----
export function toast(message, kind = "info", ms = 4200) {
  const box = $("#toasts");
  const el = h("div", { class: "toast" + (kind === "error" ? " err" : "") }, h("span", { text: message }),
    h("button", { "aria-label": "Dismiss", onclick: () => el.remove() }, "✕"));
  box.append(el);
  if (kind !== "error") setTimeout(() => el.remove(), ms);
  return el;
}

// ---- dialogs ----
export function ask({ title, text, field, value = "", confirm = "OK", danger = false }) {
  return new Promise((resolve) => {
    const dlg = h("dialog");
    const input = field ? h("input", { type: "text", value, maxLength: 120, "aria-label": field }) : null;
    const form = h("form", { method: "dialog" },
      h("h2", { text: title }),
      text ? h("p", { class: "muted", text }) : null,
      field ? h("label", { class: "f" }, h("span", { class: "lab", text: field }), input) : null,
      h("div", { class: "actions" },
        h("button", { class: "btn quiet", type: "button", onclick: () => { dlg.close(); } }, "Cancel"),
        h("button", { class: "btn " + (danger ? "danger" : "primary"), type: "submit" }, confirm)));
    let result = null;
    form.addEventListener("submit", () => { result = field ? input.value.trim() : true; });
    dlg.addEventListener("close", () => { dlg.remove(); resolve(result); });
    dlg.append(form);
    document.body.append(dlg);
    dlg.showModal();
    if (input) { input.focus(); input.select(); }
  });
}

// ---- form controls (return {el, input}) ----
export function slider({ label, min, max, step, value, fmt = (v) => String(v), onInput, hint }) {
  const out = h("output", { text: fmt(value) });
  const input = h("input", { type: "range", min, max, step, value, "aria-label": label });
  const paint = () => input.style.setProperty("--p", `${((input.value - min) / (max - min)) * 100}%`);
  input.addEventListener("input", () => { paint(); out.textContent = fmt(+input.value); onInput && onInput(+input.value); });
  paint();
  const el = h("label", { class: "f" }, h("span", { class: "lab" }, h("span", { text: label }), out), input,
    hint ? h("span", { class: "hint", text: hint }) : null);
  el.set = (v) => { input.value = v; paint(); out.textContent = fmt(+v); };
  return el;
}
export function selectField({ label, options, value, onChange, hint }) {
  const sel = h("select", { "aria-label": label });
  const fill = (opts) => {
    clear(sel);
    for (const o of opts) {
      if (o.group) {
        const g = h("optgroup", { label: o.group });
        for (const c of o.items) g.append(h("option", { value: c.value, text: c.label }));
        sel.append(g);
      } else sel.append(h("option", { value: o.value, text: o.label }));
    }
  };
  fill(options);
  if (value != null) sel.value = value;
  sel.addEventListener("change", () => onChange && onChange(sel.value));
  const el = h("label", { class: "f" }, h("span", { class: "lab", text: label }), sel, hint ? h("span", { class: "hint", text: hint }) : null);
  el.select = sel; el.fill = fill;
  return el;
}
export function checkbox(label, checked, onChange) {
  const input = h("input", { type: "checkbox", checked: !!checked });
  input.addEventListener("change", () => onChange && onChange(input.checked));
  const el = h("label", { class: "check" }, input, h("span", { text: label }));
  el.input = input;
  return el;
}
export function segmented(options, value, onChange, label) {
  const el = h("div", { class: "seg", role: "radiogroup", "aria-label": label || "" });
  const draw = (v) => $$("button", el).forEach((b) => b.setAttribute("aria-checked", String(b.dataset.v === String(v))));
  for (const o of options) {
    el.append(h("button", { type: "button", role: "radio", "data-v": o.value, text: o.label,
      onclick: () => { draw(o.value); onChange(o.value); } }));
  }
  draw(value);
  el.set = draw;
  return el;
}
export function group(title, summary, bodyEls, open = false) {
  return h("details", { class: "group", open }, h("summary", {}, h("span", { text: title }), h("span", { class: "sum", text: summary || "" })),
    h("div", { class: "body" }, bodyEls));
}
export function pageHead(title, sub, ...actions) {
  return h("div", { class: "page-head" }, h("div", {}, h("h1", { text: title }), sub ? h("p", { text: sub }) : null),
    actions.length ? h("div", { class: "row" }, actions) : null);
}
