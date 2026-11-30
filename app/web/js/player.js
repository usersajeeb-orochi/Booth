// One shared <audio> element, so playback keeps going while you move between pages.
// Frame budget: everything that runs every frame (tick listeners, WaveView.paint) must be O(1) and
// allocate nothing. Expensive work (peak drawing) happens once per size / theme / data change.
import { $ } from "./ui.js";

const audio = new Audio();
audio.preload = "auto";
const listeners = new Set();
let raf = 0;

function tick() {
  const t = audio.currentTime;
  listeners.forEach((fn) => fn(t));
  if (!audio.paused) raf = requestAnimationFrame(tick);
}
function setTally() {
  const t = $("#tally");
  if (t) t.classList.toggle("on", !audio.paused);
}
const emit = (type) => listeners.forEach((f) => f(audio.currentTime, type));
audio.addEventListener("play", () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(tick); setTally(); emit("state"); });
audio.addEventListener("pause", () => { setTally(); emit("state"); });
audio.addEventListener("ended", () => { setTally(); emit("state"); });
audio.addEventListener("seeked", () => emit("seek"));

export const player = {
  id: null,
  src: "",
  on(fn) { listeners.add(fn); return () => listeners.delete(fn); },
  load(meta) {
    if (this.id === meta.id) return;
    this.id = meta.id;
    const fmt = ["mp3", "wav", "flac"].find((f) => meta.files && meta.files[f]);
    this.setSource(fmt ? `/api/projects/${meta.id}/file/${meta.files[fmt]}` : "");
  },
  /** Point the shared player at any URL (used by the editor and the transcriber). */
  setSource(url, key = null) {
    if (key != null) this.id = key;
    if (this.src === url) return;
    this.src = url;
    audio.src = url;
    emit("load");
  },
  unload() { audio.pause(); audio.removeAttribute("src"); audio.load(); this.id = null; this.src = ""; },
  get time() { return audio.currentTime || 0; },
  get duration() { return isFinite(audio.duration) ? audio.duration : 0; },
  get playing() { return !audio.paused; },
  get rate() { return audio.playbackRate; },
  set rate(v) { audio.playbackRate = v; },
  play() { return audio.play().catch(() => {}); },
  pause() { audio.pause(); },
  toggle() { return audio.paused ? this.play() : this.pause(); },
  seek(t) { if (isFinite(t)) audio.currentTime = Math.max(0, t); },
};

// ---- theme colours, read once per theme change instead of once per frame ----
const colors = { base: "#888", accent: "#f60", text: "#000", field: "#fff" };
const colorSubs = new Set();
function readColors() {
  const cs = getComputedStyle(document.documentElement);
  const g = (n, d) => cs.getPropertyValue(n).trim() || d;
  colors.base = g("--text-3", "#888"); colors.accent = g("--accent", "#f60");
  colors.text = g("--text", "#000"); colors.field = g("--field", "#fff");
  colorSubs.forEach((fn) => fn());
}
new MutationObserver(readColors).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", readColors);
readColors();

/**
 * Waveform that costs two drawImage calls per frame.
 *  - two cached layers (idle colour / played colour) are rendered once
 *  - paint(progress) blits the played layer up to the playhead, the idle layer after it
 *  - optional range [t0,t1] (seconds) lets the editor zoom without re-fetching peaks
 */
export class WaveView {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d", { alpha: false });
    this.peaks = null; this.n = 0;
    this.v0 = 0; this.v1 = 1;          // visible fraction of the data
    this.layers = null; this.w = 0; this.h = 0; this.dpr = 1;
    this.last = -1; this.dirty = true; this.progress = 0; this.playhead = true;
    this._raf = 0;
    this.onTheme = () => { this.layers = null; this.invalidate(); };
    colorSubs.add(this.onTheme);
    this.ro = new ResizeObserver(() => { this.layers = null; this.invalidate(); });
    this.ro.observe(canvas);
  }
  destroy() { colorSubs.delete(this.onTheme); this.ro.disconnect(); cancelAnimationFrame(this._raf); }
  setPeaks(peaks) { this.peaks = peaks; this.n = peaks ? peaks.length / 2 : 0; this.layers = null; this.invalidate(); }
  setRange(v0, v1) { this.v0 = Math.max(0, v0); this.v1 = Math.min(1, Math.max(this.v0 + 1e-4, v1)); this.layers = null; this.invalidate(); }
  setProgress(p) { this.progress = p; this.paint(); }
  invalidate() { this.dirty = true; if (!this._raf) this._raf = requestAnimationFrame(() => { this._raf = 0; this.paint(); }); }

  _size() {
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(this.canvas.clientWidth * dpr)), h = Math.max(1, Math.round(this.canvas.clientHeight * dpr));
    if (w !== this.w || h !== this.h || dpr !== this.dpr) { this.w = w; this.h = h; this.dpr = dpr; this.layers = null; }
    if (this.canvas.width !== w || this.canvas.height !== h) { this.canvas.width = w; this.canvas.height = h; }
  }
  _build() {
    const { w, h } = this;
    const make = (color) => {
      const c = document.createElement("canvas"); c.width = w; c.height = h;
      const x = c.getContext("2d");
      x.fillStyle = colors.field; x.fillRect(0, 0, w, h);
      if (this.peaks && this.n) {
        x.fillStyle = color;
        const n = this.n, mid = h / 2, a0 = this.v0 * n, span = (this.v1 - this.v0) * n;
        for (let px = 0; px < w; px++) {
          const a = Math.floor(a0 + (px / w) * span), b = Math.max(a + 1, Math.floor(a0 + ((px + 1) / w) * span));
          let lo = 0, hi = 0;
          for (let i = a; i < b && i < n; i++) { const l = this.peaks[2 * i], u = this.peaks[2 * i + 1]; if (l < lo) lo = l; if (u > hi) hi = u; }
          const y0 = mid - (hi / 100) * mid * 0.95, y1 = mid - (lo / 100) * mid * 0.95;
          x.fillRect(px, y0, 1, Math.max(1, y1 - y0));
        }
      }
      return c;
    };
    this.layers = { idle: make(colors.base), done: make(colors.accent) };
  }
  paint() {
    this._size();
    if (!this.layers) { this._build(); this.dirty = true; }
    const split = this.playhead ? Math.max(0, Math.min(this.w, Math.round(this.progress * this.w))) : 0;
    if (!this.dirty && split === this.last) return;
    this.last = split; this.dirty = false;
    const { ctx, w, h, layers } = this;
    ctx.drawImage(layers.idle, 0, 0);
    if (split > 0) ctx.drawImage(layers.done, 0, 0, split, h, 0, 0, split, h);
    if (this.playhead) { ctx.fillStyle = colors.text; ctx.fillRect(Math.min(split, w - 1), 0, Math.max(1, Math.round(this.dpr)), h); }
  }
}

// Back-compat helper used by older call sites.
const views = new WeakMap();
export function drawWave(canvas, peaks, progress) {
  let v = views.get(canvas);
  if (!v) { v = new WaveView(canvas); views.set(canvas, v); }
  if (v.peaks !== peaks) v.setPeaks(peaks);
  v.setProgress(progress);
}
