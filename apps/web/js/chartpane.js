// A complete chart of one instrument: bar size, style, indicators, drawings, the person's own trades, and live prices.
// The figures of every indicator come from the server, so a chart and an agent never disagree about a number.
import { api, query, streamPrice } from "./api.js";
import { icon } from "./icons.js";
import { priceChart, TOOLS } from "./pricechart.js";
import { dataClass, day, h, input, num, price, problem, put, select, sourceName, tabs, toast, when } from "./ui.js";

export const FRAMES = [["M1", "1m"], ["M5", "5m"], ["M15", "15m"], ["H1", "1h"], ["H4", "4h"], ["D1", "Day"], ["W1", "Week"]];
const STYLES = [["candles", "Candles"], ["bars", "Bars"], ["heikin", "Heikin-Ashi"], ["line", "Line"], ["area", "Area"]];
// Each line keeps its own colour, whichever others are shown.
const LINES = [
  ["ema20", "EMA 20", "series-1", ["ema20"]], ["ema50", "EMA 50", "series-2", ["ema50"]], ["ema200", "EMA 200", "series-7", ["ema200"]], ["hma20", "Hull 20", "series-5", ["hma20"]],
  ["supertrend", "Supertrend", "series-4", ["supertrend"]], ["vwap", "VWAP (within the day)", "series-6", ["vwap"]],
];
const BANDS = [["bollinger", "Bollinger bands", "series-3", "bollinger_lower", "bollinger_upper"], ["ichimoku", "Ichimoku cloud", "series-8", "ichimoku_span_a", "ichimoku_span_b"]];
const whole = (v) => num(v, 0);
const PANES = {
  rsi: ["RSI 14", (l) => ({ range: [0, 100], marks: [30, 70], format: whole, lines: [{ name: "RSI", color: "series-5", values: l.rsi }] })],
  macd: ["MACD 12, 26, 9", (l) => ({ format: price, bars: { values: l.macd_histogram }, lines: [{ name: "MACD", color: "series-1", values: l.macd }, { name: "Signal", color: "series-2", values: l.macd_signal }] })],
  stochastic: ["Stochastic 14, 3, 3", (l) => ({ range: [0, 100], marks: [20, 80], format: whole, lines: [{ name: "K", color: "series-1", values: l.stochastic_k }, { name: "D", color: "series-2", values: l.stochastic_d }] })],
  adx: ["ADX 14", (l) => ({ range: [0, 60], marks: [25], format: whole, lines: [{ name: "ADX", color: "series-4", values: l.adx }] })],
  atr: ["ATR 14", (l) => ({ format: price, lines: [{ name: "ATR", color: "series-3", values: l.atr }] })],
  mfi: ["Money flow 14", (l) => ({ range: [0, 100], marks: [20, 80], format: whole, lines: [{ name: "MFI", color: "series-6", values: l.mfi }] })],
  cci: ["CCI 20", (l) => ({ marks: [-100, 100], format: whole, lines: [{ name: "CCI", color: "series-7", values: l.cci }] })],
  obv: ["On-balance volume", (l) => ({ format: (v) => Number(v).toLocaleString("en-IN", { notation: "compact" }), lines: [{ name: "OBV", color: "series-1", values: l.obv }] })],
};
const TOOL_NAMES = { trend: "Trend line", level: "Level", box: "Box", fib: "Fibonacci levels", measure: "Measure" };
const BARS = 500;
export const START = { frame: "D1", style: "candles", log: false, volume: true, on: ["ema20", "ema50"], panes: ["rsi"], levels: true, trades: true };

/** A small menu of ticks behind one button. */
export function pick(label, groups, chosen, change) {
  const box = h("details", { class: "menu" }, h("summary", { class: "button small" }, label), h("div", { class: "menu-body" }, groups.map(([title, items]) => h("fieldset", null, h("legend", null, title), items.map(([id, name, color]) => {
    const tick = input({ type: "checkbox" });
    tick.checked = chosen().includes(id);
    tick.addEventListener("change", () => change(id, tick.checked));
    return h("label", { class: "check" }, tick, color ? h("i", { class: "key", style: { background: `var(--${color})` } }) : null, name);
  })))));
  const shut = (event) => { if (box.open && !box.contains(event.target)) box.open = false; };
  document.addEventListener("click", shut);
  box.addEventListener("keydown", (event) => { if (event.key === "Escape" && box.open) { box.open = false; box.firstChild.focus(); event.stopPropagation(); } });
  box.stop = () => document.removeEventListener("click", shut);
  return box;
}

/**
 * ``settings`` holds what the person chose and is changed in place; ``changed`` is called so that it can be kept.
 * ``onReading`` receives the server's technical reading, ``onQuote`` every live price, and ``onSource`` the origin of the bars.
 */
