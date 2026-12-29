import { api, query, streamPrice } from "../api.js";
import { priceChart } from "../charts.js";
import { ticket } from "../ticket.js";
import { ago, amount, button, card, check, chip, dataClass, day, facts, freshness, h, load, notice, num, pageHead, pct, price, put, sourceName, table, tabs, toast, when, words } from "../ui.js";
import { supportChip } from "./markets.js";

const FRAMES = [["M5", "5 min"], ["M15", "15 min"], ["H1", "1 hour"], ["D1", "Day"], ["W1", "Week"]];
const OVERLAYS = [["ema20", "Average, 20 bars", "series-1", true], ["ema50", "Average, 50 bars", "series-2", true], ["ema200", "Average, 200 bars", "series-7", false], ["supertrend", "Supertrend", "series-4", false]];

export async function page(root, [symbol], ctx) {
  const live = h("div");
  const chart = h("div");
  const readings = h("div");
  const side = h("div", { class: "stack" });
  const depth = h("div");
  let frame = ctx.prefs.default_timeframe && FRAMES.some(([id]) => id === ctx.prefs.default_timeframe) ? ctx.prefs.default_timeframe : "D1";
  let panel = "rsi";
  let snapshot = null;
  let candles = null;
  const stops = [];

  const info = await api.get(`/markets/instruments/${encodeURIComponent(symbol)}`);
  const overlayBoxes = OVERLAYS.map(([id, label, , on]) => { const [node, box] = check(label, on); box.addEventListener("change", () => draw()); return { id, node, box }; });
  const [bandNode, bandBox] = check("Bollinger bands", false);
  const [levelNode, levelBox] = check("Support and resistance", true);
  bandBox.addEventListener("change", () => draw());
  levelBox.addEventListener("change", () => draw());

  const watching = () => ctx.prefs.watchlist.includes(info.symbol);
  const watch = button(watching() ? "Remove from watchlist" : "Add to watchlist", async () => {
    const next = watching() ? ctx.prefs.watchlist.filter((s) => s !== info.symbol) : [...ctx.prefs.watchlist, info.symbol];
    ctx.prefs = { ...ctx.prefs, ...(await api.put("/preferences", { watchlist: next })) };
    watch.textContent = watching() ? "Remove from watchlist" : "Add to watchlist";
  }, "small");

  put(root,
    pageHead(info.symbol, `${info.name}. ${words(info.category)}, priced in ${info.quote_currency}.`, [supportChip(info.eligibility.platform_support), watch]),
    h("div", { class: "grid" },
      h("div", { class: "w8 stack" },
        card(null, {}, live, h("div", { class: "row spread" }, tabs(FRAMES, frame, (id) => { frame = id; loadChart(); }), tabs([["rsi", "RSI"], ["macd", "MACD"], ["none", "No indicator"]], panel, (id) => { panel = id; draw(); })),
          h("div", { class: "row small" }, overlayBoxes.map((o) => o.node), bandNode, levelNode), chart),
        card("Technical reading", { kind: "calculated", note: "Calculated from completed bars. It describes the past and is not advice to buy or sell." }, readings),
        card("Order book", { kind: "fact", note: "Shown only when the exchange itself provides it. It is never estimated from prices." }, depth)),
      h("div", { class: "w4" }, side)));

  const tradable = info.eligibility.platform_support === "paper_trading";
  const form = tradable ? ticket(ctx, { symbol: info.symbol, onPlaced: () => ctx.refreshCounts() }) : null;
  put(side,
    card("Paper order", { kind: "account" }, form || notice("", "Prices only", "Paper trading is not available for this instrument.")),
    card("Trading hours", {}, facts([
      ["Now", chip(info.calendar.is_open ? "Open" : "Closed", info.calendar.is_open ? "good" : "plain")],
      info.calendar.never_closes ? ["Hours", "All day, every day"] : ["Next opening", when(info.calendar.next_open)],
      ["Holiday today", info.calendar.holiday_today || "No"],
      ["Exchange", info.calendar.name], ["Time zone", info.calendar.timezone]]),
      info.calendar.holiday_table_covers_today ? null : notice("warn", null, "The holiday table does not cover today, so check the exchange's own calendar.")),
    card("Contract", {}, facts([
      ["Smallest price step", num(info.tick_size, info.precision)], ["Quantity step", `${amount(info.lot_step)} ${info.lot_step === 1 ? info.quantity_unit.replace(/^([a-z ]+)s$/, "$1") : info.quantity_unit}`],
      ["Units per lot", num(info.contract_size, 0)], ["Highest leverage", `${num(info.max_leverage, 0)}×`],
      ["Can be sold short", info.short_selling_allowed ? "Yes" : "No"], ["Sector", info.sector], ["ISIN", info.isin]]),
      info.notes.length ? h("ul", { class: "plain small muted" }, info.notes.map((n) => h("li", null, n))) : null),
    card("Rules in your country", {}, h("p", null, info.eligibility.summary), h("ul", { class: "plain small" }, info.eligibility.conditions.map((c) => h("li", null, c))),
      h("p", { class: "note" }, info.eligibility.disclaimer), h("ul", { class: "plain small" }, info.eligibility.sources.map((s) => h("li", null, h("a", { href: s.url, rel: "noopener noreferrer", target: "_blank" }, s.title))))));

  const time = (t) => (frame === "D1" || frame === "W1" ? day(t) : when(t));

  function draw() {
    if (!candles) return;
    const lines = snapshot?.lines || {};
    const overlays = OVERLAYS.filter((o, i) => overlayBoxes[i].box.checked && lines[o[0]]).map(([id, name, color]) => ({ name, color, values: lines[id] }));
    const bands = bandBox.checked && lines.bollinger_upper ? [{ name: "Bollinger bands", color: "series-3", low: lines.bollinger_lower, high: lines.bollinger_upper }] : [];
    const references = levelBox.checked && snapshot ? [snapshot.nearest_support && { name: "Support", value: snapshot.nearest_support.price ?? snapshot.nearest_support }, snapshot.nearest_resistance && { name: "Resistance", value: snapshot.nearest_resistance.price ?? snapshot.nearest_resistance }].filter((r) => r && Number.isFinite(r.value)).map((r) => ({ ...r, fit: false })) : [];
    let indicator = null;
    if (panel === "rsi" && lines.rsi) indicator = { height: 90, range: [0, 100], format: (v) => num(v, 0), tipFormat: (v) => num(v, 1), lines: [{ name: "RSI (14)", color: "series-5", values: lines.rsi }], references: [{ name: "High", value: 70 }, { name: "Low", value: 30 }] };
    if (panel === "macd" && lines.macd) indicator = { height: 90, lines: [{ name: "MACD", color: "series-5", values: lines.macd }, { name: "MACD signal", color: "series-8", values: lines.macd_signal }], bars: { name: "MACD difference", values: lines.macd_histogram, color: "axis", opacity: 0.8 }, format: price };
    put(chart, priceChart({ symbol: info.symbol, candles, overlays, bands, references, indicator, timeFormat: time }), source(snapshot?.data));
  }

  const source = (data) => data && h("div", { class: "small muted row" }, dataClass(data.data_class), `${data.bars} completed bars from ${sourceName(data.source)}, last one ${time(data.last_bar)}. Data quality ${data.quality.score} of 100.`,
    data.quality.issues.length || data.notes.length ? h("details", null, h("summary", null, "Notes"), h("ul", { class: "plain" }, [...data.quality.issues, ...data.notes].map((n) => h("li", null, n)))) : null);

  function loadChart() {
    const mine = frame;
    snapshot = null;
    candles = null;
    put(readings, h("div", { class: "loading" }));
    return load(chart, async () => {
      const [bars, technical] = await Promise.all([
        api.get(`/markets/ohlcv/${encodeURIComponent(info.symbol)}${query({ timeframe: mine, count: 200 })}`),
        api.get(`/analysis/technical/${encodeURIComponent(info.symbol)}${query({ timeframe: mine, count: 420 })}`).catch((error) => ({ error })),
      ]).catch((error) => {
        if (mine === frame) put(readings, h("p", { class: "muted" }, "A reading needs price history, and there is none."));
        throw error;
      });
      return { bars, technical };
    }, ({ bars, technical }) => {
      if (mine !== frame) return "";
      candles = bars.candles;
      if (technical.error) {
        put(readings, notice("warn", "No technical reading", technical.error.message));
        return [priceChart({ symbol: info.symbol, candles, timeFormat: time }), source(bars.data)];
      }
      // The reading uses more history than the chart shows, so the lines are matched by time.
      const place = new Map(technical.times.map((t, i) => [new Date(t).getTime(), i]));
      const pick = candles.map((c) => place.get(new Date(c.timestamp).getTime()));
      technical.lines = Object.fromEntries(Object.entries(technical.lines).map(([k, values]) => [k, pick.map((i) => (i === undefined ? null : values[i]))]));
      snapshot = technical;
      put(readings, reading(technical));
      queueMicrotask(draw);
      return "";
    });
  }

  function reading(t) {
    const r = t.readings;
    const bull = (v) => (v > 0 ? "up" : v < 0 ? "down" : "flat");
    return h("div", { class: "stack" },
      h("div", { class: "row" }, chip(`Market state: ${words(t.regime.primary)}`, "calculated"), chip(`Structure: ${words(t.structure.trend)}`, "calculated"), chip(`Supertrend: ${bull(r.supertrend_direction)}`, "calculated")),
      h("ul", { class: "plain small muted" }, t.regime.reasons.map((x) => h("li", null, x))),
      facts([
        ["Averages (20, 50, 200)", `${price(r.ema20)}, ${price(r.ema50)}, ${price(r.ema200)}`],
        ["RSI (14)", num(r.rsi, 1)], ["Trend strength (ADX)", num(r.adx, 1)],
        ["Usual bar range (ATR)", `${price(r.atr)} (${pct(r.atr_pct)})`], ["Yearly volatility", pct(r.annual_volatility_pct, 1)],
        ["Nearest support", t.nearest_support ? price(t.nearest_support.price ?? t.nearest_support) : "None found"],
        ["Nearest resistance", t.nearest_resistance ? price(t.nearest_resistance.price ?? t.nearest_resistance) : "None found"]]),
      t.candle_patterns.length || t.chart_patterns.length ? h("details", { class: "small" }, h("summary", null, "Patterns in recent bars"), h("ul", { class: "plain" }, [...t.candle_patterns, ...t.chart_patterns].map((p) => h("li", null, `${words(p.name)}: ${p.description || ""}`)))) : null,
      Object.keys(t.problems).length ? notice("warn", "Not everything could be calculated", Object.entries(t.problems).map(([k, v]) => `${words(k)}: ${v}`).join(" ")) : null);
  }

  let last = null;
  const showPrice = (q) => {
    const move = last === null ? 0 : q.last - last;
    last = q.last;
    return [h("div", { class: "row", style: { alignItems: "baseline" } },
      h("span", { class: `num ${move > 0 ? "up" : move < 0 ? "down" : ""}`, style: { fontSize: "30px", fontWeight: "650" } }, price(q.last)), h("span", { class: "muted" }, q.currency || info.quote_currency),
      freshness(q), h("span", { class: "small muted" }, `Bid ${price(q.bid)}, ask ${price(q.ask)}${q.spread_is_estimated ? " (estimated spread)" : ""}. ${sourceName(q.provider || q.source)}, ${ago(q.timestamp)}.`)),
    q.stale_reason ? h("p", { class: "small muted" }, q.stale_reason) : null];
  };
  await Promise.all([
    load(live, () => api.get(`/markets/quote/${encodeURIComponent(info.symbol)}`), showPrice),
    loadChart(),
    load(depth, () => (info.features.includes("order_book") ? api.get(`/markets/orderbook/${encodeURIComponent(info.symbol)}?depth=10`).catch((error) => ({ error })) : { error: { message: "None of your price sources provides an order book for this instrument." } }), (book) => {
      if (book.error) return h("p", { class: "muted" }, book.error.message);
      const most = Math.max(...book.bids.map((l) => l[1]), ...book.asks.map((l) => l[1]));
      const rows = book.bids.map((bid, i) => ({ bid, ask: book.asks[i] }));
      // The same number of decimals in the whole column, as many as the smallest tradable quantity has.
      const size = (v) => num(v, Math.max(0, Math.round(-Math.log10(info.lot_step))));
      return h("div", { class: "depth" }, table([
        { title: "Buy quantity", right: true, cell: (r) => [h("i", { style: { right: 0, width: `${(r.bid[1] / most) * 100}%`, left: "auto", background: "var(--series-6)" } }), size(r.bid[1])] },
        { title: "Bid", right: true, cell: (r) => price(r.bid[0]) }, { title: "Ask", right: true, cell: (r) => (r.ask ? price(r.ask[0]) : "–") },
        { title: "Sell quantity", right: true, cell: (r) => (r.ask ? [h("i", { style: { left: 0, width: `${(r.ask[1] / most) * 100}%`, right: "auto", background: "var(--series-8)" } }), size(r.ask[1])] : "–") },
      ], rows, { caption: "Order book" }), h("p", { class: "small muted" }, `${sourceName(book.source)}, ${ago(book.timestamp)}`));
    }),
  ]);
  stops.push(streamPrice(info.symbol, (event) => {
    if (event.type === "quote" && Number.isFinite(event.last)) put(live, showPrice(event));
    if (event.type === "error") toast(event.detail, "bad");
  }));
  return () => stops.forEach((stop) => stop());
}
