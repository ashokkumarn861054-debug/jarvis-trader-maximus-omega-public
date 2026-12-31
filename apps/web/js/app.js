// Start, sign-in, and the choice of the page. The frame around the pages is in frame.js.
import { api, onSignedOut } from "./api.js";
import { brand, frame, TITLES } from "./frame.js";
import { mountOrb } from "./orb.js";
import { button, field, h, input, notice, problem, put } from "./ui.js";

const app = document.getElementById("app");
const ctx = {
  user: null, prefs: {}, policy: {}, currency: "INR", lastSymbol: "", frame: null, brokerAccounts: null,
  can: (scope) => ctx.user?.permissions.includes(scope) ?? false,
  applyTheme: () => window.applyTheme(),
  async refreshCounts() {},
};
let leave = null;

function gate(options, message) {
  leave?.();
  ctx.frame?.stop();
  ctx.frame = null;
  ctx.user = null;
  ctx.brokerAccounts = null;
  let creating = options.registration_open && !localStorage.getItem("known");
  const canvas = h("canvas", { "aria-hidden": "true" });
  const place = h("div");
  put(app, h("div", { class: "gate" },
    h("div", { class: "hero" }, canvas, h("h2", null, "APEX-QUANTUM", h("small", null, "Trading system")),
      h("p", null, "Markets, risk, research, and 130 specialist agents on one screen. Prices show their source and their age.")),
    place));
  const orb = mountOrb(canvas, { points: 620 });
  leave = () => { orb.stop(); leave = null; };
  const draw = () => {
    const email = input({ type: "email", autocomplete: "username", required: true, maxlength: "255" });
    const password = input({ type: "password", autocomplete: creating ? "new-password" : "current-password", required: true, minlength: creating ? "12" : "1", maxlength: "1024" });
    const trouble = h("div", { "aria-live": "assertive" });
    const submit = h("button", { type: "submit", class: "primary" }, creating ? "Create account" : "Sign in");
    put(place, h("main", { class: "card hud", id: "content" }, brand(options.version), h("h1", null, creating ? "Create your account" : "Sign in"),
      message ? notice("warn", null, message) : null,
      h("form", { on: { submit: async (event) => {
        event.preventDefault();
        submit.disabled = true;
        put(trouble);
        orb.state("working");
        try {
          await api.post(creating ? "/auth/register" : "/auth/login", { email: email.value, password: password.value, cookie: true });
          localStorage.setItem("known", "1");
          await start();
        } catch (error) {
          put(trouble, problem(error));
          orb.state("alert");
          setTimeout(() => orb.state("idle"), 2500);
        } finally {
          submit.disabled = false;
        }
      } } }, field("Email", email), field("Password", password, creating ? "At least 12 characters. A few unrelated words work well." : null), trouble, submit),
      options.registration_open ? button(creating ? "I already have an account" : "Create an account", () => { creating = !creating; draw(); }, "quiet") : h("p", { class: "small muted" }, "New accounts are closed on this server. Ask its administrator."),
      h("p", { class: "small muted" }, "Your account stays on this server. It trades on paper. Real money stays out of reach until you connect a broker and allow it yourself.")));
    email.focus();
  };
  draw();
}

let visit = 0;
async function route() {
  if (!ctx.user) return;
  const mine = (visit += 1);
  const [name = "", ...params] = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  const id = TITLES.has(name) ? name : "dashboard";
  leave?.();
  leave = null;
  const { main } = ctx.frame;
  ctx.frame.mark(id);
  const symbol = id === "markets" || id === "charts" ? params[0] : null; // Other pages have an id there, which says nothing to a person.
  document.title = `${symbol || TITLES.get(id)} · APEX-QUANTUM`;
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
  leave?.();
  leave = null;
  ctx.frame = frame(app, ctx);
  await ctx.refreshCounts();
  await route();
}

onSignedOut(async () => {
  if (!ctx.user) return;
  ctx.user = null;
  gate(await api.get("/auth/config"), "Your session has ended. Sign in again.");
});
window.addEventListener("hashchange", route);
start().catch((error) => put(app, h("div", { class: "loading-failed" }, problem(error, () => location.reload()))));
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
