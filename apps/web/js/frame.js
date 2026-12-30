// The frame around every page: navigation, search, market clocks, the price tape, the emergency stop, and the status line.
import { api, query } from "./api.js";
import { brokerAccounts, MODES, releaseStop, stopNow, stopTitle } from "./brokerage.js";
import { spark } from "./charts.js";
import { icon } from "./icons.js";
import { palette } from "./palette.js";
import { ago, button, confirm, dialog, facts, h, num, price, put, sourceName, STATES, toast } from "./ui.js";

/** Groups of [id, title, words that the search also understands]. Only pages that exist are listed. */
export const PAGES = [
  ["Command", [
    ["dashboard", "Mission control", "dashboard home overview account"], ["markets", "Markets", "watchlist instruments heat map quotes"], ["charts", "Charts", "workspace candles indicators drawing"],
    ["trade", "Paper trading", "orders positions buy sell fills journal"], ["brokers", "Brokers", "account real money live practice sandbox connect permission upstox zerodha alpaca oanda order"], ["portfolio", "Portfolio", "holdings allocation performance exposure"], ["risk", "Risk center", "limits drawdown stress value at risk"]]],
  ["Intelligence", [
    ["assistant", "Ask JARVIS", "assistant question chat ai"], ["council", "AI council", "jarvis ultron optimus prime bumblebee chatgpt claude gemini perplexity models debate"], ["agents", "Agents", "specialists run agent"], ["lab", "Strategy lab", "back-test backtest compare price range forecast"],
    ["news", "News and events", "calendar headlines"], ["screenshot", "Chart picture", "screenshot image reader"]]],
  ["Manage", [
    ["alerts", "Alerts", "notifications conditions"], ["system", "System health", "sources providers audit jobs data import"], ["companion", "Desktop companion", "hologram orb windows tray desktop robot face voice"], ["settings", "Settings", "password keys theme people claude app"]]],
];
export const TITLES = new Map(PAGES.flatMap(([, items]) => items.map(([id, title]) => [id, title])));
const DOCK = [["dashboard", "Home"], ["markets", "Markets"], ["charts", "Charts"], ["trade", "Trade"], ["assistant", "Ask"]];
const CLOCKS = [["Asia/Kolkata", "Mumbai", "XNSE"], ["Europe/London", "London", "XLON"], ["America/New_York", "New York", "XNYS"], ["Asia/Tokyo", "Tokyo", "XTKS"]];
/** Shown on the tape when the watchlist alone is short. They are the best-known names of each market. */
const TAPE = ["NIFTY50", "BANKNIFTY", "RELIANCE.NS", "HDFCBANK.NS", "TCS.NS", "BTCUSD", "ETHUSD", "SOLUSD", "USDINR", "EURUSD", "GBPUSD", "XAUUSD"];
const TYPING = "input, textarea, select, [contenteditable]";

export function brand(version, link = false) {
  return h(link ? "a" : "div", { class: "brand", href: link ? "#/dashboard" : null, "aria-label": link ? "APEX-QUANTUM, mission control" : null },
    h("img", { src: "/web/assets/icon.svg", alt: "" }), h("div", null, h("strong", null, "APEX-QUANTUM"), h("span", null, "Trading system")), version ? h("span", { class: "visually-hidden" }, `Version ${version}`) : null);
}

