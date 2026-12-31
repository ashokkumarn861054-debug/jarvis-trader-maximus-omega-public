import { api } from "../api.js";
import { bars, gauge } from "../charts.js";
import { askProof } from "../proof.js";
import { button, card, chip, field, h, input, load, money, notice, num, pageHead, pct, put, share, signed, stat, stats, table, toast, when, words } from "../ui.js";

/** Every limit a person can make stricter: [name on the server, the words for it, how it is written]. */
const LIMITS = [
  ["Losses", [
    ["max_risk_per_trade_pct", "Loss at the stop, per trade", "share"], ["max_open_risk_pct", "Total loss if every stop is hit", "share"], ["max_daily_loss_pct", "Loss in one day", "share"],
    ["max_total_drawdown_pct", "Fall from the highest account value", "share"], ["max_gap_loss_pct", "Loss on one very bad day", "share"], ["max_losing_streak", "Losing trades in a row", "count"]]],
  ["Size and spread", [
    ["max_symbol_exposure_pct", "In one instrument", "share"], ["max_sector_exposure_pct", "In one sector", "share"], ["max_country_exposure_pct", "In one foreign country", "share"], ["max_foreign_currency_pct", "In foreign currencies", "share"],
    ["max_correlated_exposure_pct", "In instruments that move together", "share"], ["max_broker_share_pct", "At one broker", "share"], ["max_margin_use_pct", "Margin in use", "share"], ["max_gross_exposure_multiple", "All positions, as a multiple of the account", "times"], ["max_open_positions", "Open positions", "count"]]],
  ["Pace", [
    ["max_orders_per_hour", "Orders in an hour", "count"], ["max_orders_per_day", "Orders in a day", "count"], ["max_strategy_orders_per_hour", "Orders of one strategy in an hour", "count"], ["duplicate_window_seconds", "Seconds before the same order again (at least)", "count"]]],
  ["Market conditions", [
    ["max_spread_pct", "Difference between buying and selling price", "share"], ["max_participation_pct", "Of the instrument's usual daily volume", "share"], ["max_annual_volatility", "Swings in a year", "share"], ["max_price_jump_pct", "Jump since the last close", "share"], ["max_signal_age_seconds", "Age of a signal, in seconds", "count"]]],
];
const NAMES = new Map(LIMITS.flatMap(([, rows]) => rows.map(([id, title, kind]) => [id, [title, kind]])));
const written = (id, value) => { const kind = NAMES.get(id)?.[1]; return kind === "share" ? share(value) : kind === "times" ? `${num(value, 1)}×` : num(value, 0); };

