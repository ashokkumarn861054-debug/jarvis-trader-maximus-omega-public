// The report on one chart picture. What was measured, what it may mean, and what real prices say stay apart.
import { button, card, check, chip, dataClass, day, facts, h, money, notice, num, pct, price, put, s, sourceName, table, tabs, when, words } from "./ui.js";

const STATE = { agrees: ["good", "Agrees with real prices"], partly: ["warn", "Agrees, except for some candles"], changed: ["bad", "Does not agree with real prices"], differs: ["warn", "Not found in real prices"], not_compared: ["off", "Not compared"] };
const SIZE = { M1: "1 minute", M3: "3 minutes", M5: "5 minutes", M15: "15 minutes", M30: "30 minutes", H1: "1 hour", H2: "2 hours", H4: "4 hours", H8: "8 hours", H12: "12 hours", D1: "Day", W1: "Week", MN1: "Month" };
const MARK = { alike: "the same as the real one", different: "different from the real one", unclear: "not clear enough to judge", read: "read, not compared", missed: "not read" };
const within = (frame, value) => (/^[DWM]/.test(frame) && !/^M\d/.test(frame) ? day(value) : when(value));
/** A price read from a picture is only as fine as one row of it. */
const about = (value, step) => num(value, step ? Math.min(8, Math.max(0, Math.ceil(-Math.log10(step)))) : 2);
const plural = (count, one, many = `${one}s`) => `${num(count, 0)} ${count === 1 ? one : many}`;

/** The picture with everything that was read drawn over it. A pointer on a candle tells its date and its real close. */
function picture(found) {
  const { width, height } = found.quality;
  const { drawing, zones, shows } = found.reading;
  const image = h("img", { src: `/api/v1/screenshots/${found.screenshot_id}/image`, alt: "The chart picture that was read" });
  if (!drawing) return h("div", { class: "shot" }, image);
  const [left, top, right, bottom] = shows.area;
  const view = { whole: [0, 0, width, height] };
  const room = Math.max(14, (bottom - top) * 0.22);
  const x = Math.max(0, left - room), y = Math.max(0, top - room);
  view.chart = [x, y, Math.min(drawing.ends_at, right + Math.max(room, 90 * Math.max(1, width / 1600))) - x, Math.min(height, bottom + room) - y];
  const step = shows.give_or_take || (zones.length ? (zones[0].high - zones[0].low) / 5 : 0);
  const line = (x1, y1, x2, y2, kind) => s("line", { x1, y1, x2, y2, class: kind });
  const at = (i) => drawing.first_x + i * drawing.spacing;
  const half = Math.max(1, drawing.spacing * 0.36);
  const marks = s("svg", { class: "shot-marks", preserveAspectRatio: "none", "aria-hidden": "true" },
    zones.map((z) => s("rect", { class: `zone ${z.kind}`, x: left, width: right - left, y: Math.min(...z.rows), height: Math.max(2, Math.abs(z.rows[1] - z.rows[0])) })),
    drawing.marks.map((mark, i) => (drawing.top[i] === null ? null : [
      line(at(i) - half, drawing.top[i] - 2, at(i) + half, drawing.top[i] - 2, mark), line(at(i) - half, drawing.bottom[i] + 2, at(i) + half, drawing.bottom[i] + 2, mark),
      mark === "different" ? s("rect", { class: "ring", x: at(i) - drawing.spacing * 0.6, width: drawing.spacing * 1.2, y: drawing.top[i] - 6, height: drawing.bottom[i] - drawing.top[i] + 12, rx: 3 }) : null,
    ])),
    drawing.numbers.map(([row]) => line(right + 4, row, right + 14, row, "number")));
  const pointer = h("i", { class: "shot-pointer", hidden: true });
  const tip = h("div", { class: "shot-tip", hidden: true });
  const labels = h("div", { class: "shot-labels", "aria-hidden": "true" });
  const box = h("div", { class: "shot" }, image, marks, labels, pointer, tip);
  let area = view.chart;

  function show(name) {
    area = view[name];
    const [vx, vy, vw, vh] = area;
    box.style.aspectRatio = `${vw} / ${vh}`;
    Object.assign(image.style, { width: `${(width / vw) * 100}%`, left: `${(-vx / vw) * 100}%`, top: `${(-vy / vh) * 100}%` });
    marks.setAttribute("viewBox", area.join(" "));
    put(labels, zones.map((z) => h("span", { class: z.kind, style: { left: `${((left - vx) / vw) * 100}%`, top: `${((Math.min(...z.rows) - vy) / vh) * 100}%` } }, words(z.kind), z.has_price ? h("i", null, ` ${about(z.low, step)} to ${about(z.high, step)}`) : null)));
    pointer.hidden = tip.hidden = true;
  }
  box.addEventListener("pointermove", (event) => {
    const edge = box.getBoundingClientRect();
    const i = Math.round((area[0] + ((event.clientX - edge.left) / edge.width) * area[2] - drawing.first_x) / drawing.spacing);
    pointer.hidden = tip.hidden = box.classList.contains("bare") || i < 0 || i >= drawing.marks.length;
    if (tip.hidden) return;
    const place = ((at(i) - area[0]) / area[2]) * 100;
    pointer.style.left = `${place}%`;
    put(tip, h("b", null, drawing.times[i] ? within(found.reading.market.timeframe, drawing.times[i]) : `Candle ${i + 1} of ${drawing.marks.length}`), drawing.closes[i] === null ? null : h("span", null, `Real close ${price(drawing.closes[i])}`), h("span", { class: drawing.marks[i] }, words(MARK[drawing.marks[i]])));
    Object.assign(tip.style, place > 60 ? { right: `${101 - place}%`, left: "auto" } : { left: `${place + 1}%`, right: "auto" });
  });
  box.addEventListener("pointerleave", () => { pointer.hidden = tip.hidden = true; });
  show("chart");
  const [drawn] = check("Show what was read", true, { on: { change: (event) => box.classList.toggle("bare", !event.target.checked) } });
  const key = [["alike", "Ends of a candle"], ["unclear", "Not clear enough"], ["different", "Differs"], ["number", "Number of the scale"], ["support", "Support"], ["resistance", "Resistance"]];
  const seen = new Set([...drawing.marks.map((m) => (m === "read" ? "alike" : m)), ...(drawing.numbers.length ? ["number"] : []), ...zones.map((z) => z.kind)]);
  return [
    h("div", { class: "row spread" }, tabs([["chart", "Only the chart"], ["whole", "Whole picture"]], "chart", show), drawn),
    box,
    h("ul", { class: "shot-key" }, key.filter(([kind]) => seen.has(kind)).map(([kind, text]) => h("li", { class: kind }, text))),
  ];
}