export function chartPane(ctx, { symbol, settings = {}, height = 460, changed = () => {}, onReading = () => {}, onQuote = () => {}, onSource = () => {}, onCross = null, head = null, small = false }) {
  for (const [key, value] of Object.entries(START)) settings[key] ??= structuredClone(value);
  const drawn = `drawings:${ctx.user.user_id}:${symbol}`;
  const kept = () => { try { return JSON.parse(localStorage.getItem(drawn)) || []; } catch { return []; } };
  const chart = priceChart({
    symbol, height, onCross,
    onDraw: (shapes) => { if (shapes.length) localStorage.setItem(drawn, JSON.stringify(shapes.slice(-60))); else localStorage.removeItem(drawn); },
    onTool: (name) => { for (const [id, node] of tools) node.setAttribute("aria-pressed", String(id === name)); },
  });
  const trouble = h("div");
  const foot = h("div", { class: "small muted row chart-foot" });
  let reading = null;
  let candles = [];
  let info = null;
  let turn = 0;
  let marks = { levels: [], markers: [] };
  let preview = [];
  let gone = false;
  const time = (t) => (["D1", "W1"].includes(settings.frame) ? day(t) : when(t));

  const lines = () => {
    if (!reading?.lines) return {};
    const place = new Map(reading.times.map((t, i) => [new Date(t).getTime(), i]));
    const at = candles.map((c) => place.get(new Date(c.timestamp).getTime()));
    return Object.fromEntries(Object.entries(reading.lines).map(([name, values]) => [name, at.map((i) => (i === undefined ? null : values[i]))]));
  };
  function dress() {
    const l = lines();
    const on = settings.on;
    const levels = [];
    if (settings.levels && reading) for (const [name, level, color] of [["Support", reading.nearest_support, "good"], ["Resistance", reading.nearest_resistance, "bad"]]) if (level) levels.push({ name, price: level.price ?? level, color });
    if (settings.trades) levels.push(...marks.levels);
    chart.setLook({ style: settings.style, log: settings.log, volume: settings.volume });
    chart.setExtras({
      lines: LINES.filter(([id, , , names]) => on.includes(id) && l[names[0]]).map(([, name, color, names]) => ({ name: name.replace(" (within the day)", ""), color, values: l[names[0]] })),
      bands: BANDS.filter(([id, , , low]) => on.includes(id) && l[low]).map(([, name, color, low, high]) => ({ name, color, low: l[low], high: l[high] })),
      panes: settings.panes.filter((id) => PANES[id] && l[id === "stochastic" ? "stochastic_k" : id]).map((id) => ({ title: PANES[id][0], height: small ? 62 : 84, ...PANES[id][1](l) })),
      levels: [...levels, ...preview], markers: settings.trades ? marks.markers : [],
    });
  }
  const keep = () => { changed(settings); dress(); };
  const switchIn = (list, id, on) => { const next = list.filter((x) => x !== id); if (on) next.push(id); return next; };

  async function loadBars(again = false) {
    const mine = (turn += 1);
    const frame = settings.frame;
    if (!again) { reading = null; chart.node.classList.add("busy"); }
    try {
      const [bars, technical] = await Promise.all([
        api.get(`/markets/ohlcv/${encodeURIComponent(symbol)}${query({ timeframe: frame, count: Math.max(BARS, again ? candles.length : 0) })}`),
        api.get(`/analysis/technical/${encodeURIComponent(symbol)}${query({ timeframe: frame, count: 700 })}`).catch((error) => ({ error })),
      ]);
      if (mine !== turn || gone) return;
      candles = bars.forming ? [...bars.candles, { ...bars.forming, forming: true }] : bars.candles;
      info = bars.data;
      reading = technical.error ? null : technical;
      put(trouble);
      chart.node.hidden = false;
      chart.setBars(candles, { timeframe: frame, keep: again });
      chart.setShapes(kept());
      dress();
      put(foot, dataClass(info.data_class), `${num(info.bars, 0)} completed bars from ${sourceName(info.source)}, last one ${time(info.last_bar)}. Data quality ${info.quality.score} of 100.`,
        info.quality.issues.length || info.notes.length ? h("details", null, h("summary", null, "Notes"), h("ul", { class: "plain" }, [...info.quality.issues, ...info.notes].map((n) => h("li", null, n)))) : null);
      onReading(technical);
      onSource(info);
    } catch (error) {
      if (mine !== turn || gone) return;
      if (again) return;
      chart.node.hidden = true;
      put(foot);
      put(trouble, problem(error, () => loadBars()));
      onReading({ error });
    } finally {
      chart.node.classList.remove("busy");
    }
  }

  /** The person's own open positions, stops, and fills, so that a chart shows what was done and what is at stake. */
  async function loadTrades() {
    try {
      const orders = (await api.get("/demo/orders?limit=200")).filter((o) => o.instrument === symbol);
      const levels = [];
      for (const o of orders.filter((x) => x.status === "FILLED")) {
        const word = o.side === "BUY" ? "Bought" : "Sold";
        levels.push({ name: word, price: o.fill_price, color: "accent", solid: true });
        if (o.stop_loss) levels.push({ name: "Stop", price: o.stop_loss, color: "bad" });
        if (o.take_profit) levels.push({ name: "Target", price: o.take_profit, color: "good" });
      }
      for (const o of orders.filter((x) => x.status === "PENDING" && (x.limit_price ?? x.stop_price))) levels.push({ name: `Waiting ${o.side === "BUY" ? "buy" : "sell"}`, price: o.limit_price ?? o.stop_price, color: "gold" });
      const markers = orders.flatMap((o) => [o.filled_at && { time: new Date(o.filled_at).getTime(), kind: o.side === "BUY" ? "buy" : "sell" }, o.closed_at && o.filled_at && { time: new Date(o.closed_at).getTime(), kind: o.side === "BUY" ? "sell" : "buy" }]).filter(Boolean);
      marks = { levels, markers };
      if (!gone) dress();
    } catch { /* The chart stays useful without the trades. */ }
  }

  const tools = new Map(Object.keys(TOOLS).map((id) => [id, h("button", { type: "button", class: "tool", title: TOOL_NAMES[id], "aria-label": TOOL_NAMES[id], "aria-pressed": "false", on: { click: (event) => chart.setTool(event.currentTarget.getAttribute("aria-pressed") === "true" ? null : id) } }, icon(id))]));
  const tool = (name, label, run) => h("button", { type: "button", class: "tool", title: label, "aria-label": label, on: { click: run } }, icon(name));
  const style = select(STYLES, settings.style, { "aria-label": "Chart style" });
  style.addEventListener("change", () => { settings.style = style.value; keep(); });
  const menu = pick("Indicators", [
    ["On the prices", [...LINES.map(([id, name, color]) => [id, name, color]), ...BANDS.map(([id, name, color]) => [id, name, color])]],
    ["Below the prices", Object.entries(PANES).map(([id, [name]]) => [id, name])],
    ["Show", [["volume", "Volume"], ["levels", "Support and resistance"], ["trades", "My paper trades"], ["log", "Percent scale (logarithmic)"]]],
  ], () => [...settings.on, ...settings.panes, ...["volume", "levels", "trades", "log"].filter((k) => settings[k])], (id, on) => {
    if (PANES[id]) settings.panes = switchIn(settings.panes, id, on);
    else if (["volume", "levels", "trades", "log"].includes(id)) settings[id] = on;
    else settings.on = switchIn(settings.on, id, on);
    keep();
  });
  const reframe = (id) => { settings.frame = id; changed(settings); loadBars(); };
  // Several charts beside each other have less room, so the bar size is a list there and buttons elsewhere.
  const frames = head ? select(FRAMES, settings.frame, { "aria-label": "Bar size" }) : tabs(FRAMES, settings.frame, reframe);
  if (head) frames.addEventListener("change", () => reframe(frames.value)); else frames.setAttribute("aria-label", "Bar size");
  const whole_ = h("div", { class: "chart-pane" });
  const full = tool("expand", "Fill the screen", async () => {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await whole_.requestFullscreen?.().catch(() => toast("This browser does not allow a full screen here.", "bad"));
  });
  const bar = h("div", { class: "toolbar" }, head, frames, style, menu, h("span", { class: "divider" }),
    h("span", { class: "tools", role: "group", "aria-label": "Drawing tools" }, [...tools.values()], tool("trash", "Remove the chosen drawing, or all of them", () => { if (chart.hasChosen()) chart.removeChosen(); else chart.clearShapes(); })), h("span", { class: "divider" }),
    tool("fit", "Show every bar", () => chart.fit()), tool("camera", "Save as a picture", async () => {
      const blob = await chart.picture();
      const link = h("a", { href: URL.createObjectURL(blob), download: `${symbol}-${settings.frame}.png` });
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    }), full);
  put(whole_, bar, trouble, chart.node, foot);

  const stopStream = streamPrice(symbol, (event) => {
    if (event.type === "quote" && Number.isFinite(event.last) && !event.doubtful) chart.live(event.last);
    // Prices were missed while the connection was away, so the bars are read again.
    if (event.type === "gap") loadBars(true);
    onQuote(event);
  });
  const accountChanged = () => loadTrades();
  window.addEventListener("accountchange", accountChanged);
  // New bars arrive about as often as a bar ends, but no more than once a minute.
  const timer = setInterval(() => { if (!document.hidden) loadBars(true); }, 60000);
  loadBars();
  loadTrades();

  return {
    node: whole_, chart, reload: loadBars,
    /** Lines of an order that is being written, before it is sent. */
    preview(levels) { preview = levels; dress(); },
    stop() { gone = true; clearInterval(timer); stopStream(); menu.stop(); chart.stop(); window.removeEventListener("accountchange", accountChanged); },
  };
}

