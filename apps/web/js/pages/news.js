import { api } from "../api.js";
import { ago, button, card, chip, day, evidence, facts, field, formDialog, h, input, keepFresh, load, notice, num, pageHead, put, select, table, tabs, toast, when } from "../ui.js";

const IMPACT = { high: ["High impact", "bad"], medium: ["Medium impact", "warn"], low: ["Low impact", "plain"] };
const impact = (name) => chip(...(IMPACT[name] || [name, "plain"]));
const tone = (value) => (value > 0.2 ? chip("▲ Good", "good") : value < -0.2 ? chip("▼ Bad", "bad") : chip("Neutral", "plain"));

/** Who says it, so that a report is never taken for a decision. */
const NATURES = {
  release: ["Official release", "fact"], data: ["Official figures", "fact"], rule: ["Official rule", "fact"], date: ["Official date", "fact"],
  speech: ["An official's own view", "model"], media: ["Media report", "warn"], company_action: ["Company date, reported", "warn"], entered: ["Entered by you", "account"],
};
const nature = (row) => chip(...(NATURES[row.nature] || [row.nature, "plain"]));
const ABOUT = { WORLD: "every market", INR: "rupee", USD: "US dollar", EUR: "euro", GBP: "pound", JPY: "yen" };
const about = (tags) => tags.map((t) => ABOUT[t] || t).join(", ");
const GROUPS = [["all", "All"], ["official", "Official"], ["media", "Media"], ["entered", "Yours"]];
const inGroup = (row, group) => group === "all" || (group === "official" ? row.classification.startsWith("official") : group === "media" ? row.classification === "reported" : row.nature === "entered");

/** The date for the reader. Without a time of day it is the publisher's own date, whatever the reader's time zone. */
const date = (row) => (row.time_known === false && row.day ? day(row.day) : when(row.time, { time: false }));
const local = (row) => (row.time_known === false ? date(row) : when(row.time));
const DAY = 86_400_000;
/** Whole days between today and a date, by the calendar and not by hours. */
function daysAhead(row) {
  const target = row.time_known === false && row.day ? new Date(`${row.day}T00:00`) : new Date(row.time);
  const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  return Math.round((midnight(target) - midnight(new Date())) / DAY);
}
const inDays = (n) => (n < 0 ? "yesterday" : n === 0 ? "today" : n === 1 ? "tomorrow" : `in ${n} days`);
const hour = (row) => (row.time_known === false ? "No time given" : `${when(row.time, { date: false })}${row.time_is_usual ? ", as last time" : ""}`);
const link = (row) => (row.url ? h("a", { href: row.url, rel: "noopener noreferrer", target: "_blank" }, row.title) : h("span", null, row.title));

/** The next large dates as a row of calendar leaves. */
function ahead(rows) {
  const next = rows.filter((r) => r.impact === "high" && daysAhead(r) >= 0).slice(0, 4);
  if (!next.length) return notice("", "No large date in the next weeks", "The calendar below shows the smaller ones.");
  return h("ol", { class: "leaves", "aria-label": "Next large dates" }, next.map((r) => {
    const at = r.time_known === false && r.day ? new Date(`${r.day}T12:00`) : new Date(r.time);
    const left = daysAhead(r);
    return h("li", { class: left <= 1 ? "near" : "" },
      h("div", { class: "leaf", "aria-hidden": "true" }, h("span", null, at.toLocaleDateString("en-IN", { month: "short" })), h("strong", null, String(at.getDate())), h("span", null, at.toLocaleDateString("en-IN", { weekday: "short" }))),
      h("div", null, h("a", { href: r.url, rel: "noopener noreferrer", target: "_blank" }, r.title), h("span", { class: "sub" }, `${date(r)} · ${hour(r)}`), h("span", { class: "sub" }, `${inDays(left)} · ${r.source}`)));
  }));
}

function story(row, remove) {
  const names = [row.source, ...row.also];
  return h("li", null,
    h("div", { class: "story-time" }, h("strong", null, row.kind === "event" ? inDays(daysAhead(row)) : row.time_known === false ? date(row) : ago(row.time)), row.time_known === false ? null : h("span", { class: "sub" }, when(row.time))),
    h("div", null,
      h("div", { class: "story-title" }, link(row)),
      row.summary ? h("p", { class: "small muted summary" }, row.summary) : null,
      h("div", { class: "row" }, nature(row), row.impact === "low" ? null : impact(row.impact), row.has_tone ? tone(row.sentiment) : null,
        h("span", { class: "small muted" }, [names.join(" and "), row.via && row.nature === "media" ? `through ${row.via}` : "", `about ${about(row.affects) || "nothing in particular"}`].filter(Boolean).join(" · ")),
        remove ? button("Delete", remove, "small quiet") : null),
      row.doubt ? h("p", { class: "small warn-text" }, `⚠ ${row.doubt}`) : null,
      row.earlier_title ? h("p", { class: "small muted" }, `The publisher changed this headline ${ago(row.revised_at)}. It was: "${row.earlier_title}"`) : null));
}

