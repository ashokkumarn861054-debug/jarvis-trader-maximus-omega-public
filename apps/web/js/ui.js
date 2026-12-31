// Small building blocks. Everything from the server is put on the page as text, never as HTML.

export function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name === "class") node.className = value;
    else if (name === "on") for (const [event, run] of Object.entries(value)) node.addEventListener(event, run);
    else if (name === "value") node.value = value;
    else if (name === "data") Object.assign(node.dataset, value);
    else if (name === "style") Object.assign(node.style, value);
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  add(node, children);
  return node;
}

export function add(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function put(node, ...children) {
  node.replaceChildren();
  return add(node, children);
}

const SVG = "http://www.w3.org/2000/svg";
export function s(tag, props, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null) continue;
    if (name === "style") Object.assign(node.style, value);
    else node.setAttribute(name, String(value));
  }
  return add(node, children);
}

// Numbers, money, and time ------------------------------------------------------------------------------------

const NONE = "–";
const known = (value) => value !== null && value !== undefined && Number.isFinite(Number(value));

export function num(value, digits = 2) {
  if (!known(value)) return NONE;
  return Number(value).toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
export function compact(value) {
  if (!known(value)) return NONE;
  return Number(value).toLocaleString("en-IN", { notation: "compact", maximumFractionDigits: 2 });
}
export function money(value, currency = "INR", digits = 2) {
  if (!known(value)) return NONE;
  const locale = currency === "INR" ? "en-IN" : "en-US";
  try {
    return Number(value).toLocaleString(locale, {
      style: "currency", currency, minimumFractionDigits: digits, maximumFractionDigits: digits,
    });
  } catch {
    return `${num(value, digits)} ${currency}`;
  }
}
/** A price keeps as many decimals as it needs: 1,230.45 but 156.123, 93.4975, 1.08754, and 0.04737. */
export function price(value) {
  if (!known(value)) return NONE;
  const size = Math.abs(Number(value));
  const most = size >= 1000 ? 2 : size >= 100 ? 3 : size >= 10 ? 4 : size >= 0.01 || size === 0 ? 5 : 8;
  return Number(value).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: most });
}
/** A quantity shows every digit that counts: 150 shares, 0.25 lots, 0.00012 bitcoin. */
export function amount(value) {
  if (!known(value)) return NONE;
  return Number(value).toLocaleString("en-IN", { maximumFractionDigits: 8 });
}
export function pct(value, digits = 2, { sign = false } = {}) {
  if (!known(value)) return NONE;
  return `${sign && value > 0 ? "+" : ""}${num(value, digits)}%`;
}
export const share = (value, digits = 1) => (known(value) ? pct(Number(value) * 100, digits) : NONE);
export function signed(value, format) {
  if (!known(value)) return NONE;
  const kind = value > 0 ? "up" : value < 0 ? "down" : "";
  const mark = value > 0 ? "▲ " : value < 0 ? "▼ " : "";
  return h("span", { class: `num ${kind}` }, mark, format(Math.abs(value)));
}
/** Only the time of day, as people in India write it. */
export const clock = (value) => new Date(value).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
export function when(value, { date = true, time = true } = {}) {
  if (!value) return NONE;
  const at = new Date(value);
  if (Number.isNaN(at.getTime())) return String(value);
  const options = {};
  if (date) Object.assign(options, { day: "numeric", month: "short", year: "numeric" });
  if (time) Object.assign(options, { hour: "2-digit", minute: "2-digit" });
  return at.toLocaleString("en-IN", options);
}
export function day(value) {
  // Daily bars carry the exchange's date at midnight UTC, so they are shown in UTC.
  return value ? new Date(value).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }) : NONE;
}
export function ago(value) {
  if (!value) return NONE;
  const seconds = Math.round((Date.now() - new Date(value).getTime()) / 1000);
  if (seconds < 0) return when(value);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return when(value, { time: false });
}
export const words = (name) => {
  const text = String(name ?? "").replaceAll("_", " ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
};
/** A price source by its proper name. The European Central Bank asks to be named wherever its rates are shown. */
const SOURCES = { ecb: "European Central Bank", twelve_data: "Twelve Data", alpha_vantage: "Alpha Vantage" };
export const sourceName = (id) => SOURCES[id] || words(id);

// Pieces of a page --------------------------------------------------------------------------------------------

/** What kind of statement something is, so that a fact is never mistaken for an opinion or a forecast. */
const KINDS = {
  fact: ["fact", "Market data"],
  calculated: ["calculated", "Calculated"],
  model: ["model", "Model output"],
  hypothesis: ["model", "Hypothesis"],
  picture: ["calculated", "Read from the picture"],
  forecast: ["forecast", "Forecast"],
  account: ["account", "Your account"],
  risk: ["warn", "Risk warning"],
  verified_fact: ["fact", "Market data"],
  model_output: ["model", "Model output"],
  risk_warning: ["warn", "Risk warning"],
  account_state: ["account", "Your account"],
  proxy_estimate: ["calculated", "Proxy estimate"],
};
export function evidence(kind) {
  const [style, text] = KINDS[kind] || ["plain", words(kind)];
  return h("span", { class: `chip ${style}` }, text);
}
export const chip = (text, kind = "plain") => h("span", { class: `chip ${kind}` }, text);

/** The state of a number in one word. The server decides it; the meanings are those of core/contracts/vocabulary.py. */
export const STATES = {
  live: ["good", "Live", "The newest price, while the market is open."],
  delayed: ["warn", "Delayed", "The source holds its prices back for some minutes."],
  historical: ["fact", "Historical", "A finished bar, a day's close, or the last price before the market closed."],
  cached: ["warn", "Cached", "Kept from earlier, because no source has given a newer one."],
  unconfirmed: ["warn", "Unconfirmed", "A sudden jump. No order, alert, or paper fill uses it until it is confirmed."],
  simulated: ["bad", "Simulated, not real", "Made by this program for practice. It is not a market price."],
  estimated: ["calculated", "Estimated", "Worked out from other numbers, not observed."],
  unavailable: ["off", "Unavailable", "No source could give it. The reason stands beside it."],
};
/** ``more`` is the reason in a few words, shown after the state. ``why`` is a whole sentence for the pointer. */
export function state(name, { more = "", why = "" } = {}) {
  const [kind, text, meaning] = STATES[name] || ["plain", words(name || "unknown source"), ""];
  return h("span", { class: `chip ${kind}`, title: why || meaning }, h("span", null, text, more ? h("span", { class: "wide-only" }, ` · ${more}`) : null));
}
/** How current a price is. A price from before the market closed is real, but it is not live any more. */
export function freshness(quote) {
  if (quote.state === "historical" && quote.session_open === false) return state("historical", { more: "market closed", why: "The market is closed. This is the last price before it closed." });
  return state(quote.state, { why: quote.stale_reason ? `The price is not used for orders: ${quote.stale_reason}.` : "" });
}
/** What kind of price an order was filled with, as it was at that moment. */
const FILLED = { live: ["good", "Live"], delayed: ["warn", "Delayed"], end_of_day: ["fact", "Historical · end of day"], historical_file: ["fact", "Historical · from a file"], simulated: ["bad", "Simulated, not real"] };
export const dataClass = (name) => chip(...(FILLED[name] ? [FILLED[name][1], FILLED[name][0]] : [words(name || "unknown source")]));

/** What each word means, for the foot of a page with prices. */
export const legend = () => h("details", { class: "small legend" }, h("summary", null, "What the words beside a price mean"),
  h("dl", { class: "facts" }, Object.keys(STATES).map((name) => [h("dt", null, state(name)), h("dd", null, STATES[name][2])])));

/** Why some rows of a price table are empty: each reason once, with the instruments it concerns. */
export function missingPrices(quotes) {
  const reasons = new Map();
  for (const q of quotes.filter((row) => row.error)) {
    const why = String(q.detail || "").replace(`No price for ${q.instrument}. `, "");
    reasons.set(why, [...(reasons.get(why) || []), q.instrument]);
  }
  return [...reasons].map(([why, names]) => h("p", { class: "note" }, h("strong", null, `No price for ${names.join(", ")}. `), why));
}

export function card(title, options = {}, ...children) {
  const { kind, actions, note, wide } = options;
  return h(
    "section", { class: `card ${wide || ""}` },
    title || kind || actions
      ? h("header", null, title ? h("h2", null, title) : null, kind ? evidence(kind) : null, actions ? h("div", { class: "actions" }, actions) : null)
      : null,
    children,
    note ? h("p", { class: "note" }, note) : null,
  );
}

export const stat = (label, value, hint) =>
  h("div", { class: "stat" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value), hint ? h("div", { class: "hint" }, hint) : null);
export const stats = (...items) => h("div", { class: "stats" }, items);

export function facts(rows) {
  return h("dl", { class: "facts" }, rows.filter(Boolean).map(([name, value]) => [h("dt", null, name), h("dd", null, value ?? NONE)]));
}

const columnClass = (c) => [c.right ? "right" : "", c.minor ? "minor" : "", c.tight ? "tight" : "", c.full ? "full" : ""].filter(Boolean).join(" ");

/**
 * A table. A column marked ``minor`` is left out on a phone, so that the ones that matter fit. ``tight`` keeps a cell on
 * one line. ``tall`` keeps a long list in its own scrolling area, so that what follows stays in reach.
 */
/**
 * ``cards`` shows each row as a small card on a phone, for tables whose columns do not fit there. The roles are written
 * out then, because a browser forgets them when a table is not laid out as one.
 */
export function table(columns, rows, { empty = "Nothing here yet.", open, caption, tall, cards } = {}) {
  if (!rows?.length) return h("p", { class: "empty" }, empty);
  const role = (name) => (cards ? { role: name } : {});
  return h(
    "div", { class: `table${tall ? " tall" : ""}${cards ? " cards" : ""}`, tabindex: "0", role: "region", "aria-label": caption || "Table" },
    h(
      "table", role("table"),
      caption ? h("caption", { class: "visually-hidden" }, caption) : null,
      h("thead", role("rowgroup"), h("tr", role("row"), columns.map((c) => h("th", { scope: "col", class: columnClass(c), ...role("columnheader") }, c.title)))),
      h("tbody", role("rowgroup"), rows.map((row) =>
        h("tr", { ...role("row"), ...(open ? { class: "click", tabindex: "0", on: { click: (e) => { if (!e.target.closest("button, a, input")) open(row); }, keydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) open(row); } } } : {}) },
          columns.map((c) => {
            const cell = h("td", { class: columnClass(c), ...role("cell") }, c.cell(row));
            if (cards) { cell.dataset.title = c.title; cell.classList.toggle("blank", cell.textContent === "–" || !cell.childNodes.length); }
            return cell;
          })))),
    ),
  );
}

