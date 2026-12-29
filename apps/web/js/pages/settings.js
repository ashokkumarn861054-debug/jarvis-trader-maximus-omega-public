import { api } from "../api.js";
import { button, card, check, chip, confirm, dialog, facts, field, h, input, load, notice, pageHead, put, select, table, toast, when, words } from "../ui.js";

function save(blob, name) {
  const link = h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

export async function page(root, _params, ctx) {
  const keys = h("div");
  const users = h("div");
  const symbol = input({ type: "text", maxlength: "40", value: ctx.prefs.default_instrument || "" });
  const frame = select([["M5", "5 minutes"], ["M15", "15 minutes"], ["H1", "1 hour"], ["D1", "Daily"], ["W1", "Weekly"]], ctx.prefs.default_timeframe);
  const theme = select([["dark", "Dark"], ["light", "Light"], ["system", "Same as the device"]], localStorage.getItem("theme") || "dark");
  theme.addEventListener("change", () => { localStorage.setItem("theme", theme.value); ctx.applyTheme(); });
  const old = input({ type: "password", autocomplete: "current-password", required: true });
  const fresh = input({ type: "password", autocomplete: "new-password", minlength: "12", required: true });
  put(root, pageHead("Settings", `Signed in as ${ctx.user.email}, with the role ${ctx.user.role}.`), h("div", { class: "grid" },
    card("Preferences", { wide: "w6" }, h("form", { class: "stack", on: { submit: async (e) => { e.preventDefault(); try { ctx.prefs = { ...ctx.prefs, ...(await api.put("/preferences", { default_instrument: symbol.value.trim(), default_timeframe: frame.value })) }; toast("Preferences saved."); } catch (error) { toast(error.message, "bad"); } } } },
      h("div", { class: "fields" }, field("First instrument", symbol), field("Chart bar size", frame), field("Colours", theme)), h("div", null, h("button", { type: "submit", class: "primary" }, "Save")))),
    card("Password", { wide: "w6" }, h("form", { class: "stack", on: { submit: async (e) => { e.preventDefault(); try { await api.put("/auth/password", { current_password: old.value, new_password: fresh.value, cookie: true }); old.value = fresh.value = ""; toast("Password changed. Other devices are signed out."); } catch (error) { toast(error.message, "bad"); } } } },
      h("div", { class: "fields" }, field("Current password", old), field("New password", fresh, "At least 12 characters")), h("div", { class: "row" }, h("button", { type: "submit", class: "primary" }, "Change password"), button("Sign out everywhere", async () => { await api.post("/auth/logout?everywhere=true"); location.reload(); })))),
    card("API keys", { kind: null, actions: button("Create a key", () => createKey(), "small"), note: "A key can never change passwords, limits, or other keys. A read-only key cannot trade, even in the paper account." }, keys),
    card("Use it from the Claude app", { note: "If a double-click does not open Claude, choose Extensions in Claude's settings, then Advanced settings, then Install Extension. What Claude reads here becomes part of your conversation with it." }, claudeSteps()),
    ctx.can("admin") ? card("People", { note: "Viewers can look. Traders can also analyse and paper-trade. Administrators can also manage people." }, users) : null,
    card("Your data", {}, h("div", { class: "row" }, button("Download my data", async () => {
      save(new Blob([JSON.stringify(await api.get("/history/export"), null, 2)], { type: "application/json" }), "apex-quantum-export.json");
    }), button("Delete my account", () => removeAccount(), "danger")))));

  function claudeSteps() {
    const about = h("p", null, "Ask Claude about your markets and it uses this application: prices, the agents, back-tests, and your paper account. It cannot place an order.");
    if (!["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) return h("div", { class: "stack" }, about, h("p", { class: "muted" }, "Open this page on the computer where APEX-QUANTUM runs to set it up."));
    return h("div", { class: "stack" }, about, h("ol", { class: "plain" },
      h("li", null, "Get the connection file."), h("li", null, "Create its key and copy it."), h("li", null, "Double-click the file. Claude opens and asks for the key.")),
    h("div", { class: "row" },
      button("Get the connection file", async () => save(await api.file("/mcp/bundle"), "apex-quantum.mcpb"), "primary"),
      button("Create its key", async () => {
        const allowed = (await api.get("/permissions")).api_key_scopes;
        await showNewKey(await api.post("/keys", { name: "Claude app", scopes: ["read", "analyze"].filter((s) => allowed.includes(s)), expires_in_days: 365 }));
      })));
  }

  const showKeys = () => load(keys, () => api.get("/keys"), (rows) => table([
    { title: "Name", cell: (k) => [k.name, h("span", { class: "sub" }, `${k.prefix}…`)] }, { title: "Can", cell: (k) => String(k.scopes).split(/[ ,]+/).map((s) => chip(words(s), s === "demo" ? "warn" : "plain")) },
    { title: "Last used", tight: true, cell: (k) => (k.last_used_at ? when(k.last_used_at) : "Never") }, { title: "Ends", tight: true, cell: (k) => (k.expires_at ? when(k.expires_at) : "Never") },
    { title: "", cell: (k) => (k.revoked ? chip("Revoked", "bad") : button("Revoke", async () => { await api.remove(`/keys/${k.key_id}`); await showKeys(); }, "small")) },
  ], rows, { empty: "No API keys.", caption: "API keys", cards: true }), { keep: true });

  async function createKey() {
    const allowed = (await api.get("/permissions")).api_key_scopes;
    const name = input({ type: "text", minlength: "2", maxlength: "120", value: "My key" });
    const days = input({ type: "number", min: "1", max: "3650", value: "90" });
    const texts = { read: "Read prices and my paper account", analyze: "Run analyses and back-tests", demo: "Place and close paper trades" };
    const boxes = allowed.map((s) => [s, ...check(texts[s] || words(s), s === "read", { disabled: s === "read" })]);
    const answer = await dialog("Create an API key", h("div", { class: "stack" }, h("div", { class: "fields" }, field("Name", name), field("Valid for (days)", days)), boxes.map(([, node]) => h("div", null, node))), [["Cancel", null], ["Create", () => ({ name: name.value.trim(), scopes: boxes.filter(([s, , box]) => s === "read" || box.checked).map(([s]) => s), expires_in_days: Number(days.value) || null }), "primary"]]);
    if (!answer) return;
    await showNewKey(await api.post("/keys", answer));
  }
  async function showNewKey(made) {
    const copy = button("Copy", async () => { await navigator.clipboard.writeText(made.api_key); toast("Copied."); });
    await dialog("Copy your key now", h("div", { class: "stack" }, notice("warn", "It is shown only once", "The server keeps only a fingerprint of it."), h("pre", null, made.api_key), h("div", null, copy)), [["Done", null, "primary"]]);
    await showKeys();
  }
  async function removeAccount() {
    const word = input({ type: "password", autocomplete: "current-password" });
    const secret = await dialog("Delete your account?", h("div", { class: "stack" }, notice("bad", "This cannot be undone", "Your paper trades, tests, alerts, keys, and images are deleted."), field("Your password", word)), [["Cancel", null], ["Delete for ever", () => word.value, "danger"]]);
    if (!secret) return;
    await api.remove("/auth/account", { password: secret });
    location.reload();
  }
  const showUsers = () => load(users, () => api.get("/admin/users"), (rows) => table([
    { title: "Person", cell: (u) => u.email }, { title: "Role", cell: (u) => (u.user_id === ctx.user.user_id ? words(u.role) : (() => { const s = select(["viewer", "trader", "admin"], u.role, { "aria-label": `Role of ${u.email}` }); s.addEventListener("change", async () => { try { await api.put(`/admin/users/${u.user_id}`, { role: s.value }); toast("Role changed. They need to sign in again."); } catch (error) { toast(error.message, "bad"); await showUsers(); } }); return s; })()) },
    { title: "Last sign-in", tight: true, cell: (u) => (u.last_login_at ? when(u.last_login_at) : "Never") },
    { title: "", cell: (u) => (u.user_id === ctx.user.user_id ? null : button(u.active ? "Switch off" : "Switch on", async () => { if (u.active && !(await confirm("Switch this account off?", "They are signed out at once.", "Switch off", "danger"))) return; await api.put(`/admin/users/${u.user_id}`, { active: !u.active }); await showUsers(); }, "small")) },
  ], rows, { caption: "People", cards: true }), { keep: true });
  await Promise.all([showKeys(), ctx.can("admin") ? showUsers() : null]);
  void facts;
}
