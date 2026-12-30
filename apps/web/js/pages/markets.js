import { api, query } from "../api.js";
import { heatmap } from "../charts.js";
import { change, moves, pulse, quoteTable } from "../quotes.js";
import { button, card, chip, h, input, legend, load, num, pageHead, put, select, sourceName, table, tabs, toast, when, words } from "../ui.js";

const SUPPORT = {
  live_verified: ["good", "Live"], paper_trading: ["good", "Paper trading"], data_only: ["fact", "Prices only"],
  research_only: ["model", "Research only"], unsupported: ["bad", "Not supported"],
};
export const supportChip = (state) => { const [kind, text] = SUPPORT[state] || ["plain", words(state)]; return chip(text, kind); };
/** Markets that have their own tab, when the server knows instruments in them. */
const GROUPS = [["indian_equities", "Indian shares"], ["indices", "Indices"], ["cryptocurrencies", "Crypto"], ["foreign_exchange", "Currencies"], ["global_equities", "US shares"], ["commodities", "Commodities"], ["energy", "Energy"]];
const AT_ONCE = 24;
const KINDS = { share: "shares", sme_share: "shares of small companies", fund: "funds", trust: "trusts", index: "indexes", future: "futures" };

export async function page(root, _params, ctx) {
  const watch = h("div");
  const list = h("div");
  const book = h("div");
  const overview = h("div");
  const map = h("div");
  const leaders = h("div");
  const search = input({ type: "search", placeholder: "Name, symbol, or ISIN", "aria-label": "Search instruments" });
  const category = select([["", "All markets"]], "", { "aria-label": "Market" });
  const categories = await api.get("/markets/categories");
  const known = new Set(categories.filter((c) => c.instrument_count).map((c) => c.category));
  const groups = [["watchlist", "Watchlist"], ...GROUPS.filter(([id]) => known.has(id))];
  let group = "watchlist";

  put(root,
    pageHead("Markets", "Every price shows where it came from and how old it is. When no source has a price, you see that instead of a number."),
    h("div", { class: "grid" },
      card("Market map", { wide: "w8 hud", kind: "fact", actions: tabs(groups, group, (id) => { group = id; showMap(); }), note: "A larger tile moved more. Each change is measured from the last daily close." }, map),
      card("Leaders", { wide: "w4", kind: "fact" }, leaders),
      card("Watchlist", { kind: "fact", actions: button("Refresh", () => quotes(), "small") }, watch, legend()),
      card("Instruments", { wide: "w7" }, h("div", { class: "row" }, h("div", { style: { flex: "2 1 200px" } }, search), h("div", { style: { flex: "1 1 160px" } }, category)), list, book),
      card("What each market supports", { wide: "w5" }, overview)));

  let shown = 0;
  const showMap = () => {
    const mine = (shown += 1);
    put(leaders, h("div", { class: "loading" }));
    return load(map, async () => pulse(group === "watchlist" ? ctx.prefs.watchlist : (await api.get(`/markets/instruments${query({ category: group, limit: AT_ONCE })}`)).map((i) => i.symbol)), (rows) => {
      if (mine !== shown) return "";
      const known_ = rows.filter((q) => !q.error && q.change_pct !== null).sort((a, b) => b.change_pct - a.change_pct);
      const why = [...new Set(rows.filter((q) => q.error).map((q) => q.detail.replace(/^No price for [^ ]+\. /, "")))][0];
      const line = (q) => h("li", null, h("div", { class: "row spread" }, h("a", { href: `#/markets/${encodeURIComponent(q.instrument)}` }, q.instrument), change(q)));
      put(leaders, known_.length ? h("div", { class: "stack" }, h("div", null, h("p", { class: "micro" }, "Up most"), h("ul", { class: "list small" }, known_.slice(0, 5).filter((q) => q.change_pct > 0).map(line))), h("div", null, h("p", { class: "micro" }, "Down most"), h("ul", { class: "list small" }, known_.slice(-5).reverse().filter((q) => q.change_pct < 0).map(line)))) : h("p", { class: "empty" }, "No changes are known."));
      if (!known_.length) return h("p", { class: "empty" }, rows.length ? `No price is known for this group. ${why || ""}` : "Your watchlist is empty. Add instruments from the list below.");
      return [heatmap(moves(rows), { height: 330 }), rows.length > known_.length ? h("p", { class: "small muted" }, `${rows.length - known_.length} of ${rows.length} have no price now.`) : null];
    }, { keep: true });
  };

  const saveList = async (symbols) => {
    ctx.prefs = { ...ctx.prefs, ...(await api.put("/preferences", { watchlist: symbols })) };
    window.dispatchEvent(new Event("watchlistchange"));
    await quotes();
    await find();
    if (group === "watchlist") await showMap();
  };
  const quotes = () => load(watch, () => pulse(ctx.prefs.watchlist), (rows) => quoteTable(rows, {
    empty: "Add instruments from the list below.", caption: "Watchlist prices",
    extra: [{ title: "", minor: true, cell: (q) => button("Remove", () => saveList(ctx.prefs.watchlist.filter((s) => s !== q.instrument)), "small quiet") }],
  }), { keep: true });

  /** How complete the list is. With an Upstox account it holds everything on NSE, BSE, and MCX. */
  const showBook = (state) => put(book, h("div", { class: "row spread small muted" }, state.total
    ? h("span", null, `${num(state.total, 0)} more from the lists of NSE, BSE, and MCX: ${Object.entries(state.counts).map(([kind, n]) => `${num(n, 0)} ${KINDS[kind] || words(kind)}`).join(", ")}. Read ${when(state.read_at)}.`)
    : h("span", null, state.allowed ? "The complete lists of NSE, BSE, and MCX have not been read yet." : "The most used instruments are built in. With an Upstox account for private use, every share, fund, index, and future of NSE, BSE, and MCX is added. The start file asks for it."),
    state.allowed && ctx.can("analyze") ? button("Read the lists now", async () => { const done = await api.post("/markets/listings/refresh"); showBook(done); toast(Object.values(done.problems)[0] || "The lists are up to date.", Object.keys(done.problems).length ? "bad" : ""); await find(); }, "small") : null));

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
      ], rows, { empty: "No instrument matches.", caption: "Instruments", tall: true });
    }, { keep: true }).then(() => { if (mine === turn && list.querySelectorAll("tbody tr").length === 25) list.append(h("p", { class: "small muted" }, "The first 25 are shown. Search or choose a market to find others.")); });
  };
  let pause;
  search.addEventListener("input", () => { clearTimeout(pause); pause = setTimeout(find, 220); });
  category.addEventListener("change", find);
  for (const c of categories) category.append(h("option", { value: c.category }, c.title));
  put(overview, categories.map((c) => h("details", { class: "small" }, h("summary", null, `${c.title} (${c.instrument_count})`),
    h("div", { class: "row" }, Object.keys(c.support_states).map(supportChip)),
    h("dl", { class: "facts" }, [["Prices from", c.data_providers.map(sourceName).join(", ") || "None"], ["History", c.history], ["Delay", c.latency], ["Terms", c.licensing], ["Cost", c.api_cost], ["Broker", c.broker_availability], ["Rules", c.regional_restrictions]].flatMap(([k, v]) => [h("dt", null, k), h("dd", null, v)])))));
  await Promise.all([quotes(), find(), showMap(), api.get("/markets/listings").then(showBook)]);
  const timer = setInterval(() => { if (!document.hidden) { quotes(); showMap(); } }, 45000);
  return () => clearInterval(timer);
}
