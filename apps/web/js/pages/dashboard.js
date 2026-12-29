import { api } from "../api.js";
import { dayBand, gauge, heatmap, lineChart } from "../charts.js";
import { mountOrb } from "../orb.js";
import { moves, pulse, quoteTable } from "../quotes.js";
import { positionColumns } from "../ticket.js";
import { ago, card, chip, h, input, load, money, notice, num, pct, put, share, signed, stat, stats, table } from "../ui.js";

const EXAMPLES = ["Should I buy Reliance?", "How risky is my portfolio?", "Is the system healthy?"];

export async function page(root, _params, ctx) {
  const notes = h("div", { class: "stack" });
  const account = h("div");
  const curve = h("div");
  const key = h("div");
  const positions = h("div");
  const watch = h("div");
  const limits = h("div");
  const map = h("div");
  const world = h("div");
  const news = h("div");
  const now = new Date();
  const greeting = now.getHours() < 12 ? "Good morning" : now.getHours() < 17 ? "Good afternoon" : "Good evening";

  // The assistant's own corner. A question goes to its page, where the answer has room.
  const canvas = h("canvas", { class: "orb", "aria-hidden": "true" });
  const state = h("p", { class: "small muted" }, "Ready");
  const question = input({ type: "text", maxlength: "2000", placeholder: "Ask about a market or your account", "aria-label": "Ask JARVIS", autocomplete: "off" });
  const ask = (text) => { if (text.trim().length < 3) return; sessionStorage.setItem("question", text.trim()); location.hash = "#/assistant"; };
  const panel = h("div", { class: "orb-panel" }, canvas, h("div", { class: "orb-name" }, "JARVIS"), state,
    h("form", { class: "ask-bar", on: { submit: (event) => { event.preventDefault(); ask(question.value); } } }, question, h("button", { type: "submit", class: "primary" }, "Ask")),
    h("div", { class: "row small", style: { justifyContent: "center" } }, EXAMPLES.map((text) => h("button", { type: "button", class: "small quiet", on: { click: () => ask(text) } }, text))));

  put(root,
    h("div", { class: "page-head" }, h("p", { class: "eyebrow" }, `${greeting} · ${now.toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long" })}`), h("h1", null, "Mission control")),
    h("div", { class: "stack" }, notes,
      h("div", { class: "grid" },
        h("div", { class: "w8 stack" },
          card("Account value", { wide: "hud", kind: "account", actions: h("a", { class: "button small", href: "#/portfolio" }, "Portfolio") }, account, curve, key),
          card("Watchlist", { kind: "fact", actions: h("a", { class: "button small", href: "#/markets" }, "Edit") }, watch)),
        h("div", { class: "w4 stack" },
          card(null, { wide: "hud" }, panel),
          card("Risk limits", { kind: "account", actions: h("a", { class: "button small", href: "#/risk" }, "Risk center") }, limits)),
        card("Moves of the day", { wide: "w7", kind: "fact", note: "A larger tile moved more. Each change is measured from the last daily close." }, map),
        card("Exchanges today", { wide: "w5", kind: "fact", note: "The gold line is now. The bars show trading hours on your own clock." }, world),
        card("Open positions", { wide: "w8", kind: "account", actions: h("a", { class: "button small", href: "#/trade" }, "Trade") }, positions),
        card("Latest notifications", { wide: "w4", actions: h("a", { class: "button small", href: "#/alerts" }, "All") }, news))));
  const orb = mountOrb(canvas, { points: 460 });

  const refresh = () => load(account, () => api.get("/demo/portfolio"), (p) => {
    ctx.currency = p.currency;
    const cash = (v) => money(v, p.currency);
    put(positions, table(positionColumns(ctx, refresh), p.positions, { empty: "No open positions. Open an instrument to place a paper order.", caption: "Open positions", cards: true }));
    put(limits, h("div", { class: "gauges" },
      gauge("Loss today", Math.max(0, -(p.daily_pnl ?? 0)) / p.starting_balance, ctx.policy.max_daily_loss_pct, share),
      gauge("Fall from the top", (p.drawdown_pct ?? 0) / 100, ctx.policy.max_total_drawdown_pct, share),
      gauge("At risk to stops", (p.open_risk ?? 0) / (p.equity || p.balance), ctx.policy.max_open_risk_pct, share),
      gauge("Open positions", p.open_positions_count, ctx.policy.max_open_positions, (v) => num(v, 0))));
    put(notes,
      p.emergency_stop ? notice("bad", "Emergency stop is on", "New positions are blocked. You can still close positions. Turn it off with the red button at the top.") : null,
      p.unpriced_symbols.length ? notice("warn", "Some positions have no price", `The account value leaves out ${p.unpriced_symbols.join(", ")}.`) : null,
      p.reconciled ? null : notice("bad", "The account does not add up", p.discrepancies.join(" ")), sources);
    put(key, stats(
      stat("Today", signed(p.daily_pnl, cash), "Closed and open trades"),
      stat("Open profit or loss", signed(p.unrealized_pnl, cash), `${p.open_positions_count} open, ${p.pending_orders_count} waiting`),
      stat("Cash", cash(p.balance), `Started with ${cash(p.starting_balance)}`),
      stat("Fall from the top", pct(p.drawdown_pct), `Highest value ${cash(p.peak_equity)}`)));
    const total = p.equity === null ? null : (p.equity / p.starting_balance - 1) * 100;
    return h("div", { class: "row", style: { alignItems: "baseline", gap: "6px 18px" } }, h("span", { class: "readout" }, cash(p.equity)), h("span", { class: "num" }, signed(total, (v) => `${num(v, 2)}%`), h("span", { class: "muted" }, " since the start")),
      p.equity_is_complete ? null : chip("Incomplete, a price is missing", "warn"));
  }, { keep: true });

  const quotes = () => load(watch, () => pulse(ctx.prefs.watchlist), (rows) => {
    put(map, moves(rows).length ? heatmap(moves(rows), { height: 236 }) : h("p", { class: "empty" }, "No changes to show, because no price of your watchlist is known."));
    return quoteTable(rows, { empty: "Your watchlist is empty. Add instruments on the Markets page.", caption: "Watchlist", wide: false });
  }, { keep: true });
  const hours = () => load(world, () => api.get("/markets/sessions"), dayBand, { keep: true });

  let sources = null;
  api.get("/providers").then(({ market_data: data }) => {
    if (data.sources.some((s) => s.status !== "not_configured" && s.status !== "simulated")) return;
    sources = notice("warn", "No price source is switched on", ["Prices stay empty until one is. ", h("a", { href: "#/system" }, "See the sources and how to switch them on"), "."]);
    notes.append(sources);
  }).catch(() => {});
  api.get("/ai/status").then((s) => { state.textContent = s.mode === "model" ? "Ready. A language model writes the answers." : "Ready. Fixed rules write the answers."; }).catch(() => {});

  await Promise.all([
    refresh(), quotes(), hours(),
    load(curve, () => api.get("/demo/analytics"), (a) => a.equity_curve.length < 2
      ? h("p", { class: "small muted", style: { margin: "10px 0 14px" } }, "A curve of the account appears here after your first closed trade.")
      : lineChart({ label: "Account value after each closed trade", times: a.equity_curve.map((p) => p.closed_at || p.step), timeFormat: (t) => (typeof t === "number" ? "Start" : new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short" })), height: 190, lines: [{ name: "Account value", color: "accent", area: true, values: a.equity_curve.map((p) => p.equity) }], format: (v) => num(v, 0) })),
    load(news, () => api.get("/notifications?limit=6"), (rows) => rows.length
      ? h("ul", { class: "list" }, rows.map((n) => h("li", null, h("strong", null, n.title), " ", n.is_read ? null : chip("New", "warn"), h("div", { class: "small muted" }, n.message), h("div", { class: "small faint" }, ago(n.created_at)))))
      : h("p", { class: "empty" }, "Nothing new.")),
  ]);
  const timer = setInterval(() => { if (!document.hidden) { refresh(); quotes(); hours(); } }, 30000);
  window.addEventListener("accountchange", refresh);
  return () => { clearInterval(timer); orb.stop(); window.removeEventListener("accountchange", refresh); };
}
