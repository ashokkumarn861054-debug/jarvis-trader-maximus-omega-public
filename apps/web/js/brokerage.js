// What several pages need for broker accounts: the words for each kind of money, the life of an order, and the stops.
import { api, query } from "./api.js";
import { askProof } from "./proof.js";
import { ago, amount, button, chip, dialog, facts, field, h, input, money, notice, num, price, problem, put, select, sourceName, toast, when, words } from "./ui.js";

/** The four kinds of accounts, never mixed. The server decides which one an account is. */
export const MODES = {
  paper: { badge: "PAPER", kind: "good", title: "Paper", text: "Made-up money on this computer." },
  practice: { badge: "PRACTICE", kind: "practice", title: "Practice", text: "A broker's own test system. No real money." },
  live_read_only: { badge: "REAL ACCOUNT, READ ONLY", kind: "warn", title: "Real, read only", text: "Real money. Orders are blocked." },
  live_trading: { badge: "REAL MONEY, ORDERS ON", kind: "bad", title: "Real, orders on", text: "Orders you confirm spend real money." },
};
export const modeBadge = (mode, { short = false } = {}) => h("span", { class: `badge ${mode}${short ? " short" : ""}` }, short ? { practice: "PRACTICE", live_read_only: "READ ONLY", live_trading: "REAL MONEY", paper: "PAPER" }[mode] : MODES[mode]?.badge || words(mode));

const STATES = {
  draft: ["Waiting for you", "warn"], refused: ["Refused before it left", "bad"], withdrawn: ["Withdrawn", "plain"], sending: ["On its way", "warn"], uncertain: ["Not clear yet", "bad"],
  not_sent: ["Never left", "plain"], accepted: ["At the broker", "fact"], working: ["Open", "good"], partially_filled: ["Partly filled", "warn"], cancel_pending: ["Being cancelled", "warn"],
  filled: ["Filled", "good"], cancelled: ["Cancelled", "plain"], rejected: ["Rejected by the broker", "bad"], expired: ["Expired", "plain"],
};
export const stateChip = (state) => chip(...(STATES[state] || [words(state), "plain"]));
const MOVING = new Set(["sending", "uncertain", "accepted", "working", "partially_filled", "cancel_pending"]);
const WAITING = new Set(["accepted", "working", "partially_filled"]);

let asked = 0;
/** The person's broker accounts. Kept for the pages that only need their names, and read again when they may have changed. */
export async function brokerAccounts(ctx, { fresh = false } = {}) {
  if (!ctx.can("broker")) return [];
  if (!fresh && ctx.brokerAccounts) return ctx.brokerAccounts;
  const turn = (asked += 1);
  const rows = await api.get("/brokers/accounts");
  if (turn === asked) ctx.brokerAccounts = rows; // Not when a newer question is on its way or already answered.
  return rows;
}
export const brokersChanged = () => window.dispatchEvent(new Event("brokerchange"));

export const describeOrder = (o) => `${o.side === "BUY" ? "Buy" : "Sell"} ${amount(o.quantity)} ${o.instrument}`;
const TYPE = { MARKET: "Market", LIMIT: "Limit", STOP: "Stop", STOP_LIMIT: "Stop with a price limit" };
const accountName = (o) => `${o.account_label}${o.account_hint ? ` ${o.account_hint}` : ""}`;

/** Where an order is on its way: prepared, confirmed, at the broker, done. */
export function track(order) {
  const step = { draft: 0, refused: 0, withdrawn: 0, sending: 1, uncertain: 1, not_sent: 1, accepted: 2, working: 2, partially_filled: 2, cancel_pending: 2, filled: 3, cancelled: 3, rejected: 3, expired: 3 }[order.state] ?? 0;
  const bad = ["refused", "uncertain", "rejected", "not_sent"].includes(order.state);
  const names = ["Checked", "Confirmed", "At the broker", order.state === "filled" || step < 3 ? "Filled" : STATES[order.state][0]];
  return h("ol", { class: `track${bad ? " bad" : ""}`, "aria-label": `Progress: ${STATES[order.state]?.[0]}` }, names.map((name, i) => h("li", { class: i < step ? "done" : i === step ? "now" : "", "aria-current": i === step ? "step" : null }, h("i"), name)));
}

