import { api } from "../api.js";
import { bars, meter } from "../charts.js";
import { button, card, chip, field, h, input, load, money, notice, num, pageHead, pct, put, share, signed, stat, stats, table, toast, words } from "../ui.js";

const LIMITS = {
  max_risk_per_trade_pct: ["Loss at the stop, per trade", "share"], max_open_risk_pct: ["Total loss if every stop is hit", "share"],
  max_daily_loss_pct: ["Loss in one day", "share"], max_total_drawdown_pct: ["Fall from the highest account value", "share"],
  max_symbol_exposure_pct: ["Share of the account in one instrument", "share"], max_sector_exposure_pct: ["Share of the account in one sector", "share"],
  max_gross_exposure_multiple: ["All positions, as a multiple of the account", "times"], max_open_positions: ["Open positions", "count"], max_orders_per_hour: ["Orders in an hour", "count"],
};

export async function page(root, _params, ctx) {
  const report = h("div");
  const limits = h("div");
  put(root, pageHead("Risk", "A separate risk check decides on every order. No strategy, agent, or AI answer can skip it, and your own limits can only make it stricter."),
    h("div", { class: "stack" }, report, card("Your limits", { kind: "account", note: "Leave a box empty to use the server's limit. API keys cannot change these." }, limits)));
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
          card("Limits in use", { wide: "w6", kind: "account" }, h("div", { class: "stack" },
            meter("Loss today", use.daily_loss.used, use.daily_loss.limit, share), meter("Fall from the highest value", use.drawdown.used, use.drawdown.limit, share),
            meter("Money at risk to stops", use.open_risk.used, use.open_risk.limit, share), meter("Open positions", use.open_positions.used, use.open_positions.limit, (n) => num(n, 0)))),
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
    load(limits, () => api.get("/risk/policy"), (policy) => {
      const boxes = Object.entries(LIMITS).map(([id, [title, kind]]) => {
        const scale = kind === "share" ? 100 : 1;
        const own = policy.yours[id];
        const box = input({ type: "number", min: "0", step: kind === "count" ? "1" : "any", value: own === undefined ? "" : String(+(own * scale).toFixed(6)), placeholder: String(+(policy.platform[id] * scale).toFixed(4)), disabled: !ctx.can("manage") });
        return { id, scale, box, node: field(`${title}${kind === "share" ? " (%)" : ""}`, box) };
      });
      return h("form", { class: "stack", on: { submit: (e) => e.preventDefault() } }, h("div", { class: "fields" }, boxes.map((b) => b.node)), h("div", { class: "row" }, button("Save limits", async () => {
        const wanted = { ...policy.yours };
        for (const b of boxes) { if (b.box.value === "") delete wanted[b.id]; else wanted[b.id] = Number(b.box.value) / b.scale; }
        const saved = await api.put("/risk/limits", { limits: wanted });
        ctx.policy = saved.in_force;
        toast("Your limits are saved.");
      }, "primary")));
    }),
  ]);
}
