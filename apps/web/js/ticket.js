// The order form. It starts on the paper account every time, and it always shows the checks and the charges first.
import { api } from "./api.js";
import { brokerAccounts, modeBadge, MODES, newKey, openOrder } from "./brokerage.js";
import { symbolBox } from "./symbolbox.js";
import { amount, button, chip, facts, field, freshness, h, input, money, notice, num, pct, price, problem, put, select, signed, sourceName, tabs, toast, words } from "./ui.js";

const TYPES = [["MARKET", "Market"], ["LIMIT", "Limit"], ["STOP", "Stop entry"]];

/** What an accepted order waits for when it cannot fill at once. */
function waitsFor(quote, kind) {
  if (kind !== "MARKET") return "It would wait until the price reaches your level.";
  if (quote?.data_class === "end_of_day") return "There is no live price, only one for each day. It would fill at the opening price of the next trading day.";
  return "It would wait until the market opens.";
}

/**
 * The order form. ``fixed`` hides the instrument, because the page already shows one.
 * ``onDraft`` receives the levels of the order while it is written, so that a chart can show them.
 */
export function ticket(ctx, { symbol = "", fixed = false, onPlaced = () => {}, onDraft = () => {}, side = "BUY", origin = "person" } = {}) {
  if (!ctx.can("demo")) return notice("", "Read-only account", "Your role can view the paper account but cannot trade in it.");
  const place_ = symbolBox({ value: symbol, required: true });
  const instrument = place_.box;
  let direction = side;
  const buttons = [["BUY", "Buy", "buy"], ["SELL", "Sell short", "sell"]].map(([id, text, kind]) => h("button", { type: "button", data: { id, kind }, on: { click: () => choose(id) } }, text));
  const choose = (id) => {
    direction = id;
    for (const b of buttons) { b.setAttribute("aria-pressed", String(b.dataset.id === id)); b.className = b.dataset.id === id ? b.dataset.kind : ""; }
    forget();
  };
  let kind = "MARKET";
  const types = tabs(TYPES, kind, (id) => { kind = id; showEntry(); forget(); });
  types.setAttribute("aria-label", "Order type");
  const quantity = input({ type: "number", min: "0", step: "any", required: true, inputmode: "decimal" });
  const entry = input({ type: "number", min: "0", step: "any", inputmode: "decimal" });
  const stop = input({ type: "number", min: "0", step: "any", inputmode: "decimal", placeholder: "Exit price if wrong" });
  const target = input({ type: "number", min: "0", step: "any", inputmode: "decimal", placeholder: "Optional" });
  const entryField = field("Entry price", entry);
  const result = h("div", { "aria-live": "polite" });
  const place = button("Place paper order", () => send(), "primary");
  place.hidden = true;
  let checked = null;

  // Which account the order is for. Paper is chosen again on every visit, so that a real order is always a decision.
  let accounts = [];
  let account = null;
  const badge = h("div", { class: "order-head" }, modeBadge("paper"));
  const where = select([["", "Paper account"]], "");
  const whereField = field("Account", where);
  whereField.hidden = true;
  const product = select([["delivery", "Delivery"], ["intraday", "Closed the same day"]], "delivery");
  const valid = select([["DAY", "Today"], ["GTC", "Until canceled"]], "DAY");
  const atBroker = h("div", { class: "fields" }, field("Kind of trade", product), field("Valid", valid));
  // An order can name a saved strategy, so that its results are counted together.
  const plan = select([["", "None"]], "");
  const planField = field("Strategy", plan);
  planField.hidden = true;
  plan.addEventListener("change", () => forget());
  if (ctx.can("analyze")) {
    api.get("/strategies/versions").then((saved) => {
      const names = [...new Set(saved.filter((v) => v.stage !== "retired").map((v) => v.name.slice(0, 64)))];
      planField.hidden = !names.length;
      put(plan, h("option", { value: "" }, "None"), names.map((name) => h("option", { value: name }, name)));
    }).catch(() => {});
  }
  const sizer = ctx.can("analyze") ? button("Size it by risk", () => size(), "small quiet", { title: "The quantity that loses 1% of the account at the stop, within your limits" }) : null;
  const pickAccount = () => {
    account = accounts.find((a) => a.id === where.value) || null;
    const mode = account?.mode || "paper";
    form.dataset.mode = mode;
    put(badge, modeBadge(mode), account ? h("span", { class: "small muted" }, MODES[mode].text) : null);
    atBroker.hidden = !account;
    if (sizer) sizer.hidden = Boolean(account);
    buttons[1].textContent = account ? "Sell" : "Sell short";
    forget();
  };
  where.addEventListener("change", pickAccount);
  const offer = (list) => {
    accounts = list.filter((a) => a.status === "connected");
    whereField.hidden = !accounts.length;
    const chosen = account?.id || "";
    put(where, h("option", { value: "" }, "Paper account"), accounts.map((a) => h("option", { value: a.id, disabled: a.mode === "live_read_only" }, `${a.mode === "live_trading" ? "REAL MONEY: " : a.mode === "practice" ? "Practice: " : ""}${a.label} ${a.hint}${a.mode === "live_read_only" ? " (read only)" : ""}`)));
    where.value = accounts.some((a) => a.id === chosen && a.mode !== "live_read_only") ? chosen : "";
    if (where.value !== chosen || account) pickAccount();
  };

  const showEntry = () => { entryField.hidden = kind === "MARKET"; };
  const value = (box) => (box.value === "" ? undefined : Number(box.value));
  const forget = () => {
    checked = null;
    place.hidden = true;
    put(result);
    onDraft([["Entry", kind === "MARKET" ? undefined : value(entry), "accent"], ["Stop", value(stop), "bad"], ["Target", value(target), "good"]].filter(([, v]) => v > 0).map(([name, v, color]) => ({ name: `${name} (draft)`, price: v, color })));
  };

  function body() {
    const order = {
      instrument: instrument.value.trim().toUpperCase(), side: direction, order_type: kind,
      quantity_lots: value(quantity), stop_loss: value(stop), take_profit: value(target),
    };
    if (plan.value) order.strategy_tag = plan.value;
    if (kind === "LIMIT") order.limit_price = value(entry);
    if (kind === "STOP") order.stop_price = value(entry);
    return order;
  }

  /** The quantity whose loss at the stop is a small, fixed part of the account. The same agent that JARVIS uses. */
  async function size() {
    const symbol = instrument.value.trim().toUpperCase();
    // A market order starts from the price of this moment. Without one, the agent uses the last close and says so.
    const quote = kind === "MARKET" ? await api.get(`/markets/quote/${encodeURIComponent(symbol)}`).catch(() => null) : null;
    const from = kind === "MARKET" ? (direction === "BUY" ? quote?.ask : quote?.bid) : entry.value ? value(entry) : null;
    const done = await api.post("/agents/position_sizing/run", { instrument: symbol, params: { position_sizing: { ...(stop.value ? { stop: value(stop) } : {}), ...(from ? { entry: from } : {}) } } });
    if (done.status !== "ok") throw new Error(done.summary);
    if (!done.data.quantity) { toast(done.summary, "bad"); return; }
    quantity.value = done.data.quantity;
    if (!stop.value && direction === "BUY") stop.value = done.data.stop;
    forget();
    toast(done.summary);
  }

  async function check() {
    put(result, h("div", { class: "loading" }));
    place.hidden = true;
    const order = body();
    // The key is made here, so a double click or a lost answer never places the order twice.
    order.idempotency_key = newKey();
    if (account) return checkAtBroker(order);
    try {
      const view = await api.post("/demo/orders/preview", order);
      checked = order;
      put(result, preview(view, order.order_type));
      place.hidden = !view.decision.approved;
      if (!place.hidden) place.focus();
    } catch (error) {
      put(result, problem(error));
    }
  }

  /** For an account at a broker the check stores a draft, and the person confirms it in its own dialog. */
  async function checkAtBroker(order) {
    try {
      const draft = await api.post("/broker-orders", { ...order, account_id: account.id, product: product.value, time_in_force: valid.value, origin });
      put(result);
      openOrder(ctx, draft, { onChange: (done) => { if (done && !["draft", "withdrawn", "refused"].includes(done.state)) { quantity.value = ""; forget(); onPlaced(done); } } });
    } catch (error) {
      put(result, problem(error), error.body?.order_id ? button("See every check", () => openOrder(ctx, error.body.order_id), "small") : null);
    }
    return undefined;
  }

  function preview(view, kind) {
    const { decision, estimated_costs: costs } = view;
    const failed = decision.checks.filter((c) => !c.passed);
    return h(
      "div", { class: "stack" },
      decision.approved
        ? notice("good", "Passes the risk check", view.would_fill_now ? "It would fill at about the price below." : waitsFor(view.quote, kind))
        : notice("bad", "The risk check refuses this order", h("ul", { class: "plain" }, (decision.reasons.length ? decision.reasons : failed.map((c) => c.detail)).map((r) => h("li", null, r)))),
      facts([
        ["Estimated price", [price(view.estimated_fill_price), " ", view.quote?.currency || ""]],
        ["Order value", money(decision.order_value, decision.account_currency)],
        ["Loss at the stop", decision.computed_risk_amount ? `${money(decision.computed_risk_amount, decision.account_currency)} (${pct(decision.computed_risk_pct * 100)} of the account)` : "Not limited: no stop"],
        ["Target for each unit at risk", view.reward_to_risk != null ? `${num(view.reward_to_risk, 2)} to 1` : "No target"],
        ["Charges", costs ? [money(costs.total, costs.currency), costs.assumed ? " (assumed rates)" : ""] : "–"],
        ["Price used", view.quote ? [freshness(view.quote), ` ${sourceName(view.quote.provider)}`] : "–"],
      ]),
      h("details", { class: "small" }, h("summary", null, `${decision.checks.length} risk checks`),
        h("ul", { class: "plain" }, decision.checks.map((c) => h("li", null, chip(c.passed ? "Passed" : "Failed", c.passed ? "good" : "bad"), ` ${words(c.control)}: ${c.detail}`)))),
    );
  }

  async function send() {
    if (!checked) return;
    const order = await api.post("/demo/orders", checked);
    const waiting = order.status === "PENDING";
    toast(waiting ? `Order placed. It waits: ${words(order.order_type).toLowerCase()} ${amount(order.quantity_lots)} ${order.instrument}.` : `${order.side === "BUY" ? "Bought" : "Sold"} ${amount(order.quantity_lots)} ${order.instrument} at ${price(order.fill_price)} in the paper account.`);
    forget();
    quantity.value = "";
    onPlaced(order);
  }

  const form = h(
    "form", { class: "stack ticket", data: { mode: "paper" }, on: { submit: (event) => { event.preventDefault(); check(); }, input: forget } },
    badge, whereField, fixed ? null : field("Instrument", place_),
    h("div", { class: "sides", role: "group", "aria-label": "Side" }, buttons), types,
    h("div", { class: "fields" }, field("Quantity", quantity), entryField, field("Stop loss", stop), field("Take profit", target)),
    planField, atBroker,
    h("div", { class: "row" }, h("button", { type: "submit" }, "Check risk and cost"), sizer, place),
    result,
  );
  atBroker.hidden = true;
  brokerAccounts(ctx).then(offer).catch(() => {});
  // The list may change while the form is open: a permission ends by itself.
  const again = () => { if (form.isConnected) brokerAccounts(ctx, { fresh: true }).then(offer).catch(() => {}); else window.removeEventListener("brokerchange", again); };
  window.addEventListener("brokerchange", again);
  choose(side);
  showEntry();
  form.fill = (values) => { if (values.stop) stop.value = values.stop; if (values.symbol) instrument.value = values.symbol; if (values.quantity) quantity.value = values.quantity; if (values.target) target.value = values.target; if (values.limit) { types.querySelectorAll("button")[TYPES.findIndex(([id]) => id === "LIMIT")]?.click(); entry.value = values.limit; } forget(); };
  return form;
}

