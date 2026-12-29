import { api } from "../api.js";
import { brokerAccounts, brokersChanged, listOrders, MODES, modeBadge, orderTable, releaseStop, stopNow, stopTitle } from "../brokerage.js";
import { lineChart } from "../charts.js";
import { icon } from "../icons.js";
import { askProof, proof } from "../proof.js";
import { ago, amount, button, card, check, chip, confirm, dialog, facts, field, formDialog, h, input, load, money, notice, num, pageHead, price, put, select, signed, stat, stats, table, tabs, toast, when, words } from "../ui.js";

const cash = (account, value, digits = 2) => money(value, account.balances?.currency || account.currency || "INR", digits);
const clock = (value) => new Date(value).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
const DOING = {
  profile: "account details", balances: "balances", positions: "positions", holdings: "holdings", quotes: "prices", preview: "cost preview", fees: "charges", place_orders: "place orders", modify_orders: "change orders", cancel_orders: "cancel orders",
  order_status: "order status", order_book: "order book", find_by_reference: "find a lost order", fills: "fills", attached_stops: "stops attached to orders", short_sales: "short sales",
};

export function page(root, params, ctx) {
  if (!ctx.can("broker")) {
    put(root, pageHead("Brokers", "Connections to real and practice accounts."), notice("", "Your role cannot use broker accounts", "An administrator can give you the role of a trader."));
    return null;
  }
  return params[0] ? one(root, params[0], ctx) : all(root, ctx);
}

// All accounts ----------------------------------------------------------------------------------------------------

