// Runs the real static/app.js against a stub page and plays WebSocket messages into it.
// Usage: node app_js_harness.js <app.js> '<json list of steps>'; prints the pop-up after each step.
// Steps: {"msg": {...}} a message from the bot, "drop" the connection is lost and reopened,
// "tap" a button that asks first (data-confirm + data-post), "go" / "close" the pop-up's buttons.
const fs = require("fs");
const els = {};
function el(id) {
  if (!els[id]) {
    els[id] = { id, hidden: id === "#overlay" || id === "#toast", textContent: "", innerHTML: "", className: "",
                dataset: {}, style: {}, classList: { toggle() {}, add() {}, remove() {} },
                appendChild() {}, onclick: null, handlers: {},
                addEventListener(what, fn) { this.handlers[what] = fn; } };
  }
  return els[id];
}
let reloads = 0;
const clicks = [], posted = [];
const sockets = [];
const timers = [];
global.window = { BARTENDRO: { status: { state: "ready", message: "", pouring: null }, metric: true },
                  matchMedia: () => ({ matches: false }), addEventListener() {} };
global.document = { querySelector: (s) => el(s), querySelectorAll: () => [],
                    addEventListener(what, fn) { if (what === "click") clicks.push(fn); },
                    createElement: () => el("tmp" + Math.random()) };
global.location = { protocol: "http:", host: "bot", reload() { reloads++; } };
global.WebSocket = class { constructor() { sockets.push(this); } };
global.fetch = async (url) => { posted.push(url); return { ok: true, json: async () => ({}) }; };
global.confirm = () => false;  // a kiosk browser with JavaScript pop-ups switched off
global.setTimeout = (fn, ms) => { timers.push([fn, ms]); return timers.length; };
global.clearTimeout = (i) => { if (i) timers[i - 1] = null; };
eval(fs.readFileSync(process.argv[2], "utf8"));  // it connects its WebSocket as it loads

const button = { textContent: " Shut down ", dataset: { confirm: "Shut Bartendro down?", post: "/api/pi/shut-down" },
                 click() {
                   const target = { closest: (s) => (s === "[data-confirm]" || s === "[data-post]" ? button : null) };
                   for (const fn of clicks) fn({ target, preventDefault() {} });
                 } };
const out = [];
let ws = sockets[sockets.length - 1];
ws.onopen();
for (const step of JSON.parse(process.argv[3])) {
  if (step === "drop") {
    ws.onclose();
    for (const t of timers.splice(0)) if (t && t[1] <= 10000 && /connect/.test(String(t[0]))) t[0]();
    ws = sockets[sockets.length - 1];
    ws.onopen();
  } else if (step === "tap") {
    button.click();
  } else if (step === "go") {
    el("#overlay-go").onclick();
  } else if (step === "close") {
    el("#overlay-close").handlers.click();
  } else {
    ws.onmessage({ data: JSON.stringify(step.msg) });
  }
  out.push({ shown: !el("#overlay").hidden, title: el("#overlay-title").textContent,
             spinner: !el("#overlay-spinner").hidden, close: !el("#overlay-close").hidden,
             ...(reloads && { reloads }), ...(posted.length && { posted: [...posted] }),
             ...(step.msg && step.msg.type === "power" && {
               tag: !el("#power-tag").hidden && el("#power-tag-text").textContent,
               box: !el("#power-warning").hidden && el("#power-text").textContent + el("#power-history").textContent }) });
}
console.log(JSON.stringify(out));
