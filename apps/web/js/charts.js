// Charts drawn as SVG: one scale per panel, a crosshair with every value, arrow keys, and a table view.
import { day, h, num, price, put, s, table } from "./ui.js";

const finite = (v) => v !== null && v !== undefined && Number.isFinite(v);
let shades = 0;

/** Round steps between two values. */
export function ticks(low, high, count) {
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
        if (path && line.area && !path.slice(1).includes("M")) {
          const id = `shade-${(shades += 1)}`;
          const known = [...line.values.keys()].filter((i) => finite(line.values[i]));
          svg.append(s("defs", null, s("linearGradient", { id, x1: 0, y1: 0, x2: 0, y2: 1 }, s("stop", { offset: 0, style: { stopColor: color(line.color), stopOpacity: 0.34 } }), s("stop", { offset: 1, style: { stopColor: color(line.color), stopOpacity: 0 } }))));
          svg.append(s("path", { d: `${path}L${x(known.at(-1)).toFixed(1)},${y0 + panel.height}L${x(known[0]).toFixed(1)},${y0 + panel.height}Z`, style: { fill: `url(#${id})` } }));
        }
        if (path) svg.append(s("path", { d: path, style: { fill: "none", stroke: color(line.color), strokeWidth: 2, strokeLinejoin: "round", strokeDasharray: line.dash ? "5 4" : "none" } }));
        if (path && line.area) {
          const end = line.values.findLastIndex(finite);
          svg.append(s("circle", { cx: x(end), cy: y(line.values[end]), r: 4, style: { fill: color(line.color), stroke: "var(--surface)", strokeWidth: 2 } }));
        }
      }
      for (const reference of panel.references || []) {
        if (reference.value < low || reference.value > high) continue;
        svg.append(s("text", { class: "tick halo", x: left + 4, y: y(reference.value) - 5 }, `${reference.name} ${(panel.format || price)(reference.value)}`));
      }
      y0 += panel.height + gap;
    }
    const base = top + tall;
    svg.append(s("line", { class: "axisline", x1: left, x2: left + inner, y1: base, y2: base }));
    // A label with the hour is longer than one with the day alone.
    const longest = Math.max(...[0, count >> 1, count - 1].map((i) => String(timeFormat(times[i])).length));
    const labels = Math.max(2, Math.min(count, Math.floor(inner / Math.max(110, 6 * longest + 20))));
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

/** A small path of prices without axes, for tables and the price tape. Its colour says up or down, and so does its end. */
export function spark(values, { width = 96, height = 28, area = true } = {}) {
  const known = (values || []).filter(finite);
  if (known.length < 2) return h("span", { class: "faint" }, "–");
  const low = Math.min(...known);
  const high = Math.max(...known);
  const x = (i) => 1.5 + (i / (known.length - 1)) * (width - 5);
  const y = (v) => 2.5 + (1 - (v - low) / (high - low || 1)) * (height - 5);
  const path = known.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const tint = color(known.at(-1) >= known[0] ? "rise" : "fall");
  const id = `shade-${(shades += 1)}`;
  return s("svg", { width, height, viewBox: `0 0 ${width} ${height}`, "aria-hidden": "true" },
    area ? [s("defs", null, s("linearGradient", { id, x1: 0, y1: 0, x2: 0, y2: 1 }, s("stop", { offset: 0, style: { stopColor: tint, stopOpacity: 0.3 } }), s("stop", { offset: 1, style: { stopColor: tint, stopOpacity: 0 } }))), s("path", { d: `${path}L${x(known.length - 1).toFixed(1)},${height}L1.5,${height}Z`, style: { fill: `url(#${id})` } })] : null,
    s("path", { d: path, style: { fill: "none", stroke: tint, strokeWidth: 1.6, strokeLinejoin: "round" } }),
    s("circle", { cx: x(known.length - 1), cy: y(known.at(-1)), r: 2, style: { fill: tint } }));
}

