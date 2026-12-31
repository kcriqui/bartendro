// Runs the real static/app.js against a stub drink page.
// Usage: node drink_page_harness.js <app.js> '<json: {first, taps, answer, status}>'
//   first:  what the page was sent to open with (the server's first plan, or {error}); null = nothing
//   taps:   the + / - buttons pressed after it opened, as [adjust, dir] pairs
//   answer: what /api/drink/<id>/plan answers (with HTTP `status`) when the page asks
// Prints {asked: the plan addresses fetched, rows: the recipe table, error: the message shown,
// make: is the Pour button enabled} as the page stood after opening and after each tap.
const fs = require("fs");
const { first, taps = [], answer = {}, status = 200 } = JSON.parse(process.argv[3]);
const els = {};
let click = null;  // the drink section's click handler
function el(id) {
  if (!els[id]) {
    els[id] = { id, hidden: id !== ".drink", textContent: "", innerHTML: "", className: "", disabled: false,
                dataset: {}, style: {}, rows: [], classList: { toggle() {}, add() {}, remove() {} },
                addEventListener(what, fn) { if (id === ".drink" && what === "click") click = fn; },
                appendChild() {}, onclick: null,
                insertRow() {
                  const row = { cells: [], insertCell() { const c = { textContent: "" }; this.cells.push(c); return c; } };
                  this.rows.push(row);
                  return row;
                } };
    // setting innerHTML = "" empties the table, as in a browser
    Object.defineProperty(els[id], "innerHTML", { set(v) { if (v === "") this.rows = []; }, get() { return ""; } });
  }
  return els[id];
}
Object.assign(el(".drink").dataset, { drink: "7", size: "100", step: "30", max: "200", steps: "2" });
const asked = [];
global.window = { BARTENDRO: { status: { state: "ready", message: "", pouring: null }, metric: true },
                  matchMedia: () => ({ matches: false }), addEventListener() {} };
global.document = { querySelector: (s) => el(s), querySelectorAll: () => [], addEventListener() {},
                    createElement: () => el("tmp" + Math.random()) };
global.location = { protocol: "http:", host: "bot" };
global.WebSocket = class {};
global.fetch = async (url) => { asked.push(url); return { ok: status === 200, json: async () => answer }; };
global.setTimeout = () => 0;
global.clearTimeout = () => {};
eval(fs.readFileSync(process.argv[2], "utf8") + "\nglobal.Bartendro = Bartendro;");

const state = () => ({ asked: [...asked], rows: el("#recipe").rows.map((r) => r.cells.map((c) => c.textContent)),
                       error: el("#plan-error").hidden ? null : el("#plan-error").textContent,
                       make: !el("#make").disabled, size: el("#size-text").textContent });
const settle = () => new Promise((done) => setImmediate(done));
(async () => {
  const out = [];
  if (first === null) global.Bartendro.drinkPage(); else global.Bartendro.drinkPage(first);
  await settle();
  out.push(state());
  for (const [adjust, dir] of taps) {
    click({ target: { closest: () => ({ dataset: { adjust, dir: String(dir) } }) } });
    await settle();
    out.push(state());
  }
  console.log(JSON.stringify(out));
})();
