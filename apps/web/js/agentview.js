// How one agent's result is shown. Used by the Agents and Assistant pages.
import { chip, dataClass, evidence, facts, h, num, pct, sourceName, state, table, when, words } from "./ui.js";

const STATUS = {
  ok: ["Done", "good"], no_data: ["No data", "warn"], needs_input: ["Needs input", "plain"],
  not_applicable: ["Does not apply", "plain"], denied: ["Not allowed", "bad"], timeout: ["Timed out", "bad"],
  failed: ["Failed", "bad"], paused: ["Resting after failures", "warn"], stopped: ["Stopped", "plain"],
};
export const statusChip = (status) => chip(...(STATUS[status] || [words(status), "plain"]));

export function lean(stance, confidence) {
  if (stance === null || stance === undefined) return null;
  const way = stance > 0.05 ? "▲ Leans up" : stance < -0.05 ? "▼ Leans down" : "Neutral";
  return h("span", { class: "small muted" }, `${way} (${num(stance, 2)} on a scale of -1 to 1), weight ${pct((confidence || 0) * 100, 0)}`);
}

const scalar = (value) => value === null || ["string", "number", "boolean"].includes(typeof value);
function show(value) {
  if (value === null || value === undefined) return "–";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") return Number.isInteger(value) ? num(value, 0) : num(value, Math.abs(value) >= 100 ? 2 : 4);
  return String(value);
}

/** Any structured figures as facts and tables, without knowing their shape in advance. */
export function figures(data, depth = 0) {
  if (scalar(data)) return show(data);
  if (Array.isArray(data)) {
    if (!data.length) return h("span", { class: "muted" }, "None");
    if (data.every(scalar)) return data.slice(0, 60).map(show).join(", ") + (data.length > 60 ? ` and ${data.length - 60} more` : "");
    const columns = [...new Set(data.slice(0, 20).flatMap((row) => Object.keys(row || {})))].slice(0, 7);
    return table(columns.map((key) => ({ title: words(key), cell: (row) => (scalar(row?.[key]) ? show(row?.[key]) : depth < 2 ? figures(row[key], depth + 1) : "…") })), data.slice(0, 50), { caption: "Figures" });
  }
  const entries = Object.entries(data);
  const simple = entries.filter(([, v]) => scalar(v));
  const nested = entries.filter(([, v]) => !scalar(v));
  return h("div", { class: "stack" },
    simple.length ? facts(simple.map(([k, v]) => [words(k), show(v)])) : null,
    nested.map(([k, v]) => h("details", { class: "small" }, h("summary", null, words(k)), depth < 3 ? figures(v, depth + 1) : h("pre", { class: "wrap" }, JSON.stringify(v).slice(0, 4000)))));
}

export function sourcesTable(sources) {
  return table([
    { title: "Instrument", cell: (s) => s.symbol || "–" },
    { title: "Source", cell: (s) => (s.source ? sourceName(s.source) : "–") },
    { title: "Kind", cell: (s) => (s.state ? state(s.state) : s.data_class ? dataClass(s.data_class) : "–") },
    { title: "Newest price", cell: (s) => when(s.price_time || s.last_bar) },
  ], sources, { empty: "No price was used.", caption: "Prices used" });
}

export function resultView(result, spec) {
  return h("div", { class: "stack" },
    h("div", { class: "row" }, h("strong", null, result.title), statusChip(result.status), evidence(result.evidence), h("span", { class: "small muted" }, `${num(result.duration_ms, 0)} ms`)),
    result.is_real_data === false ? h("div", { class: "notice warn", role: "status" }, h("div", null, h("strong", null, "Simulated prices"), "These figures come from made-up practice prices.")) : null,
    h("p", { class: "wrap" }, result.summary),
    lean(result.stance, result.confidence),
    result.warnings?.length ? h("ul", { class: "plain" }, result.warnings.map((w) => h("li", null, chip("Warning", "warn"), ` ${w}`))) : null,
    Object.keys(result.data || {}).length ? figures(result.data) : null,
    result.sources?.length ? h("details", { class: "small" }, h("summary", null, "Prices used"), sourcesTable(result.sources)) : null,
    spec?.limitations?.length ? h("details", { class: "small" }, h("summary", null, "What it cannot do"), h("ul", { class: "plain" }, spec.limitations.map((x) => h("li", null, x)))) : null);
}
