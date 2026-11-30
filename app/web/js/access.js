// Settings > "Connect Claude": API key, ready-to-paste setup for Claude Desktop, Claude Code and other programs.
import { api } from "./api.js";
import { h, clear, toast, ask, segmented } from "./ui.js";

async function copy(text, what) {
  try { await navigator.clipboard.writeText(text); toast(`${what} copied.`); }
  catch { toast("Your browser blocked copying. Select the text and copy it yourself.", "error"); }
}

const codeBlock = (text, what) => h("div", { class: "codebox" },
  h("pre", { text }),
  h("button", { class: "btn small", type: "button", onclick: () => copy(text, what) }, "Copy"));

export function accessPanel() {
  const head = h("div", { class: "panel-head" }, h("h2", { text: "Connect Claude" }));
  const body = h("div", { class: "p stack" });
  const panel = h("div", { class: "panel" }, head, body);
  let info = null, shown = false, tab = "desktop";

  const act = async (path, okMsg) => {
    try { info = await api.post(path); shown = false; draw(); if (okMsg) toast(okMsg); }
    catch (e) { toast(e.message, "error"); }
  };

  function tabs() {
    const k = info.key, launch = info.launch;
    const desktopJson = JSON.stringify({ mcpServers: { booth: launch } }, null, 2);
    const q = (s) => `"${s.replace(/"/g, '\\"')}"`;
    const code = `claude mcp add booth -e BOOTH_HOME=${q(launch.env.BOOTH_HOME)} -e PYTHONPATH=${q(launch.env.PYTHONPATH)} -- ${q(launch.command)} -m app mcp`;
    const codeHttp = `claude mcp add --transport http booth ${info.mcp_url} --header "Authorization: Bearer ${k}"`;
    const curl = `curl -H "Authorization: Bearer ${k}" ${info.base_url}/api/voices`;
    if (tab === "desktop") return [
      h("p", { class: "muted", text: "Double-click Connect Claude.bat in the Booth folder, then quit Claude Desktop completely and open it again. Booth starts by itself when Claude first uses it. Or add this by hand to Claude Desktop's config file:" }),
      codeBlock(desktopJson, "Config")];
    if (tab === "code") return [
      h("p", { class: "muted", text: "Run this once in a terminal. Booth starts by itself when Claude Code uses it:" }), codeBlock(code, "Command"),
      h("p", { class: "muted", text: "Or connect to this running Booth over HTTP:" }), codeBlock(codeHttp, "Command")];
    return [
      h("p", { class: "muted" }, "Send the key as ", h("code", { text: "Authorization: Bearer <key>" }), ". Every Booth feature is under ", h("code", { text: `${info.base_url}/api/` }), "; the Claude tool endpoint is ", h("code", { text: info.mcp_url }), "."),
      codeBlock(curl, "Command")];
  }

  function draw() {
    clear(head).append(h("h2", { text: "Connect Claude" }), h("span", { class: info && info.enabled ? "ok small" : "faint small", text: info && info.enabled ? "On" : "Off" }));
    if (!info) { clear(body).append(h("div", { class: "muted", text: "Loading..." })); return; }
    if (!info.enabled) {
      clear(body).append(
        h("p", { class: "muted", text: "Let Claude use Booth on this computer: speak scripts, make subtitles, add reactions and edit audio from a chat. Turning this on creates a private API key. Nothing leaves your computer." }),
        h("div", { class: "row" }, h("button", { class: "btn primary", onclick: () => act("/api/access/enable", "API access is on.") }, "Turn on")));
      return;
    }
    const input = h("input", { type: "text", readonly: "", value: shown ? info.key : info.masked, "aria-label": "API key", class: "mono" });
    const env = info.source === "environment";
    const seg = segmented([{ value: "desktop", label: "Claude Desktop" }, { value: "code", label: "Claude Code" }, { value: "other", label: "Other programs" }], tab, (v) => { tab = v; draw(); }, "Connect with");
    clear(body).append(
      h("div", {}, h("div", { class: "lab", text: "API key" }),
        h("div", { class: "row", style: { gap: "8px" } }, input,
          h("button", { class: "btn", onclick: () => { shown = !shown; draw(); } }, shown ? "Hide" : "Show"),
          h("button", { class: "btn", onclick: () => copy(info.key, "Key") }, "Copy"))),
      h("div", {}, h("div", { class: "lab", text: "Connect with" }), seg),
      ...tabs(),
      h("div", {}, h("div", { class: "lab", text: "Files for Claude" }),
        h("p", { class: "muted", text: "Claude reads audio from the inbox folder and saves edited audio to the exports folder. Voiceovers are in the output folder as usual." }),
        h("div", { class: "muted small" }, "Inbox: ", h("code", { text: info.inbox })), h("div", { class: "muted small" }, "Exports: ", h("code", { text: info.exports }))),
      h("p", { class: "faint small", text: "Claude in the browser (claude.ai) cannot reach a program on your computer. Use Claude Desktop or Claude Code. Anyone with the key can use Booth's voices and edit its files, so keep it private." }),
      h("div", { class: "row" },
        env ? h("span", { class: "faint small", text: "The key comes from the BOOTH_API_KEY environment variable." }) : [
          h("button", { class: "btn", onclick: async () => { if (await ask({ title: "Make a new key?", text: "The old key stops working. Claude Desktop keeps working because it reads the new key by itself; anything else you set up needs the new key.", confirm: "New key" })) act("/api/access/regenerate", "New key created."); } }, "New key"),
          h("button", { class: "btn danger", onclick: async () => { if (await ask({ title: "Turn API access off?", text: "Claude and other programs lose access until you turn it on again.", confirm: "Turn off", danger: true })) act("/api/access/disable", "API access is off."); } }, "Turn off")]));
  }

  draw();
  api.get("/api/access").then((r) => { info = r; draw(); }).catch((e) => { clear(body).append(h("div", { class: "muted", text: e.message })); });
  return panel;
}
