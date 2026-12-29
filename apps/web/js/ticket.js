// The order form for the paper account. It always shows the risk check and the charges before an order is sent.
import { api } from "./api.js";
import { amount, button, chip, facts, field, freshness, h, input, money, notice, num, pct, price, problem, put, select, signed, sourceName, toast, words } from "./ui.js";

const TYPES = [["MARKET", "Market"], ["LIMIT", "Limit"], ["STOP", "Stop entry"]];

/** What an accepted order waits for when it cannot fill at once. */
function waitsFor(quote, kind) {
  if (kind !== "MARKET") return "It would wait until the price reaches your level.";
  if (quote?.data_class === "end_of_day") return "There is no live price, only one for each day. It would fill at the opening price of the next trading day.";
  return "It would wait until the market opens.";
}

export function ticket(ctx, { symbol = "", onPlaced = () => {}, side = "BUY" } = {}) {
  if (!ctx.can("demo")) return notice("", "Read-only account", "Your role can view the paper account but cannot trade in it.");
  const instrument = input({ type: "text", value: symbol, required: true, maxlength: "40", autocomplete: "off", placeholder: "RELIANCE.NS" });
  const direction = select([["BUY", "Buy"], ["SELL", "Sell short"]], side);
  const type = select(TYPES, "MARKET");
  const quantity = input({ type: "number", min: "0", step: "any", required: true, inputmode: "decimal" });
  const entry = input({ type: "number", min: "0", step: "any", inputmode: "decimal" });
  const stop = input({ type: "number", min: "0", step: "any", inputmode: "decimal", placeholder: "Exit price if wrong" });
  const target = input({ type: "number", min: "0", step: "any", inputmode: "decimal", placeholder: "Optional" });
  const entryField = field("Entry price", entry);
  const result = h("div", { "aria-live": "polite" });
  const place = button("Place paper order", () => send(), "primary");
  place.hidden = true;
  let checked = null;

  const showEntry = () => { entryField.hidden = type.value === "MARKET"; };
  type.addEventListener("change", showEntry);
  showEntry();
  const forget = () => { checked = null; place.hidden = true; put(result); };

  function body() {
    const value = (box) => (box.value === "" ? undefined : Number(box.value));
    const order = {
      instrument: instrument.value.trim().toUpperCase(), side: direction.value, order_type: type.value,
      quantity_lots: value(quantity), stop_loss: value(stop), take_profit: value(target),
    };
    if (type.value === "LIMIT") order.limit_price = value(entry);
    if (type.value === "STOP") order.stop_price = value(entry);
    return order;
  }

  async function check() {
    put(result, h("div", { class: "loading" }));
    place.hidden = true;
    const order = body();
    // The key is made here, so a double click or a lost answer never places the order twice.
    order.idempotency_key = crypto.randomUUID?.() || `web-${Date.now()}-${Math.random().toString(16).slice(2)}`;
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
    "form", { class: "stack", on: { submit: (event) => { event.preventDefault(); check(); }, input: forget } },
    h("div", { class: "fields" }, field("Instrument", instrument), field("Side", direction), field("Type", type)),
    h("div", { class: "fields" }, field("Quantity", quantity), entryField, field("Stop loss", stop), field("Take profit", target)),
    h("div", { class: "row" }, h("button", { type: "submit" }, "Check risk and cost"), place),
    result,
  );
  form.fill = (values) => { if (values.stop) stop.value = values.stop; if (values.symbol) instrument.value = values.symbol; if (values.quantity) quantity.value = values.quantity; if (values.target) target.value = values.target; forget(); };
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
  await api.put(`/demo/orders/${position.order_id}/protection`, answer);
  toast("Stop and target saved.");
  await refresh();
}
