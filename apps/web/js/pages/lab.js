import { api } from "../api.js";
import { bars, lineChart } from "../charts.js";
import { button, card, check, chip, dataClass, day, dialog, evidence, facts, field, h, input, load, money, notice, num, pageHead, pct, price, problem, put, select, signed, sourceName, stat, stats, table, tabs, toast, when, words } from "../ui.js";

const FRAMES = [["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"], ["M5", "5 minutes"]];
const VERDICT = { strong: "good", moderate: "good", promising: "good", weak: "warn", none: "bad" };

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
    if (kind === "test") {
      const symbol = symbolBox(first);
      const strategy = select(templates.map((t) => [t.strategy_id, t.name]), "ema_crossover");
      const capital = input({ type: "number", min: "1000", step: "any", value: "1000000" });
      const riskBox = input({ type: "number", min: "0.1", max: "10", step: "any", value: "1" });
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
          assumptions: { initial_capital: Number(capital.value), risk_per_trade: Number(riskBox.value) / 100, regime_filter: regime.checked } };
      };
      put(setup, form([field("Instrument", symbol), field("Strategy", strategy), field("Bar size", frame), field("Bars of history", amount), field("Starting money", capital), field("Risk per trade (%)", riskBox)],
        () => { ctx.lastSymbol = symbol.value.trim(); run(() => api.post("/research/backtest", collect()), (r) => result(r)); }, h("div", { class: "stack" }, about, settings, h("div", { class: "row" }, tuneNode, regimeNode))));
    } else if (kind === "compare") {
      const symbol = symbolBox(first);
      put(setup, form([field("Instrument", symbol), field("Bar size", frame), field("Bars of history", amount)], () => run(() => api.post("/strategies/compare", { instrument: symbol.value.trim(), timeframe: frame.value, bars: Number(amount.value) }), comparison)));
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

  const metricRows = [["Return after charges", "return_pct", (v) => pct(v)], ["Per year", "annual_return_pct", (v) => pct(v)], ["Return for the risk (Sharpe)", "sharpe_ratio", (v) => num(v)], ["Deepest fall", "max_drawdown_pct", (v) => pct(v)], ["Trades", "total_trades", (v) => num(v, 0)], ["Winning trades", "win_rate", (v) => (v === null ? "–" : pct(v * 100, 0))], ["Gains ÷ losses", "profit_factor", (v) => num(v)], ["Bad day (1 in 20)", "value_at_risk_95_pct", (v) => pct(v)]];
  const compareMetrics = (columns) => table([{ title: "", cell: (r) => r[0] }, ...columns.map(([title, m]) => ({ title, right: true, cell: (r) => (m && m[r[1]] !== undefined ? r[2](m[r[1]]) : "–") }))], metricRows, { caption: "Results" });
  const real = (r) => (r.is_real_data === false ? notice("bad", "Simulated prices", "This test used made-up prices, so it says nothing about a real market.") : null);

  function result(r) {
    const split = new Date(r.split_at).getTime();
    const before = r.equity_curve.map((p) => (new Date(p.time).getTime() <= split ? p.equity : null));
    const after = r.equity_curve.map((p) => (new Date(p.time).getTime() >= split ? p.equity : null));
    const time = (t) => (r.timeframe === "D1" || r.timeframe === "W1" ? day(t) : when(t));
    const template = byId.get(r.strategy);
    return card(`${template?.name || r.strategy} on ${r.instrument}`, { kind: "calculated", actions: [button("Save this strategy", () => save(r), "small"), button("Repeat to confirm", () => again(r.run_id), "small")] },
      h("div", { class: "stack" }, real(r),
        notice(VERDICT[r.verdict.evidence] || "", `Evidence: ${r.verdict.evidence}`, r.verdict.summary),
        stats(stat("Unseen data: return", signed(r.out_of_sample.return_pct, (v) => pct(v)), "After charges"), stat("Holding instead", signed(r.benchmark.return_pct, (v) => pct(v)), "Same period"), stat("Unseen data: Sharpe", num(r.out_of_sample.sharpe_ratio), `Uncertainty ± ${num(r.out_of_sample.sharpe_standard_error)}`), stat("Deepest fall", pct(r.out_of_sample.max_drawdown_pct)), stat("Trades on unseen data", num(r.out_of_sample.total_trades, 0), r.out_of_sample.enough_trades ? null : "Too few to be sure")),
        lineChart({ label: "Account value during the test", times: r.equity_curve.map((p) => p.time), timeFormat: time, lines: [{ name: "Older data, used for settings", color: "series-1", values: before }, { name: "Unseen data", color: "series-2", values: after }], format: (v) => num(v, 0), height: 240 }),
        h("div", { class: "grid" },
          h("div", { class: "w6" }, h("h3", null, "Numbers"), compareMetrics([["Older data", r.in_sample], ["Unseen", r.out_of_sample], ["Walk-forward", r.walk_forward?.metrics], ["Holding", r.benchmark]])),
          h("div", { class: "w6" }, h("h3", null, "Checks"), h("ul", { class: "list small" }, r.checks.map((c) => h("li", null, chip(c.passed === null ? "Not tested" : c.passed ? "Passed" : "Failed", c.passed === null ? "plain" : c.passed ? "good" : "bad"), ` ${words(c.check)}: ${c.detail}`))))),
        h("details", null, h("summary", null, "Settings used"), facts(Object.entries(r.settings).map(([k, v]) => [words(k), String(v)]))),
        r.costs?.runs ? h("details", null, h("summary", null, "If charges were higher"), table([{ title: "Charges", cell: (x) => `${num(x.cost_multiple, 1)}×` }, { title: "Return", right: true, cell: (x) => pct(x.return_pct) }, { title: "Sharpe", right: true, cell: (x) => num(x.sharpe_ratio) }], r.costs.runs)) : null,
        r.walk_forward?.folds ? h("details", null, h("summary", null, "Walk-forward periods"), table([{ title: "Tested", cell: (x) => `${day(x.test_start)} to ${day(x.test_end)}` }, { title: "Return", right: true, cell: (x) => signed(x.test_return_pct, (v) => pct(v)) }, { title: "Sharpe", right: true, cell: (x) => num(x.test_sharpe) }, { title: "Trades", right: true, cell: (x) => num(x.test_trades, 0) }], r.walk_forward.folds)) : null,
        h("details", null, h("summary", null, "By market state"), table([{ title: "State", cell: (x) => words(x[0]) }, { title: "Trades", right: true, cell: (x) => num(x[1].trades, 0) }, { title: "Result", right: true, cell: (x) => signed(x[1].net_profit, (v) => num(v, 0)) }], Object.entries(r.regimes || {}))),
        h("details", null, h("summary", null, `Trades (${r.trades.length})`), table([{ title: "In", cell: (t) => time(t.entry_time) }, { title: "Out", cell: (t) => time(t.exit_time) }, { title: "Side", cell: (t) => words(t.side) }, { title: "Prices", right: true, cell: (t) => `${price(t.entry_price)} → ${price(t.exit_price)}` }, { title: "Result", right: true, cell: (t) => signed(t.net_profit, (v) => num(v, 0)) }, { title: "Why it ended", cell: (t) => words(t.reason) }], r.trades.slice(-200).reverse())),
        h("details", null, h("summary", null, "How this was tested"), h("dl", { class: "facts small" }, Object.entries(r.disclosure).filter(([, v]) => typeof v === "string" || Array.isArray(v)).flatMap(([k, v]) => [h("dt", null, words(k)), h("dd", null, Array.isArray(v) ? v.join(" ") : v)]))),
        h("div", { class: "small muted row" }, dataClass(r.disclosure.data.data_class), `${r.disclosure.data.bars} bars from ${sourceName(r.disclosure.data.source)}, ${day(r.disclosure.data.first_bar)} to ${day(r.disclosure.data.last_bar)}. Test ${r.run_id}.`)));
  }

  function comparison(r) {
    return card(`Every strategy on ${r.instrument}`, { kind: "calculated", note: r.disclaimer }, h("div", { class: "stack" }, real(r),
      notice(r.best_is_convincing ? "good" : "warn", r.best_is_convincing ? "The best one stands out" : "The best one could be luck", `${r.luck.settings_tried} strategies were tried. With that many tries, luck alone would give a Sharpe of about ${num(r.luck.sharpe_expected_from_luck)}.`),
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
    toast(r.same_result ? "The same test gives the same result." : `The result changed. ${r.reasons.join(" ")}`, r.same_result ? "" : "bad");
  }
  const records = () => load(saved, async () => { const [versions, tests] = await Promise.all([api.get("/strategies/versions"), api.get("/research/experiments?limit=30")]); return { versions, tests }; }, ({ versions, tests }) => h("div", { class: "stack" },
    versions.length ? table([{ title: "Strategy", cell: (v) => [v.name, h("span", { class: "sub" }, `Version ${v.version}, ${byId.get(v.strategy_id)?.name || v.strategy_id}`)] }, { title: "Stage", cell: (v) => chip(words(v.stage), v.stage === "paper" ? "good" : "plain") }, { title: "Saved", tight: true, cell: (v) => when(v.created_at) }], versions, { caption: "Saved strategies", cards: true }) : null,
    table([{ title: "Test", cell: (t) => [words(t.strategy === "all" ? "Comparison" : t.strategy), h("span", { class: "sub" }, `${t.instrument}, ${t.timeframe}`)] }, { title: "Unseen return", right: true, cell: (t) => (t.return_pct === null || t.return_pct === undefined ? "–" : pct(t.return_pct)) }, { title: "Evidence", cell: (t) => (t.evidence ? chip(words(t.evidence), VERDICT[t.evidence] || "plain") : "–") }, { title: "Run", tight: true, cell: (t) => when(t.created_at) }, { title: "", cell: (t) => (t.kind === "strategy" ? button("Open", async () => { put(output, result(await api.get(`/research/experiments/${t.run_id}`))); output.scrollIntoView({ behavior: "smooth" }); }, "small") : null) }], tests, { empty: "No tests yet.", caption: "Earlier tests", cards: true })), { keep: true });
  build("test");
  await records();
  void evidence; void money;
}
