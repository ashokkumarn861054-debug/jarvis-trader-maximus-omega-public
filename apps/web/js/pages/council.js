// The AI council: who sits in it, one question to all of them, and what was left after the checks.
import { figures } from "../agentview.js";
import { api } from "../api.js";
import { icon } from "../icons.js";
import { proposalView } from "../proposal.js";
import { sigil } from "../sigils.js";
import { symbolBox } from "../symbolbox.js";
import { ago, button, card, check, chip, dialog, facts, field, h, load, money, notice, num, pageHead, problem, put, s, select, table, tabs, toast, when, words } from "../ui.js";

const FRAMES = [["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"]];
const EXAMPLES = ["What speaks for and against Reliance?", "How risky is Bitcoin?", "Is Nifty in a trend?"];
const SEAT = { not_configured: ["No key yet", ""], not_tested: ["Key set, not tried", "warn"], connected: ["Connected", "on"], failing: ["Failing", "bad"], paused: ["Paused after failures", "warn"] };
const MEMBER = { asking: "Answering", answered: "Answered", no_key: "No key, so left out", skipped: "Left out", failed: "Could not answer", silent: "Had too little data" };
const CHECK = {
  holds: ["Holds", "good", "Its numbers and direction agree with the evidence that it names."], reported: ["Reported", "fact", "A page on the web says so. It was not checked any further."],
  opinion: ["Judgment", "model", "There is nothing to check it against, so it does not count."], contested: ["Contested", "warn", "The evidence that it names does not fully support it."],
  dropped: ["Dropped", "bad", "It failed a check and does not count."], unchecked: ["Being checked", "plain", ""],
};
const WAY = { up: ["▲", "Points up"], down: ["▼", "Points down"], flat: ["▬", "Points sideways"], none: ["•", "No direction"] };
const LEAN = { leans_up: "▲ Leans up", leans_down: "▼ Leans down", mixed: "Mixed", no_view: "No view" };
const ENDED = { stopped: "You stopped this session.", failed: "This session could not be finished.", interrupted: "The application was restarted during this session." };
const ORDER = ["jarvis", "ultron", "optimus", "bumblebee"];
const list = (items) => h("ul", { class: "plain" }, items.map((x) => h("li", null, x)));
const way = (name) => h("span", { class: `points ${name}`, title: WAY[name][1] }, h("span", { "aria-hidden": "true" }, WAY[name][0]), h("span", { class: "visually-hidden" }, WAY[name][1]));

/** How a person gives a member its key. The key is never typed into this page. */
function explainKey(seat, file) {
  const variable = `APEX_${seat.provider.toUpperCase()}_API_KEY`;
  return dialog(`Give ${seat.name} a key`, h("div", { class: "stack" },
    h("p", null, `${seat.name} is ${seat.product} by ${seat.maker}. A key for its interface is separate from a chat subscription, and ${seat.maker} bills every use to you.`),
    h("ol", { class: "steps" },
      h("li", null, h("strong", null, "Create a key"), h("p", { class: "small" }, "On ", h("a", { href: seat.key_page, target: "_blank", rel: "noopener noreferrer" }, new URL(seat.key_page).hostname), ". Set a spending limit there too.")),
      h("li", null, h("strong", null, "Put it in the settings file"), h("p", { class: "small" }, file ? ["Open ", h("code", null, file), " with Notepad"] : "Ask an administrator of this server to open its settings file", " and add the line ", h("code", null, `${variable}=your key`), ".")),
      h("li", null, h("strong", null, "Start the application again"), h("p", { class: "small" }, "Close its window and open the start file. The key stays on this computer and is sent only to its maker.")))), [["Close", null, "primary"]]);
}

function seatCard(seat, file) {
  const live = h("p", { class: "seat-state", role: "status" });
  const key = h("span", { class: "seat-key" });
  const connection = (name) => { const [state, lamp] = SEAT[name] || [words(name), ""]; put(key, h("i", { class: `lamp ${lamp}` }), state); };
  connection(seat.state);
  const node = h("article", { class: `identity ${seat.id}`, "aria-label": `${seat.name}, ${seat.role}` },
    h("header", null, sigil(seat.id), h("div", null, h("h3", null, seat.name), h("p", null, seat.role))),
    h("p", { class: "small" }, seat.does),
    h("dl", { class: "mini" }, h("dt", null, "Product"), h("dd", null, `${seat.product} by ${seat.maker}`), h("dt", null, "Model"), h("dd", null, h("code", null, seat.model))),
    h("div", { class: "seat-foot" }, key,
      seat.state === "not_configured" ? button("Add a key", () => explainKey(seat, file), "small quiet") : null), live);
  return { node, connection, show: (member) => {
    node.dataset.live = member ? member.state : "";
    live.textContent = !member ? "" : member.state === "answered" ? `Answered with ${member.claims.length} ${member.claims.length === 1 ? "claim" : "claims"}` : MEMBER[member.state] || "";
  } };
}

