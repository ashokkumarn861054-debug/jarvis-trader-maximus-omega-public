// The agent command center: every specialist, how it did lately, what it declares, and running it.
import { api } from "../api.js";
import { resultView, statusChip } from "../agentview.js";
import { ago, button, card, check, chip, dialog, evidence, facts, field, h, input, load, notice, num, pageHead, problem, put, select, stat, stats, table, tabs, toast, when, words } from "../ui.js";

const FRAMES = [["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"], ["M5", "5 minutes"]];
const MAX_AT_ONCE = 25;
const KIND = { deterministic: ["Fixed rules", "calculated"], statistical: ["Statistics", "forecast"], machine_learning: ["Machine learning", "model"] };
const HEALTH = { answered: "Answered", partly: "Failed at times", without: "Ran without an answer", resting: "Resting after failures", idle: "Not run lately" };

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

function healthOf(id, status) {
  const row = status.agents[id];
  if (status.resting.includes(id)) return "resting";
  if (!row) return "idle";
  return row.broke ? "partly" : row.answered ? "answered" : "without";
}

const kindChip = (agent) => chip(...(KIND[agent.kind] || [words(agent.kind), "plain"]));
const plain = (items) => h("ul", { class: "plain" }, items.map((x) => h("li", null, x)));

/** Everything that an agent declares about itself. */
function declared(agent, status) {
  const lately = status.agents[agent.id];
  const { on_failure: failure, budget } = agent;
  return [
    h("p", null, agent.purpose),
    h("div", { class: "row" }, kindChip(agent), evidence(agent.evidence), chip(`Version ${agent.version}`), h("span", { class: `health ${healthOf(agent.id, status)}` }, h("i"), HEALTH[healthOf(agent.id, status)])),
    facts([
      ["How it works", agent.method],
      ["Reads", agent.data_needed.length ? agent.data_needed.map(words).join(", ") : "Nothing"],
      ["Permissions", agent.permissions.length ? agent.permissions.map(words).join(", ") : "None needed"],
      agent.minimum_bars ? ["Bars needed", `At least ${num(agent.minimum_bars, 0)}`] : null,
      ["Time limit", `${num(budget.seconds, 0)} s, in the ${budget.queue} queue`],
      ["Paid AI calls", budget.paid_calls ? num(budget.paid_calls, 0) : "None"],
      [`Last ${status.days} days`, lately ? `${num(lately.runs, 0)} ${lately.runs === 1 ? "run" : "runs"}, ${num(lately.answered, 0)} answered${lately.usual_ms ? `, usually ${num(lately.usual_ms, 0)} ms` : ""}` : "Not run by you"],
    ].filter(Boolean)),
    h("div", null, h("h3", null, "What it cannot do"), plain([...agent.limitations, ...agent.non_goals])),
    h("details", { class: "small" }, h("summary", null, "What it gives back"), facts(Object.entries(agent.outputs).map(([name, text]) => [words(name), text]))),
    h("details", { class: "small" }, h("summary", null, "When something goes wrong, and what is recorded"),
      facts([["Missing data", failure.missing_data], ["Crash or timeout", failure.timeout_or_crash], ["Failing again and again", `After ${failure.pause_after_failures_in_a_row} failures in a row it rests for ${num(failure.pause_seconds / 60, 0)} minutes.`], ["Recorded", agent.record.holds], ["Code", h("code", null, `${agent.implementation} (${agent.code})`)]])),
  ];
}