function priceLine(o) {
  const limit = o.limit_price === null ? "" : `${price(o.limit_price)}`;
  if (o.asked_type === "MARKET") return [h("strong", null, `Market, at ${limit} or better`), h("span", { class: "sub" }, "It is sent with this price limit, so it cannot trade far away from the price you saw.")];
  if (o.trigger_price !== null) return [h("strong", null, `Starts at ${price(o.trigger_price)}, then ${limit} or better`), h("span", { class: "sub" }, TYPE[o.order_type] || words(o.order_type))];
  return h("strong", null, `Limit ${limit} or better`);
}

/** Everything the person has to see before an order leaves. */
function sheet(o) {
  const p = o.preview || {};
  const own = (value, digits = 2) => money(value, p.account_currency || "INR", digits);
  return facts([
    ["Broker", h("strong", null, words(o.broker))], ["Account", h("strong", null, accountName(o))],
    ["Price", priceLine(o)],
    ["Valid", `${o.time_in_force === "GTC" ? "Until you cancel it" : "Today"}, ${o.product === "intraday" ? "closed the same day" : "for delivery"}`],
    o.strategy_tag ? ["Strategy", o.strategy_tag] : null,
    ["Value", h("strong", null, money(o.order_value, p.currency || "INR"), p.currency !== p.account_currency ? ` (${own(o.account_value)})` : "")],
    ["Loss at the stop", o.reduces ? "Makes a position smaller" : p.risk_amount ? `${own(p.risk_amount)}, ${num((p.risk_pct || 0) * 100, 2)}% of the account` : "Not limited: no stop"],
    o.stop_loss ? ["Stop-loss", price(o.stop_loss)] : null, o.take_profit ? ["Take profit", price(o.take_profit)] : null,
    ["Charges", p.charges ? [money(p.charges.total, p.charges.currency), h("span", { class: "sub" }, words(p.charges.source))] : "The broker gave no figure"],
    p.margin ? ["Money needed", own(p.margin)] : null,
    ["You hold now", Number(p.held) ? `${amount(p.held)}${p.held_average ? ` at ${price(p.held_average)}` : ""}` : "None"],
    ["Price used", p.price ? `${price(p.price.bid)} to ${price(p.price.ask)}, ${sourceName(p.price.source)}, ${ago(p.price.at)}` : "–"],
  ]);
}

const GROUPS = { identity: "Who, and may this account trade", integrity: "Is it the order you meant", risk: "Does it stay within the limits", execution: "Is the account's state known" };
function checkList(o) {
  if (!o.checks?.length) return null;
  const failed = o.checks.filter((c) => !c.passed);
  return h("details", { class: "small", open: failed.length > 0 }, h("summary", null, failed.length ? `${failed.length} of ${o.checks.length} checks failed` : `All ${o.checks.length} checks passed`),
    Object.entries(GROUPS).map(([group, title]) => {
      const rows = o.checks.filter((c) => c.group === group);
      return rows.length ? h("div", null, h("p", { class: "micro" }, title), h("ul", { class: "checks" }, rows.map((c) => h("li", { class: c.passed ? "ok" : "bad" }, h("span", { class: "visually-hidden" }, c.passed ? "Passed: " : "Failed: "), c.detail)))) : null;
    }));
}

const SOURCES = { person: "you", voice: "voice, for you to confirm", assistant: "the assistant, for you to confirm", gateway: "this application", broker: "the broker" };
function story(o) {
  const lines = (o.events || []).filter((e) => e.to || e.detail?.reason || e.kind !== "prepared");
  return lines.length ? h("details", { class: "small" }, h("summary", null, "What happened, step by step"), h("ul", { class: "list" }, lines.map((e) => h("li", null, h("strong", null, e.to ? STATES[e.to]?.[0] || words(e.to) : words(e.kind)), h("span", { class: "muted" }, ` ${new Date(e.at).toLocaleTimeString("en-IN")}, by ${SOURCES[e.source] || words(e.source)}`), e.detail?.reason ? h("div", null, e.detail.reason) : null)))) : null;
}

/**
 * One order in a dialog, from the sheet to confirm until its last fill. ``first`` is an order or its id.
 * Nothing is sent from here without the person's own click on the button that says so.
 */
