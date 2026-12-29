// Ask the supervisor. It suggests at most a paper order, and only the person can place it.
import { api } from "../api.js";
import { lean, sourcesTable, statusChip } from "../agentview.js";
import { mountOrb } from "../orb.js";
import { symbolBox } from "../symbolbox.js";
import { amount, button, card, check, chip, evidence, facts, field, h, input, load, money, notice, num, pageHead, pct, price, problem, put, select, table, when, words } from "../ui.js";
import { ticket } from "../ticket.js";

const FRAMES = [["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"], ["M5", "5 minutes"]];
const EXAMPLES = ["Should I buy Reliance?", "How far could Nifty move in a month?", "How risky is my portfolio?", "Review my recent trades", "Is the system healthy?"];
const LEAN = { leans_up: "▲ Leans up", leans_down: "▼ Leans down", mixed: "Mixed", no_view: "No view" };
const list = (items) => h("ul", { class: "plain" }, items.map((x) => h("li", null, x)));

/** Lines of an answer as paragraphs, with lines that start with a dash collected into lists. */
function prose(text) {
  const blocks = [];
  for (const line of String(text || "").split(/\n+/)) {
    if (line.startsWith("- ")) {
      if (!Array.isArray(blocks.at(-1))) blocks.push([]);
      blocks.at(-1).push(line.slice(2));
    } else blocks.push(line);
  }
  return blocks.map((b) => (Array.isArray(b) ? list(b) : h("p", { class: "wrap" }, b)));
}

function proposalView(proposal, ctx) {
  if (!proposal) return null;
  if (proposal.action === "consider_closing") return notice("", "You hold this instrument", [proposal.reason, " ", h("a", { href: "#/trade" }, "Open the trading page"), "."]);
  if (proposal.action !== "consider_paper_order") return notice("", "No order suggested", proposal.reason);
  const { order } = proposal;
  const form = h("div");
  return h("div", { class: "stack" },
    h("h3", null, "A paper order to consider"),
    facts([
      ["Order", `${order.side === "BUY" ? "Buy" : "Sell"} ${amount(order.quantity_lots)} ${order.instrument} at the market price`],
      ["Estimated price", price(proposal.estimated_fill_price)],
      ["Stop loss", price(order.stop_loss)],
      ["Take profit", price(order.take_profit)],
      ["Charges", proposal.charges === null || proposal.charges === undefined ? "–" : money(proposal.charges, ctx.currency)],
    ]),
    proposal.proven === false ? notice("warn", "No proof behind it", "None of the tests found a signal that predicts this market better than chance. Use the order to practise, not because it is likely to win.") : null,
    proposal.risk_allows ? notice("good", "The risk check allows it", proposal.note) : notice("warn", "The risk check refuses it", [list(proposal.risk_reasons || []), proposal.note]),
    ctx.can("demo") ? h("div", null, button("Open in an order form", () => {
      const made = ticket(ctx, { symbol: order.instrument, side: order.side, onPlaced: () => ctx.refreshCounts() });
      made.fill?.({ quantity: order.quantity_lots, stop: order.stop_loss, target: order.take_profit });
      put(form, made);
    })) : null,
    form);
}

function answerView(answer, ctx) {
  if (answer.status === "needs_instrument") return h("p", null, answer.answer);
  const { view, data } = answer;
  const agents = answer.agents || [];
  return h("div", { class: "stack" },
    h("div", { class: "row" }, h("strong", null, answer.task_title), answer.instrument ? chip(answer.instrument, "plain") : null, view && view.label !== "no_view" ? chip(LEAN[view.label], "plain") : null, evidence(answer.answer_by === "rules" ? "calculated" : "model")),
    data?.real === false ? notice("warn", "Simulated prices", "This answer rests on made-up practice prices and says nothing about the market.") : null,
    data?.real === null ? h("p", { class: "small muted" }, "No price was used for this answer.") : null,
    prose(answer.answer),
    answer.stand_in_instrument ? h("p", { class: "small muted" }, `Checks that need prices used ${answer.stand_in_instrument}.`) : null,
    view && view.views ? h("p", { class: "small muted" }, `Score ${num(view.score, 2)} on a scale of -1 to 1, strength ${pct(view.confidence * 100, 0)}, ${view.agreement === null ? "" : `agreement ${pct(view.agreement * 100, 0)}, `}from ${view.views} opinions.`) : null,
    answer.against?.length ? h("div", null, h("strong", null, "Reasons against"), list(answer.against)) : null,
    answer.contradictions?.length ? notice("warn", "The agents disagree", list(answer.contradictions)) : null,
    answer.answer_checks?.length ? notice("warn", "The written answer was rejected", [list(answer.answer_checks), "The fixed rules wrote this answer instead."]) : null,
    proposalView(answer.proposal, ctx),
    answer.missing?.length ? h("details", { class: "small" }, h("summary", null, `What could not be checked (${answer.missing.length})`), list(answer.missing.map((m) => `${m.agent}: ${m.why}`))) : null,
    agents.length ? h("details", { class: "small" }, h("summary", null, `Agents used (${agents.length})`),
      table([
        { title: "Agent", cell: (a) => a.title },
        { title: "Result", cell: (a) => [statusChip(a.status), h("span", { class: "sub" }, a.summary)] },
        { title: "Lean", cell: (a) => lean(a.stance, a.confidence) || "–" },
      ], agents, { caption: "Agents used" })) : null,
    data?.sources?.length ? h("details", { class: "small" }, h("summary", null, "Prices used"), sourcesTable(data.sources)) : null,
    h("p", { class: "small muted" }, `Written by ${answer.answer_by === "rules" ? "fixed rules from the agent results" : answer.answer_by}. ${answer.disclaimer || ""}`));
}

