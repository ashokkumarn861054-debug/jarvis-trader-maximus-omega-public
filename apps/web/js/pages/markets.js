import { api, query } from "../api.js";
import { ago, button, card, chip, freshness, h, input, load, pageHead, price, put, select, sourceName, table, toast, words } from "../ui.js";

const SUPPORT = {
  live_verified: ["good", "Live"], paper_trading: ["good", "Paper trading"], data_only: ["fact", "Prices only"],
  research_only: ["model", "Research only"], unsupported: ["bad", "Not supported"],
};
export const supportChip = (state) => { const [kind, text] = SUPPORT[state] || ["plain", words(state)]; return chip(text, kind); };

export async function page(root, _params, ctx) {
  const watch = h("div");
  const list = h("div");
  const overview = h("div");
  const search = input({ type: "search", placeholder: "Name, symbol, or ISIN", "aria-label": "Search instruments" });
  const category = select([["", "All markets"]], "", { "aria-label": "Market" });
  put(root,
    pageHead("Markets", "Every price shows where it came from and how old it is. When no source has a price, you see that instead of a number."),
    h("div", { class: "grid" },
      card("Watchlist", { kind: "fact", actions: button("Refresh", () => quotes(), "small") }, watch),
      card("Instruments", { wide: "w7" }, h("div", { class: "row" }, h("div", { style: { flex: "2 1 200px" } }, search), h("div", { style: { flex: "1 1 160px" } }, category)), list),
      card("What each market supports", { wide: "w5" }, overview)));

  const saveList = async (symbols) => {
    ctx.prefs = { ...ctx.prefs, ...(await api.put("/preferences", { watchlist: symbols })) };
    await quotes();
    await find();
  };
  const quotes = () => load(watch, () => (ctx.prefs.watchlist.length ? api.get(`/markets/quotes${query({ symbols: ctx.prefs.watchlist.join(",") })}`) : []), (rows) => table([
    { title: "Instrument", cell: (q) => h("a", { href: `#/markets/${encodeURIComponent(q.instrument)}` }, q.instrument) },
    { title: "Last", right: true, cell: (q) => (q.error ? "No price" : price(q.last)) },
    { title: "Bid", right: true, minor: true, cell: (q) => price(q.bid) },
    { title: "Ask", right: true, minor: true, cell: (q) => [price(q.ask), q.spread_is_estimated ? h("span", { class: "sub" }, "Estimated spread") : null] },
    { title: "Currency", minor: true, cell: (q) => q.currency || "–" },
    { title: "Source", cell: (q) => (q.error ? h("span", { class: "muted small" }, q.detail) : [freshness(q), h("span", { class: "sub" }, `${sourceName(q.provider)}, ${ago(q.timestamp)}`)]) },
    { title: "", cell: (q) => button("Remove", () => saveList(ctx.prefs.watchlist.filter((s) => s !== q.instrument)), "small quiet") },
  ], rows, { empty: "Add instruments from the list below.", caption: "Watchlist prices" }), { keep: true });

  let turn = 0;
  const find = () => {
    const mine = (turn += 1);
    return load(list, () => api.get(`/markets/instruments${query({ search: search.value.trim(), category: category.value, limit: 25 })}`), (rows) => {
      if (mine !== turn) return list.firstChild || "";
      return table([
        { title: "Instrument", cell: (i) => [h("a", { href: `#/markets/${encodeURIComponent(i.symbol)}` }, i.symbol), h("span", { class: "sub" }, i.name)] },
        { title: "Market", cell: (i) => words(i.category) },
        { title: "Support", cell: (i) => supportChip(i.platform_support) },
        { title: "", cell: (i) => (ctx.prefs.watchlist.includes(i.symbol) ? h("span", { class: "muted small" }, "Watching") : button("Watch", async () => { await saveList([...ctx.prefs.watchlist, i.symbol]); toast(`${i.symbol} is on your watchlist.`); }, "small")) },
      ], rows, { empty: "No instrument matches.", caption: "Instruments" });
    }, { keep: true }).then(() => { if (mine === turn && list.querySelectorAll("tbody tr").length === 25) list.append(h("p", { class: "small muted" }, "The first 25 are shown. Search or choose a market to find others.")); });
  };
  let pause;
  search.addEventListener("input", () => { clearTimeout(pause); pause = setTimeout(find, 220); });
  category.addEventListener("change", find);

  await Promise.all([quotes(), find(), load(overview, () => api.get("/markets/categories"), (rows) => {
    for (const c of rows) category.append(h("option", { value: c.category }, c.title));
    return h("div", null, rows.map((c) => h("details", { class: "small" }, h("summary", null, `${c.title} (${c.instrument_count})`),
      h("div", { class: "row" }, Object.keys(c.support_states).map(supportChip)),
      h("dl", { class: "facts" }, [["Prices from", c.data_providers.map(sourceName).join(", ") || "None"], ["History", c.history], ["Delay", c.latency], ["Terms", c.licensing], ["Cost", c.api_cost], ["Broker", c.broker_availability], ["Rules", c.regional_restrictions]].flatMap(([k, v]) => [h("dt", null, k), h("dd", null, v)])))));
  })]);
}
