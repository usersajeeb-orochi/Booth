// Frame meter. Ctrl+Shift+F toggles it. Reads timing only; writes to the DOM twice a second.
import { h } from "./ui.js";

let box = null, raf = 0, last = 0, frames = 0, slow = 0, worst = 0, since = 0;
function loop(now) {
  if (last) {
    const dt = now - last;
    frames++; if (dt > 20) slow++; if (dt > worst) worst = dt;
  }
  last = now;
  if (!since) since = now;
  if (now - since >= 500) {
    const fps = Math.round((frames * 1000) / (now - since));
    box.textContent = `${fps} fps\nslowest frame ${worst.toFixed(0)} ms\nframes over 20 ms: ${slow}`;
    frames = slow = worst = 0; since = now;
  }
  raf = requestAnimationFrame(loop);
}
export function toggleFps(on = !box) {
  if (on && !box) { box = h("div", { id: "fps" }); document.body.append(box); last = since = 0; raf = requestAnimationFrame(loop); }
  else if (!on && box) { cancelAnimationFrame(raf); box.remove(); box = null; }
}
window.addEventListener("keydown", (e) => { if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "f") { e.preventDefault(); toggleFps(); } });
if (location.search.includes("fps")) toggleFps(true);