export function openOrder(ctx, first, { onChange = () => {} } = {}) {
  const id = typeof first === "string" ? first : first.id;
  let order = typeof first === "string" ? null : first;
  let account = null;
  let timer = 0;
  let clock = 0;
  let gone = false;
  let touched = false;
  const body = h("div", { class: "stack" });
  const say = h("div", { "aria-live": "assertive" });
  const foot = h("div", { class: "buttons" });
  const box = h("dialog", { "aria-label": "Order at a broker", class: "order" }, body, say, foot);
  const close = () => { gone = true; clearTimeout(timer); clearInterval(clock); box.close(); box.remove(); if (touched) { onChange(order); brokersChanged(); } };
  const attempt = (run) => async () => { put(say); try { await run(); } catch (error) { put(say, problem(error)); await look(true); } };
  const look = async (quiet = false) => {
    try { order = await api.get(`/broker-orders/${encodeURIComponent(id)}`); } catch (error) { if (!quiet) put(say, problem(error)); return; }
    if (!gone) draw();
  };
  const plan = () => { clearTimeout(timer); if (!gone && MOVING.has(order.state)) timer = setTimeout(() => look(true), order.state === "sending" ? 900 : 2500); };

  function draw() {
    clearInterval(clock);
    const real = order.mode === "live_trading" || order.mode === "live_read_only";
    const can = (what) => account?.capabilities?.includes(what);
    box.dataset.mode = order.mode;
    put(body,
      h("div", { class: "order-head" }, modeBadge(order.mode), stateChip(order.state), order.origin === "voice" || order.origin === "assistant" ? chip(`Prepared by ${order.origin === "voice" ? "voice" : "the assistant"}`, "model") : null),
      h("h2", { class: `order-title ${order.side === "BUY" ? "up" : "down"}` }, describeOrder(order)),
      track(order), order.state_reason && order.state !== "draft" ? h("p", { class: "muted" }, order.state_reason) : null,
      order.state === "uncertain" ? notice("bad", "Nobody knows yet whether the broker has this order", "It is being looked up every few seconds, and it is never sent a second time. The account takes no new orders until this is clear.") : null,
      Number(order.filled_quantity) > 0 ? notice(order.state === "filled" ? "good" : "", `${amount(order.filled_quantity)} of ${amount(order.quantity)} filled`, order.average_price ? `Average price ${price(order.average_price)}` : "") : null,
      sheet(order), protection(real), checkList(order), story(order),
      order.broker_order_id ? h("p", { class: "small muted" }, `The broker's number: ${order.broker_order_id}. Ours: ${order.our_reference}.`) : null);
    put(foot);
    if (order.state === "draft") return confirming(real);
    if (WAITING.has(order.state)) {
      if (can("modify_orders")) foot.append(button("Change it", attempt(change)));
      foot.append(button("Cancel this order", attempt(async () => { touched = true; order = await api.post(`/broker-orders/${id}/cancel`); draw(); }), "danger"));
    }
    if (order.state === "uncertain" && account && !can("find_by_reference")) foot.append(button("I looked at the broker", attempt(resolve), "primary"));
    if (needsStop()) foot.append(button("Place the stop-loss", attempt(protect), "primary"));
    foot.append(h("button", { type: "button", on: { click: close } }, "Close"));
    plan();
    return undefined;
  }

  const needsStop = () => order.state === "filled" && order.preview?.protection === "not_attached" && order.stop_loss && !order.reduces;
  function protection(real) {
    if (order.preview?.protection !== "not_attached") return null;
    if (needsStop()) return notice("warn", "This position has no stop at the broker yet", `${words(order.broker)} cannot attach one to an order. Place it now as a second order. It counts for today only.`);
    return order.state === "draft" ? notice("warn", "The stop-loss is not sent with this order", `${words(order.broker)} cannot attach one. After the fill, a button here prepares it as a second order.${real ? " Until then nothing limits the loss." : ""}`) : null;
  }

  /** The last step. The button works only while the checked prices are fresh, and only after the person said they looked. */
  function confirming(real) {
    const seen = h("input", { type: "checkbox" });
    const left = h("span", { class: "num" });
    const send = h("button", { type: "button", class: real ? "danger" : "primary" }, real ? `Send this real order to ${words(order.broker)}` : `Send to ${words(order.broker)}'s practice system`);
    send.disabled = real;
    seen.addEventListener("change", () => { send.disabled = !seen.checked; });
    send.addEventListener("click", async () => {
      if (send.disabled) return;
      send.disabled = true;
      touched = true;
      clearInterval(clock);
      put(say);
      try {
        order = await api.post(`/broker-orders/${id}/confirm`, { digest: order.digest });
        draw();
      } catch (error) {
        put(say, problem(error));
        await look(true);
      }
    });
    const until = performance.now() + (order.seconds_left || 0) * 1000;
    const tick = () => {
      const seconds = Math.max(0, Math.round((until - performance.now()) / 1000));
      left.textContent = seconds ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")} left` : "Time is up";
      if (!seconds) { clearInterval(clock); send.disabled = seen.disabled = true; put(say, notice("warn", "Prices move, so this check has ended", "Close this and check the order again.")); }
    };
    if (real) body.append(h("label", { class: "check sure" }, seen, h("span", null, "I have checked this order. It uses real money.")));
    put(foot, h("span", { class: "grow small muted" }, left), h("button", { type: "button", on: { click: async () => { touched = true; await api.post(`/broker-orders/${id}/cancel`).catch(() => {}); close(); } } }, "Withdraw"), send);
    clock = setInterval(tick, 1000);
    tick();
  }

  async function change() {
    const limit = input({ type: "number", step: "any", min: "0", value: order.limit_price ?? "", required: true });
    const trigger = input({ type: "number", step: "any", min: "0", value: order.trigger_price ?? "" });
    const quantity = input({ type: "number", step: "any", min: "0", value: Number(order.quantity), required: true });
    const wanted = await dialog("Change this order", h("div", { class: "fields" }, field("Price limit", limit), order.trigger_price ? field("Starts at", trigger) : null, field("Quantity", quantity)), [["Back", null], ["Check the change", () => ({ limit_price: Number(limit.value), quantity: Number(quantity.value), ...(order.trigger_price ? { trigger_price: Number(trigger.value) } : {}) }), "primary"]]);
    if (!wanted) return;
    const shown = await api.post(`/broker-orders/${id}/change`, wanted);
    const sure = await dialog("Send this change?", h("div", { class: "stack" }, facts([["Order", describeOrder(order)], ["Price limit", `${price(order.limit_price)}, then ${price(shown.change.limit_price)}`], shown.change.trigger_price ? ["Starts at", price(shown.change.trigger_price)] : null, ["Quantity", `${amount(order.quantity)}, then ${amount(shown.change.quantity)}`], ["Value", money(shown.change.account_value, order.preview?.account_currency || "INR")]]), h("p", { class: "small muted" }, `All ${shown.checks.length} checks passed again.`)), [["Back", null], ["Send the change", true, order.mode === "practice" ? "primary" : "danger"]]);
    if (!sure) return;
    touched = true;
    order = await api.post(`/broker-orders/${id}/change`, { ...wanted, digest: shown.digest });
    toast("The broker has the change.");
    draw();
  }

  async function resolve() {
    const number = input({ type: "text", maxlength: "64", placeholder: "The broker's order number" });
    const answer = await dialog("What does the broker's own page show?", h("div", { class: "stack" }, h("p", null, "This sandbox cannot be asked about an order, so please look at it yourself."), field("Order number, if it is there", number)), [["Back", null], ["It is not there", { found: false }], ["It is there", () => ({ found: true, broker_order_id: number.value.trim() }), "primary"]]);
    if (!answer) return;
    touched = true;
    order = await api.post(`/broker-orders/${id}/resolve`, answer);
    draw();
  }

  async function protect() {
    const next = await api.post("/broker-orders", {
      account_id: order.account_id, instrument: order.instrument, side: order.side === "BUY" ? "SELL" : "BUY", order_type: "STOP", quantity_lots: Number(order.filled_quantity), stop_price: Number(order.stop_loss),
      product: order.product, time_in_force: "DAY", idempotency_key: newKey(),
    });
    close();
    openOrder(ctx, next, { onChange });
  }

  box.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
  document.body.append(box);
  if (order) draw(); else put(body, h("div", { class: "loading" }));
  box.showModal();
  brokerAccounts(ctx).then((all) => { account = all.find((a) => a.id === order?.account_id) || null; if (order && !gone && order.state !== "draft") draw(); }).catch(() => {});
  if (!order) look().then(() => brokerAccounts(ctx)).then((all) => { account = all.find((a) => a.id === order?.account_id) || null; if (order && !gone) draw(); }).catch(() => {});
}

