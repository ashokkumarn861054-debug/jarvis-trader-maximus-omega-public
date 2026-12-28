// Sign-in, the frame around the pages, navigation, and search.
import { api, onSignedOut, query } from "./api.js";
import { button, field, h, input, notice, problem, put, s, toast } from "./ui.js";

const ICONS = {
  dashboard: "M4 13h6V4H4zM14 20h6v-9h-6zM4 20h6v-3H4zM14 7h6V4h-6z",
  markets: "M4 19V5M4 19h16M8 15l3-4 3 2 5-7",
  trade: "M4 7h13l-3-3M20 17H7l3 3",
  risk: "M12 3l8 3v6c0 5-3.5 8-8 9-4.500-1-8-4-8-9V6z",
  lab: "M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3",
  agents: "M12 8V4M7 8h10a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM9 13h.01M15 13h.01",
  assistant: "M4 5h16v11H9l-5 4z",
  news: "M5 4h11v16H7a2 2 0 0 1-2-2zM16 9h3v9a2 2 0 0 1-2 2M8 8h5M8 12h5M8 16h3",
  screenshot: "M4 8V5h3M17 5h3v3M20 16v3h-3M7 19H4v-3M9 10h6v4H9z",
  alerts: "M6 16V11a6 6 0 0 1 12 0v5l1.500 2h-15zM10 21h4",
  system: "M4 5h16v5H4zM4 14h16v5H4zM8 7.500h.01M8 16.500h.01",
  settings: "M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM12 3v3M12 18v3M3 12h3M18 12h3M5.600 5.600l2.200 2.200M16.200 16.200l2.200 2.200M18.400 5.600l-2.200 2.200M7.800 16.200l-2.200 2.200",
};
const icon = (name) => s("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, s("path", { d: ICONS[name] }));

const PAGES = [
  ["Trade", [["dashboard", "Dashboard"], ["markets", "Markets"], ["trade", "Paper trading"], ["risk", "Risk"]]],
  ["Research", [["lab", "Strategy lab"], ["agents", "Agents"], ["assistant", "Assistant"], ["news", "News"], ["screenshot", "Screenshot"]]],
  ["Manage", [["alerts", "Alerts"], ["system", "System"], ["settings", "Settings"]]],
];
const KNOWN = new Map(PAGES.flatMap(([, items]) => items));

const app = document.getElementById("app");
const ctx = {
  user: null, prefs: {}, policy: {}, currency: "INR", lastSymbol: "",
  can: (scope) => ctx.user?.permissions.includes(scope) ?? false,
  applyTheme() {
    const choice = localStorage.getItem("theme");
    if (choice === "light" || choice === "dark") document.documentElement.dataset.theme = choice;
    else delete document.documentElement.dataset.theme;
  },
  async refreshCounts() {},
};
let leave = null;

function brand(version) {
  return h("div", { class: "brand" }, h("img", { src: "/web/assets/icon.svg", alt: "" }), h("div", null, h("strong", null, "JARVIS TRADER"), h("span", null, `Maximus Omega ${version || ""}`)));
}

async function gate(options, message) {
  leave?.();
  leave = null;
  ctx.user = null;
  let creating = options.registration_open && !localStorage.getItem("known");
  const box = h("div", { class: "gate" });
  const draw = () => {
    const email = input({ type: "email", autocomplete: "username", required: true, maxlength: "255" });
    const password = input({ type: "password", autocomplete: creating ? "new-password" : "current-password", required: true, minlength: creating ? "12" : "1", maxlength: "1024" });
    const trouble = h("div", { "aria-live": "assertive" });
    const submit = h("button", { type: "submit", class: "primary" }, creating ? "Create account" : "Sign in");
    put(box, h("main", { class: "card", id: "content" }, brand(options.version), h("h1", null, creating ? "Create your account" : "Sign in"),
      message ? notice("warn", null, message) : null,
      h("form", { on: { submit: async (event) => {
        event.preventDefault();
        submit.disabled = true;
        put(trouble);
        try {
          await api.post(creating ? "/auth/register" : "/auth/login", { email: email.value, password: password.value, cookie: true });
          localStorage.setItem("known", "1");
          await start();
        } catch (error) {
          put(trouble, problem(error));
        } finally {
          submit.disabled = false;
        }
      } } }, field("Email", email), field("Password", password, creating ? "At least 12 characters. A few unrelated words work well." : null), trouble, submit),
      options.registration_open ? button(creating ? "I already have an account" : "Create an account", () => { creating = !creating; draw(); }, "quiet") : h("p", { class: "small muted" }, "New accounts are closed on this server. Ask its administrator."),
      h("p", { class: "small muted" }, "Research and paper trading only. Nothing here can place a real order.")));
    email.focus();
  };
  draw();
  put(app, box);
}

function shell() {
  const links = new Map();
  const nav = h("nav", { "aria-label": "Pages" }, PAGES.map(([group, items]) => [h("h2", null, group), items.map(([id, title]) => {
    const link = h("a", { href: `#/${id}` }, icon(id), h("span", null, title));
    links.set(id, link);
    return link;
  })]));
  const side = h("aside", { class: "side" }, brand(ctx.version), nav);
  const menu = h("button", { type: "button", class: "menu-button", "aria-label": "Menu", "aria-expanded": "false", on: { click: () => menu.setAttribute("aria-expanded", String(side.classList.toggle("open"))) } }, "☰");
  const main = h("main", { id: "content", tabindex: "-1" });
  const unread = h("span", { class: "count" });
  unread.hidden = true;
  links.get("alerts").append(unread);
  put(app, h("div", { class: "shell" }, side, h("div", { class: "body" },
    h("div", { class: "top" }, menu, finder(), h("div", { class: "grow" }), h("span", { class: "chip good mode" }, "Paper trading only"),
      button("Sign out", async () => { await api.post("/auth/logout"); location.hash = ""; location.reload(); }, "small")),
    main, h("footer", { class: "foot" }, "Research and paper trading only. Past results and calculated ranges do not predict the future. ", h("a", { href: "/api/docs" }, "API reference")))));
  document.addEventListener("click", (event) => { if (side.classList.contains("open") && !side.contains(event.target) && event.target !== menu) { side.classList.remove("open"); menu.setAttribute("aria-expanded", "false"); } });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") side.classList.remove("open"); });
  ctx.refreshCounts = async () => {
    try {
      const { unread: count } = await api.get("/notifications/unread-count");
      unread.textContent = count > 99 ? "99+" : count;
      unread.hidden = !count;
    } catch { /* The next check tries again. */ }
  };
  ctx.frame = { main, links, side };
}

/** Search for an instrument from any page. */
function finder() {
  const box = input({ type: "search", placeholder: "Find an instrument", "aria-label": "Find an instrument", autocomplete: "off", role: "combobox", "aria-expanded": "false" });
  const list = h("div", { class: "suggest", role: "listbox" });
  list.hidden = true;
  let pause;
  let picked = -1;
  const close = () => { list.hidden = true; picked = -1; box.setAttribute("aria-expanded", "false"); };
  const open = (symbol) => { location.hash = `#/markets/${encodeURIComponent(symbol)}`; box.value = ""; close(); };
  box.addEventListener("input", () => {
    clearTimeout(pause);
    const text = box.value.trim();
    if (!text) return close();
    pause = setTimeout(async () => {
      try {
        const rows = await api.get(`/markets/instruments${query({ search: text, limit: 8 })}`);
        if (box.value.trim() !== text) return;
        put(list, rows.length ? rows.map((r) => h("a", { href: `#/markets/${encodeURIComponent(r.symbol)}`, role: "option", data: { symbol: r.symbol }, on: { click: () => { box.value = ""; close(); } } }, r.symbol, h("small", null, r.name))) : h("p", { class: "empty" }, "No instrument matches."));
        list.hidden = false;
        box.setAttribute("aria-expanded", "true");
        picked = -1;
      } catch (error) { toast(error.message, "bad"); }
    }, 180);
  });
  box.addEventListener("keydown", (event) => {
    const options = [...list.querySelectorAll("a")];
    if (event.key === "Escape") close();
    else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!options.length) return;
      picked = (picked + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
      options.forEach((o, i) => o.setAttribute("aria-selected", String(i === picked)));
    } else if (event.key === "Enter" && options.length) open(options[Math.max(0, picked)].dataset.symbol);
  });
  document.addEventListener("click", (event) => { if (!list.contains(event.target) && event.target !== box) close(); });
  return h("div", { class: "search" }, box, list);
}

