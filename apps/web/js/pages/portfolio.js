import { api } from "../api.js";
import { bars, chart, heatmap } from "../charts.js";
import { amount, card, h, load, money, notice, num, pageHead, pct, price, put, share, signed, stat, stats, table, words } from "../ui.js";

export async function page(root, _params, ctx) {
  const top = h("div");
  const map = h("div");
  const split = h("div");
  const list = h("div");
  const curve = h("div");
  const results = h("div");
  put(root, pageHead("Portfolio", "What the paper account holds, how it is spread, and how it did. No real money is involved.", [h("a", { class: "button small", href: "#/trade" }, "Trade"), h("a", { class: "button small", href: "#/risk" }, "Risk center")]),
    h("div", { class: "stack" }, top, h("div", { class: "grid" },
      card("What you hold", { wide: "w8 hud", kind: "account", note: "The area is the value of the position, and the colour is its result since you bought it." }, map),
      card("How it is spread", { wide: "w4", kind: "calculated" }, split),
      card("Positions", { kind: "account" }, list),
      card("Account value and falls", { wide: "w8", kind: "account" }, curve),
      card("Results", { wide: "w4", kind: "account" }, results))));

  const refresh = () => load(top, () => Promise.all([api.get("/demo/portfolio"), api.get("/risk/dashboard").catch(() => null)]), ([p, r]) => {
    ctx.currency = p.currency;
    const cash = (v) => money(v, p.currency);
    const held = p.positions.filter((x) => x.market_value !== null);
    const result = (x) => (x.fill_price > 0 ? (x.current_price / x.fill_price - 1) * 100 * (x.side === "BUY" ? 1 : -1) : 0);
    put(map, held.length ? heatmap(held.map((x) => ({ name: x.instrument.replace(/\.(NS|BO)$/, ""), title: `${x.instrument}, ${cash(x.market_value)}`, href: `#/markets/${encodeURIComponent(x.instrument)}`, weight: Math.max(x.market_value, 1e-9), change: result(x) })), { height: 270, most: 10, label: "Positions by value" }) : h("p", { class: "empty" }, "You hold nothing. The whole account is cash."));
    put(split, r?.exposure.available ? h("div", { class: "stack" },
      h("div", null, h("p", { class: "micro" }, "By sector"), bars(named(r.exposure.by_sector), { format: share })),
      h("div", null, h("p", { class: "micro" }, "By currency"), bars(named(r.exposure.by_currency), { format: share, tint: "series-3" })),
      h("div", null, h("p", { class: "micro" }, "By market"), bars(named(r.exposure.by_market), { format: share, tint: "series-7" }))) : h("p", { class: "empty" }, "Nothing to spread yet."));
    put(list, table([
      { title: "Instrument", cell: (x) => [h("a", { href: `#/markets/${encodeURIComponent(x.instrument)}` }, x.instrument), h("span", { class: "sub" }, `${x.side === "BUY" ? "Long" : "Short"} ${amount(x.quantity_lots)}`)] },
      { title: "Entry", right: true, minor: true, cell: (x) => price(x.fill_price) }, { title: "Now", right: true, cell: (x) => (x.current_price === null ? "No price" : price(x.current_price)) },
      { title: "Value", right: true, cell: (x) => cash(x.market_value) }, { title: "Of the account", right: true, minor: true, cell: (x) => (x.market_value === null || !p.equity ? "–" : pct((x.market_value / p.equity) * 100, 1)) },
      { title: "Result", right: true, cell: (x) => [signed(x.unrealized_pnl, cash), x.current_price === null ? null : h("span", { class: "sub num" }, pct(result(x), 2, { sign: true }))] },
      { title: "Loss at the stop", right: true, minor: true, cell: (x) => (x.risk_to_stop === null || x.risk_to_stop === undefined ? "No stop" : cash(x.risk_to_stop)) },
    ], p.positions, { empty: "No open positions.", caption: "Positions" }));
    return h("div", { class: "stack" },
      p.unpriced_symbols.length ? notice("warn", "Some positions have no price", `The account value leaves out ${p.unpriced_symbols.join(", ")}.`) : null,
      stats(stat(p.equity_is_complete ? "Account value" : "Account value (incomplete)", cash(p.equity)), stat("Cash", cash(p.balance)), stat("In positions", cash(p.gross_exposure), `${num(p.gross_exposure_multiple, 2)}× the account`), stat("Open result", signed(p.unrealized_pnl, cash)), stat("Closed result", signed(p.total_realized_pnl, cash), `${p.closed_trades_count} closed trades`)));
  }, { keep: true });
  const named = (values) => Object.entries(values).filter(([, v]) => v > 0).map(([name, value]) => ({ name: name === "null" ? "No sector" : name.length === 3 ? name : words(name), value }));

  await Promise.all([refresh(), load(curve, () => api.get("/demo/analytics"), (a) => {
    const cash = (v) => money(v, a.currency);
    put(results, h("div", { class: "stack" }, a.sample_note ? notice("warn", "Too few trades to judge", a.sample_note) : null, table([{ title: "", cell: (r) => r[0] }, { title: "", right: true, cell: (r) => r[1] }], [
      ["Closed trades", num(a.total_closed_trades, 0)], ["Won", a.win_rate === null ? "–" : pct(a.win_rate * 100, 0)], ["Average gain", cash(a.average_win)], ["Average loss", cash(a.average_loss)],
      ["Average per trade", signed(a.expectancy, cash)], ["Gains ÷ losses", a.profit_factor === null ? "–" : num(a.profit_factor)], ["Result for each unit at risk", a.average_r_multiple === null ? "–" : num(a.average_r_multiple)], ["Deepest fall", pct(a.max_drawdown_pct)], ["Charges paid", cash(a.total_commission)]], { caption: "Results of closed trades" })));
    if (a.equity_curve.length < 2) return h("p", { class: "empty" }, "The curve starts after your first closed trade.");
    let peak = 0;
    const falls = a.equity_curve.map((p) => { peak = Math.max(peak, p.equity); return peak > 0 ? -(1 - p.equity / peak) * 100 : 0; });
    return chart({ label: "Account value after each closed trade, and its fall from the highest value", times: a.equity_curve.map((p) => p.closed_at || p.step), timeFormat: (t) => (typeof t === "number" ? "Start" : new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short" })),
      panels: [{ height: 190, format: (v) => num(v, 0), lines: [{ name: "Account value", color: "accent", area: true, values: a.equity_curve.map((p) => p.equity) }] }, { height: 80, format: (v) => pct(v, 1), lines: [{ name: "Fall from the highest value", color: "series-8", values: falls }] }] });
  })]);
  const timer = setInterval(() => { if (!document.hidden) refresh(); }, 30000);
  window.addEventListener("accountchange", refresh);
  return () => { clearInterval(timer); window.removeEventListener("accountchange", refresh); };
}