async function all(root, ctx) {
  const ladder = h("div", { class: "ladder" });
  const accounts = h("div");
  const orders = h("div");
  const stops = h("div");
  const ready = h("div");
  const matrix = h("div");
  let catalog = null;
  const connect = (id) => connectDialog(ctx, catalog, id);
  put(root,
    pageHead("Brokers", "Connect your own accounts. Every screen shows which kind of money an account uses, and no order leaves without your own confirmation.", [button([icon("plus"), "Connect an account"], () => connect(), "primary")]),
    h("div", { class: "stack" }, ladder, accounts, h("div", { class: "grid" },
      h("div", { class: "w8 stack" }, card("Orders at brokers", { kind: "account" }, orders),
        card("Emergency stops", { actions: button("Stop trading", () => stopNow(ctx), "small danger") }, stops)),
      card("Before the first real order", { wide: "w4 hud", note: "Meeting all of these places no order. Each one still passes every check and waits for your confirmation." }, ready),
      card("What each broker's interface can do", { note: "Read in each broker's own documentation. “Documentation only” means that there is no code for it here." }, matrix))));

  function rungs(rows) {
    const count = (mode) => rows.filter((a) => a.mode === mode).length;
    put(ladder, ["paper", "practice", "live_read_only", "live_trading"].map((mode) => {
      const many = mode === "paper" ? 1 : count(mode);
      const until = mode === "live_trading" && many ? rows.filter((a) => a.mode === mode).map((a) => a.permission.expires_at).sort()[0] : null;
      return h("div", { class: `rung ${mode}${many ? " on" : ""}` }, h("i", { class: "lamp" }), h("div", null, h("strong", null, MODES[mode].title), h("span", null, MODES[mode].text)),
        h("b", null, mode === "paper" ? "On" : many || "None"), until ? h("small", null, `Until ${clock(until)}`) : null);
    }));
  }

  const showAccounts = () => load(accounts, () => brokerAccounts(ctx, { fresh: true }), (rows) => {
    rungs(rows);
    if (!rows.length) return h("div", { class: "card start" }, icon("brokers"), h("div", null, h("h2", null, "No broker is connected"), h("p", null, "Paper trading works without one. To try a broker's own system first, a practice account at Alpaca or OANDA is free, and Upstox has a sandbox for its customers.")), h("div", { class: "row" }, button("Connect an account", () => connect(), "primary")));
    return h("div", { class: "accounts" }, rows.map((a) => tile(a)), button([icon("plus"), "Connect another account"], () => connect(), "card more"));
  }, { keep: true });

  const showOrders = () => load(orders, () => listOrders({ limit: 25 }), (rows) => table(orderTable(ctx, refresh), rows, { empty: "No order has been prepared for a broker yet. Choose an account in the order form of an instrument.", caption: "Orders at brokers", cards: true, tall: rows.length > 8 }), { keep: true });
  const showStops = () => load(stops, async () => [await api.get("/emergency-stops"), await brokerAccounts(ctx)], ([on, rows]) => h("div", { class: "stack" },
    on.length ? h("ul", { class: "list" }, on.map((s) => h("li", null, h("div", { class: "row spread" }, h("strong", { class: "down" }, stopTitle(s, rows)), s.scope === "server" && !ctx.can("admin") ? null : button("Turn off", () => releaseStop(s, stopTitle(s, rows)), "small")), h("div", { class: "small muted" }, `${s.reason || "No reason written down"}. On since ${when(s.set_at)}.`))))
      : h("p", { class: "calm" }, h("i", { class: "lamp on" }), "No stop is on."),
    h("details", { class: "small" }, h("summary", null, "What a stop does"), h("p", { class: "muted" }, catalog?.open_order_policy || "New orders are blocked at once."))), { keep: true });
  const showReady = () => load(ready, () => api.get("/live/readiness"), (r) => {
    const met = r.gates.filter((g) => g.passed).length;
    return h("div", { class: "stack" },
      h("div", { class: "row spread" }, h("span", { class: "readout small-readout" }, `${met}`, h("small", null, ` of ${r.gates.length} met`)), chip(r.ready ? "Real orders are possible" : "Real orders are blocked", r.ready ? "bad" : "good")),
      h("ol", { class: "gates" }, r.gates.map((g) => h("li", { class: g.passed ? "ok" : "" }, h("strong", null, g.requirement), g.passed ? null : h("span", null, g.detail)))),
      h("details", { class: "small" }, h("summary", null, "The way there, step by step"), h("ol", { class: "plain" }, r.steps.map((s) => h("li", null, s)))),
      h("p", { class: "small muted" }, r.evidence));
  }, { keep: true });
  const showMatrix = () => load(matrix, async () => (catalog ??= await api.get("/brokers")), (c) => table([
    { title: "Broker", cell: (b) => [h("strong", null, b.title), h("span", { class: "sub" }, b.region)] },
    { title: "Here", cell: (b) => (b.status === "adapter" ? h("div", { class: "row" }, b.systems.practice ? modeBadge("practice") : null, b.systems.live ? chip("Real account", "warn") : null) : chip("Documentation only", "plain")) },
    { title: "Practice system", minor: true, cell: (b) => h("span", { class: "small" }, b.practice) },
    { title: "Sign-in", minor: true, cell: (b) => h("span", { class: "small" }, b.sign_in, h("span", { class: "sub" }, b.session_life)) },
    { title: "Real money from India", minor: true, cell: (b) => h("span", { class: "small" }, b.permission) },
    { title: "", tight: true, cell: (b) => h("div", { class: "row pair" }, button("Details", () => about(b), "small quiet"), b.status === "adapter" ? button("Connect", () => connect(b.id), "small") : null) },
  ], c.brokers, { caption: "Brokers", cards: true }), { keep: true });

  const refresh = () => Promise.all([showAccounts().then(showStops), showOrders(), showReady()]);
  await Promise.all([showMatrix(), refresh()]);
  const timer = setInterval(() => { if (!document.hidden && !document.querySelector("dialog[open]")) refresh(); }, 20000);
  window.addEventListener("brokerchange", refresh);
  return () => { clearInterval(timer); window.removeEventListener("brokerchange", refresh); };
}

function tile(a) {
  const change = a.day && a.day.opening ? a.day.worth - a.day.opening : null;
  return h("a", { class: `card account ${a.mode}`, href: `#/brokers/${encodeURIComponent(a.id)}` },
    h("div", { class: "row spread" }, modeBadge(a.mode), h("span", { class: "small muted" }, a.broker_title)),
    h("div", { class: "account-name" }, a.label, a.hint ? h("small", null, ` ${a.hint}`) : null),
    a.sign_in_needed ? h("p", { class: "small" }, h("strong", { class: "down" }, "Sign in again"), ` ${a.status_detail}`)
      : h("div", { class: "row spread", style: { alignItems: "baseline" } }, h("span", { class: "readout account-worth" }, a.balances?.worth ? cash(a, a.balances.worth, 0) : "–"), change === null ? null : h("span", { class: "small" }, signed(change, (v) => cash(a, v, 0)), h("span", { class: "muted" }, " today"))),
    h("div", { class: "row small" }, state(a), a.stops.length ? chip("Stop is on", "bad") : null, a.open_orders ? chip(`${a.open_orders} open order${a.open_orders === 1 ? "" : "s"}`, "warn") : null,
      a.permission?.active ? chip(`Orders allowed until ${clock(a.permission.expires_at)}`, "bad") : null, h("span", { class: "faint" }, a.last_synced_at ? `Compared ${ago(a.last_synced_at)}` : "Not compared yet")));
}
const state = (a) => (a.sign_in_needed ? chip("Signed out", "bad") : a.reconciled ? chip("Records agree", "good") : chip("Records differ", "bad"));

