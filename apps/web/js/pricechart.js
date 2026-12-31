// The price chart: two canvases, one for the picture and one for what follows the pointer.
// Drag to move, wheel or pinch to zoom, drag the price scale to stretch it, double-click to see everything.
// With the keyboard: arrows move the cross, Shift and arrows move the chart, + and - zoom, Home and End jump.
import { ticks } from "./charts.js";
import { amount, compact, day, h, num, price, put, table, when } from "./ui.js";

const SCALE = 68;
const FOOT = 24;
const MIN_BARS = 12;
const finite = (v) => v !== null && v !== undefined && Number.isFinite(v);
const FIB = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
export const TOOLS = { trend: 2, level: 1, box: 2, fib: 2, measure: 2 };

/** Heikin-Ashi bars: averages that smooth the picture. They are not traded prices. */
export function heikinAshi(bars) {
  let open = 0;
  let close = 0;
  return bars.map((b, i) => {
    const mean = (b.open + b.high + b.low + b.close) / 4;
    open = i ? (open + close) / 2 : (b.open + b.close) / 2;
    close = mean;
    return { ...b, open, close, high: Math.max(b.high, open, mean), low: Math.min(b.low, open, mean) };
  });
}

export function priceChart({ symbol, height = 460, label = "", onCross = null, onDraw = null, onTool = null } = {}) {
  const back = h("canvas", { "aria-hidden": "true" });
  const front = h("canvas", { class: "top-layer", tabindex: "0", role: "img" });
  const legend = h("div", { class: "legend-box" });
  const said = h("div", { class: "visually-hidden", "aria-live": "polite" });
  const area = h("div", { class: "canvas", style: { height: `${height}px` } }, back, front, legend, said);
  const rows = h("details", { class: "small" }, h("summary", null, "View as a table"));
  const node = h("div", { class: "pricechart" }, area, rows);
  const pen = back.getContext("2d");
  const top = front.getContext("2d");

  let source = [];
  let bars = [];
  let stamps = [];
  let step = 86400000;
  let daily = true;
  let extra = { lines: [], bands: [], levels: [], markers: [], panes: [] };
  let look = { style: "candles", log: false, volume: true };
  let view = { right: 0, span: 120 };
  let hand = null; // A price scale that the person stretched: { low, high } in the units of the scale.
  let width = 0;
  let tall = height;
  let dirty = 0;
  let cross = null; // { x, y, i }
  let tool = null;
  let started = null;
  let shapes = [];
  let chosen = null;
  let live = null;
  let fresh = true; // Nobody has moved the chart yet, so it follows the size of its place.
  let ink = {};

  const readInk = () => {
    const style = getComputedStyle(document.documentElement);
    ink = Object.fromEntries(["surface", "surface-2", "ink", "ink-2", "ink-3", "grid", "axis", "accent", "accent-ink", "gold", "rise", "fall", "series-1", "series-2", "series-3", "series-4", "series-5", "series-6", "series-7", "series-8", "border-strong", "warn", "bad", "good"].map((name) => [name, style.getPropertyValue(`--${name}`).trim()]));
    ink.font = style.getPropertyValue("--display").trim();
  };
  const faded = (name, alpha) => { const hex = (ink[name] || name).slice(1); return `rgba(${[0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(",")},${alpha})`; };

  // Where things are ----------------------------------------------------------------------------------------
  const plot = () => Math.max(60, width - SCALE);
  const panesTall = () => extra.panes.reduce((sum, p) => sum + p.height + 6, 0);
  const mainTall = () => Math.max(120, tall - FOOT - panesTall());
  const slot = () => plot() / view.span;
  const xOf = (i) => plot() - (view.right - i - 0.5) * slot();
  const iOf = (x) => Math.floor(view.right - (plot() - x) / slot());
  const up = (v) => (look.log ? Math.log(v) : v);
  const down = (v) => (look.log ? Math.exp(v) : v);
  let range = { low: 0, high: 1 };
  // On a narrow screen the legend is tall, so the prices begin below it instead of under it.
  let inset = 8;
  const priceTall = () => mainTall() - inset - 8;
  const yOf = (v) => inset + (1 - (up(v) - range.low) / (range.high - range.low)) * priceTall();
  const priceAt = (y) => down(range.low + (1 - (y - inset) / priceTall()) * (range.high - range.low));
  const visible = () => [Math.max(0, Math.floor(view.right - view.span)), Math.min(bars.length - 1, Math.ceil(view.right))];

  /** A place in time may lie between two bars, before the first, or after the last. */
  function indexAt(time) {
    if (!stamps.length) return 0;
    if (time <= stamps[0]) return (time - stamps[0]) / step;
    const end = stamps.length - 1;
    if (time >= stamps[end]) return end + (time - stamps[end]) / step;
    let low = 0;
    let high = end;
    while (high - low > 1) { const mid = (low + high) >> 1; if (stamps[mid] <= time) low = mid; else high = mid; }
    return low + (time - stamps[low]) / (stamps[high] - stamps[low]);
  }
  function timeAt(i) {
    if (!stamps.length) return 0;
    if (i <= 0) return stamps[0] + i * step;
    const end = stamps.length - 1;
    if (i >= end) return stamps[end] + (i - end) * step;
    const low = Math.floor(i);
    return stamps[low] + (i - low) * (stamps[low + 1] - stamps[low]);
  }

  function measure() {
    const [from, to] = visible();
    let low = Infinity;
    let high = -Infinity;
    const see = (v) => { if (finite(v)) { if (v < low) low = v; if (v > high) high = v; } };
    for (let i = from; i <= to; i += 1) {
      if (look.style === "line" || look.style === "area") see(bars[i].close); else { see(bars[i].high); see(bars[i].low); }
      for (const line of extra.lines) if (line.fit !== false) see(line.values[i]);
      for (const band of extra.bands) { see(band.low[i]); see(band.high[i]); }
    }
    for (const level of extra.levels) if (level.fit) see(level.price);
    if (live && to >= bars.length - 2) see(live.price);
    if (low === Infinity) { low = 0; high = 1; }
    if (look.log) low = Math.max(low, high * 1e-6);
    let [a, b] = [up(low), up(high)];
    const pad = (b - a) * 0.07 || Math.abs(b) * 0.01 || 1;
    // Volume sits at the foot of the prices, so they keep clear of it.
    a -= pad * (look.volume && hasVolume() ? 2.4 : 1);
    b += pad;
    range = hand || { low: a, high: b };
  }
  const hasVolume = () => bars.some((b) => b.volume > 0);

  // The picture ---------------------------------------------------------------------------------------------
  const line = (g, x1, y1, x2, y2) => { g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.stroke(); };
  function tag(g, y, text, fill, color) {
    g.font = `600 11px ${ink.font}`;
    const w = SCALE - 4;
    const at = Math.max(9, Math.min(mainTall() - 9, y));
    g.fillStyle = fill;
    g.beginPath();
    g.roundRect(plot() + 2, at - 9, w, 18, 3);
    g.fill();
    g.fillStyle = color;
    g.textAlign = "left";
    g.textBaseline = "middle";
    g.fillText(text, plot() + 8, at + 0.5);
  }

  function timeMarks(from, to) {
    const found = [];
    for (let i = Math.max(1, from); i <= to; i += 1) {
      const a = new Date(stamps[i - 1]);
      const b = new Date(stamps[i]);
      const part = (d, name) => (daily ? d[`getUTC${name}`]() : d[`get${name}`]());
      const weight = part(a, "FullYear") !== part(b, "FullYear") ? 5 : part(a, "Month") !== part(b, "Month") ? 4 : part(a, "Date") !== part(b, "Date") ? (daily ? 2 : 3) : part(a, "Hours") !== part(b, "Hours") ? 1 : 0;
      found.push([weight, i, b]);
    }
    const kept = [];
    const text = (weight, at) => at.toLocaleString("en-IN", { ...(weight === 5 ? { year: "numeric" } : weight === 4 ? { month: "short" } : weight >= 2 ? { day: "numeric", month: "short" } : { hour: "2-digit", minute: "2-digit", hour12: false }), ...(daily ? { timeZone: "UTC" } : {}) });
    for (const [weight, i, at] of found.sort((p, q) => q[0] - p[0] || q[1] - p[1])) {
      const x = xOf(i);
      if (x < 26 || x > plot() - 14 || kept.some((k) => Math.abs(k.x - x) < 74)) continue;
      kept.push({ x, text: text(weight, at), strong: weight >= 4 });
      if (kept.length > plot() / 74) break;
    }
    return kept;
  }

  function drawPane(pane, y0) {
    const [from, to] = visible();
    let [low, high] = pane.range || [Infinity, -Infinity];
    if (!pane.range) {
      const see = (v) => { if (finite(v)) { low = Math.min(low, v); high = Math.max(high, v); } };
      for (let i = from; i <= to; i += 1) { for (const l of pane.lines || []) see(l.values[i]); if (pane.bars) see(pane.bars.values[i]); }
      if (pane.bars) see(0);
      if (low === Infinity) return;
      const pad = (high - low) * 0.1 || 1;
      low -= pad;
      high += pad;
    }
    const y = (v) => y0 + (1 - (v - low) / (high - low)) * pane.height;
    pen.strokeStyle = ink["border-strong"];
    pen.lineWidth = 1;
    line(pen, 0, Math.round(y0 - 3) + 0.5, width, Math.round(y0 - 3) + 0.5);
    pen.font = `11px ${ink.font}`;
    pen.textBaseline = "middle";
    pen.textAlign = "left";
    for (const mark of pane.marks || ticks(low, high, 2)) {
      if (mark < low || mark > high) continue;
      pen.strokeStyle = pane.marks ? ink.axis : ink.grid;
      pen.setLineDash(pane.marks ? [4, 4] : []);
      line(pen, 0, Math.round(y(mark)) + 0.5, plot(), Math.round(y(mark)) + 0.5);
      pen.setLineDash([]);
      pen.fillStyle = ink["ink-3"];
      pen.fillText((pane.format || price)(mark), plot() + 8, y(mark));
    }
    pen.save();
    pen.beginPath();
    pen.rect(0, y0, plot(), pane.height);
    pen.clip();
    const w = Math.max(1, Math.floor(slot() * 0.62));
    if (pane.bars) for (let i = from; i <= to; i += 1) {
      const v = pane.bars.values[i];
      if (!finite(v)) continue;
      pen.fillStyle = faded(v >= 0 ? "rise" : "fall", 0.55);
      pen.fillRect(Math.round(xOf(i) - w / 2), Math.min(y(v), y(0)), w, Math.max(1, Math.abs(y(v) - y(0))));
    }
    for (const l of pane.lines || []) stroke(l, y, from, to);
    pen.restore();
    pen.font = `600 11px ${ink.font}`;
    pen.fillStyle = ink["ink-2"];
    pen.fillText(pane.title, 10, y0 + 9);
  }

  function stroke(item, y, from, to) {
    pen.strokeStyle = ink[item.color] || item.color;
    pen.lineWidth = item.width || 1.6;
    pen.setLineDash(item.dash ? [5, 4] : []);
    pen.lineJoin = "round";
    pen.beginPath();
    let on = false;
    for (let i = Math.max(0, from - 1); i <= Math.min(bars.length - 1, to + 1); i += 1) {
      const v = item.values[i];
      if (!finite(v)) { on = false; continue; }
      if (on) pen.lineTo(xOf(i), y(v)); else pen.moveTo(xOf(i), y(v));
      on = true;
    }
    pen.stroke();
    pen.setLineDash([]);
  }

  function paint() {
    if (!width || !bars.length) { pen.clearRect(0, 0, width, tall); return; }
    legendAt(cross?.i ?? bars.length - 1);
    inset = width < 560 ? Math.max(inset, Math.min(Math.round(mainTall() * 0.4), legend.offsetHeight + 10)) : 8;
    measure();
    const [from, to] = visible();
    const high = mainTall();
    pen.clearRect(0, 0, width, tall);
    // Scale and grid.
    const levels = look.log ? ticks(priceAt(high - 8), priceAt(8), Math.max(3, Math.round(high / 62))) : ticks(range.low, range.high, Math.max(3, Math.round(high / 62)));
    pen.lineWidth = 1;
    pen.font = `11px ${ink.font}`;
    pen.textBaseline = "middle";
    pen.textAlign = "left";
    for (const v of levels) {
      const y = Math.round(yOf(v)) + 0.5;
      if (y < 4 || y > high - 2 || (look.log && v <= 0)) continue;
      pen.strokeStyle = ink.grid;
      line(pen, 0, y, plot(), y);
      pen.fillStyle = ink["ink-3"];
      pen.fillText(price(v), plot() + 8, y);
    }
    const marks = timeMarks(from, to);
    pen.textAlign = "center";
    for (const mark of marks) {
      pen.strokeStyle = ink.grid;
      line(pen, Math.round(mark.x) + 0.5, 0, Math.round(mark.x) + 0.5, tall - FOOT);
      pen.fillStyle = mark.strong ? ink["ink-2"] : ink["ink-3"];
      pen.fillText(mark.text, mark.x, tall - FOOT / 2 + 1);
    }
    pen.strokeStyle = ink["border-strong"];
    line(pen, 0, tall - FOOT + 0.5, width, tall - FOOT + 0.5);
    // The name behind the prices.
    pen.fillStyle = faded("ink-3", document.documentElement.dataset.theme === "light" ? 0.07 : 0.1);
    pen.font = `700 ${Math.min(58, plot() / 9)}px ${ink.font}`;
    pen.fillText(symbol, plot() / 2, high / 2);

    pen.save();
    pen.beginPath();
    pen.rect(0, 0, plot(), high);
    pen.clip();
    const w = Math.max(1, Math.floor(slot() * 0.7));
    if (look.volume && hasVolume()) {
      let most = 0;
      for (let i = from; i <= to; i += 1) most = Math.max(most, bars[i].volume || 0);
      const room = high * 0.17;
      for (let i = from; i <= to; i += 1) {
        const v = ((bars[i].volume || 0) / (most || 1)) * room;
        pen.fillStyle = faded(bars[i].close >= bars[i].open ? "rise" : "fall", 0.24);
        pen.fillRect(Math.round(xOf(i) - w / 2), high - v, w, v);
      }
    }
    for (const band of extra.bands) {
      const edge = [];
      for (let i = Math.max(0, from - 1); i <= Math.min(bars.length - 1, to + 1); i += 1) if (finite(band.low[i]) && finite(band.high[i])) edge.push(i);
      if (edge.length < 2) continue;
      pen.beginPath();
      edge.forEach((i, k) => (k ? pen.lineTo(xOf(i), yOf(band.high[i])) : pen.moveTo(xOf(i), yOf(band.high[i]))));
      edge.reverse().forEach((i) => pen.lineTo(xOf(i), yOf(band.low[i])));
      pen.closePath();
      pen.fillStyle = faded(band.color, 0.09);
      pen.fill();
      stroke({ values: band.high, color: band.color, width: 1 }, yOf, from, to);
      stroke({ values: band.low, color: band.color, width: 1 }, yOf, from, to);
    }
    const names = [];
    for (const level of extra.levels) {
      const y = Math.round(yOf(level.price)) + 0.5;
      if (y < 0 || y > high) continue;
      pen.strokeStyle = ink[level.color] || ink["ink-3"];
      pen.setLineDash(level.solid ? [] : [6, 5]);
      pen.lineWidth = 1.2;
      line(pen, 0, y, plot(), y);
      pen.setLineDash([]);
      names.push({ y: Math.max(y - 9, legend.offsetHeight + 18), text: `${level.name} ${price(level.price)}`, color: ink[level.color] || ink["ink-2"] });
    }
    names.sort((a, b) => a.y - b.y);
    for (let i = 1; i < names.length; i += 1) names[i].y = Math.max(names[i].y, names[i - 1].y + 15);
    if (look.style === "line" || look.style === "area") {
      const closes = bars.map((b) => b.close);
      if (look.style === "area") {
        const shade = pen.createLinearGradient(0, 0, 0, high);
        shade.addColorStop(0, faded("accent", 0.3));
        shade.addColorStop(1, faded("accent", 0));
        const [a, b] = [Math.max(0, from - 1), Math.min(bars.length - 1, to + 1)];
        pen.beginPath();
        pen.moveTo(xOf(a), high);
        for (let i = a; i <= b; i += 1) pen.lineTo(xOf(i), yOf(closes[i]));
        pen.lineTo(xOf(b), high);
        pen.closePath();
        pen.fillStyle = shade;
        pen.fill();
      }
      stroke({ values: closes, color: "accent", width: 2 }, yOf, from, to);
    } else {
      pen.lineWidth = 1;
      for (let i = from; i <= to; i += 1) {
        const b = bars[i];
        const rising = b.close >= b.open;
        const tint = rising ? ink.rise : ink.fall;
        const x = Math.round(xOf(i)) + 0.5;
        // A bar that is not finished yet is drawn fainter, because it can still change.
        pen.globalAlpha = b.forming ? 0.6 : 1;
        pen.strokeStyle = tint;
        const [hi, lo, a, z] = [yOf(b.high), yOf(b.low), yOf(Math.max(b.open, b.close)), yOf(Math.min(b.open, b.close))];
        if (look.style === "bars") {
          line(pen, x, hi, x, lo);
          line(pen, x - w / 2, yOf(b.open), x, yOf(b.open));
          line(pen, x, yOf(b.close), x + w / 2, yOf(b.close));
          continue;
        }
        if (w < 2) { line(pen, x, hi, x, lo); continue; }
        if (w < 4) { line(pen, x, hi, x, lo); pen.fillStyle = tint; pen.fillRect(Math.round(x - w / 2), a, w, Math.max(1, z - a)); continue; }
        line(pen, x, hi, x, a);
        line(pen, x, z, x, lo);
        const left = Math.round(x - w / 2);
        // A rising bar is an outline and a falling one is solid, so the direction does not depend on colour.
        pen.fillStyle = rising ? faded("rise", 0.16) : tint;
        pen.fillRect(left, a, w, Math.max(1, z - a));
        if (rising) pen.strokeRect(left + 0.5, Math.round(a) + 0.5, w - 1, Math.max(1, Math.round(z - a) - 1));
      }
      pen.globalAlpha = 1;
    }
    for (const item of extra.lines) stroke(item, yOf, from, to);
    pen.font = `500 11px ${ink.font}`;
    pen.textAlign = "left";
    for (const name of names) {
      pen.fillStyle = faded("surface", 0.84);
      pen.fillRect(8, name.y - 8, pen.measureText(name.text).width + 8, 15);
      pen.fillStyle = name.color;
      pen.fillText(name.text, 12, name.y);
    }
    for (const mark of extra.markers) {
      const i = Math.round(indexAt(mark.time));
      if (i < from || i > to || !bars[i]) continue;
      const buy = mark.kind === "buy";
      const x = xOf(i);
      const y = buy ? yOf(bars[i].low) + 12 : yOf(bars[i].high) - 12;
      pen.fillStyle = buy ? ink.rise : ink.fall;
      pen.beginPath();
      if (buy) { pen.moveTo(x, y - 7); pen.lineTo(x + 6, y + 4); pen.lineTo(x - 6, y + 4); } else { pen.moveTo(x, y + 7); pen.lineTo(x + 6, y - 4); pen.lineTo(x - 6, y - 4); }
      pen.closePath();
      pen.fill();
    }
    for (const shape of shapes) drawShape(pen, shape, shape.id === chosen);
    pen.restore();

    // The newest price: a line across, a filled tag, and the time that is left of an unfinished bar.
    const newest = live?.price ?? bars.at(-1).close;
    const before = bars.at(-1).open;
    const y = yOf(newest);
    if (y > 0 && y < high) {
      const tint = newest >= before ? ink.rise : ink.fall;
      pen.strokeStyle = tint;
      pen.setLineDash([2, 3]);
      line(pen, 0, Math.round(y) + 0.5, plot(), Math.round(y) + 0.5);
      pen.setLineDash([]);
    }
    let y0 = high + 6;
    for (const pane of extra.panes) { drawPane(pane, y0); y0 += pane.height + 6; }
    if (y > 0 && y < high) tag(pen, y, price(newest), newest >= before ? ink.rise : ink.fall, document.documentElement.dataset.theme === "light" ? "#ffffff" : "#04110b");
  }

  function drawShape(g, shape, active) {
    const [x1, y1] = [xOf(indexAt(shape.a.time)), yOf(shape.a.price)];
    const [x2, y2] = shape.b ? [xOf(indexAt(shape.b.time)), yOf(shape.b.price)] : [x1, y1];
    g.strokeStyle = active ? ink.gold : ink.accent;
    g.fillStyle = active ? ink.gold : ink.accent;
    g.lineWidth = active ? 2 : 1.5;
    g.font = `500 11px ${ink.font}`;
    g.textBaseline = "middle";
    g.textAlign = "left";
    if (shape.kind === "level") {
      line(g, 0, y1, plot(), y1);
      g.fillText(price(shape.a.price), 10, y1 - 9);
    } else if (shape.kind === "trend") line(g, x1, y1, x2, y2);
    else if (shape.kind === "box") {
      g.save();
      g.globalAlpha = 0.12;
      g.fillRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
      g.restore();
      g.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
    } else if (shape.kind === "fib") {
      const [left, right] = [Math.min(x1, x2), Math.max(x1, x2)];
      for (const part of FIB) {
        const v = shape.b.price + (shape.a.price - shape.b.price) * part;
        g.globalAlpha = part === 0 || part === 1 ? 1 : 0.72;
        line(g, left, yOf(v), Math.max(right, left + 60), yOf(v));
        g.fillText(`${num(part * 100, 1)}%  ${price(v)}`, left + 4, yOf(v) - 8);
      }
      g.globalAlpha = 1;
    } else if (shape.kind === "measure") {
      const rising = shape.b.price >= shape.a.price;
      const tint = rising ? "rise" : "fall";
      g.fillStyle = faded(tint, 0.13);
      g.fillRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
      g.strokeStyle = ink[tint];
      line(g, x1, y1, x2, y1);
      line(g, x2, y1, x2, y2);
      const change = shape.b.price - shape.a.price;
      const text = `${rising ? "+" : "−"}${price(Math.abs(change))}  (${rising ? "+" : "−"}${num(Math.abs(change / shape.a.price) * 100, 2)}%)  ${Math.abs(Math.round(indexAt(shape.b.time) - indexAt(shape.a.time)))} bars`;
      const w = g.measureText(text).width + 14;
      const x = Math.max(4, Math.min(plot() - w - 4, (x1 + x2) / 2 - w / 2));
      const y = rising ? Math.max(14, y2 - 16) : Math.min(mainTall() - 14, y2 + 16);
      g.fillStyle = ink["surface-2"];
      g.fillRect(x, y - 10, w, 20);
      g.strokeRect(x, y - 10, w, 20);
      g.fillStyle = ink.ink;
      g.fillText(text, x + 7, y);
    }
    if (active) for (const [x, y] of shape.b ? [[x1, y1], [x2, y2]] : [[x1, y1]]) { g.beginPath(); g.arc(x, y, 4.5, 0, Math.PI * 2); g.fillStyle = ink.surface; g.fill(); g.strokeStyle = ink.gold; g.stroke(); }
  }

  const timeText = (at) => (daily ? day(at) : when(at));

  function legendAt(i) {
    const b = bars[i];
    if (!b) return put(legend);
    const before = bars[i - 1]?.close ?? b.open;
    const move = b.close - before;
    const kind = move >= 0 ? "up" : "down";
    // Averages are made of finished bars, so beside the unfinished one stands the value at the end of the line.
    const settled = (values) => values[i] ?? (b.forming ? values[i - 1] : null);
    put(legend, h("div", null, h("b", null, symbol), "  ", h("span", null, timeText(stamps[i])), ["open", "high", "low", "close"].map((k) => h("span", null, `${k[0].toUpperCase()} `, h("b", { class: kind }, price(b[k])))), h("span", { class: kind }, `${move >= 0 ? "▲" : "▼"} ${num(Math.abs((move / before) * 100), 2)}%`), b.forming ? h("span", null, "not finished yet") : null, b.volume > 0 ? h("span", null, `Vol ${compact(b.volume)}`) : null),
      extra.lines.length || extra.bands.length ? h("div", null, extra.lines.map((l) => h("span", { class: "line", data: { color: l.color } }, `${l.name} `, h("b", null, price(settled(l.values))))), extra.bands.map((l) => h("span", { class: "line", data: { color: l.color } }, l.name))) : null);
    for (const item of legend.querySelectorAll(".line")) item.style.setProperty("--tint", `var(--${item.dataset.color})`);
  }

  function paintTop() {
    top.clearRect(0, 0, width, tall);
    if (started && cross) {
      const b = { time: timeAt(iOf(cross.x) + 0), price: priceAt(cross.y) };
      drawShape(top, { kind: tool, a: started, b }, false);
    }
    if (!cross || !bars.length) return;
    const x = Math.round(xOf(cross.i)) + 0.5;
    top.strokeStyle = faded("ink-2", 0.65);
    top.lineWidth = 1;
    top.setLineDash([4, 4]);
    line(top, x, 0, x, tall - FOOT);
    if (cross.y !== null && cross.y < mainTall()) line(top, 0, Math.round(cross.y) + 0.5, plot(), Math.round(cross.y) + 0.5);
    top.setLineDash([]);
    if (cross.y !== null && cross.y < mainTall()) tag(top, cross.y, price(priceAt(cross.y)), ink["surface-2"], ink.ink);
    const text = timeText(stamps[Math.max(0, Math.min(bars.length - 1, cross.i))]);
    top.font = `600 11px ${ink.font}`;
    const w = top.measureText(text).width + 16;
    const left = Math.max(0, Math.min(plot() - w, x - w / 2));
    top.fillStyle = ink["surface-2"];
    top.beginPath();
    top.roundRect(left, tall - FOOT + 2, w, 20, 3);
    top.fill();
    top.fillStyle = ink.ink;
    top.textAlign = "center";
    top.textBaseline = "middle";
    top.fillText(text, left + w / 2, tall - FOOT / 2 + 1);
  }

  const refresh = (what = 2) => {
    const waiting = dirty;
    dirty = Math.max(dirty, what);
    if (!waiting) requestAnimationFrame(() => { const all = dirty === 2; dirty = 0; if (all) paint(); paintTop(); });
  };

  function resize() {
    const w = area.clientWidth;
    const t = area.clientHeight;
    if (!w || !t) return;
    const first = !width;
    width = w;
    tall = t;
    inset = 8;
    if (bars.length && fresh && first) fit(Math.min(bars.length, roomFor()));
    const scale = Math.min(3, devicePixelRatio || 1);
    for (const canvas of [back, front]) { canvas.width = Math.round(w * scale); canvas.height = Math.round(t * scale); canvas.getContext("2d").setTransform(scale, 0, 0, scale, 0, 0); }
    paint();
    paintTop();
  }

  // Moving about --------------------------------------------------------------------------------------------
  const room = () => Math.max(2, view.span * 0.06);
  /** How many bars a new chart shows: about seven pixels for each one. */
  const roomFor = () => Math.max(40, Math.round((width ? plot() : 700) / 7));
  function clampView() {
    view.span = Math.max(MIN_BARS, Math.min(Math.max(MIN_BARS, bars.length * 1.25), view.span));
    view.right = Math.max(Math.min(MIN_BARS, bars.length), Math.min(bars.length + view.span * 0.5, view.right));
  }
  function zoom(factor, x = plot()) {
    fresh = false;
    const anchor = view.right - (plot() - x) / slot();
    const before = view.span;
    view.span *= factor;
    view.span = Math.max(MIN_BARS, Math.min(Math.max(MIN_BARS, bars.length * 1.25), view.span));
    view.right = anchor + (view.right - anchor) * (view.span / before);
    clampView();
    refresh();
  }
  function pan(count) { fresh = false; view.right += count; clampView(); refresh(); }
  function fit(count = null) {
    hand = null;
    view.span = Math.max(MIN_BARS, count ?? bars.length);
    view.right = bars.length + room();
    view.span += room();
    refresh();
  }
  const place = (event) => { const box = front.getBoundingClientRect(); return [event.clientX - box.left, event.clientY - box.top]; };
  function pointAt(x, y) {
    cross = { x, y, i: Math.max(0, Math.min(bars.length - 1, iOf(x))) };
    onCross?.(stamps[cross.i], api);
    legendAt(cross.i);
    refresh(1);
  }
  function leave() { cross = null; onCross?.(null, api); legendAt(bars.length - 1); refresh(1); }

  const near = (x, y, x1, y1, x2, y2) => { const [dx, dy] = [x2 - x1, y2 - y1]; const t = Math.max(0, Math.min(1, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy || 1))); return Math.hypot(x - x1 - t * dx, y - y1 - t * dy); };
  function shapeAt(x, y) {
    for (const shape of [...shapes].reverse()) {
      const [x1, y1] = [xOf(indexAt(shape.a.time)), yOf(shape.a.price)];
      const [x2, y2] = shape.b ? [xOf(indexAt(shape.b.time)), yOf(shape.b.price)] : [x1, y1];
      if (shape.b && Math.hypot(x - x2, y - y2) < 9) return [shape, "b"];
      if (shape.kind !== "level" && Math.hypot(x - x1, y - y1) < 9) return [shape, "a"];
      if (shape.kind === "level" ? Math.abs(y - y1) < 6 : shape.kind === "trend" ? near(x, y, x1, y1, x2, y2) < 6 : x >= Math.min(x1, x2) - 4 && x <= Math.max(x1, x2) + 4 && y >= Math.min(y1, y2) - 4 && y <= Math.max(y1, y2) + 4) return [shape, "all"];
    }
    return null;
  }
  const kept = () => onDraw?.(shapes.filter((s) => s.kind !== "measure"));

  const fingers = new Map();
  let drag = null;
  front.addEventListener("pointerdown", (event) => {
    if (event.button) return;
    const [x, y] = place(event);
    front.setPointerCapture(event.pointerId);
    fingers.set(event.pointerId, [x, y]);
    if (fingers.size === 2) { const [a, b] = [...fingers.values()]; drag = { kind: "pinch", gap: Math.abs(a[0] - b[0]) || 1, span: view.span }; return; }
    if (tool && x < plot() && y < mainTall()) {
      const point = { time: timeAt(iOf(x)), price: priceAt(y) };
      shapes = shapes.filter((s) => s.kind !== "measure");
      if (TOOLS[tool] === 1) { shapes.push({ id: crypto.randomUUID(), kind: tool, a: point }); setTool(null); kept(); refresh(); return; }
      started = point;
      drag = { kind: "shape", x, y };
      return;
    }
    if (x >= plot() && y < mainTall()) { drag = { kind: "scale", y, low: range.low, high: range.high }; return; }
    const hit = shapeAt(x, y);
    if (hit) { chosen = hit[0].id; drag = { kind: "move", shape: hit[0], part: hit[1], x, y, from: structuredClone(hit[0]) }; refresh(); return; }
    if (chosen) { chosen = null; refresh(); }
    drag = { kind: "pan", x, y, right: view.right, low: range.low, high: range.high };
  });
  front.addEventListener("pointermove", (event) => {
    const [x, y] = place(event);
    if (fingers.has(event.pointerId)) fingers.set(event.pointerId, [x, y]);
    if (drag?.kind === "pinch" && fingers.size === 2) { const [a, b] = [...fingers.values()]; const gap = Math.max(20, Math.abs(a[0] - b[0])); zoom((drag.span * drag.gap) / gap / view.span, (a[0] + b[0]) / 2); return; }
    if (drag?.kind === "pan") {
      view.right = drag.right - (x - drag.x) / slot();
      clampView();
      if (hand) { const shift = ((y - drag.y) / priceTall()) * (drag.high - drag.low); hand = { low: drag.low + shift, high: drag.high + shift }; }
      refresh();
    } else if (drag?.kind === "scale") {
      const factor = Math.exp((y - drag.y) / 160);
      const middle = (drag.low + drag.high) / 2;
      hand = { low: middle - ((drag.high - drag.low) / 2) * factor, high: middle + ((drag.high - drag.low) / 2) * factor };
      refresh();
    } else if (drag?.kind === "move") {
      const [di, dp] = [iOf(x) - iOf(drag.x), [drag.y, y].map(priceAt)];
      const moved = (point) => ({ time: timeAt(indexAt(point.time) + di), price: point.price + dp[1] - dp[0] });
      if (drag.part !== "b") drag.shape.a = moved(drag.from.a);
      if (drag.shape.b && drag.part !== "a") drag.shape.b = moved(drag.from.b);
      refresh();
    }
    front.style.cursor = tool ? "crosshair" : x >= plot() ? "ns-resize" : drag?.kind === "pan" ? "grabbing" : shapeAt(x, y) ? "pointer" : "crosshair";
    if (x < plot()) pointAt(x, y); else if (cross) leave();
  });
  const release = (event) => {
    fingers.delete(event.pointerId);
    const [x, y] = place(event);
    if (drag?.kind === "shape" && started) {
      if (Math.hypot(x - drag.x, y - drag.y) > 6) {
        shapes.push({ id: crypto.randomUUID(), kind: tool, a: started, b: { time: timeAt(iOf(Math.min(plot(), x))), price: priceAt(Math.min(mainTall(), Math.max(0, y))) } });
        setTool(null);
        kept();
      }
      started = null;
      refresh();
    } else if (drag?.kind === "move") kept();
    drag = null;
    if (event.pointerType === "touch" && !fingers.size && event.type !== "pointermove") leave();
  };
  front.addEventListener("pointerup", release);
  front.addEventListener("pointercancel", release);
  front.addEventListener("pointerleave", () => { if (!drag) leave(); });
  front.addEventListener("wheel", (event) => {
    event.preventDefault();
    if (event.shiftKey || Math.abs(event.deltaX) > Math.abs(event.deltaY)) pan(((event.deltaX || event.deltaY) / 100) * Math.max(1, view.span / 14));
    else zoom(Math.exp(Math.max(-120, Math.min(120, event.deltaY)) / 520), place(event)[0]);
  }, { passive: false });
  front.addEventListener("dblclick", (event) => { if (place(event)[0] >= plot()) { hand = null; refresh(); } else fit(); });
  front.addEventListener("keydown", (event) => {
    if (!bars.length) return;
    const at = cross?.i ?? bars.length - 1;
    const far = event.key.startsWith("Page") ? 10 : 1;
    const way = { ArrowLeft: -1, ArrowRight: 1, PageUp: -1, PageDown: 1 }[event.key];
    if (way && event.shiftKey) pan(way * Math.max(1, view.span / 10));
    else if (way || event.key === "Home" || event.key === "End") {
      const i = event.key === "Home" ? 0 : event.key === "End" ? bars.length - 1 : Math.max(0, Math.min(bars.length - 1, at + way * far));
      if (xOf(i) < 0) view.right = i + view.span - 1;
      if (xOf(i) > plot()) view.right = i + 2;
      clampView();
      cross = { x: xOf(i), y: null, i };
      onCross?.(stamps[i], api);
      legendAt(i);
      const b = bars[i];
      said.textContent = `${timeText(stamps[i])}: open ${price(b.open)}, high ${price(b.high)}, low ${price(b.low)}, close ${price(b.close)}${b.volume ? `, volume ${amount(b.volume)}` : ""}`;
      refresh();
    } else if (event.key === "+" || event.key === "=") zoom(0.8);
    else if (event.key === "-") zoom(1.25);
    else if (event.key === "Escape") { if (tool) setTool(null); chosen = null; leave(); refresh(); return; }
    else if ((event.key === "Delete" || event.key === "Backspace") && chosen) removeChosen();
    else return;
    event.preventDefault();
  });
  front.addEventListener("blur", () => { if (cross && cross.y === null) leave(); });

  function setTool(name) { tool = name; started = null; onTool?.(name); refresh(1); }
  function removeChosen() { shapes = shapes.filter((s) => s.id !== chosen); chosen = null; kept(); refresh(); }

  rows.addEventListener("toggle", () => {
    if (!rows.open) return;
    while (rows.childNodes.length > 1) rows.lastChild.remove();
    const shown = bars.map((b, i) => ({ ...b, i })).slice(-250).reverse();
    rows.append(table([{ title: "Time", cell: (r) => timeText(stamps[r.i]) }, ...["open", "high", "low", "close"].map((k) => ({ title: k, right: true, cell: (r) => price(r[k]) })), { title: "Volume", right: true, cell: (r) => (r.volume > 0 ? amount(r.volume) : "–") }, ...extra.lines.map((l) => ({ title: l.name, right: true, minor: true, cell: (r) => price(l.values[r.i]) }))], shown, { caption: `${symbol} prices`, tall: true }));
  });

  const sized = new ResizeObserver(resize);
  const themed = () => { readInk(); refresh(); };
  sized.observe(area);
  window.addEventListener("themechange", themed);
  // Text on a canvas is drawn with the fonts that are there, so it is drawn again once they have arrived.
  document.fonts?.ready.then(() => refresh());
  readInk();

  const api = {
    node,
    /** ``candles`` are completed bars, oldest first. ``keep`` leaves the view where the person moved it. */
    setBars(candles, { timeframe = "D1", keep = false } = {}) {
      const grew = candles.length - bars.length;
      source = candles;
      bars = look.style === "heikin" ? heikinAshi(candles) : candles;
      stamps = candles.map((c) => new Date(c.timestamp).getTime());
      daily = ["D1", "W1", "MN1"].includes(timeframe);
      step = stamps.length > 1 ? Math.max(60000, (stamps.at(-1) - stamps[0]) / (stamps.length - 1)) : 86400000;
      live = null;
      if (keep && grew >= 0 && view.right) { if (view.right >= bars.length - grew) view.right += grew; } else { fresh = true; fit(Math.min(candles.length, roomFor())); }
      front.setAttribute("aria-label", `${label || `${symbol} price chart`}, ${candles.length} bars from ${timeText(stamps[0])} to ${timeText(stamps.at(-1))}. Use the arrow keys to read them.`);
      clampView();
      refresh();
    },
    setExtras(next) { extra = { ...extra, ...next }; inset = 8; refresh(); },
    setLook(next) {
      const was = look.style;
      look = { ...look, ...next };
      if (next.log !== undefined) hand = null;
      if (was !== look.style) bars = look.style === "heikin" ? heikinAshi(source) : source;
      refresh();
    },
    setShapes(list) { shapes = [...(list || [])]; chosen = null; refresh(); },
    clearShapes() { shapes = []; chosen = null; kept(); refresh(); },
    removeChosen,
    hasChosen: () => Boolean(chosen),
    setTool,
    /** A newer price: it moves the unfinished bar, when there is one, and the line across the chart. */
    live(value) {
      if (!finite(value) || !bars.length) return;
      live = { price: value };
      const last = source.at(-1);
      if (last.forming) {
        source = [...source.slice(0, -1), { ...last, close: value, high: Math.max(last.high, value), low: Math.min(last.low, value) }];
        bars = look.style === "heikin" ? heikinAshi(source) : source;
      }
      refresh();
    },
    /** Show the cross at a time, because another chart of the same workspace points there. */
    crossAt(time) {
      if (time === null || !stamps.length) { cross = null; legendAt(bars.length - 1); return refresh(1); }
      const i = Math.max(0, Math.min(bars.length - 1, Math.round(indexAt(time))));
      cross = { x: xOf(i), y: null, i };
      legendAt(i);
      return refresh(1);
    },
    fit,
    zoom,
    pan,
    size: () => bars.length,
    look: () => ({ ...look }),
    view: () => ({ ...view, bars: bars.length, low: range.low, high: range.high }),
    picture() {
      const out = document.createElement("canvas");
      out.width = back.width;
      out.height = back.height;
      const g = out.getContext("2d");
      g.fillStyle = ink.surface;
      g.fillRect(0, 0, out.width, out.height);
      g.drawImage(back, 0, 0);
      return new Promise((resolve) => out.toBlob(resolve, "image/png"));
    },
    stop() { sized.disconnect(); window.removeEventListener("themechange", themed); },
  };
  return api;
}