export async function page(root, _params, ctx) {
  const report = h("div");
  const limits = h("div");
  const versions = h("div");
  put(root, pageHead("Risk center", "A separate risk check decides on every order. No strategy, agent, or AI answer can skip it, and your own limits can only make it stricter."),
    h("div", { class: "stack" }, report, card("Your limits", { kind: "account", note: "Leave a box empty to use the server's limit. A stricter limit is saved at once. A looser one needs your password. No agent, strategy, or API key can change these." }, limits), card("Earlier versions", { kind: "account" }, versions)));
  const cash = (v) => money(v, ctx.currency || "INR", 0);

  await Promise.all([
    load(report, () => api.get("/risk/dashboard"), (r) => {
      ctx.currency = r.account_currency;
      const use = r.limit_usage;
      const missing = (part) => h("p", { class: "muted" }, part.reason || "Not available yet.");
      const v = r.value_at_risk;
      return h("div", { class: "stack" },
        r.emergency_stop ? notice("bad", "Emergency stop is on", "New positions are blocked.") : null,
        r.simulated ? notice("warn", "Simulated prices", "These figures come from made-up prices.") : null,
        r.unpriced_symbols.length ? notice("warn", "Positions without a price are left out", r.unpriced_symbols.join(", ")) : null,
        stats(
          stat("Account value", cash(r.equity), `${r.positions} open positions`),
          stat("Likely worst day", v.available ? cash(v.value_at_risk.historical) : "–", v.available ? `1 day in 20 was worse, over ${v.observations} days` : v.reason),
          stat("Average of the worst days", v.available ? cash(v.expected_shortfall.historical) : "–"),
          stat("Worst stress case", r.stress.available ? share(r.stress.worst_loss_share) : "–", r.stress.available ? words(r.stress.worst) : r.stress.reason)),
        h("div", { class: "grid" },
          card("Limits in use", { wide: "w6 hud", kind: "account" }, h("div", { class: "gauges" },
            gauge("Loss today", use.daily_loss.used, use.daily_loss.limit, share), gauge("Fall from the top", use.drawdown.used, use.drawdown.limit, share),
            gauge("At risk to stops", use.open_risk.used, use.open_risk.limit, share), gauge("Open positions", use.open_positions.used, use.open_positions.limit, (n) => num(n, 0)))),
          card("Where the money is", { wide: "w6", kind: "calculated" }, r.exposure.available ? h("div", { class: "stack" }, bars(Object.entries({ ...r.exposure.by_sector }).map(([name, value]) => ({ name: name === "null" ? "No sector" : name, value })), { format: share }),
            h("p", { class: "small muted" }, `Largest position: ${r.concentration.largest.name}, ${share(r.concentration.largest.share_of_account)} of the account. It behaves like ${num(r.concentration.effective_names, 1)} equal positions.`)) : missing(r.exposure)),
          card("Stress cases", { wide: "w6", kind: "hypothesis", note: r.stress.note }, r.stress.available ? table([
            { title: "Case", cell: (s) => [words(s.scenario), h("span", { class: "sub" }, s.description)] }, { title: "Result", right: true, cell: (s) => signed(s.profit, cash) }, { title: "Of the account", right: true, cell: (s) => pct(s.share_of_account * 100, 1) },
            { title: "", cell: (s) => chip(s.within_limit ? "Within limit" : "Over limit", s.within_limit ? "good" : "bad") }], r.stress.scenarios, { caption: "Stress cases" }) : missing(r.stress)),
          card("Loss estimates", { wide: "w6", kind: "model", note: v.assumptions?.join(" ") }, v.available ? table([
            { title: "Method", cell: (x) => words(x[0]) }, { title: "Loss on a bad day", right: true, cell: (x) => cash(x[1]) }, { title: "Of the account", right: true, cell: (x) => pct((x[1] / r.equity) * 100, 2) }], Object.entries(v.value_at_risk), { caption: "Value at risk" }) : missing(v)),
          card("Positions that move together", { wide: "w6", kind: "calculated" }, r.correlation.available ? h("div", { class: "stack small" }, h("p", null, `Average correlation ${num(r.correlation.average_correlation, 2)}. One common factor explains ${share(r.correlation.share_of_movement_from_one_factor, 0)} of the movement.`), table([{ title: "Pair", cell: (x) => `${x.first} and ${x.second}` }, { title: "Correlation", right: true, cell: (x) => num(x.correlation, 2) }], r.correlation.highest_pairs, { caption: "Most related pairs" })) : missing(r.correlation)),
          card("Time to sell everything", { wide: "w6", kind: "hypothesis" }, r.exit_time.available ? h("div", null, table([{ title: "Instrument", cell: (x) => x.symbol }, { title: "Days", right: true, cell: (x) => num(x.days, 2) }], r.exit_time.positions, { caption: "Days to exit" }), h("p", { class: "small muted" }, `Selling at most ${share(r.exit_time.participation, 0)} of usual daily volume.`, r.exit_time.volume_unknown.length ? ` Volume is unknown for ${r.exit_time.volume_unknown.join(", ")}.` : "")) : missing(r.exit_time))),
        h("p", { class: "small muted" }, r.note));
    }),
    showLimits(), showVersions(),
  ]);

  function showLimits() {
    return load(limits, () => api.get("/risk/policy"), (policy) => {
      const boxes = [];
      const make = ([id, title, kind]) => {
        const scale = kind === "share" ? 100 : 1;
        const own = policy.yours[id];
        const box = input({ type: "number", min: "0", step: kind === "count" ? "1" : "any", value: own === undefined ? "" : String(+(own * scale).toFixed(6)), placeholder: String(+(policy.platform[id] * scale).toFixed(4)), disabled: !ctx.can("manage") });
        boxes.push({ id, scale, box });
        return field(`${title}${kind === "share" ? " (%)" : ""}`, box);
      };
      const why = input({ type: "text", maxlength: "300", placeholder: "Optional, kept with this version" });
      const save = async () => {
        const wanted = { ...policy.yours };
        for (const b of boxes) { if (b.box.value === "") delete wanted[b.id]; else wanted[b.id] = Number(b.box.value) / b.scale; }
        const send = (who = {}) => api.put("/risk/limits", { limits: wanted, reason: why.value.trim(), ...who });
        let saved;
        try {
          saved = await send();
        } catch (error) {
          if (error.code !== "STEP_UP_REQUIRED") throw error;
          // Stricter limits are saved at once. Only a looser one asks who is there.
          saved = await askProof("Make a limit looser?", error.message, send, { label: "Save the limits", kind: "danger" });
          if (!saved) return;
        }
        ctx.policy = saved.in_force;
        toast(saved.loosened.length ? `Saved. Looser now: ${saved.loosened.map((id) => (NAMES.get(id)?.[0] || words(id)).toLowerCase()).join(", ")}.` : "Your limits are saved.");
        await Promise.all([showLimits(), showVersions()]);
      };
      return h("form", { class: "stack", on: { submit: (e) => e.preventDefault() } }, LIMITS.map(([group, rows]) => h("fieldset", { class: "group" }, h("legend", null, group), h("div", { class: "fields" }, rows.map(make)))),
        ctx.can("manage") ? h("div", { class: "row end" }, h("div", { class: "grow" }, field("Why this change", why)), button("Save limits", save, "primary")) : null);
    });
  }
  function showVersions() {
    return load(versions, () => api.get("/risk/limits/history"), (rows) => table([
      { title: "Version", cell: (v) => [`${v.version}`, h("span", { class: "sub" }, when(v.created_at))] },
      { title: "Your limits", cell: (v) => h("span", { class: "small wrap" }, Object.entries(v.limits).map(([id, value]) => `${NAMES.get(id)?.[0] || words(id)} ${written(id, value)}`).join(", ") || "Only the server's limits") },
      { title: "Made looser", cell: (v) => (v.loosened.length ? v.loosened.map((id) => chip(NAMES.get(id)?.[0] || words(id), "warn")) : "–") }, { title: "Why", cell: (v) => h("span", { class: "small wrap" }, v.reason || "–") },
    ], rows, { empty: "Your limits were never changed.", caption: "Versions of your limits", cards: true, tall: rows.length > 6 }), { keep: true });
  }
}
