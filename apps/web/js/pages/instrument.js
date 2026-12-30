import { api } from "../api.js";
import { chartPane } from "../chartpane.js";
import { change, pulse, year } from "../quotes.js";
import { ticket } from "../ticket.js";
import { ago, amount, button, card, chip, day as dateOf, facts, freshness, h, legend, load, notice, num, pageHead, pct, price, put, sourceName, stat, state, stats, table, toast, when, words } from "../ui.js";
import { supportChip } from "./markets.js";

/** A reference rate or a middle price is not something anybody traded at, so it is named. */
const PRICE_KINDS = {
  last: "The last trade", close: "The closing price", settlement: "The settlement price", mid: "The middle between bid and ask", bid: "The bid", ask: "The ask",
  reference: "A reference rate, fixed once a day. Nobody trades at it", indicative: "Indicative: what some dealers show, not trades of one exchange",
};

export async function page(root, [symbol], ctx) {
  const live = h("div");
  const day = h("div");
  const readings = h("div");
  const side = h("div", { class: "stack" });
  const depth = h("div");
  const origin = h("div");
  const info = await api.get(`/markets/instruments/${encodeURIComponent(symbol)}`);
  ctx.lastSymbol = info.symbol;

  const watching = () => ctx.prefs.watchlist.includes(info.symbol);
  const watch = button(watching() ? "Remove from watchlist" : "Add to watchlist", async () => {
    const next = watching() ? ctx.prefs.watchlist.filter((s) => s !== info.symbol) : [...ctx.prefs.watchlist, info.symbol];
    ctx.prefs = { ...ctx.prefs, ...(await api.put("/preferences", { watchlist: next })) };
    watch.textContent = watching() ? "Remove from watchlist" : "Add to watchlist";
    window.dispatchEvent(new Event("watchlistchange"));
  }, "small");

  // The chart keeps the person's choice of bars and indicators for the next instrument.
  const store = `chart:${ctx.user.user_id}`;
  let settings = {};
  try { settings = JSON.parse(localStorage.getItem(store)) || {}; } catch { /* A damaged note starts afresh. */ }
  settings.frame ??= ctx.prefs.default_timeframe || "D1";
  let last = null;
  const pane = chartPane(ctx, {
    symbol: info.symbol, settings, height: 500, changed: (s) => localStorage.setItem(store, JSON.stringify(s)),
    onReading: (t) => put(readings, t.error ? notice("warn", "No technical reading", t.error.code === "NO_MARKET_DATA" ? "A reading needs price history, and there is none." : t.error.message) : reading(t)),
    onSource: (data) => put(origin, whereFrom(data)),
    onQuote: (event) => {
      if (event.type === "quote" && Number.isFinite(event.last)) put(live, showPrice(event));
      if (event.type === "error") toast(event.detail, "bad");
    },
  });

  const tradable = info.eligibility.platform_support === "paper_trading";
  const form = tradable ? ticket(ctx, { symbol: info.symbol, fixed: true, onPlaced: () => { ctx.refreshCounts(); pane.preview([]); window.dispatchEvent(new Event("accountchange")); }, onDraft: (levels) => pane.preview(levels) }) : null;

  put(root,
    pageHead(info.symbol, `${info.name}. ${words(info.category)}, priced in ${info.quote_currency}.`, [supportChip(info.eligibility.platform_support), h("a", { class: "button small", href: `#/assistant/${encodeURIComponent(info.symbol)}` }, "Ask JARVIS about it"), h("a", { class: "button small", href: `#/charts/${encodeURIComponent(info.symbol)}` }, "Open in the workspace"), watch]),
    h("div", { class: "grid" },
      h("div", { class: "w8 stack" },
        card(null, { wide: "hud" }, live, day, pane.node),
        card("Technical reading", { kind: "calculated", note: "Calculated from completed bars. It describes the past and is not advice to buy or sell." }, readings),
        card("Order book", { kind: "fact", note: "Shown only when the exchange itself provides it. It is never estimated from prices." }, depth)),
      h("div", { class: "w4" }, side),
      card("Where these numbers come from", { kind: "fact", wide: "w6" }, origin),
      card("Rules in your country", { wide: "w6" }, h("p", null, info.eligibility.summary), h("ul", { class: "plain small" }, info.eligibility.conditions.map((c) => h("li", null, c))),
        h("p", { class: "note" }, info.eligibility.disclaimer), h("ul", { class: "plain small" }, info.eligibility.sources.map((s) => h("li", null, h("a", { href: s.url, rel: "noopener noreferrer", target: "_blank" }, s.title)))))));

  const futures = h("div");
  api.get(`/markets/instruments/${encodeURIComponent(info.symbol)}/contracts`).then((found) => {
    const others = found.filter((c) => c.symbol !== info.symbol).slice(0, 8);
    if (others.length) {
      put(futures, card("Futures", { note: "Each contract is an instrument of its own with an own price and a last day." }, table([
        { title: "Contract", cell: (c) => h("a", { href: `#/markets/${encodeURIComponent(c.symbol)}` }, c.symbol) },
        { title: "Ends", right: true, cell: (c) => dateOf(c.expiry) },
        { title: "Size", right: true, cell: (c) => amount(c.contract_size) }], others, { caption: "Futures" })));
    }
  }).catch(() => {});

  put(side,
    card("New order", { kind: "account" }, form || notice("", "Prices only", "Paper trading is not available for this instrument.")),
    card("Trading hours", {}, facts([
      ["Now", chip(info.calendar.is_open ? "Open" : "Closed", info.calendar.is_open ? "good" : "plain")],
      info.calendar.never_closes ? ["Hours", "All day, every day"] : ["Next opening", when(info.calendar.next_open)],
      ["Holiday today", info.calendar.holiday_today || "No"],
      ["Exchange", info.calendar.name], ["Time zone", info.calendar.timezone]]),
      info.calendar.holiday_table_covers_today ? null : notice("warn", null, "The holiday table does not cover today, so check the exchange's own calendar.")),
    card("Contract", {}, facts([
      ["Smallest price step", num(info.tick_size, info.precision)], ["Quantity step", `${amount(info.lot_step)} ${info.lot_step === 1 ? info.quantity_unit.replace(/^([a-z ]+)s$/, "$1") : info.quantity_unit}`],
      ["Units per lot", num(info.contract_size, 0)], ["Highest leverage", `${num(info.max_leverage, 0)}×`],
      info.expiry ? ["Ends on", dateOf(info.expiry)] : null,
      info.underlying ? ["Follows", info.underlying.includes(".") || !info.expiry || info.quote_currency !== "INR" || info.exchange !== "MCX" ? h("a", { href: `#/markets/${encodeURIComponent(info.underlying)}` }, info.underlying) : words(info.underlying.toLowerCase())] : null,
      ["Can be sold short", info.short_selling_allowed ? "Yes" : "No"], info.sector ? ["Sector", info.sector] : null, info.isin ? ["ISIN", info.isin] : null,
      info.series ? ["Series", info.series] : null, info.mic ? ["Exchange code (MIC)", info.mic] : null,
      ...Object.entries(info.provider_symbols).map(([source, code]) => [`At ${sourceName(source)}`, h("span", { class: "small" }, code)])]),
      info.notes.length ? h("ul", { class: "plain small muted" }, info.notes.map((n) => h("li", null, n))) : null),
    futures);

  function whereFrom(data) {
    const { quality } = data;
    return h("div", { class: "stack" },
      facts([
        ["Source", h("span", { class: "row" }, sourceName(data.source), state(data.state))],
        data.source_symbol ? ["Its name there", h("code", { class: "small" }, data.source_symbol)] : null,
        ["The price is", PRICE_KINDS[data.price_kind] || words(data.price_kind)],
        ["In", `${data.currency || info.quote_currency}, days by the clock of ${words((data.timezone || info.calendar.timezone).split("/").pop())}`],
        ["Read", ago(data.retrieved_at)],
        ["stocks", "etfs"].includes(info.market) ? ["Older prices", data.adjusted ? "Adjusted for splits and bonus issues, not for dividends" : "The source does not say if they are adjusted for splits"] : null,
        ["Quality", h("span", { class: "row" }, chip({ good: "Good", usable: "Usable", poor: "Poor" }[quality.grade], { good: "good", usable: "warn", poor: "bad" }[quality.grade]), h("span", { class: "small" }, `${quality.score} of 100`))]]),
      quality.issues.length ? h("ul", { class: "plain small" }, quality.issues.map((x) => h("li", null, x))) : null,
      h("details", { class: "small" }, h("summary", null, "What was done to them"), h("ol", null, data.steps.map((x) => h("li", null, x)))), legend());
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

  const showPrice = (q) => {
    const move = last === null ? 0 : q.last - last;
    last = q.last;
    return [h("div", { class: "row", style: { alignItems: "baseline", gap: "4px 14px" } },
      h("span", { class: `readout ${move > 0 ? "flash-up" : move < 0 ? "flash-down" : ""}` }, price(q.last), " ", h("small", null, q.currency || info.quote_currency)),
      freshness(q), h("span", { class: "small muted" }, `Bid ${price(q.bid)}, ask ${price(q.ask)}. ${sourceName(q.provider || q.source)}, ${ago(q.timestamp)}.`),
      q.spread_is_estimated ? state("estimated", { more: "spread", why: "The source gives one price only. Bid and ask are that price with a typical distance between them." }) : null),
    q.stale_reason ? h("p", { class: "small muted" }, q.stale_reason) : null];
  };
  const showDay = async () => {
    const [q] = await pulse([info.symbol]);
    if (q.error || q.change_pct === null) return put(day);
    return put(day, h("div", { class: "day-stats" }, stats(
      stat("Change today", change(q), `From ${price(q.previous_close)}`), stat("Month", pct(q.returns_pct.month, 1, { sign: true })), stat("Year", pct(q.returns_pct.year, 1, { sign: true })),
      stat("In the year", year(q), `${price(q.year_low)} to ${price(q.year_high)}`), stat("Swings per year", pct(q.volatility_pct, 0), "From the last 20 days"))));
  };
  await Promise.all([
    load(live, () => api.get(`/markets/quote/${encodeURIComponent(info.symbol)}`), showPrice),
    showDay().catch(() => put(day)),
    load(depth, () => (info.features.includes("order_book") ? api.get(`/markets/orderbook/${encodeURIComponent(info.symbol)}?depth=10`).catch((error) => ({ error })) : { error: { message: "None of your price sources provides an order book for this instrument." } }), (book) => {
      if (book.error) return h("p", { class: "muted" }, book.error.message);
      const most = Math.max(...book.bids.map((l) => l[1]), ...book.asks.map((l) => l[1]));
      const rows = book.bids.map((bid, i) => ({ bid, ask: book.asks[i] }));
      // The same number of decimals in the whole column, as many as the smallest tradable quantity has.
      const size = (v) => num(v, Math.max(0, Math.round(-Math.log10(info.lot_step))));
      return h("div", { class: "depth" }, table([
        { title: "Buy quantity", right: true, cell: (r) => [h("i", { style: { right: 0, width: `${(r.bid[1] / most) * 100}%`, left: "auto", background: "var(--rise)" } }), size(r.bid[1])] },
        { title: "Bid", right: true, cell: (r) => price(r.bid[0]) }, { title: "Ask", right: true, cell: (r) => (r.ask ? price(r.ask[0]) : "–") },
        { title: "Sell quantity", right: true, cell: (r) => (r.ask ? [h("i", { style: { left: 0, width: `${(r.ask[1] / most) * 100}%`, right: "auto", background: "var(--fall)" } }), size(r.ask[1])] : "–") },
      ], rows, { caption: "Order book" }), h("p", { class: "small muted" }, `${sourceName(book.source)}, ${ago(book.timestamp)}`));
    }),
  ]);
  return () => pane.stop();
}