/** A key for one wish. Sending the same wish twice with it places one order. */
export const newKey = () => crypto.randomUUID?.() || `web-${Date.now()}-${Math.random().toString(16).slice(2)}`;

export function orderTable(ctx, refresh) {
  return [
    { title: "Order", cell: (o) => [describeOrder(o), h("span", { class: "sub" }, `${words(o.broker)}, ${accountName(o)}`)] },
    { title: "Money", cell: (o) => modeBadge(o.mode, { short: true }) },
    { title: "State", full: true, cell: (o) => [stateChip(o.state), o.state_reason && ["refused", "rejected", "uncertain", "not_sent"].includes(o.state) ? h("span", { class: "sub wrap" }, o.state_reason) : null] },
    { title: "Price", right: true, cell: (o) => (o.average_price ? [price(o.average_price), h("span", { class: "sub" }, "Filled")] : [price(o.limit_price), h("span", { class: "sub" }, "Limit")]) },
    { title: "Filled", right: true, tight: true, cell: (o) => `${amount(o.filled_quantity)} of ${amount(o.quantity)}` },
    { title: "When", tight: true, cell: (o) => [when(o.created_at, { time: false }), h("span", { class: "sub" }, when(o.created_at, { date: false }))] },
    { title: "", tight: true, cell: (o) => button("Open", () => openOrder(ctx, o.id, { onChange: refresh }), "small") },
  ];
}