/** Who is asked and who has answered, around the one question. The links carry no words between the members. */
function chamber(info, session) {
  const upper = info.identities.map((i) => ({ id: i.id, name: i.name, note: i.state === "not_configured" ? "Empty seat" : i.product, live: i.state !== "not_configured" }));
  const lower = info.desks.map((d) => ({ id: d.id, name: d.title, note: "Local", live: true }));
  const state = (node) => session?.members.find((m) => m.member === node.id)?.state || (node.live ? "ready" : "no_key");
  const gathering = session?.state === "running" && !session.members.length;
  const spot = (row, i) => [row.length === 1 ? 400 : 100 + (600 * i) / (row.length - 1), row === upper ? 84 : 262];
  const link = (node, x, y) => s("path", { class: `link ${gathering && lower.includes(node) ? "asking" : state(node)} ${node.id}`, d: `M400 164C${(400 + x) / 2} ${y < 164 ? 158 : 178} ${x} ${y < 164 ? 152 : 190} ${x} ${y < 164 ? y + 34 : y - 34}` });
  const seat = (node, x, y) => {
    const mark = sigil(node.id);
    for (const [name, value] of Object.entries({ x: x - 23, y: y - 23, width: 46, height: 46 })) mark.setAttribute(name, value);
    return s("g", { class: `seat identity-mark ${node.id} ${gathering && lower.includes(node) ? "asking" : state(node)}` }, s("circle", { cx: x, cy: y, r: 33 }), mark,
      s("text", { x, y: y < 164 ? y - 60 : y + 51, class: "who" }, node.name), s("text", { x, y: y < 164 ? y - 44 : y + 67, class: "what" }, session ? MEMBER[state(node)] || (gathering ? "Calculating" : "Waiting") : node.note));
  };
  const rows = [upper, lower].flatMap((row) => row.map((node, i) => [node, ...spot(row, i)]));
  return h("div", { class: "chamber" }, s("svg", { viewBox: "0 0 800 340", role: "img", "aria-label": "Four AI members and four desks around one question" },
    rows.map(([node, x, y]) => link(node, x, y)), rows.map(([node, x, y]) => seat(node, x, y)),
    s("path", { class: "core", d: "M400 128l31 18v36l-31 18-31-18v-36z" }), s("text", { x: 400, y: 169, class: "mark" }, "?")),
  h("p", null, session ? session.steps.find((x) => x.state === "running")?.title || "Working" : "Everyone gets the same numbered evidence, and nobody hears the others. Then fixed rules check what each one said."));
}

/** The three ways that arguments can point, as one bar with its counts written out. */
function balanceView(balance) {
  const parts = [["down", "Down"], ["flat", "Sideways"], ["up", "Up"]].map(([id, title]) => ({ id, title, count: balance[id] }));
  const total = parts.reduce((sum, p) => sum + p.count, 0);
  if (!total) return h("p", null, balance.text);
  return h("div", { class: "balance" },
    h("div", { class: "balance-bar", "aria-hidden": "true" }, parts.filter((p) => p.count).map((p) => h("i", { class: p.id, style: { flexGrow: String(p.count) } }))),
    h("div", { class: "balance-key" }, parts.map((p) => h("div", { class: p.id }, h("b", null, num(p.count, 0)), h("span", null, way(p.id), ` ${p.title}`)))),
    h("p", { class: "small muted" }, balance.text));
}

function evidenceDialog(item) {
  return dialog(`${item.id} · ${item.title}`, h("div", { class: "stack" },
    h("p", null, item.says),
    facts([["Direction", WAY[item.direction][1]], ["Prices from", item.sources.join(", ") || "None"], ["Newest price", item.as_of ? when(item.as_of) : "–"], ["Kind of prices", item.real === false ? chip("Simulated, not real", "bad") : item.real ? "Real" : "None used"]]),
    Object.keys(item.values).length ? h("div", null, h("h3", null, "Figures"), figures(item.values)) : null), [["Close", null, "primary"]]);
}

