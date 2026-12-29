// Charts drawn as SVG: one scale per panel, a crosshair with every value, arrow keys, and a table view.
import { day, h, num, price, put, s, table } from "./ui.js";

const finite = (v) => v !== null && v !== undefined && Number.isFinite(v);

function ticks(low, high, count) {
  const rough = (high - low || Math.abs(high) || 1) / count;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((v) => v >= rough * 0.999);
  const out = [];
  for (let v = Math.ceil(low / step - 1e-9) * step; v <= high + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  return out;
}

const color = (name) => `var(--${name})`;

function extent(panel) {
  const values = [];
  if (panel.candles) for (const c of panel.candles) values.push(c.high, c.low);
  for (const line of panel.lines || []) for (const v of line.values) if (finite(v)) values.push(v);
  for (const band of panel.bands || []) for (const v of [...band.low, ...band.high]) if (finite(v)) values.push(v);
  if (panel.bars) for (const v of panel.bars.values) if (finite(v)) values.push(v);
  for (const r of panel.references || []) if (r.fit !== false) values.push(r.value);
  let low = Infinity;
  let high = -Infinity;
  for (const v of values) {
    if (v < low) low = v;
    if (v > high) high = v;
  }
  if (low === Infinity) return [0, 1];
  if (panel.range) return panel.range;
  if (panel.bars) low = Math.min(0, low);
  const pad = (high - low) * 0.06 || Math.abs(high) * 0.01 || 1;
  return [panel.bars && low === 0 ? 0 : low - pad, high + pad];
}

/**
 * A chart of one or more panels that share a time axis.
 * panel = { height, format, candles, lines: [{name, color, values, dash}], bars: {name, values, color}, bands, references }
 */
export function chart({ label, times, panels, timeFormat = day, columns = null }) {
  const count = times.length;
  if (!count) return h("p", { class: "empty" }, "There is nothing to draw yet.");
  // Bands of one color lie on top of each other, so an inner one looks darker. The legend shows them as they look.
  const shade = (band, i, all) => ({ ...band, shade: Math.round(100 * (1 - 0.88 ** all.slice(0, i + 1).filter((b) => b.color === band.color).length)) });
  const named = panels.flatMap((p) => [...(p.lines || []), ...(p.bands || []).map(shade)]);
  const legend = named.length > 1 || panels.some((p) => p.candles && named.length)
    ? h("div", { class: "legend" }, named.map((line) => h("span", null, h("i", line.shade ? { class: "area", style: { backgroundColor: `color-mix(in srgb, ${color(line.color)} ${line.shade}%, transparent)`, borderColor: color(line.color) } } : { style: { borderTopColor: color(line.color), borderTopStyle: line.dash ? "dashed" : "solid" } }), line.name)))
    : null;
  const plot = h("div", { style: { position: "relative" } });
  const tip = h("div", { class: "tip" });
  tip.hidden = true;
  let cursor = null;
  let at = null;
  let geometry = null;

  function draw() {
    const width = Math.max(260, plot.clientWidth || 640);
    const left = 6;
    const right = 66;
    const top = 8;
    const gap = 16;
    const inner = width - left - right;
    const tall = panels.reduce((sum, p) => sum + p.height, 0) + gap * (panels.length - 1);
    const height = top + tall + 24;
    const x = (i) => left + ((i + 0.5) / count) * inner;
    const slot = inner / count;
    const svg = s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": label, tabindex: "0" });
    let y0 = top;
    for (const panel of panels) {
      const [low, high] = extent(panel);
      const y = (v) => y0 + panel.height - ((v - low) / (high - low)) * panel.height;
      for (const value of ticks(low, high, Math.max(2, Math.round(panel.height / 55)))) {
        svg.append(s("line", { class: "gridline", x1: left, x2: left + inner, y1: y(value), y2: y(value) }));
        svg.append(s("text", { class: "tick", x: left + inner + 6, y: y(value) + 4 }, (panel.format || price)(value)));
      }
      if (panel.title) svg.append(s("text", { class: "tick", x: left + 2, y: y0 + 10 }, panel.title));
      for (const band of panel.bands || []) {
        const upper = [];
        const lower = [];
        band.high.forEach((v, i) => { if (finite(v) && finite(band.low[i])) { upper.push(`${x(i)},${y(v)}`); lower.unshift(`${x(i)},${y(band.low[i])}`); } });
        if (upper.length) svg.append(s("path", { d: `M${upper.join("L")}L${lower.join("L")}Z`, style: { fill: color(band.color), opacity: 0.12 } }));
      }
      if (panel.bars) {
        const wide = Math.max(1, Math.min(24, slot * 0.7));
        panel.bars.values.forEach((v, i) => {
          if (!finite(v) || v === 0) return;
          const a = y(Math.max(v, 0));
          const b = y(Math.min(v, 0));
          const tint = panel.bars.colorOf ? panel.bars.colorOf(v, i) : panel.bars.color;
          svg.append(s("rect", { x: x(i) - wide / 2, y: a, width: wide, height: Math.max(1, b - a), rx: wide > 5 ? 2 : 0, style: { fill: color(tint), opacity: panel.bars.opacity ?? 0.55 } }));
        });
      }
      if (panel.candles) {
        const wide = Math.max(1, Math.min(14, slot * 0.66));
        panel.candles.forEach((c, i) => {
          const up = c.close >= c.open;
          const tint = color(up ? "series-6" : "series-8");
          const a = y(Math.max(c.open, c.close));
          const b = y(Math.min(c.open, c.close));
          svg.append(s("line", { x1: x(i), x2: x(i), y1: y(c.high), y2: y(c.low), style: { stroke: tint, strokeWidth: 1 } }));
          // Rising bars are hollow and falling ones are filled, so the direction does not depend on colour.
          svg.append(s("rect", { x: x(i) - wide / 2, y: a, width: wide, height: Math.max(1, b - a), style: { fill: up && wide > 3 ? "var(--surface)" : tint, stroke: tint, strokeWidth: 1 } }));
        });
      }
      for (const reference of panel.references || []) {
        if (reference.value < low || reference.value > high) continue;
        svg.append(s("line", { class: "reference", x1: left, x2: left + inner, y1: y(reference.value), y2: y(reference.value) }));
      }
      for (const line of panel.lines || []) {
        let path = "";
        let pen = false;
        line.values.forEach((v, i) => {
          if (!finite(v)) { pen = false; return; }
          path += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
          pen = true;
        });
        if (path) svg.append(s("path", { d: path, style: { fill: "none", stroke: color(line.color), strokeWidth: 2, strokeLinejoin: "round", strokeDasharray: line.dash ? "5 4" : "none" } }));
      }
      for (const reference of panel.references || []) {
        if (reference.value < low || reference.value > high) continue;
        svg.append(s("text", { class: "tick halo", x: left + 4, y: y(reference.value) - 5 }, `${reference.name} ${(panel.format || price)(reference.value)}`));
      }
      y0 += panel.height + gap;
    }
    const base = top + tall;
    svg.append(s("line", { class: "axisline", x1: left, x2: left + inner, y1: base, y2: base }));
    const labels = Math.max(2, Math.min(count, Math.floor(inner / 110)));
    for (let k = 0; k < labels; k += 1) {
      const i = Math.min(count - 1, Math.round(((k + 0.5) / labels) * count - 0.5));
      svg.append(s("text", { class: "tick", x: x(i), y: base + 17, "text-anchor": "middle" }, timeFormat(times[i])));
    }
    cursor = s("line", { class: "cursor", x1: 0, x2: 0, y1: top, y2: base, visibility: "hidden" });
    svg.append(cursor);
    geometry = { width, left, inner, x };
    svg.addEventListener("pointermove", (event) => {
      const box = svg.getBoundingClientRect();
      show(Math.floor(((event.clientX - box.left - left) / inner) * count));
    });
    svg.addEventListener("pointerleave", hide);
    svg.addEventListener("blur", hide);
    svg.addEventListener("focus", () => { if (svg.matches(":focus-visible")) show(at ?? count - 1); });
    svg.addEventListener("keydown", (event) => {
      const move = { ArrowLeft: -1, ArrowRight: 1, PageUp: -10, PageDown: 10 }[event.key];
      if (move) { event.preventDefault(); show((at ?? count - 1) + move); }
      else if (event.key === "Home") { event.preventDefault(); show(0); }
      else if (event.key === "End") { event.preventDefault(); show(count - 1); }
      else if (event.key === "Escape") hide();
    });
    put(plot, svg, tip);
  }

  function rowsAt(i) {
    const rows = [];
    for (const panel of panels) {
      const format = panel.tipFormat || panel.format || price;
      if (panel.candles) {
        const c = panel.candles[i];
        rows.push(["Open", format(c.open)], ["High", format(c.high)], ["Low", format(c.low)], ["Close", format(c.close)]);
      }
      for (const line of panel.lines || []) if (finite(line.values[i])) rows.push([line.name, format(line.values[i])]);
      for (const band of panel.bands || []) if (finite(band.low[i])) rows.push([band.name, `${format(band.low[i])} to ${format(band.high[i])}`]);
      if (panel.bars && finite(panel.bars.values[i])) rows.push([panel.bars.name, format(panel.bars.values[i])]);
    }
    return rows;
  }

  function show(i) {
    at = Math.max(0, Math.min(count - 1, i));
    const x = geometry.x(at);
    cursor.setAttribute("x1", x);
    cursor.setAttribute("x2", x);
    cursor.setAttribute("visibility", "visible");
    put(tip, h("div", { class: "when" }, timeFormat(times[at])), rowsAt(at).map(([name, value]) => h("div", null, h("span", null, name), h("b", null, value))));
    tip.hidden = false;
    const wide = tip.offsetWidth;
    const place = x + 14 + wide > geometry.width - 60 ? x - 14 - wide : x + 14;
    tip.style.left = `${Math.max(0, place)}px`;
    tip.style.top = "10px";
  }
  function hide() {
    tip.hidden = true;
    cursor?.setAttribute("visibility", "hidden");
  }

  const rows = h("details", { class: "small" }, h("summary", null, "View as a table"));
  rows.addEventListener("toggle", () => {
    if (!rows.open || rows.childNodes.length > 1) return;
    const names = columns || rowsAt(count - 1).map(([name]) => name);
    const shown = [...times.keys()].reverse().slice(0, 250).map((i) => ({ i, cells: Object.fromEntries(rowsAt(i)) }));
    rows.append(table([{ title: "Time", cell: (r) => timeFormat(times[r.i]) }, ...names.map((name) => ({ title: name, right: true, cell: (r) => r.cells[name] ?? "–" }))], shown, { caption: label }));
  });
  const figure = h("figure", { class: "chart" }, legend, plot, h("figcaption", null, rows));
  let last = 0;
  new ResizeObserver(() => {
    const width = plot.clientWidth;
    if (width && Math.abs(width - last) > 1) { last = width; draw(); }
  }).observe(plot);
  return figure;
}

/** Candles with optional overlays, a volume panel, and one indicator panel. */
export function priceChart({ symbol, candles, overlays = [], bands = [], references = [], indicator = null, timeFormat = day, height = 320 }) {
  const panels = [{ height, candles, lines: overlays, bands, references, format: price }];
  if (candles.some((c) => c.volume > 0)) {
    panels.push({ height: 60, title: "Volume", bars: { name: "Volume", values: candles.map((c) => c.volume), color: "series-1", opacity: 0.45 }, format: (v) => Number(v).toLocaleString("en-IN", { notation: "compact" }) });
  }
  if (indicator) panels.push(indicator);
  return chart({ label: `${symbol} price chart`, times: candles.map((c) => c.timestamp), panels, timeFormat });
}

export function lineChart({ label, times, lines, format = (v) => num(v), height = 220, references = [], bands = [], timeFormat = day }) {
  return chart({ label, times, timeFormat, panels: [{ height, lines, bands, references, format }] });
}

/** Horizontal bars for comparing a few named amounts. */
export function bars(rows, { format = (v) => num(v), max = null, tint = "series-1", empty = "Nothing to compare yet." } = {}) {
  if (!rows.length) return h("p", { class: "empty" }, empty);
  const top = max ?? Math.max(...rows.map((r) => Math.abs(r.value)), 1e-12);
  return h("div", { class: "stack" }, rows.map((r) => h(
    "div", null,
    h("div", { class: "row spread small" }, h("span", null, r.name), h("b", { class: "num" }, format(r.value))),
    h("div", { class: "meter", title: `${r.name}: ${format(r.value)}` }, h("i", { style: { width: `${Math.min(100, (Math.abs(r.value) / top) * 100)}%`, background: color(r.value < 0 ? "series-8" : r.tint || tint) } })),
  )));
}

export function meter(label, used, limit, format) {
  const portion = limit > 0 ? used / limit : 0;
  const state = portion >= 1 ? "bad" : portion >= 0.75 ? "warn" : "";
  const words = portion >= 1 ? "limit reached" : portion >= 0.75 ? "close to the limit" : "within the limit";
  return h(
    "div", null,
    h("div", { class: "row spread small" }, h("span", null, label), h("span", { class: "num" }, `${format(used)} of ${format(limit)}, ${words}`)),
    h("div", { class: `meter ${state}`, role: "meter", "aria-label": label, "aria-valuemin": "0", "aria-valuemax": String(limit), "aria-valuenow": String(used) }, h("i", { style: { width: `${Math.min(100, Math.max(0, portion * 100))}%` } })),
  );
}