let visit = 0;
async function route() {
  if (!ctx.user) return;
  const mine = (visit += 1);
  const [name = "", ...params] = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  const id = KNOWN.has(name) ? name : "dashboard";
  leave?.();
  leave = null;
  const { main, links, side } = ctx.frame;
  side.classList.remove("open");
  for (const [key, link] of links) { if (key === id) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current"); }
  document.title = `${params[0] || KNOWN.get(id)} · JARVIS TRADER`;
  const root = h("div");
  put(main, root, h("div", { class: "loading" }));
  try {
    const module = await import(id === "markets" && params[0] ? "./pages/instrument.js" : `./pages/${id}.js`);
    const cleanup = await module.page(root, params, ctx);
    if (mine !== visit) return void cleanup?.();
    leave = cleanup || null;
    main.lastChild.remove();
    window.scrollTo(0, 0);
    main.focus({ preventScroll: true });
  } catch (error) {
    if (mine !== visit || !ctx.user) return;
    put(main, problem(error, route));
    if (!error.code) console.error(error);
  }
}

async function start() {
  const options = await api.get("/auth/config");
  ctx.version = options.version;
  try {
    ctx.user = await api.get("/auth/me");
  } catch (error) {
    if (error.status !== 401) throw error;
    return gate(options);
  }
  const [prefs, policy, account] = await Promise.all([api.get("/preferences"), api.get("/risk/policy"), api.get("/demo/account")]);
  ctx.prefs = prefs;
  ctx.policy = policy.in_force;
  ctx.currency = account.currency;
  shell();
  await ctx.refreshCounts();
  await route();
}

onSignedOut(async () => {
  if (!ctx.user) return;
  ctx.user = null;
  await gate(await api.get("/auth/config"), "Your session has ended. Sign in again.");
});
window.addEventListener("hashchange", route);
setInterval(() => { if (ctx.user && !document.hidden) ctx.refreshCounts(); }, 60000);
start().catch((error) => put(app, h("div", { class: "gate" }, h("div", null, problem(error, () => location.reload())))));
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
