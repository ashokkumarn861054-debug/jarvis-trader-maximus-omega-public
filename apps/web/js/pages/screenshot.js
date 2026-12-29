import { api } from "../api.js";
import { button, card, chip, facts, field, h, input, load, notice, num, pageHead, pct, problem, put, select, table, toast, when, words } from "../ui.js";

const FRAMES = [["", "From the picture"], ["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M15", "15 minutes"], ["M5", "5 minutes"]];

function report(found) {
  const symbol = found.instrument;
  return h("div", { class: "stack" },
    facts([
      ["Instrument", symbol ? [symbol, " ", chip(found.instrument_from === "you" ? "Chosen by you" : `Read with ${pct(found.instrument_confidence * 100, 0)} confidence`, "plain")] : "Not found"],
      ["Bar size", found.timeframe || "Not found"],
      ["Picture", `${found.quality.width}×${found.quality.height}, ${words(found.picture.chart_type_guess).toLowerCase()} chart, about ${num(found.picture.estimated_candle_count, 0)} candles`],
      ["Lines seen", `${num(found.picture.detected_horizontal_lines, 0)} level, ${num(found.picture.detected_trendlines, 0)} sloping`],
      ["Indicator names", found.text.indicators.join(", ") || "None read"],
      ["Numbers on the price axis", found.text.price_labels.length ? found.text.price_labels.join(", ") : "None read"],
    ]),
    found.warnings.map((w) => notice("warn", null, w)),
    found.missing.map((m) => h("p", { class: "small muted" }, m)),
    h("p", { class: "small muted" }, found.note),
    symbol ? h("p", null, h("a", { class: "button primary", href: `#/assistant/${encodeURIComponent(symbol)}` }, `Analyse ${symbol} with market data`)) : null);
}

export async function page(root, _params, ctx) {
  const can = ctx.can("analyze");
  const output = h("div", { "aria-live": "polite" });
  const earlier = h("div");
  const file = input({ type: "file", accept: "image/png,image/jpeg,image/webp", required: true, "aria-label": "Chart picture" });
  const instrument = input({ type: "text", maxlength: "40", placeholder: "Read from the picture", autocomplete: "off" });
  const frame = select(FRAMES, "");
  let shown = null;
  const clear = () => { if (shown) URL.revokeObjectURL(shown); shown = null; };

  const form = () => { const data = new FormData(); data.append("file", file.files[0]); return data; };
  const need = () => { if (!file.files.length) throw new Error("Choose a PNG, JPEG, or WebP picture first."); };

  async function read() {
    need();
    put(output, card(null, {}, h("div", { class: "loading" })));
    const query = new URLSearchParams();
    if (instrument.value.trim()) query.set("instrument_override", instrument.value.trim());
    if (frame.value) query.set("timeframe_override", frame.value);
    try {
      const found = await api.upload(`/screenshots/analyze${query.size ? `?${query}` : ""}`, form());
      put(output, card("What the picture shows", {}, report(found)));
      await showEarlier();
    } catch (error) {
      put(output, card(null, {}, problem(error)));
    }
  }

  async function annotate() {
    need();
    const blob = await api.uploadForImage("/screenshots/annotate", form());
    clear();
    shown = URL.createObjectURL(blob);
    put(output, card("What was found, drawn on a copy", {}, h("img", { src: shown, alt: "The chart with the found areas outlined", style: { maxWidth: "100%" } })));
  }

  const showEarlier = () => load(earlier, () => api.get("/screenshots"), (rows) => table([
    { title: "When", cell: (r) => when(r.created_at) },
    { title: "Instrument", cell: (r) => r.instrument || "Not found" },
    { title: "Picture", cell: (r) => h("a", { href: `/api/v1/screenshots/${r.screenshot_id}/image`, target: "_blank", rel: "noopener" }, "Open") },
    { title: "", cell: (r) => h("div", { class: "row" }, button("Details", () => put(output, card("What the picture shows", {}, report(r))), "small"), can ? button("Delete", async () => { await api.remove(`/screenshots/${r.screenshot_id}`); await showEarlier(); toast("Deleted."); }, "small") : null) },
  ], rows, { empty: "No pictures yet.", caption: "Earlier pictures", cards: true }), { keep: true });

  put(root, pageHead("Chart screenshot", "Upload a picture of a chart to find the instrument and bar size. It is stored encrypted and never used as price data, so it gives no buy or sell view."),
    h("div", { class: "stack" },
      can ? card("New picture", {}, h("form", { class: "stack", on: { submit: async (e) => { e.preventDefault(); try { await read(); } catch (error) { toast(error.message, "bad"); } } } },
        h("div", { class: "fields" }, field("Picture", file), field("Instrument", instrument), field("Bar size", frame)),
        h("div", { class: "row" }, h("button", { type: "submit", class: "primary" }, "Read picture"), button("Draw what was found", annotate))))
        : notice("", "Read-only account", "Your role cannot upload pictures."),
      output,
      card("Earlier pictures", { kind: "account" }, earlier)));
  await showEarlier();
  return clear;
}
