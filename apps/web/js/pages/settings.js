import { api } from "../api.js";
import { askProof } from "../proof.js";
import { canSpeak, change, chosenVoice, hearing, install, LANGUAGES, settings, speak, voices } from "../speech.js";
import { button, card, check, chip, confirm, dialog, field, formDialog, h, input, load, notice, pageHead, put, s, select, table, toast, when, words } from "../ui.js";

/** The code for a phone's camera. Always dark on light, because many cameras cannot read the opposite. */
function squares(rows) {
  const size = rows.length + 8;
  const path = rows.flatMap((row, y) => [...row].map((dark, x) => (dark === "1" ? `M${x + 4} ${y + 4}h1v1h-1z` : ""))).join("");
  return s("svg", { viewBox: `0 0 ${size} ${size}`, class: "squares", role: "img", "aria-label": "Code for an authenticator app", "shape-rendering": "crispEdges" }, s("path", { d: `M0 0h${size}v${size}H0z`, fill: "#fff" }), s("path", { d: path, fill: "#000" }));
}

function save(blob, name) {
  const link = h("a", { href: URL.createObjectURL(blob), download: name });
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}

/** Language, voice, and where speech becomes text. These stay in this browser. */
async function drawVoice(box) {
  const now = settings();
  const ear = await hearing(now.lang);
  const again = (next) => { change(next); drawVoice(box); };
  const pick = (options, value, name) => { const node = select(options, value); node.addEventListener("change", () => again({ [name]: node.value })); return node; };
  const list = voices(now.lang);
  const rate = pick([["0.85", "Slow"], ["1", "Normal"], ["1.15", "Fast"], ["1.3", "Very fast"]], String(now.rate), "rate");
  const [aloudNode, aloud] = check("Read answers aloud", now.aloud);
  aloud.addEventListener("change", () => again({ aloud: aloud.checked }));
  const [wakeNode, wake] = check("Listen for the word \"Jarvis\" while a page is open", now.wake);
  wake.disabled = !ear.here;
  wake.addEventListener("change", () => again(wake.checked ? { wake: true, agreed: "here" } : { wake: false }));
  put(box,
    !ear.supported ? notice("warn", "This browser cannot turn speech into text", "Chrome and Edge can. You can still type, and answers can be read aloud.")
      : notice("", ear.here ? "Your speech stays on this computer" : `Your speech goes to ${ear.service}`, [ear.here ? "The browser recognizes it here. " : "The browser uses its maker's service for it, and only while you hold the button. ", "This application gets the text and never a recording.",
        h("div", { class: "row" },
          now.where !== "here" ? button("Recognize speech on this computer instead", () => again({ where: "here" }), "small") : button("Use the service instead", () => again({ where: "service", wake: false }), "small quiet"),
          ear.local === "downloadable" || ear.local === "downloading" ? button("Download what this computer needs", async (event) => { event.target.disabled = true; event.target.textContent = "Downloading"; if (!(await install(now.lang))) toast("The download did not work.", "bad"); again({}); }, "small primary") : null),
        now.where === "here" && ear.local === "unavailable" ? h("p", { class: "small" }, "This browser cannot do it for this language. English (United States) is the most likely to work.") : null]),
    h("div", { class: "fields" }, field("Language", pick(LANGUAGES, now.lang, "lang"), "JARVIS understands English"),
      field("Voice", canSpeak() && list.length ? pick([["", "The first one on this computer"], ...list.map((v) => [v.voiceURI, `${v.name}${v.localService ? "" : " (needs the internet)"}`])], now.voice, "voice") : h("p", { class: "small muted" }, "This browser has no voice for this language.")), field("Speed", rate)),
    aloudNode, wakeNode, ear.here ? null : h("p", { class: "small muted" }, "The wake word needs recognition on this computer. Otherwise the microphone would send sound away all the time."),
    h("div", { class: "row" }, button("Try the voice", () => speak(["Good day. This is how I sound."]), "small"), now.agreed ? button("Forget my permission", () => again({ agreed: "", wake: false }), "small quiet") : null, chosenVoice() ? null : h("span", { class: "small muted" }, "No voice on this computer")));
}

