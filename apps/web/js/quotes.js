// Tables of prices with the day's change, a small path, and the place in the year. Used wherever instruments are listed.
import { api, query } from "./api.js";
import { spark } from "./charts.js";
import { ago, freshness, h, missingPrices, num, price, sourceName, state, table } from "./ui.js";

export const pulse = (symbols) => (symbols.length ? api.get(`/markets/pulse${query({ symbols: symbols.join(",") })}`) : Promise.resolve([]));

export function change(q, { amount = false } = {}) {
  if (q.error || q.change_pct === null) return "–";
  const kind = q.change_pct > 0 ? "up" : q.change_pct < 0 ? "down" : "";
  const mark = q.change_pct > 0 ? "▲" : q.change_pct < 0 ? "▼" : "";
  return h("span", { class: `num ${kind}` }, `${mark} ${num(Math.abs(q.change_pct), 2)}%`, amount ? h("span", { class: "sub num" }, `${q.change > 0 ? "+" : q.change < 0 ? "−" : ""}${price(Math.abs(q.change))}`) : null);
}

export function year(q) {
  if (q.error || q.year_position === null || q.year_position === undefined) return "–";
  const words = `${num(q.year_position * 100, 0)}% of the way from the lowest (${price(q.year_low)}) to the highest (${price(q.year_high)}) of ${q.year_is_complete ? "the last year" : `the ${num(q.history_bars, 0)} days that are known`}`;
  return h("span", { class: "range", title: words, role: "img", "aria-label": words }, h("i", { style: { left: `${Math.min(100, Math.max(0, q.year_position * 100))}%` } }));
}

/** Rows from ``pulse``. ``extra`` adds columns at the end, for example a button. */
export function quoteTable(rows, { empty = "Nothing to show.", caption = "Prices", extra = [], wide = true, tall = false } = {}) {
  return [table([
    { title: "Instrument", cell: (q) => [h("a", { href: `#/markets/${encodeURIComponent(q.instrument)}` }, q.instrument), q.name ? h("span", { class: "sub" }, q.name) : null] },
    { title: "Last", right: true, cell: (q) => (q.error ? h("span", { title: q.detail }, "No price") : price(q.last)) },
    { title: "Change", right: true, cell: (q) => change(q, { amount: true }) },
    { title: "30 days", minor: true, cell: (q) => (q.error ? "–" : spark(q.spark)) },
    ...(wide ? [{ title: "In the year", minor: true, cell: year }, { title: "Month", right: true, minor: true, cell: (q) => (q.returns_pct?.month === null || q.returns_pct?.month === undefined ? "–" : h("span", { class: `num ${q.returns_pct.month > 0 ? "up" : "down"}` }, `${q.returns_pct.month > 0 ? "+" : "−"}${num(Math.abs(q.returns_pct.month), 1)}%`)) }] : []),
    { title: "Source", cell: (q) => (q.error ? state("unavailable", { why: q.detail }) : [freshness(q), h("span", { class: "sub" }, `${sourceName(q.provider)}, ${ago(q.timestamp)}`)]) },
    ...extra,
  ], rows, { empty, caption, tall }), missingPrices(rows)];
}

/** What a heat map needs. A bigger tile moved more, because no source here gives the size of a company. */
export function moves(rows) {
  return rows.filter((q) => !q.error && q.change_pct !== null).map((q) => ({
    name: q.instrument.replace(/\.(NS|BO)$/, ""), title: q.name || q.instrument, href: `#/markets/${encodeURIComponent(q.instrument)}`, change: q.change_pct, weight: 0.6 + Math.min(6, Math.abs(q.change_pct)),
  }));
}
