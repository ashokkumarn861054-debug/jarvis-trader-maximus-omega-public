import { api } from "../api.js";
import { healthView, referenceButton } from "../healthview.js";
import { ago, button, card, chip, confirm, day, facts, field, h, input, load, notice, num, pageHead, price, put, select, sourceName, stat, stats, table, toast, when, words } from "../ui.js";

const STATE = {
  connected: ["Working", "good"], idle: ["Worked earlier", "fact"], not_tested: ["Not used yet", "fact"], paused: ["Paused after errors", "warn"],
  failing: ["Not working", "bad"], not_configured: ["Needs setting up", "plain"], simulated: ["Simulated, not real", "bad"],
};

export async function page(root, _params, ctx) {
  const health = h("div");
  const sources = h("div");
  const data = h("div");
  const live = h("div");
  const aside = h("div");
  const jobs = h("div");
  const audit = h("div");
  const own = ctx.can("admin") ? healthView() : null;
  put(root, pageHead("System health", "What is running, where prices come from, and a record of what happened."),
    h("div", { class: "stack" }, health, h("div", { class: "grid" },
      own ? own.node : null,
      card("Price sources", { kind: "fact", actions: ctx.can("analyze") ? button("Test all now", async () => { const r = await api.post("/providers/test"); await showSources(r.results); }, "small") : null, note: "“Working” means that a real call succeeded within the last hour." }, sources),
      card("Price history on this server", { wide: "w7", kind: "fact" }, data),
      card("Background jobs", { wide: "w5" }, jobs),
      card("Prices set aside", { kind: "fact", note: "A price that jumps far away and comes straight back, or a row that cannot be right, is not used. It is kept here with its numbers." }, aside),
      card("Real-money orders", { wide: "w5", actions: h("a", { class: "button small", href: "#/brokers" }, "Brokers") }, live),
      card("Audit log", { wide: "w7", actions: button("Verify", () => showHealth(true), "small"), note: ctx.can("admin") ? "Everyone's events, because you are an administrator." : "Your events only." }, audit))));

  const showHealth = async (say) => {
    await load(health, () => Promise.all([api.get("/system/status"), api.get("/audit/verify")]), ([s, a]) => {
      put(jobs, h("div", { class: "stack" }, facts([["Worker", { running: "Running", separate: "Runs as a separate program", stopped: "Not running" }[s.worker] || words(s.worker)], ["Started", when(s.started_at)], ["Live streams", s.streams.length ? s.streams.join(", ") : "None"]]),
        table([{ title: "Job", cell: (j) => words(j.name) }, { title: "Last run", tight: true, cell: (j) => [ago(j.last_finished_at || j.last_started_at), j.last_status && j.last_status !== "ok" ? h("span", { class: "sub wrap" }, `${words(j.last_status)} ${j.last_detail || ""}`) : null] }], s.jobs, { empty: "No job has run yet.", caption: "Background jobs" })));
      if (say) toast(a.valid ? `All ${num(a.entries, 0)} audit entries are intact.` : a.detail, a.valid ? "" : "bad");
      return stats(stat("Application", s.status === "ok" ? "Working" : words(s.status), `Version ${s.version}`), stat("Database", s.database === "ok" ? "Working" : words(s.database)), stat("Audit log", a.valid ? "Intact" : "Changed!", `${num(a.entries, 0)} entries checked`), stat("Price sources working", num(s.market_data.connected_sources.length, 0), s.market_data.simulation_enabled ? "Simulated prices are allowed" : "Simulated prices are off"));
    }, { keep: true });
  };
  const showSources = (tested) => load(sources, () => api.get("/providers"), (p) => table([
    { title: "Source", cell: (s) => [h("strong", null, s.title), h("span", { class: "sub" }, s.features.map(words).join(", "))] },
    { title: "State", cell: (s) => { const [text, kind] = STATE[s.status] || [words(s.status), "plain"]; return [chip(text, kind), s.last_success_at ? h("span", { class: "sub" }, `Last answer ${ago(s.last_success_at)}`) : null]; } },
    { title: "Details", cell: (s) => { const t = tested?.find((x) => x.id === s.id); return h("span", { class: "small wrap" }, t ? (t.ok ? `Test passed: ${t.bars} bars of ${t.checked_symbol}. ` : `Test failed: ${t.detail}. `) : null, s.detail || (t ? null : "–"), s.licence ? h("span", { class: "sub" }, `Terms: ${s.licence}`) : null, s.documentation ? h("a", { href: s.documentation, target: "_blank", rel: "noopener noreferrer" }, "Documentation") : null); } },
    { title: "Answer time", right: true, cell: (s) => (s.latency_ms ? `${num(s.latency_ms, 0)} ms` : "–") },
  ], p.market_data.sources, { caption: "Price sources", cards: true }), { keep: true });

  const showData = () => load(data, () => Promise.all([api.get("/data/coverage"), api.get("/data/datasets")]), ([rows, files]) => {
    const symbol = input({ type: "text", placeholder: "RELIANCE.NS", maxlength: "40" });
    const frame = select(["D1", "W1", "H1", "M15", "M5"], "D1");
    const count = input({ type: "number", value: "1000", min: "1", max: "50000" });
    const file = input({ type: "file", accept: ".csv,.zip,.gz,text/csv" });
    const fileSymbol = input({ type: "text", placeholder: "Leave empty for a daily exchange file", maxlength: "40" });
    return h("div", { class: "stack" },
      table([{ title: "Instrument", cell: (r) => [r.symbol, h("span", { class: "sub" }, `${r.timeframe} from ${sourceName(r.source)}`)] }, { title: "Bars", right: true, cell: (r) => num(r.bars, 0) }, { title: "From", cell: (r) => day(r.first_bar) }, { title: "To", cell: (r) => day(r.last_bar) }], rows, { empty: "No history is stored yet. It is saved when you open a chart, if the source allows it.", caption: "Stored history", tall: true }),
      ctx.can("analyze") ? [
        h("details", null, h("summary", null, "Download history"), h("div", { class: "fields" }, field("Instrument", symbol), field("Bar size", frame), field("Bars", count), button("Download", async () => { const r = await api.post("/data/backfill", { instrument: symbol.value.trim(), timeframe: frame.value, bars: Number(count.value) }); toast(`Stored ${num(r.stored ?? r.bars ?? r.rows ?? 0, 0)} bars.`); await showData(); }, "primary"))),
        h("details", null, h("summary", null, "Import a price file"), h("p", { class: "small muted" }, "A CSV with date, open, high, low, close, and volume columns, or an NSE or BSE daily file. Use only files you have the right to use."), h("div", { class: "fields" }, field("File", file), field("Instrument", fileSymbol), button("Import", async () => {
          if (!file.files.length) return toast("Choose a file first.", "bad");
          const form = new FormData(); form.append("file", file.files[0]); if (fileSymbol.value.trim()) form.append("symbol", fileSymbol.value.trim());
          const r = await api.upload("/data/import", form); toast(`Imported ${num(r.rows ?? r.bars ?? r.stored ?? 0, 0)} rows.`); await showData();
        }, "primary")))] : null,
      files.length ? table([{ title: "Imported file", cell: (f) => [f.name, h("span", { class: "sub" }, `${num(f.rows, 0)} rows, ${f.symbols} instruments`)] }, { title: "When", tight: true, cell: (f) => when(f.imported_at) }, { title: "", cell: (f) => button("Remove", async () => { if (await confirm("Remove this file from the list?", "You can then import it again. The prices already read from it stay on the server.", "Remove")) { await api.remove(`/data/datasets/${f.dataset_id}`); await showData(); } }, "small") }], files) : null);
  }, { keep: true });

  const showAside = () => load(aside, () => api.get("/data/set-aside?limit=60"), (rows) => table([
    { title: "Instrument", cell: (r) => [h("a", { href: `#/markets/${encodeURIComponent(r.instrument)}` }, r.instrument), h("span", { class: "sub" }, `${r.timeframe ? `${r.timeframe} bar` : "Newest price"} from ${sourceName(r.source)}`)] },
    { title: "Of", tight: true, cell: (r) => when(r.at) },
    { title: "Numbers", cell: (r) => h("span", { class: "small" }, Object.entries(r.values).filter(([k]) => k !== "volume").map(([k, v]) => `${words(k)} ${price(v)}`).join(", ")) },
    { title: "Why", cell: (r) => h("span", { class: "small wrap" }, r.detail) },
    { title: "Now", tight: true, cell: (r) => chip(r.state === "released" ? "Used, by decision" : "Not used", r.state === "released" ? "fact" : "warn") },
    ctx.can("admin") ? { title: "", cell: (r) => (r.reason === "far_from_neighbours" || r.reason === "far_from_last_price" ? button(r.state === "released" ? "Set aside again" : "Use it", async () => {
      if (r.state !== "released" && !(await confirm("Use this price?", `${r.instrument}, ${when(r.at)}. Do this only when you know from another source that the price was real. The decision is written into the audit log.`, "Use it"))) return;
      if (r.state === "released") await api.post(`/data/set-aside/${encodeURIComponent(r.id)}/hold`); else await api.post(`/data/set-aside/${encodeURIComponent(r.id)}/release`);
      await showAside();
    }, "small") : null) } : null,
  ].filter(Boolean), rows, { empty: "No price had to be set aside.", caption: "Prices set aside", cards: true, tall: true }), { keep: true });

  await Promise.all([own?.show(), showHealth(), showSources(), showData(), showAside(),
    load(live, () => api.get("/live/readiness"), (r) => h("ul", { class: "list small" }, h("li", null, chip(r.ready ? "Possible, each with your confirmation" : "Blocked", r.ready ? "bad" : "good")), r.gates.map((g) => h("li", null, chip(g.passed ? "Met" : "Not met", g.passed ? "good" : "plain"), ` ${g.requirement}`, g.passed ? null : h("div", { class: "muted" }, g.detail))))),
    load(audit, () => api.get(ctx.can("admin") ? "/admin/audit?limit=40" : "/audit/logs?limit=40"), (rows) => table([{ title: "Time", tight: true, cell: (r) => when(r.created_at) }, { title: "Event", cell: (r) => words(r.event_type.toLowerCase()) }, { title: "Details", cell: (r) => { const { reference, ...rest } = r.details; void reference; return Object.keys(rest).length ? h("code", { class: "wrap small" }, JSON.stringify(rest).slice(0, 160)) : "–"; } }, own ? { title: "", tight: true, cell: (r) => referenceButton(r.details.reference, own.follow) } : null].filter(Boolean), rows, { empty: "No events yet.", caption: "Audit log", cards: true, tall: true })),
  ]);
  void notice;
}
