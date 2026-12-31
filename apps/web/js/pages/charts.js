// The chart workspace: one, two, or four charts whose crosshairs move together. The layout is kept on this device.
import { api } from "../api.js";
import { chartPane } from "../chartpane.js";
import { icon } from "../icons.js";
import { symbolBox } from "../symbolbox.js";
import { check, h, pageHead, problem, put } from "../ui.js";

const LAYOUTS = [[1, "One chart", "one", ""], [2, "Two charts", "two", "two"], [4, "Four charts", "four", "four"]];
const FIRST = [["BTCUSD", "H1"], ["RELIANCE.NS", "D1"], ["ETHUSD", "H1"], ["USDINR", "D1"]];

export async function page(root, params, ctx) {
  const name = `workspace:${ctx.user.user_id}`;
  let kept = {};
  try { kept = JSON.parse(localStorage.getItem(name)) || {}; } catch { /* A damaged note starts afresh. */ }
  const watch = ctx.prefs.watchlist || [];
  const state = { count: LAYOUTS.some(([n]) => n === kept.count) ? kept.count : (innerWidth >= 1200 ? 2 : 1), linked: kept.linked !== false, panes: Array.isArray(kept.panes) ? kept.panes.slice(0, 4) : [] };
  for (let i = state.panes.length; i < 4; i += 1) state.panes.push({ symbol: watch[i] || FIRST[i][0], settings: { frame: ctx.prefs.default_timeframe || FIRST[i][1], panes: i ? [] : ["rsi"] } });
  if (params[0]) state.panes[0].symbol = params[0].toUpperCase();
  const save = () => localStorage.setItem(name, JSON.stringify(state));

  const place = h("div", { class: "workspace" });
  const trouble = h("div");
  const live = [];
  const layout = h("div", { class: "tabs", role: "group", "aria-label": "Layout" }, LAYOUTS.map(([n, title, symbol]) => h("button", { type: "button", title, "aria-label": title, "aria-pressed": String(n === state.count), data: { n }, on: { click: () => { state.count = n; save(); for (const b of layout.children) b.setAttribute("aria-pressed", String(Number(b.dataset.n) === n)); draw(); } } }, icon(symbol))));
  const [linkNode, link] = check("Move the crosshairs together", state.linked);
  link.addEventListener("change", () => { state.linked = link.checked; save(); });

  const crossed = (time, from) => { if (state.linked) for (const pane of live) if (pane && pane.chart !== from) pane.chart.crossAt(time); };
  function mount(i, spot) {
    live[i]?.stop();
    const pane = state.panes[i];
    const box = symbolBox({ value: pane.symbol, label: `Instrument of chart ${i + 1}`, onPick: async (symbol) => {
      if (symbol === state.panes[i].symbol) return;
      put(trouble);
      try {
        const info = await api.get(`/markets/instruments/${encodeURIComponent(symbol)}`);
        state.panes[i].symbol = info.symbol;
        save();
        mount(i, spot);
      } catch (error) { put(trouble, problem(error)); box.box.value = pane.symbol; }
    } });
    const high = state.count === 1 ? Math.max(420, innerHeight - 330) : state.count === 2 ? Math.max(380, innerHeight - 360) : 330;
    live[i] = chartPane(ctx, { symbol: pane.symbol, settings: pane.settings, height: high, head: box, small: state.count === 4, changed: save, onCross: crossed });
    put(spot, live[i].node);
  }
  function draw() {
    live.splice(0).forEach((pane) => pane?.stop());
    place.className = `workspace ${LAYOUTS.find(([n]) => n === state.count)[3]}`;
    const spots = state.panes.slice(0, state.count).map(() => h("section", { class: "card" }));
    put(place, spots);
    spots.forEach((spot, i) => mount(i, spot));
  }

  put(root, pageHead("Charts", null, [linkNode, layout]), h("div", { class: "stack" }, trouble, place));
  draw();
  return () => live.forEach((pane) => pane?.stop());
}