export async function page(root, _params, ctx) {
  const voice = h("div", { class: "stack" });
  const keys = h("div");
  const users = h("div");
  const second = h("div");
  const symbol = input({ type: "text", maxlength: "40", value: ctx.prefs.default_instrument || "" });
  const frame = select([["M5", "5 minutes"], ["M15", "15 minutes"], ["H1", "1 hour"], ["D1", "Daily"], ["W1", "Weekly"]], ctx.prefs.default_timeframe);
  const theme = select([["dark", "Dark"], ["light", "Light"], ["system", "Same as the device"]], localStorage.getItem("theme") || "dark");
  theme.addEventListener("change", () => { localStorage.setItem("theme", theme.value); ctx.applyTheme(); });
  const old = input({ type: "password", autocomplete: "current-password", required: true });
  const fresh = input({ type: "password", autocomplete: "new-password", minlength: "12", required: true });
  put(root, pageHead("Settings", `Signed in as ${ctx.user.email}, with the role ${ctx.user.role}.`), h("div", { class: "grid" },
    card("Preferences", { wide: "w6" }, h("form", { class: "stack", on: { submit: async (e) => { e.preventDefault(); try { ctx.prefs = { ...ctx.prefs, ...(await api.put("/preferences", { default_instrument: symbol.value.trim(), default_timeframe: frame.value })) }; toast("Preferences saved."); } catch (error) { toast(error.message, "bad"); } } } },
      h("div", { class: "fields" }, field("First instrument", symbol), field("Chart bar size", frame), field("Colours", theme)), h("div", null, h("button", { type: "submit", class: "primary" }, "Save")))),
    card("Voice", { wide: "w6", note: "Hold the microphone at the top of any page, or the V key, and speak. A spoken order is only a filled-in form: you check it and press the button yourself." }, voice),
    card("Password", { wide: "w6" }, h("form", { class: "stack", on: { submit: async (e) => { e.preventDefault(); try { await api.put("/auth/password", { current_password: old.value, new_password: fresh.value, cookie: true }); old.value = fresh.value = ""; toast("Password changed. Other devices are signed out."); } catch (error) { toast(error.message, "bad"); } } } },
      h("div", { class: "fields" }, field("Current password", old), field("New password", fresh, "At least 12 characters")), h("div", { class: "row" }, h("button", { type: "submit", class: "primary" }, "Change password"), button("Sign out everywhere", async () => { await api.post("/auth/logout?everywhere=true"); location.reload(); })))),
    card("Authenticator app", { wide: "w6", note: "Real-money orders need it, and so does everything that makes a limit looser." }, second),
    card("API keys", { wide: "w6", actions: button("Create a key", () => createKey(), "small"), note: "A key can never change passwords, limits, or other keys. A read-only key cannot trade, even in the paper account." }, keys),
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

  const showSecond = () => load(second, () => api.get("/auth/second-step"), ({ enabled, since }) => h("div", { class: "stack" },
    h("div", { class: "row" }, chip(enabled ? "In use" : "Not set up", enabled ? "good" : "plain"), h("span", { class: "small muted" }, enabled ? `Since ${when(since, { time: false })}` : "A code from your phone, next to the password.")),
    h("div", { class: "row" }, enabled ? button("Remove it", async () => {
      if (!(await askProof("Remove the authenticator app?", "Any permission for real orders ends at once. The code below is the last one you need.", (who) => api.post("/auth/second-step/remove", who), { label: "Remove it", kind: "danger" }))) return;
      toast("The authenticator app is removed.");
      await showSecond();
    }, "small") : button("Set it up", () => setUp(), "primary"))), { keep: true });

  async function setUp() {
    const word = input({ type: "password", autocomplete: "current-password", required: true, maxlength: "1024" });
    const made = await formDialog("Set up an authenticator app", [h("p", null, "You need an app on your phone that shows six-digit codes, such as Google Authenticator, Microsoft Authenticator, or Aegis."), field("Your password", word)], { label: "Continue", run: () => api.post("/auth/second-step", { password: word.value }) });
    if (!made) return;
    const code = input({ type: "text", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9 ]{6,7}", maxlength: "7", required: true, placeholder: "123 456", class: "code" });
    const done = await formDialog("Scan this with your app", [h("div", { class: "scan" }, squares(made.squares), h("div", { class: "stack" }, h("p", null, "Point the app's camera at the picture. It then shows a new code every 30 seconds."), h("p", { class: "small muted" }, "Without a camera, type this key into the app:"), h("code", { class: "wrap" }, made.secret.match(/.{1,4}/g).join(" ")), field("The code it shows now", code)))],
      { label: "Finish", style: "wide-dialog", run: () => api.post("/auth/second-step/confirm", { code: code.value.replace(/\s/g, "") }) });
    toast(done ? "The authenticator app is in use." : "Nothing was changed.");
    await showSecond();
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
  await Promise.all([drawVoice(voice), showKeys(), showSecond(), ctx.can("admin") ? showUsers() : null]);
}