/** Open positions with their controls. */
export function positionColumns(ctx, refresh) {
  const act = (label, run, kind = "small") => button(label, async () => { await run(); await refresh(); }, kind);
  return [
    { title: "Instrument", cell: (p) => [h("a", { href: `#/markets/${encodeURIComponent(p.instrument)}` }, p.instrument), h("span", { class: "sub" }, `${p.side === "BUY" ? "Long" : "Short"} ${amount(p.quantity_lots)}`)] },
    { title: "Entry", right: true, cell: (p) => price(p.fill_price) },
    { title: "Now", right: true, cell: (p) => (p.current_price === null ? h("span", { title: p.price_problem || "" }, "No price") : [price(p.current_price), p.price_is_stale ? h("span", { class: "sub" }, "Last known") : null]) },
    { title: "Profit or loss", right: true, cell: (p) => signed(p.unrealized_pnl, (v) => money(v, ctx.currency)) },
    { title: "Stop / target", right: true, cell: (p) => [price(p.stop_loss), h("span", { class: "sub" }, price(p.take_profit))] },
    { title: "", cell: (p) => !ctx.can("demo") ? null : h("div", { class: "row" },
      p.hold_reason ? act("Confirm price", () => api.post(`/demo/orders/${p.order_id}/release`)) : null,
      act("Close", async () => { const done = await api.post(`/demo/orders/${p.order_id}/close`); toast(done.status === "CLOSED" ? `Closed ${p.instrument} at ${price(done.close_price)}.` : `${p.instrument} will close at the next price from its market.`); }),
      button("Move stop", () => moveStop(p, refresh), "small quiet")) },
  ];
}

async function moveStop(position, refresh) {
  const { dialog } = await import("./ui.js");
  const stop = input({ type: "number", step: "any", min: "0", value: position.stop_loss ?? "" });
  const target = input({ type: "number", step: "any", min: "0", value: position.take_profit ?? "" });
  const answer = await dialog(`Stop and target for ${position.instrument}`, h("div", { class: "fields" }, field("Stop loss", stop), field("Take profit", target)),
    [["Cancel", null], ["Save", () => ({ stop_loss: stop.value ? Number(stop.value) : undefined, take_profit: target.value ? Number(target.value) : undefined }), "primary"]]);
  if (!answer) return;
  if ((position.stop_loss && !answer.stop_loss) || (position.take_profit && !answer.take_profit)) {
    toast("A stop or a target can be moved, but not removed. Nothing was changed.", "bad");
    return;
  }
  await api.put(`/demo/orders/${position.order_id}/protection`, answer);
  toast("Stop and target saved.");
  await refresh();
}