export async function page(root, params, ctx) {
  const [listed, options, first] = await Promise.all([api.get("/agents"), api.get("/auth/config"), api.get("/agents/status?days=7")]);
  let status = first;
  const byId = new Map(listed.agents.map((a) => [a.id, a]));
  const divisions = listed.divisions.map((d) => ({ ...d, agents: listed.agents.filter((a) => a.division === d.id) }));
  const overview = h("div", { class: "matrix" });
  const summary = h("div");
  const rows = h("div", { class: "stack" });
  const output = h("div", { class: "stack", "aria-live": "polite" });
  const history = h("div");
  const chosen = new Set();
  const opened = new Set();
  const can = ctx.can("analyze");
  let kind = "";
  let health = "";

  const search = input({ type: "search", placeholder: "Search by name or purpose", "aria-label": "Search agents" });
  const instrument = input({ type: "text", value: ctx.lastSymbol || "RELIANCE.NS", maxlength: "40", autocomplete: "off" });
  const frame = select(FRAMES, "D1");
  const [practiceNode, practice] = check("Use practice (simulated) prices", false);
  practiceNode.hidden = !options.simulation_enabled;
  const count = h("span", { class: "small muted", role: "status" });
  const several = button("Run selected", () => run([...chosen]), "primary");
  const clear = button("Clear selection", () => { chosen.clear(); draw(); }, "quiet");
  const state = select([["", "Any condition"], ...Object.entries(HEALTH)], "", { "aria-label": "Condition" });

  const body = () => ({ instrument: instrument.value.trim() || null, timeframe: frame.value, simulated: practice.checked });
  const choice = () => { several.disabled = !chosen.size; several.textContent = chosen.size ? `Run selected (${chosen.size})` : "Run selected"; clear.hidden = !chosen.size; };

  async function show(work) {
    put(output, card(null, {}, h("div", { class: "loading" })));
    output.scrollIntoView({ block: "start", behavior: "smooth" });
    try {
      const results = await work();
      put(output, results.length > 1 ? resultsList(results) : results.map((r) => card(null, {}, resultView(r, byId.get(r.agent_id)))));
    } catch (error) {
      put(output, card(null, {}, problem(error)));
    }
    status = await api.get("/agents/status?days=7");
    drawOverview();
    draw();
    await showHistory();
  }

  const resultsList = (results) => card(`${results.length} results`, { actions: button("Close", () => put(output), "small quiet") },
    h("div", { class: "results" }, results.map((r) => h("details", null,
      h("summary", null, h("strong", null, r.title), statusChip(r.status), h("span", { class: "small muted" }, r.summary)), resultView(r, byId.get(r.agent_id))))));

  const run = (ids) => ids.length && show(async () => (await api.post("/agents/run", { ...body(), agents: ids })).results);

  async function open(agent) {
    const settings = Object.entries(agent.inputs || {}).map(([name, schema]) => setting(name, schema)).filter(Boolean);
    const about = h("div", { class: "stack" }, declared(agent, status),
      can && settings.length ? h("details", null, h("summary", null, "Settings (empty means default)"), h("div", { class: "fields" }, settings.map((s) => field(s.label, s.node, s.hint)))) : null);
    const answer = await dialog(agent.title, about, can ? [["Close", null], [`Run on ${instrument.value.trim() || "no instrument"}`, true, "primary"]] : [["Close", null]]);
    if (!answer) return;
    const given = {};
    for (const s of settings) { const v = s.read(s.node); if (v !== undefined) given[s.name] = v; }
    await show(async () => [await api.post(`/agents/${agent.id}/run`, { ...body(), params: Object.keys(given).length ? { [agent.id]: given } : {} })]);
  }

  /** One tile for each division with one mark for each of its agents. */
  function drawOverview() {
    put(overview, divisions.map((d) => {
      const states = d.agents.map((a) => healthOf(a.id, status));
      const answered = states.filter((x) => x === "answered" || x === "partly").length;
      return h("button", { type: "button", class: "tile", "aria-label": `${d.title}: ${d.agents.length} agents, ${answered} answered lately`, on: { click: () => { search.value = ""; state.value = health = ""; opened.clear(); opened.add(d.id); draw(); rows.querySelector(`[data-division="${d.id}"]`)?.scrollIntoView({ block: "start", behavior: "smooth" }); } } },
        h("span", { class: "tile-letter", "aria-hidden": "true" }, d.id), h("strong", null, d.title), h("span", { class: "small muted" }, `${answered} of ${d.agents.length} answered`),
        h("span", { class: "cells", "aria-hidden": "true" }, d.agents.map((a, i) => h("i", { class: states[i], title: `${a.title}: ${HEALTH[states[i]]}` }))));
    }));
    const lately = Object.values(status.agents);
    const total = (key) => lately.reduce((sum, a) => sum + a[key], 0);
    const waiting = status.load.quick.waiting + status.load.heavy.waiting;
    put(summary, stats(
      stat("Agents", num(listed.count, 0), `In ${divisions.length} divisions`),
      stat("Runs in 7 days", num(total("runs"), 0), total("runs") ? `${num(total("answered"), 0)} gave an answer` : "Run one to see how it does"),
      stat("Failures", num(total("broke"), 0), "Crashes and timeouts"),
      stat("Resting", num(status.resting.length, 0), status.resting.length ? status.resting.map((id) => byId.get(id)?.title || id).join(", ") : "None"),
      stat("Workers", num(status.load.quick.workers + status.load.heavy.workers, 0), waiting ? `${num(waiting, 0)} jobs wait` : "Nothing waits")));
  }

  function row(agent) {
    const lately = status.agents[agent.id];
    const how = healthOf(agent.id, status);
    let tick = null;
    if (can) {
      const [node, box] = check("", chosen.has(agent.id), { "aria-label": `Select ${agent.title}` });
      box.addEventListener("change", () => {
        if (box.checked && chosen.size >= MAX_AT_ONCE) { box.checked = false; toast(`At most ${MAX_AT_ONCE} agents at once.`, "bad"); return; }
        if (box.checked) chosen.add(agent.id); else chosen.delete(agent.id);
        choice();
      });
      tick = node;
    }
    return h("li", { class: "agent" }, tick,
      h("div", { class: "agent-text" }, h("strong", null, agent.title), h("p", { class: "small" }, agent.purpose)),
      h("div", { class: "agent-kind" }, kindChip(agent), h("span", { class: "small muted" }, `v${agent.version}`)),
      h("div", { class: "agent-health" }, h("span", { class: `health ${how}` }, h("i"), HEALTH[how]), lately ? h("span", { class: "small muted" }, `${ago(lately.last_run_at)}${lately.usual_ms ? ` · ${num(lately.usual_ms, 0)} ms` : ""}`) : null),
      button(can ? "Open and run" : "Open", () => open(agent), "small"));
  }

  function draw() {
    const text = search.value.trim().toLowerCase();
    const fits = (a) => (!text || `${a.title} ${a.purpose} ${a.id}`.toLowerCase().includes(text)) && (!kind || a.kind === kind) && (!health || healthOf(a.id, status) === health);
    const narrowed = Boolean(text || kind || health);
    let found = 0;
    const groups = divisions.map((d) => {
      const agents = d.agents.filter(fits);
      found += agents.length;
      if (!agents.length) return null;
      const list = h("ul", { class: "agents" });
      const fill = () => { if (!list.childNodes.length) put(list, agents.map(row)); };
      const all = can && agents.length <= MAX_AT_ONCE ? button(narrowed ? `Run these ${agents.length}` : `Run all ${agents.length}`, () => run(agents.map((a) => a.id)), "small") : null;
      const node = h("details", { class: "card division", "data-division": d.id }, h("summary", null, h("span", { class: "tile-letter", "aria-hidden": "true" }, d.id), h("strong", null, d.title), h("span", { class: "small muted" }, `${agents.length} ${agents.length === 1 ? "agent" : "agents"}`)), all ? h("div", { class: "row end" }, all) : null, list);
      node.addEventListener("toggle", () => { if (node.open) { fill(); opened.add(d.id); } else opened.delete(d.id); });
      if (narrowed || opened.has(d.id)) { node.open = true; fill(); }
      return node;
    });
    count.textContent = `${found} of ${listed.count} agents`;
    choice();
    put(rows, found ? groups : h("p", { class: "empty" }, "No agent matches."));
  }

  const showHistory = () => load(history, () => api.get("/agents/runs?limit=30"), (runs) => table([
    { title: "When", tight: true, cell: (r) => when(r.created_at) },
    { title: "Agent", cell: (r) => byId.get(r.agent_id)?.title || r.agent_id },
    { title: "Instrument", cell: (r) => r.instrument || "–" },
    { title: "Result", cell: (r) => [statusChip(r.status), h("span", { class: "sub" }, r.summary || "")] },
    { title: "", cell: (r) => button("Open", async () => show(async () => [await api.get(`/agents/runs/${r.run_id}`)]), "small") },
  ], runs, { empty: "No agent has been run yet.", caption: "Earlier runs", cards: true }), { keep: true });

  search.addEventListener("input", draw);
  state.addEventListener("change", () => { health = state.value; draw(); });
  put(root,
    pageHead("Agent command center", "Specialists with one job each. Every one declares what it may read, how long it may take, and what it cannot do. None of them can place an order, and what they say is a reading of rules and models, not a promise."),
    h("div", { class: "stack" }, summary,
      card("Divisions", { note: "One mark stands for one agent, by how it did for you in the last 7 days." }, overview,
        h("div", { class: "legend" }, Object.entries(HEALTH).map(([id, title]) => h("span", { class: `health ${id}` }, h("i"), title)))),
      can ? card("What to run on", { wide: "hud" }, h("div", { class: "fields" }, field("Instrument", instrument, "Leave empty for checks that need none"), field("Bar size", frame)), practiceNode, h("div", { class: "row" }, several, clear, h("span", { class: "small muted" }, "Tick agents below, run a whole division, or open one.")))
        : notice("", "Your role can read but not run agents", "Ask an administrator for the trader role."),
      output,
      h("div", { class: "agents-bar" }, search, tabs([["", "All kinds"], ...Object.entries(KIND).map(([id, [title]]) => [id, title])], "", (id) => { kind = id; draw(); }), state, count),
      rows,
      card("Earlier runs", { kind: "account" }, history)));
  drawOverview();
  draw();
  if (params[0] && byId.has(params[0])) open(byId.get(params[0]));
  await showHistory();
}