export const notice = (kind, title, text) =>
  h("div", { class: `notice ${kind}`, role: kind === "bad" ? "alert" : "status" }, h("div", null, title ? h("strong", null, title) : null, text));

export function problem(error, retry) {
  const reasons = error.reasons?.length ? h("ul", { class: "plain" }, error.reasons.map((r) => h("li", null, r))) : null;
  return h(
    "div", { class: "notice bad", role: "alert" },
    h("div", null, h("strong", null, TITLES[error.code] || "That did not work"), reasons || error.message,
      retry ? h("div", null, button("Try again", retry, "small")) : null),
  );
}
const TITLES = {
  NO_MARKET_DATA: "No price is available",
  INSUFFICIENT_DATA: "There is not enough price history",
  RISK_REJECTED: "The risk check refused this order",
  ORDER_REFUSED: "This order was refused before it left",
  STEP_UP_REQUIRED: "Show that it is you",
  LIVE_TRADING_DISABLED: "Real-money orders are not open",
  BROKER_SIGN_IN_NEEDED: "Sign in to the broker again",
  BROKER_CANNOT: "This broker cannot do that",
  BROKER_NOT_REACHED: "The broker was not reached",
  BROKER_REJECTED: "The broker refused this",
  BROKER_UNAVAILABLE: "The broker does not answer",
  PERMISSION_DENIED: "You do not have permission for this",
  RATE_LIMIT_EXCEEDED: "Too many requests",
  OFFLINE: "You are offline",
};

