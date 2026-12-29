import { api } from "../api.js";
import { button, card, chip, evidence, facts, field, h, input, load, notice, num, pageHead, problem, put, select, table, toast, when } from "../ui.js";

const IMPACT = { high: "bad", medium: "warn", low: "plain" };
const tone = (value) => (value > 0.2 ? chip("▲ Good", "good") : value < -0.2 ? chip("▼ Bad", "bad") : chip("Neutral", "plain"));

export async function page(root, params, ctx) {
  const can = ctx.can("analyze");
  const items = h("div");
  const view = h("div", { "aria-live": "polite" });

  const kind = select([["news", "News"], ["event", "Scheduled event"]], "news");
  const title = input({ type: "text", required: true, minlength: "3", maxlength: "500", autocomplete: "off" });
  const source = input({ type: "text", required: true, maxlength: "120", placeholder: "Where you read it", autocomplete: "off" });
  const link = input({ type: "url", maxlength: "1000", placeholder: "Optional" });
  const at = input({ type: "datetime-local" });
  const affects = input({ type: "text", maxlength: "200", placeholder: "RELIANCE, USD", autocomplete: "off" });
  const impact = select([["high", "High"], ["medium", "Medium"], ["low", "Low"]], "medium");
  kind.addEventListener("change", () => { at.required = kind.value === "event"; });
  const instrument = input({ type: "text", maxlength: "40", value: params[0] || ctx.lastSymbol || "RELIANCE.NS", autocomplete: "off" });

  async function add() {
    const item = {
      kind: kind.value, title: title.value.trim(), source: source.value.trim(), impact: impact.value,
      affects: affects.value.split(",").map((x) => x.trim()).filter(Boolean),
    };
    if (link.value.trim()) item.url = link.value.trim();
    if (at.value) item.published_at = new Date(at.value).toISOString();
    const made = await api.post("/news/ingest", { items: [item] });
    toast(made.added ? "Added." : "That item is already there.");
    title.value = "";
    link.value = "";
    await Promise.all([showItems(), showView()]);
  }

  const showView = () => load(view, () => api.get(`/news/${encodeURIComponent(instrument.value.trim())}`), (summary) => h("div", { class: "stack" },
    summary.high_impact_soon ? notice("warn", "A large item is within a day", summary.warnings[0]) : null,
    facts([
      ["Instrument", summary.instrument],
      ["Tone of the last week", summary.score === null ? "No news with a direction" : [tone(summary.score), ` ${num(summary.score, 2)}`]],
      ["News that counts", num(summary.news.length, 0)],
      ["Events within two weeks", summary.events.length ? h("ul", { class: "plain" }, summary.events.map((e) => h("li", null, `${when(e.time)}: ${e.title}`))) : "None"],
    ]),
    summary.warnings.filter((w) => !summary.high_impact_soon || w !== summary.warnings[0]).map((w) => h("p", { class: "small muted" }, w)),
    h("p", { class: "small muted" }, summary.note)), { keep: true });

  const showItems = () => load(items, () => api.get("/news"), (rows) => table([
    { title: "When", tight: true, cell: (r) => when(r.time) },
    { title: "Item", cell: (r) => [r.url ? h("a", { href: r.url, rel: "noopener noreferrer", target: "_blank" }, r.title) : r.title, h("span", { class: "sub" }, `${r.kind === "event" ? "Event" : "News"} · ${r.source} · entered by you`)] },
    { title: "About", cell: (r) => r.affects.join(", ") || "Nothing in particular" },
    { title: "Impact", cell: (r) => chip(r.impact, IMPACT[r.impact] || "plain") },
    { title: "Tone", cell: (r) => (r.kind === "news" ? tone(r.sentiment) : "–") },
    { title: "", cell: (r) => (can ? button("Delete", async () => { await api.remove(`/news/${r.id}`); await Promise.all([showItems(), showView()]); }, "small") : null) },
  ], rows, { empty: "Nothing entered in the last week, and no events ahead.", caption: "News and events", cards: true }), { keep: true });

  put(root, pageHead("News and events", "No news source is connected. Enter headlines and dates you have seen; the agents weigh them and warn before a large one. Everything is marked as entered by you."),
    h("div", { class: "grid" },
      h("div", { class: "w7 stack" },
        can ? card("Add", {}, h("form", { class: "stack", on: { submit: async (e) => { e.preventDefault(); try { await add(); } catch (error) { toast(error.reasons?.join(" ") || error.message, "bad"); } } } },
          h("div", { class: "fields" }, field("Kind", kind), field("Headline or event", title), field("Source", source)),
          h("div", { class: "fields" }, field("About", affects, "Symbols or currency codes, separated by commas"), field("Impact", impact), field("Time", at, "Empty means now"), field("Link", link)),
          h("div", null, h("button", { type: "submit", class: "primary" }, "Add")))) : notice("", "Read-only account", "Your role cannot add news."),
        card("Entered", { kind: "account" }, items)),
      h("div", { class: "w5 stack" },
        card("For one instrument", { actions: evidence("hypothesis") },
          h("form", { class: "row", on: { submit: (e) => { e.preventDefault(); showView(); } } }, field("Instrument", instrument), h("button", { type: "submit" }, "Show")),
          view))));
  await Promise.all([showItems(), showView().catch((error) => put(view, problem(error)))]);
}