/** Build the frame once after sign-in. Returns what the router needs. */
export function frame(app, ctx) {
  const links = new Map();
  const dockLinks = new Map();
  let shell = null;
  const nav = h("nav", { "aria-label": "Pages" }, PAGES.map(([group, items]) => [h("h2", null, group), items.map(([id, title]) => {
    const link = h("a", { href: `#/${id}`, title }, icon(id), h("span", null, title));
    links.set(id, link);
    return link;
  })]));
  const unread = h("span", { class: "count" });
  unread.hidden = true;
  links.get("alerts").append(unread);

  const slim = h("button", { type: "button", class: "icon-button", on: { click: () => shrink(!shell.classList.contains("slim")) } }, icon("panel"));
  const signOut = button(icon("out"), async () => { await api.post("/auth/logout"); location.hash = ""; location.reload(); }, "icon-button", { "aria-label": "Sign out", title: "Sign out" });
  const side = h("aside", { class: "side" }, brand(ctx.version, true), nav,
    h("div", { class: "foot-row" }, h("span", { class: "avatar", "aria-hidden": "true" }, ctx.user.email.charAt(0).toUpperCase()), h("div", { class: "who" }, h("b", { title: ctx.user.email }, ctx.user.email), h("span", null, ctx.user.role)), slim, signOut));
  const menu = h("button", { type: "button", class: "icon-button menu-button", "aria-label": "Menu", "aria-expanded": "false", on: { click: () => menu.setAttribute("aria-expanded", String(side.classList.toggle("open"))) } }, icon("menu"));

  const show = palette({ pages: PAGES.flatMap(([, items]) => items), actions: [
    { title: "Emergency stop", words: "kill switch halt stop trading", icon: "stop", hint: "Block new orders", when: () => ctx.can("demo"), run: () => stopSwitch() },
    { title: "Change between dark and light", words: "theme colors colours light dark", icon: "settings", run: () => { localStorage.setItem("theme", document.documentElement.dataset.theme === "light" ? "dark" : "light"); ctx.applyTheme(); } },
    { title: "Show or hide the names in the menu", words: "sidebar slim menu", icon: "panel", hint: "[", run: () => shrink(!shell.classList.contains("slim")) },
    { title: "Keyboard shortcuts", words: "help keys", icon: "search", hint: "?", run: shortcuts },
    { title: "API reference", words: "documentation routes", icon: "system", run: () => { location.href = "/api/docs"; } },
  ] });
  const finder = h("button", { type: "button", class: "finder", "aria-haspopup": "dialog", on: { click: () => show() } }, icon("search"), h("span", null, "Find an instrument, page, or action"), h("kbd", null, "Ctrl K"));

  const clocks = h("div", { class: "clocks", role: "group", "aria-label": "Exchange clocks" });
  const mode = h("a", { class: "mode", href: "#/trade" });
  // The strongest kind of money that an order could use right now, on every page.
  const showMode = () => {
    const rows = ctx.brokerAccounts || [];
    const top = ["live_trading", "live_read_only", "practice"].find((m) => rows.some((a) => a.mode === m)) || "paper";
    const [look, lamp, text, more, hint] = {
      paper: ["", "on", "Paper", "trading", "Every order goes to the paper account. No broker is connected."],
      practice: ["info", "on", "Practice", "account", "A broker's practice account is connected. No real money is used."],
      live_read_only: ["warn", "warn", "Real", "read only", "A real account is connected. Real orders are blocked."],
      live_trading: ["bad", "bad", "Real money", "orders on", "Real orders are allowed in one of your accounts. Each still needs your confirmation."],
    }[top];
    mode.className = `mode ${look}`;
    mode.href = top === "paper" ? "#/trade" : "#/brokers";
    mode.title = hint;
    put(mode, h("i", { class: `lamp ${lamp}` }), text, h("span", null, more));
    shell?.classList.toggle("live-money", top === "live_trading");
  };
  const kill = h("button", { type: "button", class: "kill", title: "Cancel waiting orders and block new ones", "aria-label": "Emergency stop", on: { click: () => stopSwitch() } }, icon("stop"), h("span", null, "Emergency stop"));
  // Talking works on every page. What it needs is loaded when somebody first uses it, or waits for the wake word.
  const talk = h("button", { type: "button", class: "talk-button", title: "Hold and speak, or press V", "aria-label": "Talk to JARVIS", "aria-pressed": "false" }, icon("voice"));
  let voice = null;
  const speaker = () => (voice ||= import("./voicedock.js").then((module) => module.voiceDock(ctx, talk)));
  let down = 0;
  const pressTalk = async () => { if (down) return; down = Date.now(); const mine = down; const dock_ = await speaker(); await dock_.press(); if (down !== mine) dock_.release(false); };
  const releaseTalk = async () => { if (!down) return; const short = Date.now() - down < 350; down = 0; (await speaker()).release(short); };
  talk.addEventListener("pointerdown", (event) => { if (event.button === 0) pressTalk(); });
  window.addEventListener("pointerup", releaseTalk);
  window.addEventListener("pointercancel", releaseTalk);
  // A click without a pointer comes from the keyboard or a screen reader, and counts as a short tap.
  talk.addEventListener("click", async (event) => { if (event.detail) return; await pressTalk(); down &&= Date.now(); await releaseTalk(); });
  const tape = h("div", { class: "tape", role: "group", "aria-label": "Latest prices" });
  tape.hidden = true;
  const main = h("main", { id: "content", tabindex: "-1" });
  const status = h("footer", { class: "status" });
  const dock = h("nav", { class: "dock", "aria-label": "Main pages" }, DOCK.map(([id, title]) => { const link = h("a", { href: `#/${id}` }, icon(id), title); dockLinks.set(id, link); return link; }));
  shell = h("div", { class: "shell" }, side,
    h("div", { class: "body" }, h("div", { class: "deck" }, h("div", { class: "top" }, menu, finder, h("div", { class: "grow" }), clocks, talk, mode, ctx.can("demo") ? kill : null), tape), main,
      h("p", { class: "foot" }, "Not investment advice. Past results and calculated ranges do not predict the future."), status), dock);
  put(app, shell);
  showMode();

  function shrink(on) {
    shell.classList.toggle("slim", on);
    localStorage.setItem("slim", on ? "1" : "");
    slim.setAttribute("aria-label", on ? "Show the names of the pages" : "Hide the names of the pages");
    slim.title = slim.getAttribute("aria-label");
  }
  shrink(localStorage.getItem("slim") === "1");
  if (localStorage.getItem("voice")?.includes('"wake":true')) speaker();

  // The emergency stop is in reach on every page. Stopping takes one confirmation, and going on again takes a password.
  let stopped = false;
  const showStop = (on) => {
    stopped = Boolean(on);
    kill.classList.toggle("on", stopped);
    kill.setAttribute("aria-pressed", String(stopped));
    const words = stopped ? "Emergency stop is on" : "Emergency stop";
    kill.lastChild.textContent = words;
    kill.setAttribute("aria-label", words); // on a phone only the picture shows
  };
  const wide = (stop) => stop.scope === "all" || stop.scope === "server";
  async function stopSwitch() {
    try {
      const [paper, stops] = await Promise.all([api.get("/demo/account"), api.get("/emergency-stops")]);
      const mine = stops.find((stop) => stop.scope === "all");
      const server = stops.find((stop) => stop.scope === "server");
      showStop(paper.emergency_stop || mine || server);
      if (mine) await releaseStop(mine, stopTitle(mine));
      else if (server && !ctx.can("admin")) toast("An administrator stopped everyone on this server. Only an administrator can allow trading again.", "bad");
      else if (server) await releaseStop(server, stopTitle(server));
      else if (paper.emergency_stop) {
        // A stop from an older version, or one that a program turned on for the paper account alone.
        if (!(await confirm("Turn off the emergency stop?", "New paper orders will be allowed again, after the usual risk check.", "Turn off"))) return;
        await api.post("/demo/emergency-stop", { active: false, reason: "Turned off on the page" });
        window.dispatchEvent(new Event("accountchange"));
      } else await stopNow(ctx);
      await account();
    } catch (error) { toast(error.message, "bad"); }
  }

  async function shortcuts() {
    await dialog("Keyboard shortcuts", facts([
      [h("kbd", null, "Ctrl K"), "Find an instrument, a page, or an action, or ask a question"], [h("kbd", null, "/"), "The same, when you are not typing"],
      [h("kbd", null, "V"), "Hold it and speak to JARVIS"], [h("kbd", null, "G, then D"), "Mission control"], [h("kbd", null, "G, then M"), "Markets"], [h("kbd", null, "G, then C"), "Charts"], [h("kbd", null, "G, then T"), "Paper trading"], [h("kbd", null, "G, then B"), "Brokers"], [h("kbd", null, "G, then R"), "Risk center"], [h("kbd", null, "G, then A"), "Ask JARVIS"],
      [h("kbd", null, "["), "Show or hide the names in the menu"], ["On a chart", "Arrows read the bars, Shift and arrows move, + and − zoom, Delete removes a chosen drawing"]]), [["Close", null, "primary"]]);
  }
  const JUMP = { b: "brokers", d: "dashboard", m: "markets", c: "charts", t: "trade", r: "risk", a: "assistant", p: "portfolio", l: "lab", s: "system" };
  let armed = 0;
  const keys = (event) => {
    if (!ctx.user) return;
    const key = event.key.toLowerCase();
    if ((event.ctrlKey || event.metaKey) && key === "k") { event.preventDefault(); show(); return; }
    if (event.key === "Escape") { side.classList.remove("open"); menu.setAttribute("aria-expanded", "false"); }
    if (event.ctrlKey || event.metaKey || event.altKey || event.target.closest?.(TYPING) || document.querySelector("dialog[open]")) return;
    if (key === "v") { if (!event.repeat) pressTalk(); return; }
    if (event.key === "/") { event.preventDefault(); show(); } else if (event.key === "?") shortcuts();
    else if (event.key === "[") shrink(!shell.classList.contains("slim"));
    else if (key === "g") armed = Date.now();
    else if (JUMP[key] && Date.now() - armed < 1200) { armed = 0; location.hash = `#/${JUMP[key]}`; }
  };
  const keyUp = (event) => { if (event.key.toLowerCase() === "v") releaseTalk(); };
  document.addEventListener("keydown", keys);
  document.addEventListener("keyup", keyUp);
  document.addEventListener("click", (event) => { if (side.classList.contains("open") && !side.contains(event.target) && !menu.contains(event.target)) { side.classList.remove("open"); menu.setAttribute("aria-expanded", "false"); } });

  // Clocks -------------------------------------------------------------------------------------------------
  const lamps = new Map();
  const faces = CLOCKS.map(([zone, city, calendar]) => {
    const lamp = h("i", { class: "lamp" });
    const face = h("b");
    lamps.set(calendar, lamp);
    clocks.append(h("div", { class: "clock", data: { calendar } }, h("small", null, lamp, city), face));
    return [face, new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: zone })];
  });
  const utc = h("span", { title: "Time in UTC, as the server records it" });
  const tick = () => {
    const now = new Date();
    for (const [face, format] of faces) face.textContent = format.format(now);
    utc.textContent = `${now.toISOString().slice(11, 19)} UTC`;
  };
  const openings = async () => {
    try {
      const { venues } = await api.get("/markets/sessions");
      for (const v of venues) {
        const lamp = lamps.get(v.calendar);
        if (!lamp) continue;
        lamp.classList.toggle("on", v.is_open);
        lamp.parentElement.parentElement.title = `${v.name}: ${v.is_open ? "open" : v.holiday_today ? `closed, ${v.holiday_today}` : "closed"}`;
      }
    } catch { /* The next check tries again. */ }
  };

  // The tape ------------------------------------------------------------------------------------------------
  const cells = new Map();
  const prices = async () => {
    const wanted = [...new Set([...(ctx.prefs.watchlist || []), ...TAPE])].slice(0, 18);
    try {
      const rows = (await api.get(`/markets/pulse${query({ symbols: wanted.join(",") })}`)).filter((q) => !q.error);
      tape.hidden = !rows.length;
      for (const [symbol, cell] of cells) if (!rows.some((q) => q.instrument === symbol)) { cell.node.remove(); cells.delete(symbol); }
      for (const q of rows) {
        const change = q.change_pct;
        const kind = change > 0 ? "up" : change < 0 ? "down" : "";
        const lamp = q.state === "live" ? "on" : q.state === "historical" ? "" : q.state === "simulated" ? "bad" : "warn";
        const content = [h("i", { class: `lamp ${lamp}`, "aria-hidden": "true" }), h("b", null, q.instrument.replace(/\.(NS|BO)$/, "")), h("span", null, price(q.last)), change === null ? null : h("span", { class: kind }, `${change > 0 ? "▲" : change < 0 ? "▼" : ""} ${num(Math.abs(change), 2)}%`), q.spark.length > 1 ? spark(q.spark, { width: 54, height: 20, area: false }) : null];
        let cell = cells.get(q.instrument);
        if (!cell) { cell = { node: h("a", { href: `#/markets/${encodeURIComponent(q.instrument)}` }), last: null }; cells.set(q.instrument, cell); tape.append(cell.node); }
        put(cell.node, content);
        cell.node.title = `${q.name || q.instrument}. ${STATES[q.state]?.[1] || q.state}: ${sourceName(q.provider)}, ${ago(q.timestamp)}`;
        if (cell.last !== null && cell.last !== q.last) { const flash = q.last > cell.last ? "flash-up" : "flash-down"; cell.node.classList.remove("flash-up", "flash-down"); void cell.node.offsetWidth; cell.node.classList.add(flash); }
        cell.last = q.last;
      }
    } catch { /* The tape keeps the last prices, which carry their time on the instrument's own page. */ }
  };

  // The status line -----------------------------------------------------------------------------------------
  const health = async () => {
    try {
      const s = await api.get("/system/status");
      const lamp = (state) => h("i", { class: `lamp ${state}` });
      const working = s.market_data.connected_sources.length;
      const urgent = ctx.can("admin") ? s.needs_action : 0;
      const well = s.status === "ok" && !urgent;
      put(status,
        h("a", { href: "#/system" }, lamp(well ? "on" : "bad"), well ? "System working" : urgent > 1 ? `${urgent} things need attention` : "System needs attention"),
        h("a", { href: "#/system" }, lamp(working ? "on" : "warn"), working ? `${working} price source${working === 1 ? "" : "s"} working` : "No price source in use"),
        h("span", null, lamp(s.worker === "stopped" ? "bad" : "on"), s.worker === "stopped" ? "Background work stopped" : "Background work running"),
        h("span", null, lamp(s.audit_chain_valid === false ? "bad" : s.audit_chain_valid ? "on" : ""), s.audit_chain_valid === false ? "Audit log changed" : s.audit_chain_valid ? "Audit log sealed" : "Audit log not checked yet"),
        s.market_data.simulation_enabled ? h("span", null, lamp("warn"), "Practice prices allowed") : null,
        h("span", { class: "push" }, (ctx.brokerAccounts || []).some((a) => a.mode === "live_trading") ? "Real orders allowed" : "Real orders blocked"), utc, h("span", null, `v${s.version}`), h("a", { href: "/api/docs" }, "API"));
    } catch {
      put(status, h("span", null, h("i", { class: "lamp bad" }), "The server does not answer"), h("span", { class: "push" }), utc);
    }
  };

  ctx.refreshCounts = async () => {
    try {
      const { unread: count } = await api.get("/notifications/unread-count");
      unread.textContent = count > 99 ? "99+" : count;
      unread.hidden = !count;
    } catch { /* The next check tries again. */ }
  };
  const account = () => Promise.all([api.get("/demo/account"), api.get("/emergency-stops")]).then(([a, stops]) => showStop(a.emergency_stop || stops.some(wide))).catch(() => {});
  const money = (fresh = true) => brokerAccounts(ctx, { fresh }).then(showMode).catch(() => {});
  const moneyChanged = () => { showMode(); money().then(health); };

  tick();
  const timers = [setInterval(tick, 1000), setInterval(() => { if (!document.hidden) { health(); openings(); account(); money(); ctx.refreshCounts(); } }, 60000), setInterval(() => { if (!document.hidden) prices(); }, 45000)];
  money().then(health); openings(); prices(); account();
  window.addEventListener("watchlistchange", prices);
  window.addEventListener("brokerchange", moneyChanged);

  return {
    main, side, stopSwitch, find: show,
    mark(id) {
      side.classList.remove("open");
      menu.setAttribute("aria-expanded", "false");
      for (const map of [links, dockLinks]) for (const [key, link] of map) { if (key === id) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current"); }
    },
    stop() { timers.forEach(clearInterval); document.removeEventListener("keydown", keys); document.removeEventListener("keyup", keyUp); window.removeEventListener("pointerup", releaseTalk); window.removeEventListener("pointercancel", releaseTalk); voice?.then((v) => v.stop()); window.removeEventListener("watchlistchange", prices); window.removeEventListener("brokerchange", moneyChanged); },
  };
}

