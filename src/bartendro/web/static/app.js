// Bartendro pages: live status over a WebSocket, buttons that call the JSON API, the drink page.
// No libraries: the bot's hotspot has no internet.
"use strict";

const Bartendro = (() => {
  const $ = (sel) => document.querySelector(sel);
  const metric = window.BARTENDRO.metric;
  const ML_PER_OZ = 29.57;
  const amount = (ml) => metric ? `${Math.round(ml)} ml` : `${(ml / ML_PER_OZ).toFixed(1)} oz`;

  const STATUS_TEXT = {
    low: "A bottle is running low", out: "A bottle is empty", hard_out: "Nothing can be made right now",
    pouring: "Pouring…", cleaning: "Cleaning…", error: "Something is wrong", current_sense: "A pump stalled",
  };

  // ------------------------------------------------------------- toast / overlay
  let toastTimer;
  function toast(msg) {
    const t = $("#toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 4000);
  }

  let overlayTimer;
  function handLine(h) {  // {ingredient, ml, text} or [ingredient, ml, text]
    const [name, ml, text] = Array.isArray(h) ? h : [h.ingredient, h.ml, h.text];
    return text ? `${text} ${name}` : `${amount(ml)} ${name}`;
  }

  let onOverlayClose = null;
  let overlayBusy = false;  // the pop-up up now has no button: only an event closes it
  function overlay({ title, text = "", manual = [], spinner = false, bad = false, reset = false, close = false,
                     autoHide = 0, go = null, goLabel = "Pour", bigGo = false, onClose = null }) {
    onOverlayClose = onClose;
    overlayBusy = spinner;
    const o = $("#overlay");
    $("#overlay-title").textContent = title;
    $("#overlay-text").textContent = text;
    $("#overlay-finish").textContent = "";
    $("#overlay-spinner").hidden = !spinner;
    $("#overlay-reset").hidden = !reset;
    $("#overlay-close").hidden = !close;
    const ul = $("#overlay-manual");
    ul.innerHTML = "";
    for (const h of manual) {
      const li = document.createElement("li");
      li.textContent = handLine(h);
      ul.appendChild(li);
    }
    $("#overlay-close").textContent = go ? "Cancel" : "OK";
    const goBtn = $("#overlay-go");
    goBtn.hidden = !go;
    goBtn.textContent = goLabel;
    goBtn.classList.toggle("huge", bigGo);
    goBtn.onclick = go ? () => { onOverlayClose = null; hideOverlay(); go(); } : null;
    o.classList.toggle("bad", bad);
    o.hidden = false;
    clearTimeout(overlayTimer);
    if (autoHide) overlayTimer = setTimeout(hideOverlay, autoHide);
  }
  function hideOverlay() { $("#overlay").hidden = true; overlayBusy = false; }
  // Before every pour (drinks, tasters, shots): one pop-up with a big OK, plus any by-hand steps
  // that come first (ice, muddled mint) so the guest gets one pop-up, not two.
  function placeCup(go, { manual = [], instructions = "" } = {}) {
    const text = manual.length
      ? `${instructions ? instructions + " " : ""}Then put the glass under the spout.`
      : "Put your glass under the spout, then press OK.";
    overlay({ title: manual.length ? "Get your glass ready" : "Place cup under spout", text, manual,
              close: true, go, goLabel: "OK", bigGo: true });
  }
  document.addEventListener("click", (e) => {  // shots: data-cup-post="/api/shot/3"
    const btn = e.target.closest("[data-cup-post]");
    if (!btn) return;
    e.preventDefault();
    placeCup(() => post(btn.dataset.cupPost).catch((err) => toast(err.message)));
  });

  // ------------------------------------------------------------------ API
  async function post(url, body) {
    const res = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (res.status === 401) {  // the login has run out, or the password was changed
      location.href = `/admin/login?next=${encodeURIComponent(location.pathname + location.search)}`;
    }
    let data = {};
    try { data = await res.json(); } catch (e) { /* empty body */ }
    if (!res.ok) throw new Error(data.error || data.detail || `${res.status} ${res.statusText}`);
    return data;
  }

  // ------------------------------------------------------------- live status
  let lastState = window.BARTENDRO.status.state;
  const pumpsOut = String(window.BARTENDRO.status.missing || "");  // as this page was made

  function showStatus(s) {
    const bar = $("#statusbar");
    bar.className = `statusbar state-${s.state}`;
    let text = STATUS_TEXT[s.state] || "";
    if (s.state === "pouring" && s.pouring) text = `Pouring ${s.pouring}…`;
    if (s.message && (s.state === "error" || s.state === "current_sense" || s.state === "cleaning")) text += `: ${s.message}`;
    $("#status-text").textContent = text;
    if (s.state === "error" || s.state === "current_sense") {
      overlay({ title: STATUS_TEXT[s.state], text: s.message, bad: true, reset: true, close: true });
    } else if (s.state === "cleaning") {
      overlay({ title: "Cleaning", text: "Flushing the lines…", spinner: true });
    } else if (lastState === "cleaning" || (overlayBusy && s.state !== "pouring")) {
      // Also a "Pouring..." pop-up whose "done" never arrived (the phone slept, the Wi-Fi
      // dropped, the bot restarted): the status sent on reconnect says the pour is over.
      hideOverlay();
    }
    lastState = s.state;
    // A Reset left a pump out, or found it again: the menu, the shots and the pump cards aren't
    // right any more. Not while something is wrong or pouring: the status after it comes here too.
    if (String(s.missing || "") !== pumpsOut && document.querySelector("[data-follows-pumps]")
        && !["starting", "pouring", "cleaning", "error", "current_sense"].includes(s.state)) location.reload();
  }

  // The Pi's voltage or heat changed: the tag at the top of every page, and the box in Admin.
  function showPower(p) {
    const tag = $("#power-tag"), box = $("#power-warning");
    if (tag) {
      if (p.tag) $("#power-tag-text").textContent = p.tag;
      tag.hidden = !p.tag;
    }
    if (box) {
      for (const part of ["text", "todo", "history"]) $(`#power-${part}`).textContent = p[part];
      box.classList.toggle("past", !p.text);
      box.hidden = !p.text && !p.history;
    }
  }

  function onEvent(ev) {
    if (ev.type === "status") showStatus(ev);
    else if (ev.type === "power") showPower(ev);
    else if (ev.type === "pouring") overlay({ title: `Pouring ${ev.name}`, text: amount(ev.ml), spinner: true });
    else if (ev.type === "stage_done") {  // e.g. absinthe poured: rinse the glass, then continue
      overlay({ title: "Your turn", text: ev.instructions || "", manual: ev.before || [], close: true,
                go: () => post("/api/continue").catch((err) => toast(err.message)),
                goLabel: "Continue", onClose: () => post("/api/cancel-pour").catch(() => {}) });
    }
    else if (ev.type === "turning_off") {
      overlay(ev.restart
        ? { title: "Restarting", text: "Back in a minute or two. If this screen doesn't come back by itself, " +
                                       "check that it's still on Bartendro's Wi-Fi.", spinner: true }
        : { title: "Shutting down", text: "Wait 30 seconds, then switch the power off. " +
                                          "(The green light on the Pi has stopped blinking by then.)" });
      overlayBusy = true;  // nothing to press; the status sent when the bot is back closes it
    }
    else if (ev.type === "cancelled") overlay({ title: "Cancelled", text: `${ev.name} was not finished.`,
                                               close: true, autoHide: 4000 });
    else if (ev.type === "done") {
      const manual = ev.after || [];
      const todo = manual.length || ev.finish;
      let text = `Your ${ev.name} is ready.`;
      if (manual.length) text = `Now add to your ${ev.name}:`;
      else if (ev.finish) text = ev.finish;
      overlay({ title: todo ? "Almost done!" : "Enjoy!", text, manual, close: true,
                autoHide: todo ? 0 : 5000 });
      if (manual.length && ev.finish) $("#overlay-finish").textContent = ev.finish;
    }
  }

  function connect(delay = 500) {
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    ws.onmessage = (m) => onEvent(JSON.parse(m.data));
    ws.onopen = () => { delay = 500; };
    ws.onclose = () => setTimeout(() => connect(Math.min(delay * 2, 10000)), delay);
  }

  // ------------------------------------------------------------ generic buttons
  let confirmed = null;  // the button whose "are you sure?" was just answered yes
  document.addEventListener("click", async (e) => {
    const asks = e.target.closest("[data-confirm]");
    if (asks && asks !== confirmed) {
      // Our own pop-up, not confirm(): a kiosk browser can have those switched off, and then the
      // button did nothing at all and said nothing (Shut down on the bot's tablet, 2026-12-30).
      e.preventDefault();
      const label = asks.textContent.trim();
      overlay({ title: label, text: asks.dataset.confirm, close: true, goLabel: label,
                go: () => { confirmed = asks; asks.click(); confirmed = null; } });
      return;
    }
    const btn = e.target.closest("[data-post]");
    if (!btn) return;
    e.preventDefault();
    btn.disabled = true;
    try {
      await post(btn.dataset.post, btn.dataset.body ? JSON.parse(btn.dataset.body) : undefined);
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  document.addEventListener("change", async (e) => {
    const box = e.target.closest("[data-toggle]");
    if (!box) return;
    try { await post(box.dataset.toggle); } catch (err) { box.checked = !box.checked; toast(err.message); }
  });

  $("#overlay-close").addEventListener("click", () => {
    const cb = onOverlayClose;
    onOverlayClose = null;
    hideOverlay();
    if (cb) cb();
  });
  $("#overlay-reset").addEventListener("click", async () => {
    try { await post("/api/reset"); hideOverlay(); } catch (err) { toast(err.message); }
  });

  // ------------------------------------------------------------------ drink page
  // `first`: the amounts for the page as it opens, sent with the page (what /api/drink/<id>/plan
  // would answer, or {error}); only the + and - buttons ask the bot.
  function drinkPage(first) {
    const sec = $(".drink");
    const id = sec.dataset.drink, step = +sec.dataset.step, max = +sec.dataset.max, steps = +sec.dataset.steps;
    let size = +sec.dataset.size, strength = 0, tartness = 0, plan = null;
    let asked = 0;  // how many plans have been asked for: only the answer to the last one is shown
    const strengthNames = { "-2": "much weaker", "-1": "weaker", "0": "normal", "1": "stronger", "2": "much stronger" };
    const tartnessNames = { "-2": "much sweeter", "-1": "sweeter", "0": "normal", "1": "tarter", "2": "much tarter" };
    const stepName = (names, n) => names[n] || (n > 0 ? `+${n}` : `${n}`);

    async function refresh(ready) {
      const sizeText = $("#size-text");
      if (sizeText) sizeText.textContent = amount(size);
      const st = $("#strength-text");
      if (st) st.textContent = stepName(strengthNames, strength);
      const tt = $("#tartness-text");
      if (tt) tt.textContent = stepName(tartnessNames, tartness);
      const mine = ++asked;
      let ok = false, data = {};
      if (ready) {
        data = ready;
        ok = !ready.error;
      } else {
        try {
          const res = await fetch(`/api/drink/${id}/plan?size_ml=${size}&strength=${strength}&tartness=${tartness}`);
          data = await res.json();
          ok = res.ok;
        } catch (e) {  // no connection, or an answer that isn't JSON (a server error page)
          ok = false;
          data = {};
        }
      }
      if (mine !== asked) return;  // + or - was pressed again meanwhile: that answer is on its way
      const err = $("#plan-error");
      if (!ok) {
        err.textContent = data.error || "can't make this now";
        err.hidden = false;
        $("#make").disabled = true;
        return;
      }
      err.hidden = true;
      $("#make").disabled = false;
      const table = $("#recipe");
      table.innerHTML = "";
      plan = data;
      const rows = data.before.map((m) => [`${m.ingredient} (first, by hand)`, m.text || amount(m.ml)])
        .concat(data.pumps.map((p) => [p.ingredient, amount(p.ml)]))
        .concat(data.after.map((m) => [`${m.ingredient} (after pouring, by hand)`, m.text || amount(m.ml)]));
      for (const [name, qty] of rows) {
        const tr = table.insertRow();
        tr.insertCell().textContent = name;
        const td = tr.insertCell();
        td.className = "num";
        td.textContent = qty;
      }
    }

    sec.addEventListener("click", (e) => {
      const b = e.target.closest("[data-adjust]");
      if (!b) return;
      const dir = +b.dataset.dir;
      const clamp = (n) => Math.min(steps, Math.max(-steps, n));
      if (b.dataset.adjust === "size") size = Math.min(max, Math.max(step, size + dir * step));
      else if (b.dataset.adjust === "tartness") tartness = clamp(tartness + dir);
      else strength = clamp(strength + dir);
      refresh();
    });

    async function make(ml) {
      const btn = $("#make");
      btn.disabled = true;
      try { await post(`/api/drink/${id}/make`, { size_ml: ml, strength, tartness }); }
      catch (err) { toast(err.message); }
      finally { btn.disabled = false; }
    }
    // "Place cup under spout" first; drinks with a before-pour step (ice, muddled mint) list it
    // there too. A pumped first stage (absinthe rinse) asks for the by-hand steps between stages.
    function confirmThen(ml) {
      if (plan && plan.before.length && !plan.pre_pumps.length) {
        placeCup(() => make(ml), { manual: plan.before, instructions: plan.instructions });
      } else {
        placeCup(() => make(ml));
      }
    }
    $("#make").addEventListener("click", () => confirmThen(size));
    const taster = $("#taster");
    if (taster) taster.addEventListener("click", () => confirmThen(+taster.dataset.taster));
    refresh(first);
  }

  // --------------------------------------------------------------- admin helpers
  // Type to hide rows (data-filter = searchable text); an optional toggle button shows only rows
  // with data-ok (e.g. drinks that can be made now).
  function filterTable(inputSel, tableSel, onlySel = null) {
    const input = $(inputSel), rows = document.querySelectorAll(`${tableSel} tr[data-filter]`);
    const only = onlySel && $(onlySel);
    const apply = () => {
      const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      const okOnly = only && only.getAttribute("aria-pressed") === "true";
      for (const tr of rows) {
        tr.hidden = !words.every((w) => tr.dataset.filter.includes(w)) || (okOnly && !("ok" in tr.dataset));
      }
    };
    input.addEventListener("input", apply);
    if (only) only.addEventListener("click", () => {
      only.setAttribute("aria-pressed", only.getAttribute("aria-pressed") === "true" ? "false" : "true");
      apply();
    });
  }

  // Click a column heading to sort by it (again: reverse). Cells sort by data-sort if set, else
  // by a tick box's state, a number, or the text. Headings with data-nosort are left alone.
  function sortableTable(tableSel) {
    const table = $(tableSel), body = table.tBodies[0];
    const heads = [...table.querySelectorAll("th")];
    const key = (tr, i) => {
      const td = tr.cells[i];
      if (!td) return "";
      if (td.dataset.sort !== undefined) return td.dataset.sort.toLowerCase();
      const box = td.querySelector("input[type=checkbox]");
      if (box) return box.checked ? 0 : 1;  // switched on first
      const text = td.textContent.trim().toLowerCase();
      const num = parseFloat(text);
      return text !== "" && !Number.isNaN(num) && /^[\d.\-]/.test(text) ? num : text;
    };
    heads.forEach((th, i) => {
      if ("nosort" in th.dataset) return;
      th.classList.add("sortable");
      th.addEventListener("click", () => {
        const dir = th.dataset.dir === "asc" ? "desc" : "asc";
        heads.forEach((h) => delete h.dataset.dir);
        th.dataset.dir = dir;
        const rows = [...body.rows].filter((tr) => !tr.querySelector("th"));
        rows.sort((a, b) => {
          const x = key(a, i), y = key(b, i);
          const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
          return dir === "asc" ? c : -c;
        });
        for (const tr of rows) body.appendChild(tr);
      });
    });
  }

  function drinkEditor() {
    const table = $("#ing-table"), tpl = $("#row-template"), preview = $("#preview");
    const form = $("#drink-form");
    $("#add-row").addEventListener("click", () => {
      table.tBodies[0].appendChild(tpl.content.firstElementChild.cloneNode(true));
      table.querySelector("tr.ing-row:last-child input").focus();
    });
    table.addEventListener("click", (e) => {
      const b = e.target.closest(".remove-row");
      if (b) { b.closest("tr").remove(); refresh(); }
    });
    const HOW = { pump: "pumped", hand: "by hand", missing: "not available now", new: "new ingredient" };
    let timer, problems = [];
    async function refresh() {
      const rows = [...table.querySelectorAll("tr.ing-row")].map((tr) => ({
        ingredient: tr.querySelector("[name=ing_name]").value, amount: tr.querySelector("[name=amount]").value,
        unit: tr.querySelector("[name=unit]").value, step: tr.querySelector("[name=step]").value,
      })).filter((r) => r.ingredient.trim());
      if (!rows.length) { preview.textContent = ""; problems = []; return; }
      const own = form.querySelector("[name=size_ml]");  // only on a drink with its own glass size
      const size = own ? own.value : "";
      try {
        const data = await post("/api/drink-preview", { rows, size_ml: size ? +size : null });
        problems = data.errors;
        preview.innerHTML = "";
        const head = document.createElement("div");
        head.textContent = `Pours ${amount(data.size_ml)}: ${data.abv}% ABV, ` +
          `${data.std_drinks} standard drink${data.std_drinks === 1 ? "" : "s"}`;
        preview.appendChild(head);
        const ul = document.createElement("ul");
        for (const l of data.lines) {
          const li = document.createElement("li");
          const qty = l.text || (l.ml == null ? "" : amount(l.ml));
          const when = l.how === "hand" ? ` (${l.step} the pour)` : "";
          li.textContent = `${l.ingredient}: ${qty} - ${HOW[l.how] || l.how}${when}`;
          if (l.how === "missing") li.className = "bad";
          ul.appendChild(li);
        }
        preview.appendChild(ul);
        for (const err of data.errors) {
          const p = document.createElement("div");
          p.className = "bad";
          p.textContent = err;
          preview.appendChild(p);
        }
      } catch (err) { preview.textContent = err.message; }
    }
    form.addEventListener("submit", (e) => {  // the server refuses these too, as a bare error page
      const btn = e.submitter;  // only Save: Delete and Duplicate don't use the rows
      if (problems.length && (!btn || (!btn.name && !btn.hasAttribute("formaction")))) {
        e.preventDefault();
        preview.scrollIntoView({ block: "center" });
      }
    });
    form.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(refresh, 300); });
    form.addEventListener("change", () => { clearTimeout(timer); timer = setTimeout(refresh, 100); });
    refresh();
  }

  function pumpCards() {  // bottle / calibration saved as soon as they change
    for (const card of document.querySelectorAll(".pump")) {
      const n = card.dataset.pump, bottle = card.querySelector(".pump-bottle"), cal = card.querySelector(".pump-cal");
      const isNew = card.querySelector(".pump-new");  // "Replaced. ..."
      let last = bottle.value;
      async function save() {
        try {
          const data = await post(`/api/dispenser/${n}`, { ingredient: bottle.value, ticks_per_ml: cal && cal.value ? +cal.value : null });
          last = bottle.value = data.ingredient;
          const makes = card.querySelector(".pump-makes"), ul = makes.querySelector("ul");
          makes.hidden = !data.ingredient;
          makes.querySelector("summary").textContent = `${data.makes} drink(s)`;
          ul.innerHTML = "";
          for (const d of data.drinks) {  // each opens the drink editor
            const a = document.createElement("a");
            a.href = `/admin/drink/${d.id}`;
            a.textContent = d.name;
            ul.appendChild(document.createElement("li")).appendChild(a);
          }
          $("#menu-count").textContent = data.menu;
          if (isNew && !data.replaced) isNew.hidden = true;  // calibrated now
          card.classList.add("saved");
          setTimeout(() => card.classList.remove("saved"), 1500);
        } catch (err) { toast(err.message); bottle.value = last; }
      }
      bottle.addEventListener("change", save);
      if (cal) cal.addEventListener("change", save);
      if (isNew) isNew.querySelector("button").addEventListener("click", async () => {
        try { await post(`/api/dispenser/${n}/keep-calibration`); isNew.hidden = true; } catch (err) { toast(err.message); }
      });
    }
  }

  // ---------------------------------------------------------------- LED sign (party marquee)
  // A scrolling RGB dot-matrix sign: 16 LED rows plus a dark row above and below, the text in the
  // 9x15 bold bitmap font (static/led-font.js) - one LED per font pixel. Every lit LED is coloured
  // from a rainbow that drifts along as the text moves.
  function ledSign(canvas) {
    const ROWS = 16, PAD = 1;
    const font = window.LED_FONT || { width: 0, height: 0, first: 32, data: "" };
    const top = Math.floor((ROWS - font.height) / 2);   // font rows centred in the 16
    const glyph = (ch) => {
      let code = ch.charCodeAt(0);
      if (code < 32 || code > 126) code = 63;  // "?" for anything the font doesn't have
      const at = (code - font.first) * font.width * 4;
      return Array.from({ length: font.width },
        (_, i) => (parseInt(font.data.substr(at + i * 4, 4), 16) || 0) << top);
    };
    const columns = [];                         // one bitmask (bit 0 = top LED row) per column
    for (const ch of canvas.dataset.text || "") columns.push(...glyph(ch));
    const ctx = canvas.getContext("2d");
    const slow = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let cols = 0, pitch = 0, step = 0, last = 0;

    const unlit = document.createElement("canvas");   // the dark LEDs, drawn once per size

    function size() {
      const dpr = window.devicePixelRatio || 1;
      canvas.width = unlit.width = Math.round(canvas.clientWidth * dpr);
      canvas.height = unlit.height = Math.round(canvas.clientHeight * dpr);
      pitch = canvas.height / (ROWS + 2 * PAD);
      cols = Math.floor(canvas.width / pitch);
      const u = unlit.getContext("2d");
      u.fillStyle = "#0b0b0f";
      u.fillRect(0, 0, unlit.width, unlit.height);
      u.fillStyle = "#1b1b22";
      u.beginPath();
      for (let c = 0; c < cols; c++) {
        for (let row = 0; row < ROWS + 2 * PAD; row++) {
          u.moveTo(x0() + c * pitch + pitch * 0.4, (row + 0.5) * pitch);
          u.arc(x0() + c * pitch, (row + 0.5) * pitch, pitch * 0.4, 0, 2 * Math.PI);
        }
      }
      u.fill();
    }
    const x0 = () => (canvas.width - cols * pitch) / 2 + pitch / 2;
    function draw() {                          // the dark board, then only the lit LEDs on top
      const loop = columns.length + cols;       // the text, then a blank screen's width
      ctx.drawImage(unlit, 0, 0);
      const r = pitch * 0.4, left = x0();
      for (let c = 0; c < cols; c++) {
        const sx = ((step + c) % loop) - cols;   // message column under this LED (< 0: the gap)
        const bits = sx >= 0 ? columns[sx] : 0;
        if (!bits) continue;
        ctx.fillStyle = `hsl(${(sx * 3 - step * 3) % 360}, 100%, 62%)`;
        ctx.beginPath();
        for (let row = 0; row < ROWS; row++) {
          if (!((bits >> row) & 1)) continue;
          const x = left + c * pitch, y = (row + PAD + 0.5) * pitch;
          ctx.moveTo(x + r, y);
          ctx.arc(x, y, r, 0, 2 * Math.PI);
        }
        ctx.fill();
      }
    }
    function frame(t) {                        // redraw only when the text moves (easy on a Pi)
      if (t - last > (slow ? 120 : 35)) { step++; last = t; draw(); }
      requestAnimationFrame(frame);
    }
    size();
    window.addEventListener("resize", () => { size(); draw(); });
    requestAnimationFrame(frame);              // starts blank; the text comes in from the right
  }
  document.querySelectorAll("canvas.led-sign").forEach(ledSign);

  // ------------------------------------------------------------- page times
  // What this screen spent on the pages it opened, by the browser's own clock, for the last line
  // of the Admin pages. Every page notes its own (in this tab only, the last 8), so the menu's
  // times can be read in Admin. In milliseconds:
  //   tap:    finger (or mouse button) down until the browser asked for the page
  //   waited: from then until the bot's answer began to arrive
  //   shown:  from then until the page was first drawn
  const TIMES = "bartendro-page-times", PRESSED = "bartendro-pressed", KEEP = 8;
  function pageTimes() {
    const perf = window.performance;
    if (!perf || !perf.now) return;
    const recall = (key, none) => {
      try { return JSON.parse(sessionStorage.getItem(key)) || none; } catch (e) { return none; }
    };
    const keep = (key, value) => {
      try { sessionStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* no storage: no times */ }
    };
    const pressed = recall(PRESSED, 0);   // on the page before this one
    document.addEventListener("pointerdown", () => keep(PRESSED, Date.now()), { capture: true, passive: true });

    const entries = (type) => perf.getEntriesByType ? perf.getEntriesByType(type) : [];
    const nav = entries("navigation")[0], old = perf.timing || {};   // `old`: browsers before 2017
    const waited = nav ? nav.responseStart : old.responseStart - old.navigationStart;
    const asked = perf.timeOrigin || old.navigationStart || 0;       // by the wall clock, like `pressed`
    const back = nav ? nav.type === "back_forward" : !!perf.navigation && perf.navigation.type === 2;

    function show(times) {
      const box = $("#page-times");
      if (!box) return;                    // not an Admin page
      const ms = (n) => n === null ? "" : `${n} ms`;
      $("#page-times-now").textContent =
        `This page: waited ${times[0].waited} ms for the bot, on screen after ${times[0].shown} ms`;
      const body = $("#page-times-rows");
      body.innerHTML = "";
      times.forEach((t, i) => {
        const row = body.insertRow();
        const cells = [t.page + (i ? "" : " (this page)") + (t.back ? " (Back)" : ""), ms(t.tap), ms(t.waited), ms(t.shown)];
        for (const text of cells) row.insertCell().textContent = text;
      });
      box.hidden = false;
    }
    function note(shown) {
      const tap = asked - pressed;         // a press over a second before didn't open this page
      const times = [{ page: location.pathname, tap: pressed && tap >= 0 && tap < 1000 ? Math.round(tap) : null,
                       waited: Math.round(waited), shown: Math.round(shown), back },
                     ...recall(TIMES, [])].slice(0, KEEP);
      keep(TIMES, times);
      show(times);
    }
    // The browser reports the first drawing a little after it happened, so look for it a few
    // times; one too old to report it gets the time of the first frame after the page loaded.
    let frame = 0, looks = 0;
    function look() {
      const drawn = entries("paint").filter((p) => p.name === "first-contentful-paint")[0];
      if (drawn) note(drawn.startTime);
      else if (++looks < 10) setTimeout(look, 100);
      else note(frame);
    }
    const loaded = () => requestAnimationFrame(() => { frame = perf.now(); setTimeout(look, 0); });
    if (document.readyState === "complete") loaded(); else window.addEventListener("load", loaded);
  }
  pageTimes();

  showStatus(window.BARTENDRO.status);
  connect();
  return { drinkPage, drinkEditor, filterTable, sortableTable, pumpCards, toast, post };
})();