function about(b) {
  const does = Object.entries(b.systems).map(([name, system]) => [name === "live" ? "Works here (real)" : "Works here (practice)", system.capabilities.map((c) => DOING[c] || words(c)).join(", ")]);
  return dialog(b.title, h("div", { class: "stack" }, facts([["Region", b.region], ["Accounts", b.account_types], ["Markets", b.markets], ["Sign-in", b.sign_in], ["Lasts", b.session_life], ["Orders", b.order_types], ["Practice", b.practice], ["Streaming", b.streaming], ["Request limits", b.limits], ["Prices", b.data], ["Permission", b.permission], ["Terms", b.terms], ...does,
    ["Evidence", b.evidence], ["Source", h("a", { href: b.documentation, target: "_blank", rel: "noreferrer noopener" }, "The broker's documentation")], ["Read on", b.checked_on]]),
  b.limitations.length ? h("div", null, h("p", { class: "micro" }, "Good to know"), h("ul", { class: "plain small" }, b.limitations.map((l) => h("li", null, l)))) : null), [["Close", null, "primary"]]);
}

// Connecting ------------------------------------------------------------------------------------------------------

async function connectDialog(ctx, catalog, wanted) {
  const usable = catalog.brokers.filter((b) => b.status === "adapter");
  const who = await proof();
  const broker = select(usable.map((b) => [b.id, `${b.title}, ${b.region}`]), wanted && usable.some((b) => b.id === wanted) ? wanted : usable[0].id);
  const label = input({ type: "text", maxlength: "80", placeholder: "Such as “Family account”" });
  const kind = h("div");
  const rest = h("div", { class: "stack" });
  let environment = "practice";
  let boxes = [];
  const chosen = () => usable.find((b) => b.id === broker.value);
  const systems = () => {
    const b = chosen();
    if (!b.systems[environment]) environment = b.systems.practice ? "practice" : "live";
    put(kind, tabs([["practice", "Practice system"], ["live", "Real account"]].filter(([id]) => b.systems[id]), environment, (id) => { environment = id; draw(); }));
    draw();
  };
  const draw = () => {
    const b = chosen();
    const system = b.systems[environment];
    boxes = system.fields.map((f) => [f.name, input({ type: f.secret ? "password" : "text", autocomplete: "off", required: true, maxlength: "4000", spellcheck: "false" }), f]);
    put(rest,
      environment === "live" ? notice("warn", "This is a real account", "It starts read-only. Real orders need the operator's switch, your authenticator app, and a permission with your own limits.") : notice("", "No real money", b.practice),
      h("div", null, h("p", { class: "micro" }, `At ${b.title}`), h("ol", { class: "plain small" }, system.steps.map((s) => h("li", null, s)))),
      system.signs_in_on_broker_page ? field("Redirect address to enter there", input({ type: "text", readonly: true, value: catalog.redirect_address, class: "mono", on: { focus: (e) => e.target.select() } })) : null,
      h("div", { class: "fields" }, boxes.map(([, box, f]) => field(f.label, box, f.help || null)), field("Your name for it", label)),
      environment === "live" ? h("div", null, h("p", { class: "micro" }, "Show that it is you"), who.node) : null,
      h("p", { class: "small muted" }, system.signs_in_on_broker_page ? `You sign in on ${b.title}'s own page next. This application never sees that password.` : "The keys are stored encrypted on this server, are sent to this broker only, and are never shown again."));
  };
  broker.addEventListener("change", systems);
  systems();
  const made = await formDialog("Connect an account", [h("div", { class: "fields" }, field("Broker", broker), h("div", { class: "field" }, h("span", { class: "label-text" }, "Which system"), kind)), rest], {
    label: "Connect", style: "wide-dialog",
    run: () => api.post("/brokers/accounts", { broker: broker.value, environment, label: label.value.trim(), credentials: Object.fromEntries(boxes.map(([name, box]) => [name, box.value.trim()])), ...(environment === "live" ? who.values() : {}) }),
  });
  if (!made) return;
  await brokerAccounts(ctx, { fresh: true });
  brokersChanged();
  if (made.sign_in_needed && made.signs_in_on_broker_page) return void signIn(made);
  toast(`${made.broker_title} is connected: ${made.badge.toLowerCase()}.`);
  location.hash = `#/brokers/${encodeURIComponent(made.id)}`;
}