const hypotheses = (rows) => h("ul", { class: "readings" }, rows.map((m) => h("li", null,
  h("div", { class: "row" }, h("b", null, m.statement), chip(m.confidence === "likely" ? "Likely" : "Weak", m.confidence === "likely" ? "calculated" : "off")), h("p", { class: "small muted" }, m.why))));

function realPrices(found) {
  const m = found.reading.market;
  const looked = m.tried.filter((t) => "bars" in t);
  if (!("likeness" in m)) {
    if (!looked.length) return h("p", null, "No real prices were looked through.");
    return h("div", { class: "stack" }, h("p", null, m.state === "differs"
      ? "These real prices were looked through, and none of them runs like the picture."
      : "These real prices were looked through, but the picture does not allow a comparison."), table([
      { title: "Instrument", cell: (t) => t.instrument }, { title: "Bar size", cell: (t) => SIZE[t.timeframe] || t.timeframe },
      { title: "Bars", right: true, cell: (t) => num(t.bars, 0) }, { title: "From", cell: (t) => (t.from ? within(t.timeframe, t.from) : "") },
    ], looked, { caption: "Real prices that were compared with the picture" }));
  }
  const scale = m.scale_ratio === null ? "Not read" : Math.abs(m.scale_ratio - 1) <= 0.01 ? "Agree with the real prices" : `${num(m.scale_ratio, 2)} times the real prices`;
  return h("div", { class: "stack" },
    facts([
      ["Instrument", h("a", { href: `#/markets/${encodeURIComponent(m.instrument)}` }, m.instrument)],
      ["Bar size", SIZE[m.timeframe] || m.timeframe],
      ["Time shown", `${within(m.timeframe, m.first_bar)} to ${within(m.timeframe, m.last_bar)}`],
      ["Candles", h("span", null, `${num(m.alike, 0)} of ${num(m.compared, 0)} are the same`, m.unclear ? `, ${plural(m.unclear, "is", "are")} not clear` : "", m.different_count ? `, ${plural(m.different_count, "differs", "differ")}` : "")],
      ["Numbers beside the chart", scale],
      ["Close of the last candle", money(m.last_close, m.currency)],
      ["Since then", m.since ? `${pct(m.since.pct, 2, { sign: true })} in ${plural(m.since.bars, "candle")}, now ${money(m.since.close, m.currency)}` : "The picture ends at the newest candle"],
      ["Source", h("span", null, sourceName(m.source), " ", dataClass(m.data_state))],
    ]),
    m.notes.map((text) => notice(m.state === "changed" ? "bad" : "warn", null, text)),
    m.different.length ? h("p", { class: "small" }, h("b", null, "Different candles: "), m.different.map((d) => within(m.timeframe, d)).join(", ")) : null);
}

