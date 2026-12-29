import { api } from "../api.js";
import { resultView, statusChip } from "../agentview.js";
import { button, card, check, chip, dialog, evidence, facts, field, h, input, load, notice, num, pageHead, problem, put, select, stat, stats, table, toast, when, words } from "../ui.js";

const FRAMES = [["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"], ["M5", "5 minutes"]];
const MAX_AT_ONCE = 25;

/** A form field for one setting an agent accepts, built from its schema. */
function setting(name, schema) {
  const options = (schema.anyOf || [schema]).find((s) => s.type !== "null") || {};
  const label = words(name);
  const hint = schema.description || null;
  if (options.enum) return { name, node: select([["", "Default"], ...options.enum.map((v) => [v, words(v)])], ""), label, hint, read: (n) => n.value || undefined };
  if (options.type === "integer" || options.type === "number") {
    return { name, node: input({ type: "number", step: options.type === "integer" ? "1" : "any", placeholder: schema.default === undefined || schema.default === null ? "" : String(schema.default) }), label, hint, read: (n) => (n.value === "" ? undefined : Number(n.value)) };
  }
  if (options.type === "string") return { name, node: input({ type: "text", maxlength: String(options.maxLength || 400) }), label, hint, read: (n) => n.value.trim() || undefined };
  if (options.type === "array" && options.items?.type === "string") return { name, node: input({ type: "text", placeholder: "Comma separated" }), label, hint, read: (n) => (n.value.trim() ? n.value.split(",").map((x) => x.trim()).filter(Boolean) : undefined) };
  return null;
}