/** How much of a limit is used, as a dial. The word below it says the same without colour. */
export function gauge(label, used, limit, format) {
  const portion = limit > 0 && finite(used) ? Math.max(0, used / limit) : 0;
  const state = portion >= 1 ? "bad" : portion >= 0.75 ? "warn" : "accent";
  const words = !finite(used) ? "not known" : portion >= 1 ? "limit reached" : portion >= 0.75 ? "close to the limit" : "within the limit";
  const [cx, cy, r] = [60, 58, 46];
  const at = (part, radius) => { const a = Math.PI * (0.8 + 1.4 * part); return [cx + Math.cos(a) * radius, cy + Math.sin(a) * radius]; };
  const arc = (from, to) => { const [x1, y1] = at(from, r); const [x2, y2] = at(to, r); return `M${x1.toFixed(2)},${y1.toFixed(2)}A${r},${r} 0 ${1.4 * (to - from) > 1 ? 1 : 0} 1 ${x2.toFixed(2)},${y2.toFixed(2)}`; };
  const marks = Array.from({ length: 21 }, (_, i) => { const [x1, y1] = at(i / 20, r + 7); const [x2, y2] = at(i / 20, r + (i % 5 ? 9.5 : 12)); return s("line", { x1, y1, x2, y2, style: { stroke: i / 20 >= 0.75 ? "var(--warn)" : "var(--axis)", strokeWidth: 1.2 } }); });
  return h("div", { class: "gauge", role: "meter", "aria-label": label, "aria-valuemin": "0", "aria-valuemax": String(limit), "aria-valuenow": String(finite(used) ? used : 0), "aria-valuetext": `${format(used)} of ${format(limit)}, ${words}` },
    s("svg", { viewBox: "0 0 120 98", "aria-hidden": "true" }, marks,
      s("path", { d: arc(0, 1), style: { fill: "none", stroke: "var(--surface-3)", strokeWidth: 8, strokeLinecap: "round" } }),
      portion > 0 ? s("path", { d: arc(0, Math.max(0.004, Math.min(1, portion))), style: { fill: "none", stroke: color(state), strokeWidth: 8, strokeLinecap: "round" } }) : null,
      s("text", { x: cx, y: cy + 6, "text-anchor": "middle", style: { fill: "var(--ink)", font: "600 19px var(--display)" } }, format(used))),
    h("div", { class: "small" }, label), h("div", { class: "small faint" }, `limit ${format(limit)}`),
    portion >= 0.75 ? h("div", { class: `small ${portion >= 1 ? "down" : ""}` }, words) : null);
}

/** Rectangles whose areas follow the weights, as close to squares as they get (Bruls, Huizing, van Wijk). */
export function squarify(weights, width, height) {
  const total = weights.reduce((a, b) => a + b, 0) || 1;
  const areas = weights.map((v) => (v / total) * width * height);
  const out = [];
  let [x, y, w, d] = [0, 0, width, height];
  let i = 0;
  while (i < areas.length) {
    const side = Math.min(w, d);
    let row = [areas[i]];
    let sum = areas[i];
    const worst = (list, all) => Math.max(...list.map((a) => Math.max((side * side * a) / (all * all), (all * all) / (side * side * a))));
    while (i + row.length < areas.length && worst([...row, areas[i + row.length]], sum + areas[i + row.length]) <= worst(row, sum)) { sum += areas[i + row.length]; row = [...row, areas[i + row.length]]; }
    const thick = sum / side;
    let along = 0;
    for (const a of row) {
      const long = a / thick;
      out.push(w >= d ? [x, y + along, thick, long] : [x + along, y, long, thick]);
      along += long;
    }
    if (w >= d) { x += thick; w -= thick; } else { y += thick; d -= thick; }
    i += row.length;
  }
  return out;
}

const mix = (a, b, t) => `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * t)).join(",")})`;
const [FALL, FLAT, RISE] = [[168, 34, 54], [52, 68, 94], [10, 122, 75]];
/** Red for a fall, grey-blue for no change, green for a rise. White text stays readable on each. */
export const changeColor = (value, most) => { const t = Math.max(-1, Math.min(1, value / most)); return t < 0 ? mix(FLAT, FALL, -t) : mix(FLAT, RISE, t); };

/** A table of numbers with a colour behind each one. ``values[row][column]`` may be null where a pair makes no sense. */
export function matrix({ label, across, down, columns, rows, values, chosen = null, format = (v) => num(v), most = null }) {
  const known = values.flat().filter(finite);
  const top = most ?? Math.max(...known.map(Math.abs), 1e-9);
  const isChosen = (c, r) => chosen && c === chosen[0] && r === chosen[1];
  return h("div", { class: "table", tabindex: "0", role: "region", "aria-label": label }, h("table", { class: "heat" },
    h("caption", { class: "visually-hidden" }, label),
    h("thead", null, h("tr", null, h("th", { scope: "col", class: "small faint" }, `${down} ↓  ${across} →`), columns.map((c) => h("th", { scope: "col", class: "right num" }, String(c))))),
    h("tbody", null, rows.map((r, i) => h("tr", null, h("th", { scope: "row", class: "num" }, String(r)), columns.map((c, j) => {
      const value = values[i][j];
      if (!finite(value)) return h("td", { class: "none", title: "These two settings do not fit together" }, "–");
      return h("td", { class: isChosen(c, r) ? "chosen" : null, title: `${across} ${c}, ${down} ${r}: ${format(value)}${isChosen(c, r) ? " (in use)" : ""}`, style: { background: changeColor(value, top) } }, format(value));
    }))))));
}