const source = (title, mark, ...body) => h("details", null, h("summary", null, h("span", null, title), mark), h("div", { class: "small" }, body));
function state(s) {
  if (!s.in_use) return chip("Off", "plain");
  if (s.error) return chip("Cannot be read", "bad");
  if (s.is_late) return chip("Late", "warn");
  return s.read_at ? chip(`Read ${ago(s.read_at)}`, "good") : chip("Not read yet", "plain");
}

export async function page(root, params, ctx) {
  const can = ctx.can("analyze"), admin = ctx.can("admin");
  const leaves = h("div"), items = h("div"), view = h("div", { "aria-live": "polite" }), dates = h("div"), sources = h("div"), counts = h("span", { class: "small muted" });
  let rows = [], group = "all", quiet = true;
  const instrument = input({ type: "text", maxlength: "40", value: params[0] || ctx.lastSymbol || "RELIANCE.NS", autocomplete: "off" });

  const draw = () => {
    const news = rows.filter((r) => r.nature !== "date");
    const kept = news.filter((r) => inGroup(r, group) && !(quiet && group !== "entered" && r.impact === "low" && r.classification === "official"));
    const hidden = news.filter((r) => inGroup(r, group)).length - kept.length;
    put(counts, hidden ? `${hidden} routine notices are not shown` : "");
    put(items, kept.length ? h("ul", { class: "stories" }, kept.slice(0, 60).map((r) => story(r, r.nature === "entered" && can ? async () => { await api.remove(`/news/${r.id}`); await Promise.all([showItems(), showView()]); } : null)))
      : h("p", { class: "empty" }, group === "media" ? "No media report was read yet. With your Upstox account connected, the shares on your watchlist are read by themselves." : group === "entered" ? "You entered nothing for this week." : "Nothing in the last week."));
  };
  const showItems = () => load(items, () => api.get("/news"), (found) => { rows = found; draw(); return items.firstChild; }, { keep: true });

  const showView = () => load(view, () => api.get(`/news/${encodeURIComponent(instrument.value.trim())}`), (summary) => h("div", { class: "stack" },
    summary.high_impact_soon ? notice("warn", "A large item is within a day", summary.warnings[0]) : null,
    facts([
      ["Tone of the last week", summary.score === null ? "No headline with a tone" : [tone(summary.score), ` ${num(summary.score, 2)}`]],
      ["Headlines", summary.news.length ? h("ul", { class: "plain" }, summary.news.slice(0, 5).map((n) => h("li", null, link(n), h("span", { class: "sub" }, `${n.source} · ${n.time_known === false ? date(n) : ago(n.time)}${n.doubt ? " · doubtful" : ""}`)))) : "None that concern it directly"],
      ["Within two weeks", summary.events.length ? h("ul", { class: "plain" }, summary.events.map((e) => h("li", null, `${local(e)}: ${e.title}`))) : "Nothing"],
    ]),
    summary.warnings.filter((w, i) => !(summary.high_impact_soon && i === 0)).map((w) => h("p", { class: "small muted" }, w)),
    h("p", { class: "small muted" }, summary.note)), { keep: true });

  const showDates = () => load(dates, () => api.get("/news/calendar?days=90"), (found) => {
    put(leaves, ahead(found));
    return table([
      { title: "Day", tight: true, cell: (r) => [date(r), h("span", { class: "sub" }, inDays(daysAhead(r)))] },
      { title: "What", cell: (r) => [link(r), h("span", { class: "sub" }, [r.source, r.note].filter(Boolean).join(" · "))] },
      { title: "Your time", cell: hour },
      { title: "About", cell: (r) => about(r.affects) },
      { title: "Impact", cell: (r) => impact(r.impact) },
    ], found, { empty: "No official date in this time.", caption: "Official dates of the next 90 days", cards: true, tall: true });
  }, { keep: true });

  const after = () => Promise.all([showSources(), showItems()]);
  async function turn(s) {
    await api.post(`/news/sources/${encodeURIComponent(s.key)}`, { is_on: !s.is_on });
    await after();
  }
  async function readNow(s) {
    const r = await api.post(`/news/sources/${encodeURIComponent(s.key)}/read`);
    toast(r.error || (r.added ? `${r.added} new headlines.` : "Nothing new."), r.error ? "bad" : "");
    await after();
  }
  const showSources = () => load(sources, () => api.get("/news/sources"), (found) => h("div", { class: "stack" },
    h("div", { class: "sources" }, found.official.map((s) => source(s.title, state(s),
      s.reason || s.error ? h("p", null, s.reason || s.error) : h("p", null, `${s.headlines} headlines this week. Read every ${s.every_minutes} minutes.`),
      h("p", { class: "muted" }, `${s.terms} `, h("a", { href: s.terms_url, rel: "noopener noreferrer", target: "_blank" }, "Terms")),
      admin ? h("div", { class: "row" },
        s.in_use ? button("Read now", () => readNow(s), "small") : null,
        s.in_use || !s.is_on ? button(s.is_on ? "Switch off" : "Switch on", () => turn(s), "small quiet") : null) : null))),
    h("h3", null, "Through your own accounts"),
    h("div", { class: "sources" }, found.own.map((s) => source(s.title, s.connected ? chip("Connected", "good") : chip("Not connected", "plain"), h("p", null, `${s.covers}.`), h("p", { class: "muted" }, s.detail)))),
    h("details", { class: "small" }, h("summary", null, "Not covered, and why"),
      h("ul", { class: "plain small" }, [...found.not_read, ...found.undated].map((x) => h("li", null, h("strong", null, `${x.title}: `), x.reason)),
        found.calendar.filter((c) => c.ends_soon).map((c) => h("li", null, h("strong", null, `${c.title}: `), `dates are known until ${day(c.known_until)}. Newer ones appear on the `, h("a", { href: c.url, rel: "noopener noreferrer", target: "_blank" }, "publisher's page"), "."))))), { keep: true });

  async function enter() {
    const kind = select([["news", "News"], ["event", "Scheduled event"]], "news");
    const title = input({ type: "text", required: true, minlength: "3", maxlength: "500", autocomplete: "off" });
    const source = input({ type: "text", required: true, maxlength: "120", placeholder: "Where you read it", autocomplete: "off" });
    const address = input({ type: "url", maxlength: "1000", placeholder: "Optional" });
    const at = input({ type: "datetime-local" });
    const affects = input({ type: "text", maxlength: "200", placeholder: "RELIANCE, USD", autocomplete: "off" });
    const size = select([["high", "High"], ["medium", "Medium"], ["low", "Low"]], "medium");
    kind.addEventListener("change", () => { at.required = kind.value === "event"; });
    const done = await formDialog("Add news or a date", h("div", { class: "stack" },
      h("p", { class: "small muted" }, "The agents weigh it and warn before a large one. It is marked as entered by you, and nobody else sees it."),
      h("div", { class: "fields" }, field("Kind", kind), field("Headline or event", title), field("Source", source)),
      h("div", { class: "fields" }, field("About", affects, "Symbols or currency codes, separated by commas"), field("Impact", size), field("Time", at, "Empty means now"), field("Link", address))), {
      label: "Add",
      run: async () => {
        const item = { kind: kind.value, title: title.value.trim(), source: source.value.trim(), impact: size.value, affects: affects.value.split(",").map((x) => x.trim()).filter(Boolean) };
        if (address.value.trim()) item.url = address.value.trim();
        if (at.value) item.published_at = new Date(at.value).toISOString();
        return api.post("/news/ingest", { items: [item] });
      },
    });
    if (!done) return;
    toast(done.added ? "Added." : "That item is already there.");
    await Promise.all([showItems(), showView()]);
  }

  const routine = h("button", { type: "button", class: "small quiet", "aria-pressed": "false", on: { click: () => { quiet = !quiet; routine.setAttribute("aria-pressed", String(!quiet)); routine.textContent = quiet ? "Show routine notices" : "Hide routine notices"; draw(); } } }, "Show routine notices");
  put(root, pageHead("News and events", "Official releases and dates, read from the publishers themselves. Media reports come through your own accounts and are marked as reports.", can ? button("Add news or a date", enter) : null),
    h("div", { class: "grid" },
      card("Next large dates", {}, leaves),
      h("div", { class: "w8 stack" },
        card("Latest", { actions: counts }, h("div", { class: "row" }, tabs(GROUPS, group, (g) => { group = g; draw(); }), routine), items),
        card("Official calendar", { note: "Publishers do move dates. Each one links to the page where it can be checked." }, dates)),
      h("div", { class: "w4 stack" },
        card("For one instrument", { actions: evidence("hypothesis") },
          h("form", { class: "row", on: { submit: (e) => { e.preventDefault(); showView(); } } }, field("Instrument", instrument), h("button", { type: "submit" }, "Show")),
          view),
        card("Sources", {}, sources))));
  return keepFresh(() => Promise.all([showItems(), showSources()]), {
    event: "accountchange", seconds: 300, first: () => Promise.all([showItems(), showView(), showDates(), showSources()]),
  });
}
