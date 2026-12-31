import { api } from "../api.js";
import { bars, lineChart, matrix } from "../charts.js";
import { trialCard, trialTable, way } from "../trialview.js";
import { button, card, check, chip, confirm, dataClass, day, dialog, facts, field, h, input, load, notice, num, pageHead, pct, price, problem, put, select, signed, sourceName, stat, state, stats, table, tabs, toast, when, words } from "../ui.js";

const FRAMES = [["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"], ["M5", "5 minutes"]];
const VERDICT = { some: "good", weak: "warn", none: "bad" };
const PARTS = { training: ["Search for settings", "series-1"], validation: ["Confirming them", "series-3"], earlier: ["Older data", "series-1"], unseen: ["Unseen data", "series-2"] };

export async function page(root, _params, ctx) {
  if (!ctx.can("analyze")) return void put(root, pageHead("Strategy lab"), notice("", "Your role can read but not run analyses", "Ask an administrator for the trader role."));
  const output = h("div", { "aria-live": "polite" });
  const setup = h("div");
  const saved = h("div");
  const templates = await api.get("/strategies");
  const byId = new Map(templates.map((t) => [t.strategy_id, t]));
  put(root,
    pageHead("Strategy lab", "Test rules on past prices with charges, spreads, and market impact included. Each result is checked for luck, over-tuning, and use of future data. A good past result is not a promise."),
    h("div", { class: "stack" },
      card("New test", { actions: tabs([["test", "Back-test"], ["compare", "Compare all"], ["portfolio", "Portfolio"], ["pair", "Pair"], ["range", "Price range"]], "test", (id) => build(id)) }, setup),
      output,
      card("Saved strategies and earlier tests", { kind: "calculated" }, saved)));

  const run = async (work, draw) => {
    put(output, card(null, {}, h("div", { class: "loading" }), h("p", { class: "muted", style: { textAlign: "center" } }, "Testing. This can take up to a minute.")));
    try { put(output, draw(await work())); output.scrollIntoView({ block: "start", behavior: "smooth" }); } catch (error) { put(output, problem(error)); }
    await records();
  };
  const symbolBox = (value = "") => input({ type: "text", value, required: true, maxlength: "40", placeholder: "RELIANCE.NS", autocomplete: "off" });
  const first = ctx.lastSymbol || "RELIANCE.NS";
  const form = (fields, submit, extra) => h("form", { class: "stack", on: { submit: (e) => { e.preventDefault(); submit(); } } }, h("div", { class: "fields" }, fields), extra, h("div", null, h("button", { type: "submit", class: "primary" }, "Run")));

  function build(kind) {
    const frame = select(FRAMES, "D1");
    const amount = input({ type: "number", min: "200", max: "5000", value: "1500" });
    const capital = input({ type: "number", min: "1000", step: "any", value: "1000000" });
    const riskBox = input({ type: "number", min: "0.1", max: "5", step: "any", value: "1" });
    const terms = () => ({ initial_capital: Number(capital.value), risk_per_trade: Number(riskBox.value) / 100 });
    const moneyFields = [field("Starting money", capital), field("Risk per trade (%)", riskBox)];
    if (kind === "test") {
      const symbol = symbolBox(first);
      const strategy = select(templates.map((t) => [t.strategy_id, t.name]), "ema_crossover");
      const holding = input({ type: "number", min: "0", max: "100", step: "any", placeholder: "Usual rate" });
      const [tuneNode, tune] = check("Search for the best settings on the older data", true);
      const [regimeNode, regime] = check("Trade only in market states the strategy is made for", false);
      const settings = h("div");
      const about = h("div", { class: "small muted" });
      let boxes = [];
      const describe = () => {
        const t = byId.get(strategy.value);
        boxes = [...t.parameters.map((p) => [p.name, field(words(p.name), input({ type: "number", min: String(p.low), max: String(p.high), step: p.whole_number ? "1" : "any", placeholder: String(p.default) }), p.description)]),
          ...t.text_settings.map((name) => [name, field(words(name), input({ type: "text", maxlength: "400", placeholder: name === "entry_rule" ? "close > sma(close, 50) and rsi(close, 14) < 60" : "close < sma(close, 50)" }))])];
        const typed = boxes.length ? h("details", { open: t.text_settings.length ? "" : undefined }, h("summary", null, "Settings (empty means default)"), h("div", { class: "fields" }, boxes.map(([, node]) => node))) : null;
        put(settings, typed);
        put(about, h("p", null, t.description), h("p", null, `Idea: ${t.hypothesis}`), t.limitations.length ? h("details", null, h("summary", null, "Known weaknesses"), h("ul", { class: "plain" }, t.limitations.map((x) => h("li", null, x)))) : null,
          t.text_settings.length ? button("What a rule can contain", async () => { const words_ = await api.get("/strategies/rule-language"); await dialog("Rule language", table([{ title: "Name", cell: (r) => h("code", null, r.name + (r.arguments.length ? `(${r.arguments.join(", ")})` : "")) }, { title: "Meaning", cell: (r) => r.description }], words_), [["Close", null]]); }, "small") : null);
      };
      strategy.addEventListener("change", describe);
      describe();
      const collect = () => {
        const params = {};
        for (const [name, node] of boxes) { const box = node.querySelector("input"); if (box.value !== "") params[name] = box.type === "number" ? Number(box.value) : box.value; }
        return { instrument: symbol.value.trim(), timeframe: frame.value, strategy: strategy.value, params: Object.keys(params).length ? params : null, bars: Number(amount.value), tune: tune.checked && !Object.keys(params).length,
          assumptions: { ...terms(), regime_filter: regime.checked, holding_rate: holding.value === "" ? null : Number(holding.value) / 100 } };
      };
      put(setup, form([field("Instrument", symbol), field("Strategy", strategy), field("Bar size", frame), field("Bars of history", amount), ...moneyFields, field("Overnight cost (% a year)", holding, "For borrowed money, short positions, and currency pairs")],
        () => { ctx.lastSymbol = symbol.value.trim(); run(() => api.post("/research/backtest", collect()), (r) => result(r)); }, h("div", { class: "stack" }, about, settings, h("div", { class: "row" }, tuneNode, regimeNode))));
    } else if (kind === "compare") {
      const symbol = symbolBox(first);
      put(setup, form([field("Instrument", symbol), field("Bar size", frame), field("Bars of history", amount), ...moneyFields], () => run(() => api.post("/strategies/compare", { instrument: symbol.value.trim(), timeframe: frame.value, bars: Number(amount.value), assumptions: terms() }), comparison)));
    } else if (kind === "portfolio") {
      const symbols = input({ type: "text", value: "RELIANCE.NS, TCS.NS, HDFCBANK.NS, INFY.NS", required: true });
      const method = select([["risk_parity", "Equal risk"], ["equal", "Equal money"], ["inverse_volatility", "Less in volatile ones"], ["minimum_variance", "Lowest swings"]], "risk_parity");
      put(setup, form([field("Instruments, with commas", symbols), field("Weights", method), field("Bar size", frame), field("Bars of history", amount)], () => run(() => api.post("/research/portfolio-backtest", { instruments: symbols.value.split(",").map((x) => x.trim()).filter(Boolean), timeframe: frame.value, method: method.value, bars: Number(amount.value) }), portfolio)));
    } else if (kind === "pair") {
      const one = symbolBox("HDFCBANK.NS");
      const two = symbolBox("ICICIBANK.NS");
      put(setup, form([field("First", one), field("Second", two), field("Bar size", frame), field("Bars of history", amount)], () => run(() => api.post("/research/pair-backtest", { first: one.value.trim(), second: two.value.trim(), timeframe: frame.value, bars: Number(amount.value) }), pair)));
    } else {
      const symbol = symbolBox(first);
      const horizon = input({ type: "number", min: "1", max: "260", value: "21" });
      put(setup, form([field("Instrument", symbol), field("Bar size", frame), field("Bars ahead", horizon)], () => run(() => api.post("/research/price-range", { instrument: symbol.value.trim(), timeframe: frame.value, horizon: Number(horizon.value) }), range)));
    }
  }

  const metricRows = [["Return after charges", "return_pct", (v) => pct(v)], ["Per year", "annual_return_pct", (v) => pct(v)], ["Return for the risk (Sharpe)", "sharpe_ratio", (v) => num(v)], ["Deepest fall", "max_drawdown_pct", (v) => pct(v)], ["Trades", "total_trades", (v) => num(v, 0)], ["Winning trades", "win_rate", (v) => (v === null ? "–" : pct(v * 100, 0))], ["Gains ÷ losses", "profit_factor", (v) => num(v)], ["Bad bar (1 in 20)", "value_at_risk_95_pct", (v) => pct(v)], ["Average of those", "expected_shortfall_95_pct", (v) => pct(v)], ["Worst 20 bars", "worst_20_bars_pct", (v) => pct(v)], ["Longest time below a peak", "longest_drawdown_bars", (v) => `${num(v, 0)} bars`], ["Overnight costs", "holding_costs", (v) => num(v, 0)]];
  const compareMetrics = (columns) => table([{ title: "", cell: (r) => r[0] }, ...columns.map(([title, m]) => ({ title, right: true, cell: (r) => (m && m[r[1]] !== undefined && m[r[1]] !== null ? r[2](m[r[1]]) : "–") }))], metricRows, { caption: "Results" });
  const real = (r) => (r.is_real_data === false ? notice("bad", "Simulated prices", "This test used made-up prices, so it says nothing about a real market.") : null);

  function result(r) {
    // A test from an earlier version has only two parts.
    const parts = r.parts || [{ part: "earlier", from: r.equity_curve[0].time, to: r.split_at }, { part: "unseen", from: r.split_at, to: r.equity_curve.at(-1).time }];
    const line = ({ part, from, to }, i) => {
      const [start, end] = [new Date(from).getTime(), new Date(i + 1 < parts.length ? parts[i + 1].from : to).getTime()];
      return { name: PARTS[part][0], color: PARTS[part][1], values: r.equity_curve.map((p) => { const t = new Date(p.time).getTime(); return t >= start && t <= end ? p.equity : null; }) };
    };
    const time = (t) => (r.timeframe === "D1" || r.timeframe === "W1" ? day(t) : when(t));
    const template = byId.get(r.strategy);
    return card(`${template?.name || r.strategy} on ${r.instrument}`, { kind: "calculated", actions: [button("Save this strategy", () => save(r), "small"), button("Repeat to confirm", () => again(r.run_id), "small")] },
      h("div", { class: "stack" }, real(r),
        notice(VERDICT[r.verdict.evidence] || "", `Evidence: ${r.verdict.evidence}`, r.verdict.summary),
        stats(stat("Unseen data: return", signed(r.out_of_sample.return_pct, (v) => pct(v)), "After charges"), stat("Holding instead", signed(r.benchmark.return_pct, (v) => pct(v)), "Same period"), stat("Unseen data: Sharpe", num(r.out_of_sample.sharpe_ratio), `Uncertainty ± ${num(r.out_of_sample.sharpe_standard_error)}`), stat("Deepest fall", pct(r.out_of_sample.max_drawdown_pct)), stat("Trades on unseen data", num(r.out_of_sample.total_trades, 0), r.out_of_sample.enough_trades ? null : "Too few to be sure")),
        lineChart({ label: "Account value during the test", times: r.equity_curve.map((p) => p.time), timeFormat: time, lines: parts.map(line), format: (v) => num(v, 0), height: 240 }),
        h("div", { class: "grid" },
          h("div", { class: "w6" }, h("h3", null, "Numbers"), compareMetrics([...(r.validation ? [["Search", r.training], ["Confirming", r.validation]] : [["Older data", r.in_sample]]), ["Unseen", r.out_of_sample], ["Walk-forward", r.walk_forward?.metrics], ["Holding", r.benchmark]])),
          h("div", { class: "w6" }, h("h3", null, "Checks"), h("ul", { class: "list small" }, r.checks.map((c) => h("li", null, chip(c.passed === null ? "Not tested" : c.passed ? "Passed" : "Failed", c.passed === null ? "plain" : c.passed ? "good" : "bad"), ` ${words(c.check)}: ${c.detail}`))))),
        settingsMap(r.settings_map),
        r.finalists?.length > 1 ? h("details", null, h("summary", null, "The best settings of the search"), h("p", { class: "small muted" }, "Each of them was tried on the next part of the data. The one whose weaker result is the best was chosen."), table([{ title: "Settings", cell: (x) => Object.entries(x.settings).map(([k, v]) => `${words(k)} ${v}`).join(", ") }, { title: "Search: Sharpe", right: true, cell: (x) => num(x.training_sharpe) }, { title: "Confirming: Sharpe", right: true, cell: (x) => num(x.validation_sharpe) }, { title: "Trades", right: true, cell: (x) => num(x.validation_trades, 0) }], r.finalists)) : null,
        h("details", null, h("summary", null, "Settings used"), facts(Object.entries(r.settings).map(([k, v]) => [words(k), String(v)]))),
        r.costs?.runs ? h("details", null, h("summary", null, "If charges were higher"), table([{ title: "Charges", cell: (x) => `${num(x.cost_multiple, 1)}×` }, { title: "Return", right: true, cell: (x) => pct(x.return_pct) }, { title: "Sharpe", right: true, cell: (x) => num(x.sharpe_ratio) }], r.costs.runs)) : null,
        r.walk_forward?.folds ? h("details", null, h("summary", null, "Walk-forward periods"), table([{ title: "Tested", cell: (x) => `${day(x.test_start)} to ${day(x.test_end)}` }, { title: "Return", right: true, cell: (x) => signed(x.test_return_pct, (v) => pct(v)) }, { title: "Sharpe", right: true, cell: (x) => num(x.test_sharpe) }, { title: "Trades", right: true, cell: (x) => num(x.test_trades, 0) }], r.walk_forward.folds)) : null,
        h("details", null, h("summary", null, "By market state"), table([{ title: "State", cell: (x) => words(x[0]) }, { title: "Trades", right: true, cell: (x) => num(x[1].trades, 0) }, { title: "Result", right: true, cell: (x) => signed(x[1].net_profit, (v) => num(v, 0)) }], Object.entries(r.regimes || {}))),
        h("details", null, h("summary", null, `Trades (${r.trades.length})`), table([{ title: "In", cell: (t) => time(t.entry_time) }, { title: "Out", cell: (t) => time(t.exit_time) }, { title: "Side", cell: (t) => words(t.side) }, { title: "Prices", right: true, cell: (t) => `${price(t.entry_price)} → ${price(t.exit_price)}` }, { title: "Result", right: true, cell: (t) => signed(t.net_profit, (v) => num(v, 0)) }, { title: "Why it ended", cell: (t) => words(t.reason) }], r.trades.slice(-200).reverse())),
        h("details", null, h("summary", null, "How this was tested"), h("dl", { class: "facts small" }, Object.entries(r.disclosure).filter(([, v]) => typeof v === "string" || Array.isArray(v)).flatMap(([k, v]) => [h("dt", null, words(k)), h("dd", null, Array.isArray(v) ? v.join(" ") : v)]))),
        h("div", { class: "small muted row" }, r.disclosure.data.state ? state(r.disclosure.data.state) : dataClass(r.disclosure.data.data_class), `${r.disclosure.data.bars} bars from ${sourceName(r.disclosure.data.source)}, ${day(r.disclosure.data.first_bar)} to ${day(r.disclosure.data.last_bar)}. Test ${r.run_id}.`)));
  }

  function settingsMap(map) {
    if (!map?.sharpe) return null;
    const [across, down] = [words(map.across), words(map.down)];
    return h("details", { open: "" }, h("summary", null, "Map of settings"),
      h("div", { class: "stack" }, h("p", { class: "small muted" }, `Return for the risk (Sharpe) on the older data for ${across.toLowerCase()} and ${down.toLowerCase()} together. A broad green area is a good sign. One green spot among red ones is luck. The framed one is in use.`),
        matrix({ label: "Return for the risk with other settings", across, down, columns: map.columns, rows: map.rows, values: map.sharpe, chosen: map.chosen, most: 2 }),
        h("p", { class: "small muted" }, `${pct(map.profitable_share * 100, 0)} of these pairs made money.`)));
  }

  function comparison(r) {
    return card(`Every strategy on ${r.instrument}`, { kind: "calculated", note: r.disclaimer }, h("div", { class: "stack" }, real(r),
      r.no_trade ? notice("warn", "Nothing was traded", r.no_trade)
        : notice(r.best_is_convincing ? "good" : "warn", r.best_is_convincing ? "The best one stands out" : "The best one could be luck", `${r.luck.settings_tried} strategies were tried. With that many tries, luck alone would give a Sharpe of about ${num(r.luck.sharpe_expected_from_luck)}.`),
      table([{ title: "Strategy", cell: (x) => [x.name, h("span", { class: "sub" }, words(x.category))] }, { title: "Unseen return", right: true, cell: (x) => signed(x.oos_return_pct, (v) => pct(v)) }, { title: "Sharpe", right: true, cell: (x) => num(x.oos_sharpe) }, { title: "Deepest fall", right: true, cell: (x) => pct(x.oos_max_drawdown_pct) }, { title: "Trades", right: true, cell: (x) => num(x.oos_trades, 0) }], r.entries, { caption: "Strategies" }),
      h("p", { class: "small" }, "Holding instead: ", pct(r.benchmark.return_pct), ", Sharpe ", num(r.benchmark.sharpe_ratio), "."),
      Object.keys(r.skipped).length ? h("details", { class: "small" }, h("summary", null, "Not tried"), h("ul", { class: "plain" }, Object.values(r.skipped).map((x) => h("li", null, x)))) : null));
  }
  function portfolio(r) {
    return card("Portfolio test", { kind: "calculated" }, h("div", { class: "stack" }, real(r), stats(stat("Return after charges", signed(r.metrics.return_pct, (v) => pct(v))), stat("Sharpe", num(r.metrics.sharpe_ratio)), stat("Deepest fall", pct(r.metrics.max_drawdown_pct)), stat("Rebalanced", num(r.rebalances, 0))),
      compareMetrics([["This portfolio", r.metrics], ["Equal money", r.equal_weight_benchmark]]), h("h3", null, "Latest weights"), bars(Object.entries(r.latest_weights?.weights || r.latest_weights || {}).filter(([k, v]) => k !== "date" && typeof v === "number").map(([name, value]) => ({ name, value })), { format: (v) => pct(v * 100, 1) }), h("ul", { class: "plain small muted" }, r.notes.map((n) => h("li", null, n)))));
  }
  function pair(r) {
    return card(`Pair: ${r.instruments.join(" and ")}`, { kind: "calculated" }, h("div", { class: "stack" }, real(r), notice(r.related_in_training ? "good" : "warn", r.related_in_training ? "The two moved together in the training period" : "No stable link was found", r.limitations.join?.(" ") || ""), r.tradable ? null : notice("warn", "This pair cannot be traded as shown", "It needs selling shares short, which Indian delivery trading does not allow."),
      stats(stat("Return after charges", signed(r.metrics.return_pct, (v) => pct(v))), stat("Sharpe", num(r.metrics.sharpe_ratio)), stat("Trades", num(r.trades.length, 0)), stat("Hedge ratio", num(r.hedge_ratio, 3))),
      table([{ title: "In", cell: (t) => day(t.entry) }, { title: "Out", cell: (t) => day(t.exit) }, { title: "Side", cell: (t) => t.side }, { title: "Result", right: true, cell: (t) => signed(t.net_profit, (v) => num(v, 0)) }, { title: "Why it ended", cell: (t) => words(t.reason) }], r.trades, { empty: "No trades." })));
  }
  function range(r) {
    const at = (v) => r.last_price * v;
    const past = r.track_record;
    const share = `${num(past.held, 0)} of ${num(past.periods, 0)} earlier periods${past.periods ? `, ${pct(past.share * 100, 0)}` : ""}`;
    return card(`Possible prices of ${r.instrument}`, { kind: "forecast", note: "This replays past moves, sized for how much the price swings now. It assumes no direction and does not say where the price will go." }, h("div", { class: "stack" },
      past.verdict === "too_narrow" ? notice("warn", "Expect larger moves than this", `On this price's own past, the range for 9 of 10 cases held in only ${share}.`) : null,
      lineChart({ label: "Range of possible prices", times: r.fan.bar, timeFormat: (b) => `${b} bars`, lines: [{ name: "Middle", color: "series-1", values: r.fan["50"].map(at) }], bands: [{ name: "9 of 10 paths", color: "series-1", low: r.fan["5"].map(at), high: r.fan["95"].map(at) }, { name: "Half of paths", color: "series-1", low: r.fan["25"].map(at), high: r.fan["75"].map(at) }], format: price, height: 260 }),
      facts([["Now", price(r.last_price)], ["9 of 10 paths end between", `${price(at(1 + r.percentiles["5"]))} and ${price(at(1 + r.percentiles["95"]))}`], ["Paths that end lower", pct(r.probability_of_loss * 100, 0)], ["The 9 of 10 range held in", past.verdict === "too_few" ? `${share} (too few to judge)` : share]]), h("ul", { class: "plain small muted" }, r.assumptions.map((x) => h("li", null, x)))));
  }

  async function save(r) {
    const name = input({ type: "text", maxlength: "120", value: `${byId.get(r.strategy)?.name || r.strategy} on ${r.instrument}` });
    const chosen = await dialog("Save this strategy", field("Name", name), [["Cancel", null], ["Save", () => name.value.trim(), "primary"]]);
    if (!chosen) return;
    const version = await api.post("/strategies/versions", { name: chosen, strategy: r.strategy, params: r.settings });
    if (version.stage === "draft") await api.put(`/strategies/versions/${version.id}/stage`, { stage: "tested", experiment_id: r.run_id }).catch((error) => toast(error.message, "bad"));
    toast("Saved.");
    await records();
  }
  async function again(id) {
    const r = await api.post(`/research/experiments/${id}/repeat`);
    toast(r.same_result ? ["The same test gives the same result.", ...r.reasons].join(" ") : `The result changed. ${r.reasons.join(" ")}`, r.same_result ? "" : "bad");
  }

  const show = (node) => { put(output, node); output.scrollIntoView({ block: "start", behavior: "smooth" }); };
  const drawTrial = (trial) => put(output, trialCard(trial, { again: drawTrial, changed: records }));
  const openTrial = async (id) => { drawTrial(await api.get(`/strategies/trials/${encodeURIComponent(id)}`)); output.scrollIntoView({ block: "start", behavior: "smooth" }); };
  async function begin(version) {
    const sure = await confirm("Start the paper trial?", "The strategy is followed on new prices with paper money for at least 90 days and 20 finished trades. Its settings stay fixed. No order is sent anywhere.", "Start the trial");
    if (!sure) return;
    const trial = await api.post(`/strategies/versions/${encodeURIComponent(version.id)}/trial`, { experiment_id: version.experiment_id });
    toast("The trial has begun.");
    drawTrial(trial);
    await records();
  }
  async function retire(version) {
    if (!(await confirm("Retire this strategy?", "A running trial ends. The strategy stays in the list, so its record is kept.", "Retire"))) return;
    await api.put(`/strategies/versions/${encodeURIComponent(version.id)}/stage`, { stage: "retired" });
    await records();
  }
  const next = (v, trials) => {
    const trial = trials.find((t) => t.version_id === v.id && ["running", "passed"].includes(t.status));
    return h("div", { class: "row" },
      trial ? button("Open the trial", () => openTrial(trial.id), "small") : v.experiment_id && v.stage !== "retired" ? button("Start a paper trial", () => begin(v), "small") : null,
      v.stage === "retired" ? null : button("Retire", () => retire(v), "small quiet"));
  };
  const records = () => load(saved, async () => { const [versions, trials, tests] = await Promise.all([api.get("/strategies/versions"), api.get("/strategies/trials"), api.get("/research/experiments?limit=30")]); return { versions, trials, tests }; }, ({ versions, trials, tests }) => h("div", { class: "stack" },
    versions.length ? table([{ title: "Strategy", cell: (v) => [v.name, h("span", { class: "sub" }, `Version ${v.version}, ${byId.get(v.strategy_id)?.name || v.strategy_id}`)] }, { title: "Progress", full: true, cell: (v) => way(v.stage) }, { title: "Saved", tight: true, cell: (v) => when(v.created_at) }, { title: "", cell: (v) => next(v, trials) }], versions, { caption: "Saved strategies", cards: true }) : null,
    trials.length ? [h("h3", null, "Paper trials"), trialTable(trials, openTrial)] : null,
    h("h3", null, "Earlier tests"),
    table([{ title: "Test", cell: (t) => [t.strategy === "all" ? "Comparison" : byId.get(t.strategy)?.name || words(t.strategy), h("span", { class: "sub" }, `${t.instrument}, ${t.timeframe}`)] }, { title: "Unseen return", right: true, cell: (t) => (t.return_pct === null || t.return_pct === undefined ? "–" : pct(t.return_pct)) }, { title: "Evidence", cell: (t) => (t.evidence ? chip(words(t.evidence), VERDICT[t.evidence] || "plain") : "–") }, { title: "Run", tight: true, cell: (t) => when(t.created_at) }, { title: "", cell: (t) => (t.kind === "strategy" ? button("Open", async () => show(result(await api.get(`/research/experiments/${t.run_id}`))), "small") : null) }], tests, { empty: "No tests yet.", caption: "Earlier tests", cards: true })), { keep: true });
  build("test");
  await records();
}