/** A map of tiles: the area is the weight, the colour is the change, and each tile says its change as a number. */
export function heatmap(items, { height = 260, most = 3, label = "Changes of the day" } = {}) {
  if (!items.length) return h("p", { class: "empty" }, "No changes to show yet.");
  const box = h("div", { class: "tiles", role: "group", "aria-label": label, style: { height: `${height}px` } });
  let last = 0;
  const draw = () => {
    const width = box.clientWidth;
    if (!width || Math.abs(width - last) < 2) return;
    last = width;
    const sorted = [...items].sort((a, b) => b.weight - a.weight);
    const places = squarify(sorted.map((i) => i.weight), width, height);
    put(box, sorted.map((item, i) => {
      const [x, y, w, d] = places[i];
      const text = Math.max(10, Math.min(21, Math.sqrt(w * d) / 6.500));
      const change = `${item.change > 0 ? "+" : item.change < 0 ? "−" : ""}${num(Math.abs(item.change), 2)}%`;
      return h("a", { href: item.href, title: `${item.title || item.name}: ${change}`, "aria-label": `${item.title || item.name}: ${change}`, style: { left: `${x + 1}px`, top: `${y + 1}px`, width: `${Math.max(0, w - 2)}px`, height: `${Math.max(0, d - 2)}px`, background: changeColor(item.change, most) } },
        w > 34 && d > 20 ? h("b", { style: { fontSize: `${text}px` } }, item.name) : null, w > 44 && d > 40 ? h("span", { style: { fontSize: `${Math.max(10, text * 0.72)}px` } }, change) : null);
    }));
  };
  new ResizeObserver(draw).observe(box);
  return h("div", null, box, h("div", { class: "scale", "aria-hidden": "true" }, `−${most}% and less`, h("i", { style: { background: `linear-gradient(90deg, ${changeColor(-most, most)}, ${changeColor(0, most)}, ${changeColor(most, most)})` } }), `+${most}% and more`));
}

/** One day of the world's exchanges: when each is open, with a mark for now. */
export function dayBand({ now, venues }) {
  const at = new Date(now).getTime();
  const from = at - 6 * 3600e3;
  const wide = 24 * 3600e3;
  const clock = (value, zone) => new Date(value).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: zone });
  const until = (value) => { const m = Math.max(0, Math.round((new Date(value).getTime() - at) / 60000)); return m < 60 ? `${m} min` : m < 2880 ? `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}` : `${Math.round(m / 1440)} days`; };
  const mine = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return h("div", { class: "band" }, venues.map((v) => {
    const parts = v.never_closes ? [[from, from + wide]] : v.sessions.map((x) => [new Date(x.open).getTime(), new Date(x.close).getTime()]).filter(([a, b]) => b > from && a < from + wide);
    const text = v.never_closes ? "Always open" : v.is_open ? `Closes in ${until(v.closes_at)}` : v.next_open ? `Opens in ${until(v.next_open)}` : "Closed";
    const title = `${v.name}: ${v.is_open ? "open" : "closed"}${v.holiday_today ? `, holiday today (${v.holiday_today})` : ""}. ${parts.map(([a, b]) => `${clock(a, mine)} to ${clock(b, mine)} on your clock`).join(", ")}`;
    return [h("span", { class: "city", title }, h("span", { class: `lamp ${v.is_open ? "on" : ""}` }), v.city),
      h("span", { class: "lane", title, "aria-hidden": "true" }, parts.map(([a, b]) => h("i", { class: a <= at && b > at ? "on" : "", style: { left: `${Math.max(0, ((a - from) / wide) * 100)}%`, right: `${Math.max(0, 100 - ((b - from) / wide) * 100)}%` } })), h("u", { style: { left: "25%" } })),
      h("span", { class: "state" }, v.holiday_today && !v.is_open ? "Holiday" : text)];
  }));
}