export async function page(root, params, ctx) {
  const talk = h("div", { class: "talk", "aria-live": "polite" });
  const history = h("div");
  const model = h("div");
  const options = await api.get("/auth/config");
  const can = ctx.can("analyze");

  const question = h("textarea", { required: true, minlength: "3", maxlength: "2000", rows: "3", placeholder: "For example: Should I buy Reliance?", "aria-label": "Your question" });
  const instrumentBox = symbolBox({ value: params[0] || "", placeholder: "Optional, e.g. RELIANCE.NS" });
  const instrument = instrumentBox.box;
  const canvas = h("canvas", { class: "orb", "aria-hidden": "true" });
  const state = h("p", { class: "small muted", role: "status" }, "Ready");
  let orb = null;
  const mood = (name, text) => { orb?.state(name); state.textContent = text; };
  const frame = select(FRAMES, "D1");
  const [practiceNode, practice] = check("Use practice (simulated) prices", false);
  practiceNode.hidden = !options.simulation_enabled;
  const submit = h("button", { type: "submit", class: "primary" }, "Ask");

  const say = (who, ...content) => {
    const node = h("div", { class: `said ${who}` }, content);
    talk.append(node);
    node.scrollIntoView({ block: "nearest", behavior: "smooth" });
    return node;
  };

  async function ask() {
    const text = question.value.trim();
    if (text.length < 3 || submit.disabled) return;
    submit.disabled = true;
    say("you", h("p", { class: "wrap" }, text));
    const reply = say("jarvis", h("div", { class: "loading" }), h("p", { class: "small muted" }, "Choosing agents and checking. This can take up to a minute."));
    mood("thinking", "Choosing agents and checking");
    try {
      const answer = await api.post("/assistant/ask", { question: text, instrument: instrument.value.trim() || null, timeframe: frame.value, simulated: practice.checked });
      put(reply, answerView(answer, ctx));
      question.value = "";
      mood("idle", "Ready");
      await showHistory();
    } catch (error) {
      put(reply, problem(error));
      mood("alert", "The last question failed");
    } finally {
      submit.disabled = false;
    }
  }

  const showHistory = () => load(history, () => api.get("/assistant/answers?limit=25"), (rows) => rows.length ? h("ul", { class: "list tall" }, rows.map((r) => h("li", null,
    button(r.question, async () => {
      const kept = await api.get(`/assistant/answers/${r.session_id}`);
      say("you", h("p", { class: "wrap" }, kept.question));
      say("jarvis", answerView(kept, ctx));
    }, "quiet"), h("div", { class: "small muted" }, `${when(r.created_at)}${r.instrument ? ` · ${r.instrument}` : ""}`)))) : h("p", { class: "empty" }, "No questions yet."), { keep: true });

  const showModel = () => load(model, () => api.get("/ai/status"), (status) => h("div", { class: "stack" },
    h("p", null, status.mode === "model" ? "A language model plans and writes answers. Its text is checked against the agent results before it is shown." : "No language model is set up, so fixed rules plan and write every answer. The agents and figures are the same."),
    facts([["Spent today", money(status.spent_today_usd, "USD", 4)], ["Daily limit", money(status.budget_usd, "USD")]]),
    table([
      { title: "Provider", cell: (p) => p.title },
      { title: "State", cell: (p) => chip(words(p.status), p.status === "connected" ? "good" : p.status === "failing" || p.status === "paused" ? "bad" : "plain") },
      { title: "Model", cell: (p) => p.model },
    ], status.providers, { caption: "Language model providers" })));

  const form = h("form", { class: "stack", on: { submit: (e) => { e.preventDefault(); ask(); } } },
    question,
    h("div", { class: "fields" }, field("Instrument", instrumentBox), field("Bar size", frame)),
    practiceNode,
    h("div", { class: "row" }, submit, EXAMPLES.map((text) => button(text, () => { question.value = text; return ask(); }, "small quiet"))));
  question.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); ask(); } });

  put(root,
    pageHead("Ask JARVIS", "Ask about an instrument, your paper account, or the system. JARVIS picks specialist agents, weighs what they find, and says where they disagree. It never places an order."),
    h("div", { class: "grid" },
      h("div", { class: "w8 stack" }, card("Ask", { wide: "hud" }, can ? form : notice("", "Your role can read answers but not ask", "Ask an administrator for the trader role."), talk)),
      h("div", { class: "w4 stack" }, card(null, {}, h("div", { class: "orb-panel" }, canvas, h("div", { class: "orb-name" }, "JARVIS"), state)), card("Earlier questions", { kind: "account" }, history), card("Language model", {}, model))));
  orb = mountOrb(canvas, { points: 460 });
  await Promise.all([showHistory(), showModel()]);
  // A question typed on another page, such as in the search or on mission control.
  const waiting = sessionStorage.getItem("question");
  if (waiting && can) { sessionStorage.removeItem("question"); question.value = waiting; ask(); }
  return () => orb.stop();
}
