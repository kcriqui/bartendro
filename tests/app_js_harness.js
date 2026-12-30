// Runs the real static/app.js against a stub page and plays WebSocket messages into it.
// Usage: node app_js_harness.js <app.js> '<json list of steps>'; prints the pop-up after each step.
// Steps: {"msg": {...}} a message from the bot, "drop" the connection is lost and reopened.
const fs = require("fs");
const els = {};
function el(id) {
  if (!els[id]) {
    els[id] = { id, hidden: id === "#overlay" || id === "#toast", textContent: "", innerHTML: "", className: "",
                dataset: {}, style: {}, classList: { toggle() {}, add() {}, remove() {} },
                addEventListener() {}, appendChild() {}, onclick: null };
  }
  return els[id];
}
let reloads = 0;
const sockets = [];
const timers = [];
global.window = { BARTENDRO: { status: { state: "ready", message: "", pouring: null }, metric: true },
                  matchMedia: () => ({ matches: false }), addEventListener() {} };
global.document = { querySelector: (s) => el(s), querySelectorAll: () => [], addEventListener() {},
                    createElement: () => el("tmp" + Math.random()) };
global.location = { protocol: "http:", host: "bot", reload() { reloads++; } };
global.WebSocket = class { constructor() { sockets.push(this); } };
global.fetch = async () => ({ ok: true, json: async () => ({}) });
global.confirm = () => true;
global.setTimeout = (fn, ms) => { timers.push([fn, ms]); return timers.length; };
global.clearTimeout = (i) => { if (i) timers[i - 1] = null; };
eval(fs.readFileSync(process.argv[2], "utf8"));  // it connects its WebSocket as it loads

const out = [];
let ws = sockets[sockets.length - 1];
ws.onopen();
for (const step of JSON.parse(process.argv[3])) {
  if (step === "drop") {
    ws.onclose();
    for (const t of timers.splice(0)) if (t && t[1] <= 10000 && /connect/.test(String(t[0]))) t[0]();
    ws = sockets[sockets.length - 1];
    ws.onopen();
  } else {
    ws.onmessage({ data: JSON.stringify(step.msg) });
  }
  out.push({ shown: !el("#overlay").hidden, title: el("#overlay-title").textContent,
             spinner: !el("#overlay-spinner").hidden, close: !el("#overlay-close").hidden,
             ...(reloads && { reloads }),
             ...(step.msg && step.msg.type === "power" && {
               tag: !el("#power-tag").hidden && el("#power-tag-text").textContent,
               box: !el("#power-warning").hidden && el("#power-text").textContent + el("#power-history").textContent }) });
}
console.log(JSON.stringify(out));