function measured(found) {
  const { shows, market } = found.reading, text = found.text;
  const named = (l) => (l.is ? h("b", null, l.is) : "no average of the closes fits");
  return h("div", { class: "stack" },
    shows ? facts([
      ["Candles", `${num(shows.candles, 0)} read of ${plural(shows.places, "place")}`],
      ["Price scale", shows.scale ? `${about(shows.scale.low, shows.give_or_take)} to ${about(shows.scale.high, shows.give_or_take)}, from ${plural(shows.scale.numbers, "number")}${shows.scale.logarithmic ? ", logarithmic" : ""}` : "Not read"],
      ["Last close", shows.last_close === null ? "No scale to read it from" : `About ${about(shows.last_close, shows.give_or_take)}${shows.give_or_take ? `, give or take ${about(shows.give_or_take, shows.give_or_take / 10)}` : ""}`],
      ...shows.lines.map((l) => [`${words(l.colour)} line`, h("span", null, l.at === null ? "" : `Ends at about ${about(l.at, shows.give_or_take)}. `, "likeness" in market ? [words("fits"), " ", named(l)] : `It ends ${l.ends} the last close.`)]),
      ["Other charts", shows.other_charts ? `${plural(shows.other_charts, "more chart")} in the picture. Cut the picture to read another one.` : null],
    ].filter(([, value]) => value !== null)) : h("p", null, "No evenly spaced green and red candles were found, so only words were read."),
    h("h3", null, "Words in the picture"),
    facts([
      ["Instrument", text.instruments.join(", ") || "None read"],
      ["Bar size", text.timeframe ? SIZE[text.timeframe] || text.timeframe : "None read"],
      ["Indicators", text.indicators.join(", ") || "None read"],
      text.exchange_or_broker ? ["Exchange or program", text.exchange_or_broker] : null,
      text.annotations.length ? ["Notes on the chart", text.annotations.map((a) => words(a.toLowerCase())).join(", ")] : null,
    ]));
}

/** Pictures read before version 5 had only the words and a count of candles. */
function older(found) {
  return card("What the picture shows", {}, facts([
    ["Instrument", found.instrument || "Not found"], ["Bar size", found.timeframe || "Not found"],
    ["Picture", `${found.quality.width}×${found.quality.height}, about ${num(found.picture.estimated_candle_count, 0)} candles`],
    ["Indicator names", found.text.indicators.join(", ") || "None read"],
    ["Numbers on the price axis", found.text.price_labels.join(", ") || "None read"],
  ]), h("p", { class: "small muted" }, "This picture was read by an earlier version. Upload it again to compare it with real prices."));
}

export function report(found, { again } = {}) {
  const remarks = [found.warnings.map((w) => notice("warn", null, w)), found.missing.map((m) => h("p", { class: "small muted" }, m)), h("p", { class: "small muted" }, found.note)];
  if (!found.reading) return h("div", { class: "stack" }, older(found), remarks);
  const { market, meaning, question } = found.reading;
  const trend = (rows) => rows?.find((m) => m.about === "trend")?.statement;
  const apart = trend(market.meaning) && trend(meaning) !== trend(market.meaning);
  const [kind, state] = STATE[market.state];
  const symbol = found.instrument;
  return h("div", { class: "stack" },
    h("section", { class: `card verdict ${kind}` },
      h("div", null, h("p", { class: "row" }, chip(state, kind), "likeness" in market ? h("span", { class: "small muted" }, `Likeness ${pct(market.likeness * 100, 0)}`) : null), h("h2", null, market.statement), question ? h("p", null, question) : null),
      h("div", { class: "row" }, question && again ? button("Choose the instrument", again) : null, symbol ? h("a", { class: "button primary", href: `#/assistant/${encodeURIComponent(symbol)}` }, `Analyze ${symbol}`) : null)),
    h("div", { class: "grid" },
      card("The picture", { wide: "w7 short" }, picture(found)),
      h("div", { class: "w5 stack" },
        card("What real prices say", { kind: "likeness" in market ? "fact" : undefined }, realPrices(found)),
        card("What the picture shows", { kind: "picture" }, measured(found))),
      card("What it may mean", { kind: "hypothesis", note: "By fixed rules. None of it says where the price will go." }, h("div", { class: "columns" },
        h("section", null, market.meaning?.length ? h("h3", null, "From the picture alone") : null, meaning.length ? hypotheses(meaning) : h("p", null, "Too few clear candles for an interpretation.")),
        market.meaning?.length ? h("section", null, h("h3", null, "From the real bars of the same dates"), hypotheses(market.meaning)) : null),
        apart ? notice("warn", null, "The two differ about the trend. The real bars are exact, and a picture is only as fine as its rows, so go by the real bars.") : null)),
    remarks);
}