export async function page(root, _params, ctx) {
  const listed = await api.get("/agents");
  const options = await api.get("/auth/config");
  const byId = new Map(listed.agents.map((a) => [a.id, a]));
  const rows = h("div");
  const output = h("div", { class: "stack", "aria-live": "polite" });
  const history = h("div");
  const chosen = new Set();
  const can = ctx.can("analyze");

  const division = select([["", "All divisions"], ...listed.divisions.map((d) => [d.id, d.title])], "");
  const search = input({ type: "search", placeholder: "Search by name or purpose", "aria-label": "Search agents" });
  const instrument = input({ type: "text", value: ctx.lastSymbol || "RELIANCE.NS", maxlength: "40", autocomplete: "off" });
  const frame = select(FRAMES, "D1");
  const [practiceNode, practice] = check("Use practice (simulated) prices", false);
  practiceNode.hidden = !options.simulation_enabled;
  const count = h("span", { class: "small muted", "aria-live": "polite" });
  const several = button("Run selected", () => runSeveral(), "primary");
  several.disabled = true;

  const body = () => ({ instrument: instrument.value.trim() || null, timeframe: frame.value, simulated: practice.checked });

  async function show(work) {
    put(output, card(null, {}, h("div", { class: "loading" })));
    output.scrollIntoView({ block: "start", behavior: "smooth" });
    try {
      const results = await work();
      put(output, results.map((r) => card(null, {}, resultView(r, byId.get(r.agent_id)))));
    } catch (error) {
      put(output, card(null, {}, problem(error)));
    }
    await showHistory();
  }

  async function runSeveral() {
    if (!chosen.size) return;
    await show(async () => (await api.post("/agents/run", { ...body(), agents: [...chosen] })).results);
  }

  async function open(spec) {
    const settings = Object.entries(spec.inputs || {}).map(([name, schema]) => setting(name, schema)).filter(Boolean);
    const about = h("div", { class: "stack" },
      h("p", null, spec.purpose),
      facts([["Division", spec.division_title], ["How it works", spec.method], ["Reads", spec.data_needed.length ? spec.data_needed.map(words).join(", ") : "Nothing"], ["Permissions", spec.permissions.map(words).join(", ")], ["Kind of statement", evidence(spec.evidence)], ["Time limit", `${num(spec.timeout_seconds, 0)} s`], ["Code", h("code", null, spec.implementation)]]),
      spec.limitations.length ? h("div", null, h("strong", null, "What it cannot do"), h("ul", { class: "plain" }, spec.limitations.map((x) => h("li", null, x)))) : null,
      can && settings.length ? h("details", null, h("summary", null, "Settings (empty means default)"), h("div", { class: "fields" }, settings.map((s) => field(s.label, s.node, s.hint)))) : null);
    const answer = await dialog(spec.title, about, can ? [["Close", null], ["Run on the chosen instrument", true, "primary"]] : [["Close", null]]);
    if (!answer) return;
    const params = {};
    for (const s of settings) { const v = s.read(s.node); if (v !== undefined) params[s.name] = v; }
    await show(async () => [await api.post(`/agents/${spec.id}/run`, { ...body(), params: Object.keys(params).length ? { [spec.id]: params } : {} })]);
  }

  function draw() {
    const text = search.value.trim().toLowerCase();
    const found = listed.agents.filter((a) => (!division.value || a.division === division.value) && (!text || `${a.title} ${a.purpose} ${a.id}`.toLowerCase().includes(text)));
    count.textContent = `${found.length} of ${listed.count} agents`;
    put(rows, table([
      { title: "", cell: (a) => { if (!can) return null; const [node, box] = check("", chosen.has(a.id), { "aria-label": `Select ${a.title}` }); box.addEventListener("change", () => { if (box.checked && chosen.size >= MAX_AT_ONCE) { box.checked = false; toast(`At most ${MAX_AT_ONCE} agents at once.`, "bad"); return; } if (box.checked) chosen.add(a.id); else chosen.delete(a.id); several.disabled = !chosen.size; several.textContent = chosen.size ? `Run selected (${chosen.size})` : "Run selected"; }); return node; } },
      { title: "Agent", cell: (a) => [h("strong", null, a.title), h("span", { class: "sub" }, a.purpose)] },
      { title: "Division", cell: (a) => a.division_title },
      { title: "Statement", cell: (a) => evidence(a.evidence) },
      { title: "", cell: (a) => button(can ? "Details and run" : "Details", () => open(a), "small") },
    ], found, { empty: "No agent matches.", caption: "Agents" }));
  }

  const showHistory = () => load(history, () => api.get("/agents/runs?limit=30"), (runs) => table([
    { title: "When", tight: true, cell: (r) => when(r.created_at) },
    { title: "Agent", cell: (r) => byId.get(r.agent_id)?.title || r.agent_id },
    { title: "Instrument", cell: (r) => r.instrument || "–" },
    { title: "Result", cell: (r) => [statusChip(r.status), h("span", { class: "sub" }, r.summary || "")] },
    { title: "", cell: (r) => button("Open", async () => show(async () => [await api.get(`/agents/runs/${r.run_id}`)]), "small") },
  ], runs, { empty: "No agent has been run yet.", caption: "Earlier runs", cards: true }), { keep: true });

  search.addEventListener("input", draw);
  division.addEventListener("change", draw);
  put(root,
    pageHead("Agents", "Specialists with one job each. An agent reads only what its permissions allow, and none of them can place an order. Their views are opinions from rules and models, not promises."),
    h("div", { class: "stack" },
      stats(stat("Agents", num(listed.count, 0), "Each with its own tests"), stat("Divisions", num(listed.divisions.length, 0)), stat("Run at once", `Up to ${MAX_AT_ONCE}`)),
      can ? card("What to run on", {}, h("div", { class: "fields" }, field("Instrument", instrument, "Leave empty for checks that need none"), field("Bar size", frame)), practiceNode, h("div", { class: "row" }, several, h("span", { class: "small muted" }, "Tick agents in the list, or open one.")))
        : notice("", "Your role can read but not run agents", "Ask an administrator for the trader role."),
      output,
      card("All agents", { actions: count }, h("div", { class: "fields" }, field("Division", division), field("Search", search)), rows),
      card("Earlier runs", { kind: "account" }, history)));
  draw();
  await showHistory();
}
