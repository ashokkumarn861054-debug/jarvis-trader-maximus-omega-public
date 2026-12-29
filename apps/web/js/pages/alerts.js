import { api } from "../api.js";
import { ago, button, card, chip, field, h, input, load, notice, num, pageHead, price, put, select, table, toast, when } from "../ui.js";

export async function page(root, _params, ctx) {
  const rules = h("div");
  const inbox = h("div");
  const conditions = await api.get("/monitors/conditions");
  const symbol = input({ type: "text", required: true, maxlength: "40", placeholder: "RELIANCE.NS", autocomplete: "off" });
  const kind = select(conditions.map((c) => [c.id, c.title]));
  const target = input({ type: "number", step: "any", required: true });
  const frame = select([["D1", "Daily"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"], ["M5", "5 minutes"]], "D1");
  const frameField = field("Bar size", frame);
  const update = () => { const c = conditions.find((x) => x.id === kind.value); frameField.hidden = !c.uses_timeframe; target.placeholder = c.target === "price" ? "Price" : c.target; };
  kind.addEventListener("change", update);
  update();
  const showRules = () => load(rules, () => api.get("/monitors"), (rows) => table([
    { title: "Instrument", cell: (r) => h("a", { href: `#/markets/${encodeURIComponent(r.instrument)}` }, r.instrument) },
    { title: "Condition", cell: (r) => [`${r.title} ${conditions.find((c) => c.id === r.condition_type)?.target === "price" ? price(r.target) : num(r.target)}`, r.last_error ? h("span", { class: "sub" }, r.last_error) : null] },
    { title: "State", cell: (r) => (r.triggered ? chip(`Happened ${ago(r.triggered_at)}`, "good") : r.last_error ? chip("Cannot check", "warn") : chip("Watching", "fact")) },
    { title: "Last checked", cell: (r) => (r.last_checked_at ? ago(r.last_checked_at) : "Not yet") },
    { title: "", cell: (r) => (ctx.can("analyze") ? button("Delete", async () => { await api.remove(`/monitors/${r.rule_id}`); await showRules(); }, "small") : null) },
  ], rows, { empty: "No alerts yet.", caption: "Alerts", cards: true }), { keep: true });
  const showInbox = () => load(inbox, () => api.get("/notifications?limit=100"), (rows) => rows.length ? h("ul", { class: "list" }, rows.map((n) => h("li", null, h("div", { class: "row" }, h("strong", null, n.title), n.is_read ? null : chip("New", "warn"), h("span", { class: "small muted" }, when(n.created_at))), h("p", { class: "small wrap" }, n.message)))) : h("p", { class: "empty" }, "No notifications."), { keep: true });
  put(root, pageHead("Alerts", "Alerts are checked in the background about once a minute, and each one fires once. Messages appear in this application only."),
    h("div", { class: "grid" },
      ctx.can("analyze") ? card("New alert", {}, h("form", { class: "stack", on: { submit: async (e) => {
        e.preventDefault();
        try { await api.post("/monitors", { instrument: symbol.value.trim(), condition_type: kind.value, target: Number(target.value), timeframe: frame.value }); toast("Alert created."); target.value = ""; await showRules(); } catch (error) { toast(error.message, "bad"); }
      } } }, h("div", { class: "fields" }, field("Instrument", symbol), field("Condition", kind), field("Value", target), frameField), h("div", null, h("button", { type: "submit", class: "primary" }, "Create alert")))) : notice("", "Read-only account", "Your role cannot create alerts."),
      card("Your alerts", { wide: "w7", kind: "account", actions: ctx.can("analyze") ? button("Check now", async () => { const r = await api.post("/monitors/evaluate"); toast(r.notifications_generated ? `${r.notifications_generated} alert(s) happened.` : "Nothing happened yet."); await Promise.all([showRules(), showInbox(), ctx.refreshCounts()]); }, "small") : null }, rules),
      card("Notifications", { wide: "w5", actions: button("Mark all as read", async () => { await api.post("/notifications/read"); await Promise.all([showInbox(), ctx.refreshCounts()]); }, "small") }, inbox)));
  await Promise.all([showRules(), showInbox()]);
}