// Emergency stops ------------------------------------------------------------------------------------------------

const SCOPE = { server: "Everyone on this server", all: "All of your accounts", account: "One account", strategy: "One strategy" };
export const stopTitle = (stop, accounts = []) => (stop.scope === "account" ? accounts.find((a) => a.id === stop.target)?.label || "One account" : stop.scope === "strategy" ? `Strategy ${words(stop.target)}` : SCOPE[stop.scope]);

function report(done) {
  const cancelled = done.accounts.reduce((sum, a) => sum + a.cancelled.length, 0);
  const failed = done.accounts.flatMap((a) => a.failed);
  if (failed.length) toast(`The stop is on, but ${failed.length} order${failed.length === 1 ? "" : "s"} could not be cancelled: ${failed.map((f) => `${f.order} (${f.reason})`).join("; ")}. Look at the broker's own page.`, "bad");
  else toast(cancelled ? `The stop is on. ${cancelled} waiting order${cancelled === 1 ? "" : "s"} cancelled at the broker.` : "The emergency stop is on.");
  window.dispatchEvent(new Event("accountchange"));
  brokersChanged();
}

/** Turn a stop on. It needs one confirmation and no password, because stopping is always easy. */
export async function stopNow(ctx, scope = "all", target = "") {
  const accounts = await brokerAccounts(ctx).catch(() => []);
  const what = select([["all", "All of my accounts, paper included"], ...accounts.map((a) => [`account:${a.id}`, `Only ${a.label} ${a.hint}`]), ["strategy", "Only one strategy"], ...(ctx.can("admin") ? [["server", "Everyone on this server"]] : [])], scope === "account" ? `account:${target}` : scope);
  const strategy = input({ type: "text", maxlength: "64", placeholder: "The strategy's name", value: scope === "strategy" ? target : "" });
  const named = field("Strategy", strategy);
  const show = () => { named.hidden = what.value !== "strategy"; };
  what.addEventListener("change", show);
  show();
  const why = input({ type: "text", maxlength: "300", placeholder: "Optional" });
  const answer = await dialog("Stop trading?", h("div", { class: "stack" },
    h("p", null, "New orders are blocked at once, and waiting orders that would add risk are cancelled. Orders that only make a position smaller stay, and so do your positions: nothing is sold by itself."),
    h("div", { class: "fields" }, field("What to stop", what), named, field("Why", why))),
  [["Cancel", null], ["Stop now", () => ({ scope: what.value.split(":")[0], target: what.value.startsWith("account:") ? what.value.slice(8) : what.value === "strategy" ? strategy.value.trim() : "", reason: why.value.trim() }), "danger"]]);
  if (!answer) return false;
  report(await api.post("/emergency-stops", answer));
  return true;
}

/** Turn a stop off. This one asks who is there. */
export async function releaseStop(stop, title) {
  const done = await askProof("Allow trading again?", [h("p", null, `${title}: ${stop.reason || "no reason was written down"}. It has been on since ${when(stop.set_at)}.`), h("p", { class: "muted" }, "Orders will pass through the usual checks again. Nothing that was cancelled comes back.")], (who) => api.post(`/emergency-stops/${encodeURIComponent(stop.id)}/clear`, who), { label: "Turn the stop off" });
  if (!done) return false;
  toast("The emergency stop is off.");
  window.dispatchEvent(new Event("accountchange"));
  brokersChanged();
  return true;
}

export const listOrders = (options = {}) => api.get(`/broker-orders${query(options)}`);
