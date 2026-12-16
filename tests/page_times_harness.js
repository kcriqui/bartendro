// Runs the real static/app.js against a stub page and a stub of the browser's clock.
// Usage: node page_times_harness.js <app.js> '<json setup>'
//   path:      the page's address;  admin: does the page have the readout (Admin pages do)
//   nav:       the browser's navigation entry {responseStart, type}, or null for a browser too old for one
//   timing:    performance.timing for such a browser {navigationStart, responseStart}
//   origin:    when the page was asked for, by the wall clock (performance.timeOrigin)
//   drawn:     when the page was first drawn (first-contentful-paint), or null if the browser doesn't say
//   drawnLate: how many times the page looks before the browser reports it
//   frame:     performance.now() at the first frame after the page loaded
//   before:    what the tab's storage held: {times: [...], pressed: wall-clock time of the last press}
//   storage:   false = the browser refuses storage (private browsing)
//   press:     a press on this page at this wall-clock time, after it loaded
// Prints {kept, pressed: the storage afterwards, shown: is the readout visible, now: its first line,
// rows: its table}.
const fs = require("fs");
const { path = "/", admin = false, nav = { responseStart: 0, type: "navigate" }, timing = null, origin = 0,
        drawn = null, drawnLate = 0, frame = 0, before = {}, storage = true, press = null } = JSON.parse(process.argv[3]);
const els = {};
function el(id) {
  if (id.startsWith("#page-times") && !admin) return null;
  if (!els[id]) {
    els[id] = { id, hidden: true, textContent: "", className: "", dataset: {}, style: {}, rows: [],
                classList: { toggle() {}, add() {}, remove() {} }, addEventListener() {}, appendChild() {}, onclick: null,
                insertRow() {
                  const row = { cells: [], insertCell() { const c = { textContent: "" }; this.cells.push(c); return c; } };
                  this.rows.push(row);
                  return row;
                } };
    Object.defineProperty(els[id], "innerHTML", { set(v) { if (v === "") this.rows = []; }, get() { return ""; } });
  }
  return els[id];
}
const held = {};
if (before.times) held["bartendro-page-times"] = JSON.stringify(before.times);
if (before.pressed) held["bartendro-pressed"] = JSON.stringify(before.pressed);
global.sessionStorage = {
  getItem(k) { if (!storage) throw new Error("refused"); return k in held ? held[k] : null; },
  setItem(k, v) { if (!storage) throw new Error("refused"); held[k] = v; },
};
let looks = 0, onLoad = null, onPress = null;
const queue = [];
const performance = { now: () => frame };
if (nav || drawn !== null) {
  performance.timeOrigin = origin;
  performance.getEntriesByType = (type) => {
    if (type === "navigation") return nav ? [nav] : [];
    if (type !== "paint" || drawn === null || looks++ < drawnLate) return [];
    return [{ name: "first-paint", startTime: drawn - 1 }, { name: "first-contentful-paint", startTime: drawn }];
  };
}
if (timing) { performance.timing = timing; performance.navigation = { type: timing.type || 0 }; }
global.window = { BARTENDRO: { status: { state: "ready", message: "", pouring: null }, metric: true }, performance,
                  matchMedia: () => ({ matches: false }),
                  addEventListener(what, fn) { if (what === "load") onLoad = fn; } };
global.document = { readyState: "interactive", querySelector: (s) => el(s), querySelectorAll: () => [],
                    addEventListener(what, fn) { if (what === "pointerdown") onPress = fn; },
                    createElement: () => el("tmp" + Math.random()) };
global.location = { protocol: "http:", host: "bot", pathname: path };
global.WebSocket = class {};
global.fetch = async () => ({ ok: true, json: async () => ({}) });
global.setTimeout = (fn) => { queue.push(fn); return queue.length; };
global.clearTimeout = () => {};
global.requestAnimationFrame = (fn) => queue.push(fn);
eval(fs.readFileSync(process.argv[2], "utf8"));

if (onLoad) onLoad();
for (let i = 0; i < 100 && queue.length; i++) queue.shift()();   // the frame after loading, then each look
if (press !== null && onPress) { Date.now = () => press; onPress(); }
const parsed = (k) => (k in held ? JSON.parse(held[k]) : null);
const box = el("#page-times");
console.log(JSON.stringify({
  kept: parsed("bartendro-page-times"), pressed: parsed("bartendro-pressed"),
  shown: !!box && !box.hidden, now: box ? el("#page-times-now").textContent : null,
  rows: box ? el("#page-times-rows").rows.map((r) => r.cells.map((c) => c.textContent)) : null,
}));