export function button(label, run, kind = "", props = {}) {
  const node = h("button", { type: "button", class: kind, ...props }, label);
  node.addEventListener("click", async (event) => {
    if (node.disabled) return;
    node.disabled = true;
    try {
      await run(event);
    } catch (error) {
      if (error.name !== "AbortError") toast(error.reasons?.length ? error.reasons.join(" ") : error.message, "bad");
    } finally {
      node.disabled = false;
    }
  });
  return node;
}

export const field = (label, control, hint) =>
  h("label", { class: "field" }, h("span", null, label), control, hint ? h("small", { class: "muted" }, hint) : null);
export const input = (props) => h("input", props);
export function select(options, value, props = {}) {
  const node = h("select", props, options.map((o) => {
    const [id, title] = Array.isArray(o) ? o : [o, o];
    return h("option", { value: id }, title);
  }));
  if (value !== undefined && value !== null) node.value = value;
  return node;
}
export const check = (label, checked = false, props = {}) => {
  const box = h("input", { type: "checkbox", ...props });
  box.checked = checked;
  return [h("label", { class: "check" }, box, label), box];
};
export function tabs(options, value, choose) {
  const nodes = options.map(([id, title]) =>
    h("button", { type: "button", "aria-pressed": String(id === value), on: { click: () => {
      for (const n of nodes) n.setAttribute("aria-pressed", String(n === nodes[options.findIndex((o) => o[0] === id)]));
      choose(id);
    } } }, title));
  return h("div", { class: "tabs", role: "group" }, nodes);
}

