import { api } from "../api.js";
import { bars, lineChart } from "../charts.js";
import { positionColumns, ticket } from "../ticket.js";
import { button, card, check, chip, confirm, dataClass, dialog, field, h, input, load, money, notice, num, pageHead, pct, price, put, select, signed, stat, stats, table, tabs, toast, when, words } from "../ui.js";

const STATUS = { PENDING: ["Waiting", "warn"], FILLED: ["Open", "good"], CLOSED: ["Closed", "plain"], REJECTED: ["Refused", "bad"], CANCELLED: ["Cancelled", "plain"] };
export const statusChip = (s) => { const [text, kind] = STATUS[s] || [words(s), "plain"]; return chip(text, kind); };

export async function page(root, _params, ctx) {
  const top = h("div");
  const open = h("div");
  const waiting = h("div");
  const history = h("div");
  let view = "orders";
  const canTrade = ctx.can("demo");
  put(root,
    pageHead("Paper trading", "Practice with real prices and made-up money. Every order passes the same risk check, and charges follow published rates.", canTrade ? [
      button("Emergency stop", () => stopSwitch(), "danger"), button("Start again", () => reset())] : null),
    h("div", { class: "stack" }, top, h("div", { class: "grid" },
      h("div", { class: "w8 stack" }, card("Open positions", { kind: "account" }, open), card("Waiting orders", { kind: "account" }, waiting)),
      h("div", { class: "w4" }, card("New order", {}, ticket(ctx, { symbol: ctx.prefs.default_instrument?.includes(".") ? ctx.prefs.default_instrument : "", onPlaced: () => refresh() }))),
      card("Records", { kind: "account", actions: tabs([["orders", "Orders"], ["performance", "Performance"], ["ledger", "Balance changes"], ["journal", "Notes"]], view, (id) => { view = id; records(); }) }, history))));

  async function stopSwitch() {
    const now = await api.get("/demo/account");
    if (now.emergency_stop) {
      if (!(await confirm("Turn off the emergency stop?", "New paper orders will be allowed again, after the usual risk check.", "Turn off"))) return;
      await api.post("/demo/emergency-stop", { active: false, reason: "Turned off on the page" });
    } else {
      if (!(await confirm("Stop all new trading?", "Waiting orders are cancelled and new positions are blocked. Open positions stay open, and you can close them.", "Stop now", "danger"))) return;
      await api.post("/demo/emergency-stop", { active: true, reason: "Turned on on the page" });
    }
    await refresh();
  }

  async function reset() {
    const balance = input({ type: "number", min: "100", value: "1000000", step: "any" });
    const currency = select(["INR", "USD", "EUR", "GBP"], ctx.currency || "INR");
    const [node, box] = check("Drop open positions without settling them");
    const answer = await dialog("Start the paper account again", h("div", { class: "stack" }, h("p", null, "Earlier trades stay in your history."), h("div", { class: "fields" }, field("Starting balance", balance), field("Currency", currency)), node),
      [["Cancel", null], ["Start again", () => ({ starting_balance: Number(balance.value), currency: currency.value, void_open: box.checked }), "primary"]]);
    if (!answer) return;
    await api.post("/demo/account/reset", answer);
    toast("The paper account starts again.");
    await refresh();
  }

  async function refresh() {
    await load(top, () => api.get("/demo/portfolio"), (p) => {
      ctx.currency = p.currency;
      const cash = (v) => money(v, p.currency);
      put(open, table(positionColumns(ctx, refresh), p.positions, { empty: "No open positions.", caption: "Open positions" }));
      put(waiting, table([
        { title: "Instrument", cell: (o) => [o.instrument, h("span", { class: "sub" }, `${words(o.order_type.toLowerCase())} ${o.side === "BUY" ? "buy" : "sell"} ${num(o.quantity_lots, o.quantity_lots % 1 ? 2 : 0)}`)] },
        { title: "Level", right: true, cell: (o) => price(o.limit_price ?? o.stop_price) },
        { title: "Stop / target", right: true, cell: (o) => [price(o.stop_loss), h("span", { class: "sub" }, price(o.take_profit))] },
        { title: "Placed", cell: (o) => when(o.created_at) },
        { title: "", cell: (o) => (canTrade ? button("Cancel", async () => { await api.post(`/demo/orders/${o.order_id}/cancel`); toast("Order cancelled."); await refresh(); }, "small") : null) },
      ], p.pending_orders, { empty: "No waiting orders.", caption: "Waiting orders" }));
      return h("div", { class: "stack" },
        p.emergency_stop ? notice("bad", "Emergency stop is on", "New positions are blocked. Press Emergency stop again to turn it off.") : null,
        p.unpriced_symbols.length ? notice("warn", "Some positions have no price", `The account value leaves out ${p.unpriced_symbols.join(", ")}.`) : null,
        stats(stat("Account value", cash(p.equity)), stat("Cash balance", cash(p.balance)), stat("Today", signed(p.daily_pnl, cash)), stat("Size of positions", cash(p.gross_exposure), `${num(p.gross_exposure_multiple, 2)}× the account`)));
    }, { keep: true });
    await records();
  }

  async function records() {
    if (view === "orders") return load(history, () => api.get("/demo/orders?limit=100"), (rows) => table([
      { title: "Placed", cell: (o) => when(o.created_at) },
      { title: "Order", cell: (o) => [o.instrument, h("span", { class: "sub" }, `${o.side === "BUY" ? "Buy" : "Sell"} ${num(o.initial_quantity, o.initial_quantity % 1 ? 2 : 0)}, ${words(o.order_type.toLowerCase()).toLowerCase()}`)] },
      { title: "Status", cell: (o) => [statusChip(o.status), o.rejection_reason || o.close_reason ? h("span", { class: "sub wrap" }, words(o.rejection_reason || o.close_reason)) : null] },
      { title: "In", right: true, cell: (o) => price(o.fill_price) }, { title: "Out", right: true, cell: (o) => price(o.close_price) },
      { title: "Charges", right: true, cell: (o) => money(o.commission_cost, ctx.currency) },
      { title: "Result", right: true, cell: (o) => (o.realized_pnl === null ? "–" : signed(o.realized_pnl, (v) => money(v, ctx.currency))) },
      { title: "Price", cell: (o) => (o.data_class ? dataClass(o.data_class) : "–") },
    ], rows, { empty: "No orders yet.", caption: "Orders" }), { keep: true });
    if (view === "ledger") return load(history, () => api.get("/demo/ledger"), (rows) => h("div", null, table([
      { title: "Time", cell: (r) => when(r.effective_at) }, { title: "What", cell: (r) => words(r.kind) },
      { title: "Amount", right: true, cell: (r) => signed(r.amount, (v) => money(v, ctx.currency)) }, { title: "Balance after", right: true, cell: (r) => money(r.balance_after, ctx.currency) },
    ], rows, { caption: "Balance changes" }), h("p", { class: "row" }, button("Check the sums", async () => { const r = await api.get("/demo/reconcile"); toast(r.reconciled ? `Everything adds up (${r.orders_checked} orders checked).` : r.discrepancies.join(" "), r.reconciled ? "" : "bad"); }, "small"))), { keep: true });
    if (view === "journal") return load(history, () => api.get("/demo/journal"), (rows) => {
      const note = h("textarea", { maxlength: "2000", "aria-label": "New note", placeholder: "What did you see, and what did you decide?" });
      return h("div", { class: "stack" }, canTrade ? h("div", { class: "stack" }, note, button("Save note", async () => { if (!note.value.trim()) return; await api.post("/demo/journal", { note: note.value.trim() }); await records(); }, "small")) : null,
        rows.length ? h("ul", { class: "list" }, rows.map((n) => h("li", null, h("div", { class: "small muted" }, when(n.created_at)), h("p", { class: "wrap" }, n.note)))) : h("p", { class: "empty" }, "No notes yet."));
    });
    return load(history, () => api.get("/demo/analytics"), (a) => {
      const cash = (v) => money(v, a.currency);
      return h("div", { class: "stack" }, a.sample_note ? notice("warn", "Too few trades to judge", a.sample_note) : null,
        stats(stat("Closed trades", num(a.total_closed_trades, 0)), stat("Won", a.win_rate === null ? "–" : pct(a.win_rate * 100, 0)), stat("Result after charges", signed(a.net_result, cash)), stat("Average per trade", signed(a.expectancy, cash)), stat("Gains ÷ losses", a.profit_factor === null ? "–" : num(a.profit_factor), a.profit_factor_note), stat("Deepest fall", pct(a.max_drawdown_pct)), stat("Charges paid", cash(a.total_commission))),
        a.equity_curve.length > 1 ? lineChart({ label: "Account value after each closed trade", times: a.equity_curve.map((p) => p.closed_at || "start"), timeFormat: (t) => (t === "start" ? "Start" : new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short" })), lines: [{ name: "Account value", color: "series-1", values: a.equity_curve.map((p) => p.equity) }], format: (v) => num(v, 0) }) : null,
        a.by_strategy.length ? [h("h3", null, "By strategy"), bars(a.by_strategy.map((s) => ({ name: s.strategy === "untagged" ? "No label" : words(s.strategy), value: s.net_result })), { format: cash })] : null);
    });
  }
  await refresh();
  const timer = setInterval(() => { if (!document.hidden && !document.querySelector("dialog[open]")) refresh(); }, 30000);
  return () => clearInterval(timer);
}
