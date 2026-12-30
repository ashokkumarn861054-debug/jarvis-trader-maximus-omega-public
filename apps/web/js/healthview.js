/** For administrators: what needs attention and what to do about it, the newest failures, and the state of the computer. */
import { api } from "./api.js";
import { ago, button, card, chip, facts, field, h, input, load, num, put, sourceName, table, toast, when, words } from "./ui.js";

const LEVELS = { act: ["Act now", "bad"], watch: ["Worth knowing", "warn"] };
const STEPS = {
  request: "Request", source: "Price source", model: "AI model", agent: "Agent", broker: "Broker", order: "Order",
  news: "News source", job: "Background job", audit: "Audit log",
};
const BYTES = [["GB", 1e9], ["MB", 1e6], ["kB", 1e3]];
const size = (bytes) => {
  const [unit, one] = BYTES.find(([, n]) => bytes >= n) || ["bytes", 1];
  return `${num(bytes / one, unit === "GB" && bytes < 1e11 ? 1 : 0)} ${unit}`;
};
const second = (value) => new Date(value).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const OUTCOMES = {
  ok: "Done", failed: "Failed", timeout: "Took too long", no_answer: "No answer", not_reached: "Not reached", "no answer": "Has no data for it",
  auth: "Key refused", rate_limit: "Limit reached", server: "Its server failed", network: "Not reached", bad_request: "Request refused",
  cut_off: "Answer cut off", invalid_answer: "Answer not usable", no_data: "No data", needs_input: "Needs an input", not_applicable: "Does not apply",
  denied: "Not allowed", paused: "Paused",
};
const outcome = (row) => {
  const code = Number(row.outcome);
  return Number.isInteger(code) ? `${code < 400 ? "Done" : code < 500 ? "Refused" : "Failed"} (${code})` : OUTCOMES[row.outcome] || words(row.outcome);
};
const name = (row) => (row.kind === "source" ? sourceName(row.name) : row.kind === "request" ? row.name.replace("/api/v1", "") : row.kind === "audit" ? words(row.name.toLowerCase()) : ["model", "broker", "order"].includes(row.kind) ? row.name : words(row.name));
const step = (row) => [h("strong", { class: "wrap" }, name(row)), h("span", { class: "sub" }, STEPS[row.kind] || words(row.kind))];
const result = (row) => [chip(outcome(row), row.is_problem ? "bad" : "good"), row.detail ? h("span", { class: "sub wrap" }, row.detail) : null];

const finding = (f) => {
  const [level, kind] = LEVELS[f.level] || [words(f.level), "plain"];
  return h("li", { class: "finding" },
    h("i", { class: `lamp ${kind}`, "aria-hidden": "true" }),
    h("div", null, h("div", { class: "row" }, h("strong", null, f.title), chip(level, kind)), h("p", { class: "small muted wrap" }, f.detail)),
    h("p", { class: "small todo" }, h("b", null, "What to do: "), f.action));
};

/** A reference that shows its steps when it is pressed. */
export const referenceButton = (reference, follow) => (reference ? button("Steps", () => follow(reference), "small", { title: `Show every step under the reference ${reference}` }) : "–");