async function signIn(account) {
  const { address } = await api.post(`/brokers/accounts/${encodeURIComponent(account.id)}/sign-in`);
  if (await confirm(`Sign in at ${account.broker_title}`, `${new URL(address).host} opens in this window. After you sign in there, you come back here by yourself.`, "Go there")) location.href = address;
}

// One account -----------------------------------------------------------------------------------------------------

async function one(root, id, ctx) {
  const key = encodeURIComponent(id);
  const box = h("div");
  put(root, box);
  const refresh = () => load(box, () => api.get(`/brokers/accounts/${key}`), (a) => draw(a), { keep: true });
  const act = (run) => async () => { await run(); await refresh(); brokersChanged(); };

  function draw(a) {
    const live = a.environment === "live";
    const day = a.day && a.day.opening ? a.day.worth - a.day.opening : null;
    return [
      h("div", { class: "page-head" }, h("p", { class: "eyebrow" }, h("a", { href: "#/brokers" }, "Brokers"), ` · ${a.broker_title}`),
        h("div", { class: "row spread" }, h("h1", null, a.label, a.hint ? h("small", { class: "muted" }, ` ${a.hint}`) : null), h("div", { class: "row" },
          a.signs_in_on_broker_page ? button(a.sign_in_needed ? "Sign in" : "Sign in again", () => signIn(a), a.sign_in_needed ? "primary small" : "small") : null,
          a.sign_in_needed ? null : button("Compare now", act(async () => { const r = await api.post(`/brokers/accounts/${key}/sync`); toast(r.ok ? "Holdings and orders agree with the broker." : r.detail || "The records differ.", r.ok ? "" : "bad"); }), "small"),
          button("Stop this account", () => stopNow(ctx, "account", a.id).then((done) => done && refresh()), "small danger"), button("Disconnect", () => leave(a), "small quiet"))),
        h("div", { class: `banner ${a.mode}` }, modeBadge(a.mode), h("span", null, a.meaning), a.verified_by ? h("span", { class: "small muted" }, `Known from: ${a.verified_by}`) : null)),
      h("div", { class: "stack" },
        a.stops.map((s) => notice("bad", stopTitle(s, [a]), h("div", { class: "row spread" }, h("span", null, s.text), s.scope === "server" && !ctx.can("admin") ? null : button("Turn off", () => releaseStop(s, stopTitle(s, [a])).then((done) => done && refresh()), "small")))),
        a.sign_in_needed ? notice("warn", "You are signed out at the broker", h("div", { class: "row spread" }, h("span", null, a.status_detail), a.signs_in_on_broker_page ? button("Sign in", () => signIn(a), "small primary") : null)) : null,
        a.reconciled || a.sign_in_needed ? null : notice("bad", a.last_synced_at ? "The broker's record is different" : "Not compared with the broker yet", h("div", null, a.differences.length ? h("ul", { class: "plain" }, a.differences.map((d) => h("li", null, d))) : null, h("p", null, "New orders wait until this is settled. If you know why, for example because you traded in the broker's own app, take over its record."), a.differences.length ? button("Take over the broker's record", () => accept(a), "small") : null)),
        stats(stat("Worth", a.balances?.worth ? cash(a, a.balances.worth) : "–", a.balances?.at ? `At ${when(a.balances.at)}` : null), stat("Free for orders", a.balances?.available ? cash(a, a.balances.available) : "–"),
          stat("Today", day === null ? "–" : signed(day, (v) => cash(a, v))), stat("Fall from the top", a.day?.peak ? `${num(Math.max(0, 1 - a.day.worth / a.day.peak) * 100, 2)}%` : "–", a.day?.peak ? `Highest ${cash(a, a.day.peak, 0)}` : null), stat("Open orders", num(a.open_orders, 0))),
        h("div", { class: "grid" },
          live ? card("Permission for real orders", { wide: "w5 hud", kind: "account" }, permission(a)) : null,
          card("What it holds", { wide: live ? "w7" : "w8", kind: "account" }, table([
            { title: "Instrument", cell: (x) => [x.recognised && x.symbol ? h("a", { href: `#/markets/${encodeURIComponent(x.symbol)}` }, x.symbol) : x.symbol, h("span", { class: "sub" }, x.recognised ? (x.kind === "holding" ? "Long-term" : "Today's position") : "Not known here, so it cannot be checked")] },
            { title: "Quantity", right: true, cell: (x) => amount(x.quantity) }, { title: "Average", right: true, cell: (x) => price(x.average_price) }, { title: "Last", right: true, cell: (x) => (x.last_price ? price(x.last_price) : "–") },
            { title: "Result", right: true, cell: (x) => (x.unrealized === null ? "–" : signed(Number(x.unrealized), (v) => cash(a, v))) },
          ], a.holdings, { empty: a.last_synced_at ? "Nothing is held." : "Not read yet.", caption: "Holdings", cards: true })),
          card("Orders", { wide: "w8", kind: "account" }, table(orderTable(ctx, refresh), a.orders, { empty: "No orders here yet.", caption: "Orders", cards: true, tall: a.orders.length > 8 })),
          card("Connection", { wide: "w4" }, facts([["Broker", a.broker_title], ["System", a.environment === "live" ? "Real" : "Practice"], ["Checked", when(a.verified_at)], ["Signed in until", a.signed_in_until ? when(a.signed_in_until) : "No end"], ["Compared", ago(a.last_synced_at)], ["Currency", a.currency]]), h("details", { class: "small" }, h("summary", null, "What this connection can do"), h("p", { class: "muted" }, a.capabilities.map((c) => DOING[c] || words(c)).join(", ")))),
          a.worth_by_day.length > 1 ? card("Worth, day by day", { kind: "account" }, lineChart({ label: "Worth of the account at each day's last comparison", times: a.worth_by_day.map((d) => d.day), timeFormat: (t) => new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short" }), height: 180, lines: [{ name: "Worth", color: "accent", area: true, values: a.worth_by_day.map((d) => d.worth) }], format: (v) => num(v, 0) })) : null)),
    ];
  }

  function permission(a) {
    const p = a.permission;
    if (p?.active) {
      const share = (used, most) => Math.min(100, (Number(used) / Number(most)) * 100);
      const meter = (title, used, most, text) => h("div", null, h("div", { class: "row spread small" }, h("span", null, title), h("span", { class: "num" }, text)), h("div", { class: `meter ${share(used, most) > 80 ? "bad" : "warn"}` }, h("i", { style: { width: `${share(used, most)}%` } })));
      return h("div", { class: "stack" }, notice("bad", `Real orders are allowed until ${clock(p.expires_at)}`, "It ends by itself, and at once when you end it, sign out, change your password, or restart the program."),
        meter("Orders used", p.orders_used, p.bounds.max_orders, `${p.orders_used} of ${p.bounds.max_orders}`), meter("Value used", p.value_used, p.bounds.max_day_value, `${cash(a, p.value_used, 0)} of ${cash(a, p.bounds.max_day_value, 0)}`),
        facts([["Largest order", cash(a, p.bounds.max_order_value, 0)], ["Largest quantity", amount(p.bounds.max_quantity)], ["Instruments", p.bounds.symbols.join(", ")], ["Sides", p.bounds.sides.map((s) => (s === "BUY" ? "Buy" : "Sell")).join(" and ")]]),
        h("div", { class: "row" }, button("End it now", act(async () => { await api.remove(`/brokers/accounts/${key}/permission`); toast("Real orders are blocked again."); }), "danger")));
    }
    return h("div", { class: "stack" }, h("p", null, h("strong", null, "Real orders are blocked. "), "You can allow them for a few hours, for the instruments you name, and up to the amounts you set."),
      p?.ended_because ? h("p", { class: "small muted" }, `The last permission ended because ${p.ended_because}.`) : null,
      a.obstacles.length ? h("div", null, h("p", { class: "micro" }, "First"), h("ul", { class: "plain small" }, a.obstacles.map((o) => h("li", null, o)))) : null,
      h("div", { class: "row" }, button("Allow real orders…", () => allow(a), a.obstacles.length ? "" : "danger", a.obstacles.length ? { disabled: true, title: "Settle the points above first" } : {}), a.obstacles.some((o) => o.includes("authenticator")) ? h("a", { class: "button small", href: "#/settings" }, "Settings") : null));
  }

  async function allow(a) {
    const { permission: most } = await api.get("/brokers");
    const number = (props) => input({ type: "number", min: "0", step: "any", required: true, ...props });
    const each = number({ max: String(most.max_order_value), value: String(Math.min(5000, most.max_order_value)) });
    const total = number({ max: String(most.max_day_value), value: String(Math.min(10000, most.max_day_value)) });
    const count = number({ step: "1", min: "1", max: String(most.max_orders), value: "2" });
    const quantity = number({ value: "10" });
    const hours = number({ min: "0.25", max: String(most.max_hours), value: "1" });
    const symbols = input({ type: "text", required: true, maxlength: "500", placeholder: "TCS.NS, INFY.NS" });
    const [buyNode, buy] = check("Buy", true);
    const [sellNode, sell] = check("Sell", true);
    const phrase = input({ type: "text", required: true, autocomplete: "off", placeholder: most.phrase, maxlength: "60" });
    const done = await askProof("Allow real orders", h("div", { class: "stack" }, notice("bad", `${a.broker_title}, ${a.label} ${a.hint}`, "Within these limits, an order that you confirm here spends real money. You can lose it."),
      h("div", { class: "fields" }, field("Largest order", each, `At most ${cash(a, most.max_order_value, 0)}`), field("In total", total, `At most ${cash(a, most.max_day_value, 0)}`), field("Number of orders", count, `At most ${most.max_orders}`), field("Largest quantity", quantity), field("For how many hours", hours, `At most ${most.max_hours}`)),
      field("Only these instruments", symbols, `Up to ${most.max_symbols}, with commas between them`), h("div", { class: "row" }, buyNode, sellNode), field(`Type ${most.phrase} to show that you mean it`, phrase)),
    (who) => api.post(`/brokers/accounts/${key}/permission`, { max_order_value: each.value, max_day_value: total.value, max_orders: Number(count.value), max_quantity: quantity.value, hours: Number(hours.value), symbols: symbols.value.split(/[\s,]+/).filter(Boolean).map((s) => s.toUpperCase()), sides: [buy.checked ? "BUY" : null, sell.checked ? "SELL" : null].filter(Boolean), phrase: phrase.value, ...who }),
    { label: "Allow real orders", kind: "danger", style: "wide-dialog live" });
    if (!done) return;
    toast(`Real orders are allowed until ${clock(done.permission.expires_at)}.`);
    await refresh();
    brokersChanged();
  }

  async function accept(a) {
    const [node, restart] = check("Also start the daily loss and drawdown limits again from today's value");
    const done = await askProof("Take over the broker's record?", h("div", { class: "stack" }, h("ul", { class: "plain" }, a.differences.map((d) => h("li", null, d))), h("p", { class: "muted" }, "The application keeps the broker's holdings as the right ones from now on, and writes this down in the audit log."), node), (who) => api.post(`/brokers/accounts/${key}/accept`, { restart_limits: restart.checked, ...who }), { label: "Take it over" });
    if (done) { toast("The broker's record is the right one now."); await refresh(); brokersChanged(); }
  }

  async function leave(a) {
    if (!(await confirm(`Disconnect ${a.label}?`, "Its keys are deleted here. The order history stays, and nothing changes at the broker.", "Disconnect", "danger"))) return;
    await api.remove(`/brokers/accounts/${key}`);
    await brokerAccounts(ctx, { fresh: true });
    brokersChanged();
    toast("Disconnected.");
    location.hash = "#/brokers";
  }

  await refresh();
  const timer = setInterval(() => { if (!document.hidden && !document.querySelector("dialog[open]")) refresh(); }, 15000);
  return () => clearInterval(timer);
}
