import { api } from "../api.js";
import { report } from "../pictureview.js";
import { symbolBox } from "../symbolbox.js";
import { button, card, chip, field, h, input, load, notice, pageHead, problem, put, select, table, toast, when, words } from "../ui.js";

const FRAMES = [["", "From the picture"], ["D1", "Daily"], ["W1", "Weekly"], ["H4", "4 hours"], ["H1", "1 hour"], ["M30", "30 minutes"], ["M15", "15 minutes"], ["M5", "5 minutes"], ["M1", "1 minute"]];
const KINDS = ["image/png", "image/jpeg", "image/webp"];
const RESULT = { agrees: ["good", "Agrees"], partly: ["warn", "Some candles differ"], changed: ["bad", "Does not agree"], differs: ["warn", "Not found"], not_compared: ["off", "Not compared"] };

export async function page(root, _params, ctx) {
  const can = ctx.can("analyze");
  const output = h("div", { "aria-live": "polite" });
  const earlier = h("div");
  const file = input({ type: "file", accept: KINDS.join(","), required: true, "aria-label": "Chart picture", on: { change: () => preview() } });
  const chooser = symbolBox({ placeholder: "Read from the picture" });
  const instrument = chooser.box;
  const frame = select(FRAMES, "");
  const sample = h("img", { alt: "", hidden: true });
  const hint = h("span", null, h("b", null, "Choose a chart picture"), h("span", { class: "small muted" }, "or drop it here, or paste it with Ctrl+V. PNG, JPEG, or WebP."));
  const drop = h("label", { class: "drop" }, sample, hint, file);
  const shown = [];
  const link = (blob) => { shown.push(URL.createObjectURL(blob)); return shown.at(-1); };

  function preview() {
    const chosen = file.files[0];
    sample.hidden = !chosen;
    if (chosen) sample.src = link(chosen);
    put(hint, h("b", null, chosen ? chosen.name : "Choose a chart picture"), h("span", { class: "small muted" }, chosen ? "Choose another picture, drop it here, or paste it." : "or drop it here, or paste it with Ctrl+V. PNG, JPEG, or WebP."));
  }
  function take(files) {
    const chosen = [...files].find((f) => KINDS.includes(f.type));
    if (!chosen) return false;
    const data = new DataTransfer();
    data.items.add(chosen);
    file.files = data.files;
    preview();
    return true;
  }
  const form = () => { const data = new FormData(); data.append("file", file.files[0]); return data; };
  const need = () => { if (!file.files.length) throw new Error("Choose a PNG, JPEG, or WebP picture first."); };
  const show = (found) => put(output, report(found, can && file.files.length ? { again: () => instrument.focus() } : {}));

  async function read() {
    need();
    put(output, card(null, {}, h("div", { class: "loading" })));
    const query = new URLSearchParams();
    if (instrument.value.trim()) query.set("instrument_override", instrument.value.trim());
    if (frame.value) query.set("timeframe_override", frame.value);
    try {
      show(await api.upload(`/screenshots/analyze${query.size ? `?${query}` : ""}`, form()));
      await showEarlier();
    } catch (error) {
      put(output, card(null, {}, problem(error)));
    }
  }

  async function annotate() {
    need();
    const blob = await api.uploadForImage("/screenshots/annotate", form());
    put(output, card("What was read, drawn on a copy", { note: "Neither the picture nor this drawing was saved." }, h("img", { class: "copy", src: link(blob), alt: "The chart with the candles, zones, and scale numbers that were read" })));
  }

  const showEarlier = () => load(earlier, () => api.get("/screenshots"), (rows) => table([
    { title: "When", cell: (r) => when(r.created_at) },
    { title: "Instrument", cell: (r) => r.instrument || "Not found" },
    { title: "Real prices", cell: (r) => (r.reading ? chip(RESULT[r.reading.market.state][1], RESULT[r.reading.market.state][0]) : chip("Not compared", "off")) },
    { title: "", cell: (r) => h("div", { class: "row" }, button("Open", () => { show(r); output.scrollIntoView({ block: "start", behavior: "smooth" }); }, "small"), can ? button("Delete", async () => { await api.remove(`/screenshots/${r.screenshot_id}`); await showEarlier(); toast("Deleted."); }, "small") : null) },
  ], rows, { empty: "No pictures yet.", caption: "Earlier pictures", cards: true }), { keep: true });

  const over = (on) => (event) => { event.preventDefault(); drop.classList.toggle("over", on); };
  drop.addEventListener("dragover", over(true));
  drop.addEventListener("dragleave", over(false));
  drop.addEventListener("drop", (event) => { over(false)(event); if (!take(event.dataTransfer.files)) toast("That is not a PNG, JPEG, or WebP picture.", "bad"); });
  const paste = (event) => { if (can && event.clipboardData?.files.length && take(event.clipboardData.files)) event.preventDefault(); };
  document.addEventListener("paste", paste);

  put(root, pageHead("Chart screenshot", "Upload a picture of a chart. It is measured, compared with real prices, and explained, and the three are kept apart. The picture is stored encrypted and is never used as price data."),
    h("div", { class: "stack" },
      can ? card("New picture", {}, h("form", { class: "upload", on: { submit: async (e) => { e.preventDefault(); try { await read(); } catch (error) { toast(error.message, "bad"); } } } },
        drop,
        h("div", { class: "stack" },
          h("div", { class: "fields" }, field("Instrument", chooser), field("Bar size", frame)),
          h("p", { class: "small muted" }, "Leave both as they are if the picture shows them. Green and red candles can be read. Line charts give only their words."),
          h("div", { class: "row" }, h("button", { type: "submit", class: "primary" }, "Read picture"), button("Only draw, without saving", annotate)))))
        : notice("", "Read-only account", "Your role cannot upload pictures."),
      output,
      card("Earlier pictures", { kind: "account" }, earlier)));
  await showEarlier();
  return () => { document.removeEventListener("paste", paste); shown.forEach((url) => URL.revokeObjectURL(url)); };
}
