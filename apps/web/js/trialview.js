// The way of a saved strategy from a draft to "ready", and the paper trial that decides it.
import { api } from "./api.js";
import { lineChart } from "./charts.js";
import { button, card, chip, confirm, dataClass, day, h, notice, num, pct, price, signed, sourceName, stat, state, stats, table, toast, when, words } from "./ui.js";

const WAY = [["draft", "Saved"], ["tested", "Tested"], ["paper", "Paper trial"], ["ready", "Ready"]];
const STATUS = { running: ["", "Running"], passed: ["good", "Passed"], failed: ["bad", "Failed"], withdrawn: ["bad", "Withdrawn"], stopped: ["plain", "Stopped"] };
const NAMES = {
  enough_days: "Enough days", enough_trades: "Enough trades", made_money: "Made money after charges",
  fall_within_limit: "Losses stayed within the limit", fits_the_back_test: "Fits the back-test", record_unchanged: "Record unchanged",
};

/** Four steps, the present one marked. A retired strategy has left the way. */
export function way(stage) {
  if (stage === "retired") return chip("Retired");
  const at = WAY.findIndex(([id]) => id === stage);
  return h("ol", { class: "way", "aria-label": `Stage: ${WAY[at]?.[1] || stage}` }, WAY.map(([id, name], i) =>
    h("li", { class: i < at ? "done" : i === at ? "now" : null, "aria-current": i === at ? "step" : null }, name)));
}

const progress = (label, have, need, unit) => h("div", null,
  h("div", { class: "row spread small" }, h("span", null, label), h("b", { class: "num" }, `${num(Math.min(have, need), 0)} of ${num(need, 0)} ${unit}`)),
  h("div", { class: "meter", role: "progressbar", "aria-label": label, "aria-valuemin": "0", "aria-valuemax": String(need), "aria-valuenow": String(Math.min(have, need)) }, h("i", { style: { width: `${Math.min(100, (have / need) * 100)}%` } })));

export const statusChip = (trial) => chip(STATUS[trial.status][1], STATUS[trial.status][0]);

export function trialTable(trials, open) {
  return table([
    { title: "Strategy", cell: (t) => [t.strategy, h("span", { class: "sub" }, `Version ${t.version} on ${t.instrument}, ${t.timeframe}`)] },
    { title: "Trial", cell: statusChip },
    { title: "Days", right: true, cell: (t) => `${num(t.days, 0)} of ${t.days_needed}` },
    { title: "Trades", right: true, cell: (t) => `${num(t.trades, 0)} of ${t.trades_needed}` },
    { title: "Result", right: true, cell: (t) => (t.metrics ? signed(t.metrics.return_pct, (v) => pct(v)) : "–") },
    { title: "", cell: (t) => button("Open", () => open(t.id), "small") },
  ], trials, { caption: "Paper trials", cards: true });
}

/** One trial with everything that is known about it. ``again`` draws it anew, ``changed`` renews the lists around it. */
export function trialCard(trial, { again, changed }) {
  const running = trial.status === "running" || trial.status === "passed";
  const time = (t) => (trial.timeframe === "D1" || trial.timeframe === "W1" ? day(t) : when(t));
  const look = async () => { const fresh = await api.post(`/strategies/trials/${encodeURIComponent(trial.id)}/follow`); again(fresh); await changed(); };
  const stop = async () => {
    if (!(await confirm("Stop this trial?", "It cannot go on later. A new trial starts again at zero days and zero trades.", "Stop the trial", "danger"))) return;
    const ended = await api.post(`/strategies/trials/${encodeURIComponent(trial.id)}/stop`);
    toast("The trial has ended.");
    again(ended);
    await changed();
  };
  const [kind] = STATUS[trial.status];
  const known = trial.decision?.requirements || trial.requirements;
  const rules = known.length ? known : Object.keys(NAMES).map((name) => ({ name, passed: null }));
  const text = {
    running: "It is followed every hour on prices that did not exist when it began. Its settings cannot change, and the result is decided once, when there are enough days and enough trades.",
    passed: `${trial.note} A real-money order for ${trial.instrument} may now name this strategy. That is not a promise of profit.`,
  }[trial.status] || trial.note;
  return card(`Paper trial: ${trial.strategy} on ${trial.instrument}`, { kind: "calculated", actions: running ? [button("Look now", look, "small"), button("Stop", stop, "small")] : null }, h("div", { class: "stack" },
    way(trial.stage),
    notice(kind === "plain" ? "" : kind, STATUS[trial.status][1], text),
    h("div", { class: "grid" },
      h("div", { class: "w6 stack" }, progress("Time", trial.days, trial.days_needed, "days"), progress("Finished trades", trial.trades, trial.trades_needed, "trades")),
      h("div", { class: "w6" }, h("ul", { class: "list small" }, rules.map((r) => h("li", null, chip(r.passed === null ? "Open" : r.passed ? "Met" : "Missed", r.passed === null ? "plain" : r.passed ? "good" : "bad"), ` ${NAMES[r.name] || words(r.name)}${r.detail ? `. ${r.detail}` : ""}`))))),
    trial.metrics ? stats(
      stat("Result so far", signed(trial.metrics.return_pct, (v) => pct(v)), "After charges, paper money"),
      stat("Back-test on unseen data", signed(trial.expected.return_pct, (v) => pct(v)), "For comparison"),
      stat("Deepest fall", pct(trial.metrics.max_drawdown_pct), `The limit is ${pct(trial.fall_limit_pct, 1)}`),
      stat("Open position", trial.open ? words(trial.open.side) : "None", trial.open ? `since ${time(trial.open.entry_time)}` : null)) : h("p", { class: "muted" }, "No bar has closed since it began."),
    trial.curve?.length > 1 ? lineChart({ label: "Account value during the trial", times: trial.curve.map((p) => p.time), timeFormat: time, lines: [{ name: "Paper account", color: "series-1", values: trial.curve.map((p) => p.equity) }], format: (v) => num(v, 0), height: 200 }) : null,
    trial.finished_trades?.length ? h("details", null, h("summary", null, `Finished trades (${trial.trades})`), table([
      { title: "In", cell: (t) => time(t.entry_time) }, { title: "Out", cell: (t) => time(t.exit_time) }, { title: "Side", cell: (t) => words(t.side) },
      { title: "Prices", right: true, cell: (t) => `${price(t.entry_price)} → ${price(t.exit_price)}` }, { title: "Result", right: true, cell: (t) => signed(t.net_profit, (v) => num(v, 0)) }, { title: "Why it ended", cell: (t) => words(t.reason) },
    ], trial.finished_trades.slice().reverse())) : null,
    trial.data ? h("div", { class: "small muted row" }, trial.data.state ? state(trial.data.state) : dataClass(trial.data.data_class), `Prices from ${sourceName(trial.data.source)} until ${time(trial.data.last_bar)}. Last look ${when(trial.checked_at)}.`) : null));
}
