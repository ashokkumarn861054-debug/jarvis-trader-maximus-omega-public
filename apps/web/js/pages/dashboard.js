import { api, query } from "../api.js";
import { lineChart, meter } from "../charts.js";
import { positionColumns } from "../ticket.js";
import { ago, card, chip, evidence, freshness, h, load, money, notice, num, pageHead, pct, price, put, share, signed, sourceName, stat, stats, table } from "../ui.js";

export async function page(root, _params, ctx) {
  const top = h("div");
  const positions = h("div");
  const watch = h("div");
  const curve = h("div");
  const limits = h("div");
  const news = h("div");
  const sources = h("div");
  put(root,
    pageHead("Dashboard", "Your paper account, watchlist, and warnings. No real money is involved."),
    h("div", { class: "stack" }, sources, top,
      h("div", { class: "grid" },
        card("Watchlist", { wide: "w7", kind: "fact", actions: h("a", { class: "button small", href: "#/markets" }, "Edit") }, watch),
        card("Risk limits", { wide: "w5", kind: "account", actions: h("a", { class: "button small", href: "#/risk" }, "Details") }, limits),
        card("Open positions", { wide: "w7", kind: "account", actions: h("a", { class: "button small", href: "#/trade" }, "Trade") }, positions),
        card("Latest notifications", { wide: "w5", actions: h("a", { class: "button small", href: "#/alerts" }, "All") }, news),
        card("Closed trades: account value", { kind: "account" }, curve))));

  const refresh = () => load(top, () => api.get("/demo/portfolio"), (p) => {
    ctx.currency = p.currency;
    const cash = (v) => money(v, p.currency);
    put(positions, table(positionColumns(ctx, refresh), p.positions, { empty: "No open positions. Open an instrument to place a paper order.", caption: "Open positions" }));
    put(limits, h("div", { class: "stack" },
      meter("Loss today", Math.max(0, -(p.daily_pnl ?? 0)) / p.starting_balance, ctx.policy.max_daily_loss_pct, share),
      meter("Fall from the highest value", (p.drawdown_pct ?? 0) / 100, ctx.policy.max_total_drawdown_pct, share),
      meter("Money at risk to stops", (p.open_risk ?? 0) / (p.equity || p.balance), ctx.policy.max_open_risk_pct, share),
      meter("Open positions", p.open_positions_count, ctx.policy.max_open_positions, (v) => num(v, 0))));
    return h("div", { class: "stack" },
      p.emergency_stop ? notice("bad", "Emergency stop is on", "New positions are blocked. You can still close positions. Turn it off on the Paper trading page.") : null,
      p.unpriced_symbols.length ? notice("warn", "Some positions have no price", `The account value leaves out ${p.unpriced_symbols.join(", ")}.`) : null,
      p.reconciled ? null : notice("bad", "The account does not add up", p.discrepancies.join(" ")),
      stats(
        stat(p.equity_is_complete ? "Account value" : "Account value (incomplete)", cash(p.equity), `Started with ${cash(p.starting_balance)}`),
        stat("Today", signed(p.daily_pnl, cash), "Closed and open trades"),
        stat("Open profit or loss", signed(p.unrealized_pnl, cash), `${p.open_positions_count} open, ${p.pending_orders_count} waiting`),
        stat("Fall from the top", pct(p.drawdown_pct), `Highest value ${cash(p.peak_equity)}`)));
  }, { keep: true });

  const quotes = () => load(watch, () => api.get(`/markets/quotes${query({ symbols: ctx.prefs.watchlist.join(",") })}`), (rows) =>
    table([
      { title: "Instrument", cell: (q) => h("a", { href: `#/markets/${encodeURIComponent(q.instrument)}` }, q.instrument) },
      { title: "Last", right: true, cell: (q) => (q.error ? h("span", { title: q.detail }, "No price") : price(q.last)) },
      { title: "Bid / ask", right: true, minor: true, cell: (q) => (q.error ? "–" : [`${price(q.bid)} / ${price(q.ask)}`, q.spread_is_estimated ? h("span", { class: "sub" }, "Estimated spread") : null]) },
      { title: "Source", cell: (q) => (q.error ? h("span", { class: "muted small" }, q.detail) : [freshness(q), h("span", { class: "sub" }, `${sourceName(q.provider)}, ${ago(q.timestamp)}`)]) },
    ], rows, { empty: "Your watchlist is empty. Add instruments on the Markets page.", caption: "Watchlist" }), { keep: true });

  await Promise.all([
    refresh(), quotes(),
    load(curve, () => api.get("/demo/analytics"), (a) => a.equity_curve.length < 2
      ? h("p", { class: "empty" }, "The curve starts after your first closed trade.")
      : lineChart({ label: "Account value after each closed trade", times: a.equity_curve.map((p) => p.closed_at || p.step), timeFormat: (t) => (typeof t === "number" ? "Start" : new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short" })), lines: [{ name: "Account value", color: "series-1", values: a.equity_curve.map((p) => p.equity) }], format: (v) => num(v, 0) })),
    load(news, () => api.get("/notifications?limit=6"), (rows) => rows.length
      ? h("ul", { class: "list" }, rows.map((n) => h("li", null, h("strong", null, n.title), " ", n.is_read ? null : chip("New", "warn"), h("div", { class: "small muted" }, n.message), h("div", { class: "small muted" }, ago(n.created_at)))))
      : h("p", { class: "empty" }, "Nothing new.")),
    api.get("/providers").then(({ market_data: data }) => {
      if (data.sources.some((s) => s.status !== "not_configured" && s.status !== "simulated")) return;
      put(sources, notice("warn", "No price source is switched on", [
        "Prices stay empty until one is. ", h("a", { href: "#/system" }, "See the sources and how to switch them on"), "."]));
    }).catch(() => {}),
  ]);
  const timer = setInterval(() => { if (!document.hidden) { refresh(); quotes(); } }, 30000);
  void evidence;
  return () => clearInterval(timer);
}