function claimRow(claim, evidence) {
  const [state, look, meaning] = CHECK[claim.state] || CHECK.unchecked;
  return h("li", { class: `claim ${claim.state}` }, way(claim.direction),
    h("div", null, h("p", null, claim.text),
      h("div", { class: "claim-foot" }, h("span", { class: `chip ${look}`, title: meaning }, state),
        claim.evidence.map((id) => (evidence.has(id) ? h("button", { type: "button", class: "ref", title: evidence.get(id).title, on: { click: () => evidenceDialog(evidence.get(id)) } }, id) : null)),
        claim.sources.map((page) => h("a", { class: "ref", href: page.url, target: "_blank", rel: "noopener noreferrer", title: page.title }, new URL(page.url).hostname.replace(/^www\./, ""))),
        claim.state === "holds" ? null : h("span", { class: "small muted" }, claim.why))));
}

function claimsView(session, titles) {
  const evidence = new Map((session.evidence || []).map((e) => [e.id, e]));
  const spot = h("div", { class: "voices" });
  const all = session.claims || [];
  const trouble = all.filter((c) => c.state === "dropped" || c.state === "contested");
  // The desks say in words what the evidence list says in figures, so next to answers of AI members they start closed.
  const models = session.members.some((m) => ORDER.includes(m.member) && m.state === "answered");
  const wide = matchMedia("(min-width: 700px)").matches;
  const draw = (which) => {
    const shown = { all, holds: all.filter((c) => c.state === "holds" || c.state === "reported"), trouble }[which];
    const members = session.members.filter((m) => shown.some((c) => c.member === m.member) || (which === "all" && m.state !== "no_key"));
    put(spot, members.length ? members.map((m) => {
      const own = shown.filter((c) => c.member === m.member);
      const isModel = ORDER.includes(m.member);
      const kept = own.filter((c) => c.state !== "dropped").length;
      return h("details", { class: `voice identity ${m.member}`, open: wide && (isModel || !models) },
        h("summary", null, h("header", null, sigil(m.member), h("div", null, h("h3", null, titles.get(m.member)), h("p", null, isModel ? (m.model ? `${m.model} · ${num(m.latency_ms / 1000, 1)} s · ${money(m.cost_usd, "USD", 3)}` : m.detail) : m.detail)), chip(own.length === kept ? num(own.length, 0) : `${kept} of ${own.length}`))),
        h("div", { class: "voice-body" }, own.length ? h("ul", { class: "claims" }, own.map((c) => claimRow(c, evidence))) : h("p", { class: "small muted" }, m.state === "answered" ? "It made no claim." : m.detail),
          m.would_change ? h("p", { class: "small muted" }, h("strong", null, "Would change its mind: "), m.would_change) : null));
    }) : h("p", { class: "empty" }, "No claim is in this group."));
  };
  draw("all");
  return card("What each one said", { actions: tabs([["all", `All ${all.length}`], ["holds", "Passed"], ["trouble", `Did not pass ${trouble.length}`]], "all", draw) }, spot);
}

function sessionView(session, titles, ctx) {
  const { summary, balance } = session;
  const done = session.state === "done";
  return h("div", { class: "stack" },
    ENDED[session.state] ? notice(session.state === "failed" ? "bad" : "warn", ENDED[session.state], session.problem || null) : null,
    session.data_is_real === false ? notice("warn", "Simulated prices", "This session rests on made-up practice prices and says nothing about the market.") : null,
    session.details_removed_from_question ? notice("", "Private details were taken out", "Your question held an address, a number, or a key. It was removed before anyone was asked.") : null,
    done && summary ? h("section", { class: "card hud verdict" },
      h("header", null, h("h2", null, "The summary"), h("div", { class: "actions" }, chip(LEAN[summary.view.label] || "No view", "plain"), chip(`${words(summary.uncertainty)} uncertainty`, "warn"))),
      summary.text.split(/\n+/).map((line, i) => h("p", { class: i ? "wrap" : "lead wrap" }, line)),
      h("p", { class: "small muted" }, `${summary.because} ${summary.by === "rules" ? "Written by fixed rules on this computer." : `Written by ${titles.get(summary.member)} (${summary.by}). Every number in it was found in the evidence.`}`),
      summary.checks.length ? h("details", { class: "small" }, h("summary", null, "What was not used"), list(summary.checks)) : null) : null,
    done && balance ? h("div", { class: "grid" },
      card("Separate arguments", { wide: "w6" }, balanceView(balance)),
      card("How independent they are", { wide: "w6" }, list(session.overlap.notes),
        session.overlap.repeated.length ? h("p", { class: "note" }, `Counted once because they say the same: ${session.overlap.repeated.map((g) => g.join(" and ")).join("; ")}.`) : null)) : null,
    session.members.length ? claimsView(session, titles) : null,
    done ? h("div", { class: "grid" },
      card("Where they disagree", { wide: "w6" }, session.disagreements.length ? h("ul", { class: "plain" }, session.disagreements.map((d) => h("li", null, h("strong", null, `About ${d.about}: `), d.text))) : h("p", { class: "muted" }, "No two members read the same evidence in opposite ways.")),
      card("What is missing", { wide: "w6" }, session.missing.length ? list(session.missing) : h("p", { class: "muted" }, "Nobody asked for more."))) : null,
    done && session.proposal ? card("Proposed action", { kind: "risk", note: "It rests on this program's own calculations. No AI member can change it, and nothing is ever placed from here." }, proposalView(session.proposal, ctx)) : null,
    session.evidence?.length ? h("details", { class: "card" }, h("summary", null, `The evidence that everyone got (${session.evidence.length})`),
      table([
        { title: "Id", tight: true, cell: (e) => h("button", { type: "button", class: "ref", on: { click: () => evidenceDialog(e) } }, e.id) },
        { title: "Result", cell: (e) => [h("strong", null, e.title), h("span", { class: "sub" }, e.says)] },
        { title: "Direction", minor: true, cell: (e) => way(e.direction) },
        { title: "Prices from", minor: true, cell: (e) => e.sources.join(", ") || "–" },
      ], session.evidence, { caption: "Evidence" })) : null);
}