/** How much of something is in use. The bar turns yellow and red late, because a half-full disk is no trouble. */
const usage = (label, portion, text) => {
  const state = portion >= 0.95 ? "bad" : portion >= 0.88 ? "warn" : "";
  return h("div", null, h("div", { class: "row spread small" }, h("span", null, label), h("span", { class: "num" }, text)),
    h("div", { class: `meter ${state}`, role: "meter", "aria-label": label, "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(Math.round(portion * 100)) },
      h("i", { style: { width: `${Math.min(100, Math.max(0, portion * 100))}%` } })));
};

export function healthView() {
  const list = h("div");
  const computer = h("div");
  const troubles = h("div");
  const steps = h("div", { "aria-live": "polite" });
  const reference = input({ type: "text", placeholder: "For example 4f1c09aa52be7d10", maxlength: "64", minlength: "8", pattern: "[A-Za-z0-9_.\\-]{8,64}", autocomplete: "off", spellcheck: "false", required: true });

  const follow = async (wanted) => {
    reference.value = wanted;
    await load(steps, () => api.get(`/system/trace/${encodeURIComponent(wanted)}`), (t) => [
      table([
        { title: "Time", tight: true, cell: (r) => second(r.at) },
        { title: "Step", cell: step },
        { title: "Outcome", cell: result },
        { title: "Took", right: true, cell: (r) => (r.duration_ms === null ? "–" : `${num(r.duration_ms, r.duration_ms < 10 ? 1 : 0)} ms`) },
      ], t.steps, { empty: "No step is known under this reference. The server keeps the newest 6,000 steps, and forgets them when it stops.", caption: "Steps", cards: true, tall: true }),
      t.audit.length ? h("p", { class: "small muted" }, `Audit entries: ${t.audit.map((a) => `${words(a.event_type.toLowerCase())} (number ${a.id})`).join(", ")}`) : null,
    ]);
    steps.scrollIntoView({ block: "nearest", behavior: "smooth" });
  };

  const show = () => load(list, () => api.get("/system/attention"), (a) => {
    put(computer, h("div", { class: "stack" },
      machine(a.computer),
      facts([
        ["This program", a.computer.own_memory_bytes === null ? null : `${size(a.computer.own_memory_bytes)} of memory`],
        ["Database", a.computer.database_bytes === null ? "On a server of its own" : size(a.computer.database_bytes)],
        ["Agents", Object.entries(a.agent_queues).map(([name, q]) => `${words(name)} work: ${num(q.workers, 0)} at once, ${num(q.waiting, 0)} waiting`).join("; ") || null],
        ["Newest backup", a.backups.is_on ? (a.backups.files.length ? [ago(a.backups.files[0].made_at), h("span", { class: "sub" }, `${size(a.backups.files[0].bytes)}. The newest ${a.backups.kept} are kept.`)] : "None yet. The first one is written within a day.") : "Switched off, or the database has its own"],
        a.backups.is_on ? ["Backups lie in", h("code", { class: "wrap small" }, a.backups.folder)] : null,
      ])));
    put(troubles, table([
      { title: "What", cell: (r) => [step(r), h("span", { class: "sub" }, when(r.at))] },
      { title: "Outcome", cell: result },
      { title: "", tight: true, cell: (r) => referenceButton(r.reference, follow) },
    ], a.problems, { empty: "Nothing has failed since the server started.", caption: "Recent problems", cards: true, tall: true }));
    if (!a.findings.length) return h("p", { class: "row calm" }, h("i", { class: "lamp on", "aria-hidden": "true" }), "Nothing needs you now. Prices, background work, brokers, disk, memory, and backups were looked at.");
    return h("ul", { class: "findings" }, a.findings.map(finding));
  }, { keep: true });

  const backUp = button("Back up now", async () => { const r = await api.post("/system/backup"); toast(`${r.file} was written.`); await show(); }, "small");
  const node = [
    card("Needs attention", { note: "Looked at every two minutes. What is urgent also arrives as a notification, once a day at most." }, list),
    card("Recent problems", { wide: "w7", note: "Names, times, and reasons only, never what was asked or answered." }, troubles),
    card("This computer", { wide: "w5", actions: backUp, note: "Backups lie on the same disk, so copy one to another disk from time to time. To go back to one, close APEX-QUANTUM and double-click restore-backup.bat." }, computer),
    card("Follow a reference", { note: "Every error message shows a reference. It leads to each step that the request caused: price sources, models, brokers, agents, orders, and the audit log." },
      h("form", { class: "follow", on: { submit: (e) => { e.preventDefault(); follow(reference.value.trim()); } } }, field("Reference", reference), h("button", { type: "submit" }, "Show the steps")), steps),
  ];
  return { node, show, follow };
}

function machine(c) {
  const rows = [];
  if (c.cpu_busy !== null) rows.push(usage("Processor", c.cpu_busy, `${num(c.cpu_busy * 100, 0)}% of ${c.cpu_count} cores`));
  if (c.memory_total_bytes) rows.push(usage("Memory", 1 - c.memory_available_bytes / c.memory_total_bytes, `${size(c.memory_available_bytes)} of ${size(c.memory_total_bytes)} free`));
  rows.push(usage("Disk", 1 - c.disk_free_bytes / c.disk_total_bytes, `${size(c.disk_free_bytes)} of ${size(c.disk_total_bytes)} free`));
  return rows;
}