const turns = new WeakMap();
/**
 * Fill a box from the server: a spinner first, then the content, or the reason there is none.
 * An older question can be answered after a newer one. Only the answer to the newest is shown.
 */
export async function load(box, fetcher, draw, { keep = false } = {}) {
  const turn = (turns.get(box) || 0) + 1;
  turns.set(box, turn);
  const newest = () => turns.get(box) === turn;
  if (keep && box.childNodes.length) box.classList.add("busy");
  else put(box, h("div", { class: "loading", "aria-label": "Loading" }));
  try {
    const data = await fetcher();
    if (newest()) put(box, draw(data));
  } catch (error) {
    if (error.name === "AbortError" || !newest()) return;
    put(box, problem(error, () => load(box, fetcher, draw)));
    if (!error.status && !error.code) console.error(error);
  } finally {
    if (newest()) box.classList.remove("busy");
  }
}

/** Do this every so many seconds while the page is in view, and at once when the person comes back to it later. */
export function repeat(run, seconds) {
  let last = Date.now();
  const turn = () => { if (!document.hidden) { last = Date.now(); run(); } };
  const back = () => { if (Date.now() - last >= seconds * 1000) turn(); };
  const timer = setInterval(turn, seconds * 1000);
  document.addEventListener("visibilitychange", back);
  return () => { clearInterval(timer); document.removeEventListener("visibilitychange", back); };
}

/**
 * Show a page, and show it again after a change and every so many seconds. Gives back what ends this.
 * It listens before the first answer is there, so a change that happens while the page loads is not missed.
 */
export async function keepFresh(refresh, { event, seconds, first = refresh, every = refresh }) {
  window.addEventListener(event, refresh);
  const end = repeat(() => { if (!document.querySelector("dialog[open]")) every(); }, seconds);
  const stop = () => { end(); window.removeEventListener(event, refresh); };
  try { await first(); } catch (error) { stop(); throw error; }
  return stop;
}

export function toast(message, kind = "") {
  const node = h("div", { class: kind, role: kind === "bad" ? "alert" : "status" }, message);
  document.getElementById("toasts").append(node);
  setTimeout(() => node.remove(), kind === "bad" ? 9000 : 4500);
}

export function dialog(title, body, buttons) {
  return new Promise((resolve) => {
    const box = h("dialog", { "aria-label": title });
    const close = (value) => { box.close(); box.remove(); resolve(value); };
    add(box, [h("h2", null, title), body, h("div", { class: "buttons" }, buttons.map(([label, value, kind]) =>
      h("button", { type: "button", class: kind || "", on: { click: () => close(typeof value === "function" ? value() : value) } }, label)))]);
    box.addEventListener("cancel", (event) => { event.preventDefault(); close(null); });
    document.body.append(box);
    box.showModal();
  });
}
/** A dialog with a form. It stays open until ``run`` succeeds, and resolves with what ``run`` gave, or null. */
export function formDialog(title, body, { label = "Save", kind = "primary", style = "", run }) {
  return new Promise((resolve) => {
    const box = h("dialog", { "aria-label": title, class: style });
    const close = (value) => { box.close(); box.remove(); resolve(value); };
    const trouble = h("div", { "aria-live": "assertive" });
    const send = h("button", { type: "submit", class: kind }, label);
    box.append(h("h2", null, title), h("form", { class: "stack", on: { submit: async (event) => {
      event.preventDefault();
      if (send.disabled) return;
      send.disabled = true;
      put(trouble);
      try {
        close((await run()) ?? true);
      } catch (error) {
        put(trouble, problem(error));
        trouble.scrollIntoView({ block: "nearest" });
        if (!error.status && !error.code && !error.plain) console.error(error);
      } finally { send.disabled = false; }
    } } }, body, trouble, h("div", { class: "buttons" }, h("button", { type: "button", on: { click: () => close(null) } }, "Cancel"), send)));
    box.addEventListener("cancel", (event) => { event.preventDefault(); close(null); });
    document.body.append(box);
    box.showModal();
  });
}
export const confirm = (title, text, label = "Continue", kind = "primary") =>
  dialog(title, h("p", null, text), [["Cancel", false], [label, true, kind]]);

export function pageHead(title, text, actions) {
  return h("div", { class: "page-head" }, h("div", { class: "row spread" }, h("h1", null, title), actions ? h("div", { class: "row" }, actions) : null), text ? h("p", null, text) : null);
}