function stepsView(session) {
  return h("ol", { class: "steps live" }, session.steps.map((step) => h("li", { class: step.state },
    h("strong", null, step.title), h("p", { class: "small muted" }, step.detail || { waiting: "Waiting", running: "Working", skipped: "Not reached" }[step.state] || ""))));
}

export async function page(root, params, ctx) {
  const info = await api.get("/council");
  const options = await api.get("/auth/config");
  const seats = new Map(info.identities.map((i) => [i.id, seatCard(i, info.settings_file)]));
  const titles = new Map([...info.identities.map((i) => [i.id, i.name]), ...info.desks.map((d) => [d.id, d.title])]);
  const ready = info.identities.filter((i) => i.state !== "not_configured").length;
  const can = ctx.can("analyze");
  const place = h("div");
  const progress = h("div");
  const history = h("div");
  const usage = h("div");
  let running = null;
  let turn = 0;
  let timer = 0;
  let gone = false;

  const question = h("textarea", { rows: "2", minlength: "3", maxlength: "1000", required: true, placeholder: "What speaks for and against Reliance?", "aria-label": "Your question to the council" });
  const instrument = symbolBox({ value: "", placeholder: "Taken from the question, or choose one" });
  const frame = select(FRAMES, "D1");
  const [practiceNode, practice] = check("Use practice (simulated) prices", false);
  practiceNode.hidden = !options.simulation_enabled;
  const submit = h("button", { type: "submit", class: "primary" }, icon("council"), "Open a session");
  const stop = button("Stop", async () => { if (running) await api.post(`/council/sessions/${running}/cancel`); }, "danger");
  stop.hidden = true;

  const showSteps = (session) => put(progress, session ? stepsView(session) : h("ol", { class: "steps live" }, info.steps.map((step) => h("li", null, h("strong", null, step.title)))));

  function show(session) {
    const busy = session.state === "running";
    running = busy ? session.id : null;
    submit.disabled = busy;
    stop.hidden = !busy;
    for (const [id, seat] of seats) seat.show(session.members.find((m) => m.member === id));
    showSteps(session);
    put(place, h("div", { class: "session-head" }, h("h2", null, session.question), h("p", { class: "small muted" }, `${session.instrument} · ${session.instrument_name} · ${FRAMES.find(([id]) => id === session.timeframe)?.[1] || session.timeframe} · ${when(session.created_at)}${session.cost_usd ? ` · ${money(session.cost_usd, "USD", 3)} spent` : ""}`)),
      busy ? card(null, {}, chamber(info, session)) : sessionView(session, titles, ctx));
  }

  /** Look again and again until the session has ended or the person leaves the page. */
  async function follow(id) {
    const mine = (turn += 1);
    let seen = "";
    try {
      for (;;) {
        const session = await api.get(`/council/sessions/${encodeURIComponent(id)}`);
        if (gone || mine !== turn) return;
        // Drawing again only when something changed keeps an open list open.
        const mark = JSON.stringify([session.state, session.steps, session.members.map((m) => m.state)]);
        if (mark !== seen) show(session);
        seen = mark;
        if (session.state !== "running") break;
        await new Promise((again) => { timer = setTimeout(again, 700); });
      }
      const fresh = await api.get("/council");
      for (const seat of fresh.identities) seats.get(seat.id)?.connection(seat.state);
      await Promise.all([showHistory(), showUsage()]);
    } catch (error) {
      running = null;
      submit.disabled = false;
      stop.hidden = true;
      put(place, problem(error));
    }
  }

  async function start() {
    const text = question.value.trim();
    if (text.length < 3 || submit.disabled) return;
    submit.disabled = true;
    try {
      const session = await api.post("/council/sessions", { question: text, instrument: instrument.box.value.trim() || null, timeframe: frame.value, simulated: practice.checked });
      window.history.replaceState(null, "", `#/council/${session.id}`);
      show(session);
      await follow(session.id);
      place.scrollIntoView({ block: "start", behavior: "smooth" });
    } catch (error) {
      submit.disabled = false;
      toast(error.message, "bad");
    }
  }

  const showHistory = () => load(history, () => api.get("/council/sessions?limit=12"), (rows) => rows.length ? h("ul", { class: "list tall" }, rows.map((r) => h("li", null,
    h("a", { href: `#/council/${r.id}`, class: "past" }, r.question), h("div", { class: "small muted" }, `${ago(r.created_at)} · ${r.instrument}${r.state === "done" ? ` · ${LEAN[r.view] || "No view"}` : ` · ${words(r.state)}`}`)))) : h("p", { class: "empty" }, "No session yet."), { keep: true });

  const showUsage = () => load(usage, () => api.get("/ai/usage?days=30"), (data) => h("div", { class: "stack" },
    facts([["Last 30 days", money(data.cost_usd, "USD", 3)], ["Limit of one session", money(info.session_budget_usd, "USD")]]),
    data.by_provider.length ? table([
      { title: "Member", cell: (p) => info.identities.find((i) => i.provider === p.id)?.name || words(p.id) },
      { title: "Calls", right: true, cell: (p) => num(p.calls, 0) },
      { title: "Failed", right: true, cell: (p) => num(p.failed, 0) },
      { title: "Usual time", right: true, cell: (p) => (p.typical_ms ? `${num(p.typical_ms / 1000, 1)} s` : "–") },
      { title: "Cost", right: true, cell: (p) => money(p.cost_usd, "USD", 3) },
    ], data.by_provider, { caption: "Use of AI models" }) : h("p", { class: "small muted" }, "No AI model has been called. The desks work without one and cost nothing.")), { keep: true });

  const form = h("form", { class: "stack", on: { submit: (event) => { event.preventDefault(); start(); } } }, question,
    h("div", { class: "fields" }, field("Instrument", instrument), field("Bar size", frame)), practiceNode,
    h("div", { class: "row" }, submit, stop, EXAMPLES.map((text) => button(text, () => { question.value = text; question.focus(); }, "small quiet"))));

  put(root,
    pageHead("AI council", "One question to several analysts who cannot hear each other. Fixed rules check every claim against the evidence, count repeats once, and show where they disagree. The council never places an order."),
    h("div", { class: "seats" }, ORDER.filter((id) => seats.has(id)).map((id) => seats.get(id).node)),
    ready ? null : h("div", { class: "seats-note" }, icon("council"), h("p", null, h("strong", null, "The council works without a key. "), "Until you add one, only the four desks of this program answer, and an empty seat stays empty. No other model plays it.")),
    h("div", { class: "grid" },
      h("div", { class: "w8 stack" }, card("Convene the council", { wide: "hud" }, can ? form : notice("", "Your role can read sessions but not open one", "Ask an administrator for the trader role.")), place, card("Earlier sessions", {}, history)),
      h("div", { class: "w4 stack" }, card("Eight steps", {}, progress),
        card("The desks", { note: "They are ordinary programs, so they are always here and cost nothing." }, h("ul", { class: "desks" }, info.desks.map((d) => h("li", null, sigil(d.id), h("div", null, h("strong", null, d.title), h("span", { class: "sub" }, d.does)))))),
        card("Use and cost", {}, usage))));
  showSteps(null);
  put(place, card(null, {}, chamber(info, null)));
  await Promise.all([showHistory(), showUsage()]);
  if (params[0]) follow(params[0]);
  return () => { gone = true; clearTimeout(timer); };
}
