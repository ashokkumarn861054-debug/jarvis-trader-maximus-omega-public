// Talking to JARVIS on any page: hold the button, speak, and let go. Loaded when it is first used.
import { api, query } from "./api.js";
import { icon } from "./icons.js";
import { mountOrb } from "./orb.js";
import { proposalView } from "./proposal.js";
import { chosenVoice, change, commandOf, hearing, listen, settings, speak, speakable } from "./speech.js";
import { ticket } from "./ticket.js";
import { button, chip, dialog, h, problem, put } from "./ui.js";

const LEAN = { leans_up: "▲ Leans up", leans_down: "▼ Leans down", mixed: "Mixed" };
const WAKE = /\bjarvis\b[,.!?]?\s*(.*)$/i;

/** Said before the first recording, and again when the voice would go somewhere else. */
async function agree(ear) {
  const place = ear.here ? "here" : ear.service;
  if (settings().agreed === place) return true;
  const yes = await dialog("Before you talk", h("div", { class: "stack" },
    h("p", null, ear.here ? "Your speech becomes text on this computer. No sound leaves it." : `Your browser turns speech into text with a service of ${ear.service}. While you hold the button, your voice goes there.`),
    h("p", null, "This application gets only the text. It never receives or keeps a recording, and it listens only while the button shows it."),
    h("p", { class: "small muted" }, "Talking can fill in an order form. It can never send an order: you check the form and press the button yourself.")),
  [["Not now", false], ["Use the microphone", true, "primary"]]);
  if (yes) change({ agreed: place });
  return Boolean(yes);
}

export function voiceDock(ctx, talkButton) {
  const canvas = h("canvas", { class: "orb", "aria-hidden": "true" });
  const state = h("p", { class: "voice-state", role: "status" });
  const heard = h("p", { class: "heard" });
  const answer = h("div", { class: "voice-answer stack", "aria-live": "polite" });
  const where = h("p", { class: "small muted" });
  const mute = button("", () => { change({ aloud: !settings().aloud }); if (!settings().aloud) hush(); }, "small quiet");
  const typed = h("input", { type: "text", maxlength: "1000", placeholder: "Or type here", "aria-label": "Type a question or a command", autocomplete: "off" });
  const about = h("div", { class: "row" });
  const panel = h("section", { class: "voice-dock", role: "dialog", "aria-label": "Talk to JARVIS" },
    h("header", null, canvas, h("div", null, h("strong", null, "JARVIS"), state), h("button", { type: "button", class: "quiet icon-only", "aria-label": "Close", on: { click: () => close() } }, icon("close"))),
    heard, answer, about, h("form", { on: { submit: (event) => { event.preventDefault(); const text = typed.value.trim(); typed.value = ""; if (text) take(text); } } }, typed),
    h("div", { class: "row" }, mute, h("a", { class: "button small quiet", href: "#/settings" }, "Voice settings")), where);
  panel.hidden = true;
  document.body.append(panel);
  const orb = mountOrb(canvas, { points: 180 });
  let ear = null;       // what this browser can do
  let session = null;   // the running recognizer
  let guard = null;     // the recognizer that waits for the wake word
  let instrument = null; // what the talk is about
  let quiet = () => {};
  let turn = 0;

  const mood = (name, text) => { orb.state(name); state.textContent = text; talkButton.dataset.state = name; talkButton.setAttribute("aria-pressed", String(name === "listening")); };
  const hush = () => { quiet(); quiet = () => {}; };
  const settle = () => { mood("idle", ear?.supported === false ? "Type your question" : "Hold the button and speak"); watch(); };

  function drawFoot() {
    const { aloud } = settings();
    put(mute, aloud ? "Mute answers" : "Read answers aloud");
    const voice = chosenVoice();
    where.textContent = [
      !ear?.supported ? "This browser cannot turn speech into text. Chrome and Edge can." : ear.here ? "Speech becomes text on this computer." : `While you hold the button, your voice goes to ${ear.service}.`,
      aloud ? (voice ? (voice.localService ? "Answers are read by a voice on this computer." : `The text of answers goes to ${ear?.service || "a service"} to be read aloud.`) : "This browser has no English voice.") : "",
    ].join(" ");
    put(about, instrument ? [chip(`About ${instrument}`), button("Forget", () => { instrument = null; drawFoot(); }, "small quiet")] : null);
  }

  function tell(text, ...more) {
    put(answer, h("p", null, text), more);
    say(text);
  }
  function say(text) {
    hush();
    if (!settings().aloud) { settle(); return; }
    mood("speaking", "Speaking. Press the button to interrupt");
    let fade = 0;
    quiet = speak(speakable(text), {
      onBeat: () => { orb.level(1); clearTimeout(fade); fade = setTimeout(() => orb.level(0.25), 130); },
      onEnd: () => { orb.level(0); if (!session) settle(); },
    });
  }

  const find = async (name) => (await api.get(`/markets/instruments${query({ search: name, limit: 1 })}`))[0]?.symbol || null;

  async function prepare(order) {
    const symbol = await find(order.name);
    if (!symbol) { tell(`I do not know an instrument called ${order.name}.`); return; }
    instrument = symbol;
    const form = ticket(ctx, { symbol, side: order.side, origin: "voice", onPlaced: () => ctx.refreshCounts?.() });
    form.fill?.({ quantity: order.quantity, stop: order.stop, limit: order.limit });
    tell("I filled in the form. Nothing was sent. Check it, and press the button yourself.", form);
  }

  async function question(text) {
    mood("thinking", "Choosing agents and checking");
    put(answer, h("div", { class: "loading" }));
    const mine = (turn += 1);
    let found = await api.post("/assistant/ask", { question: text });
    // A question such as "And how risky is it?" goes on about the instrument of the last answer.
    if (found.status === "needs_instrument" && instrument) found = await api.post("/assistant/ask", { question: text, instrument });
    if (mine !== turn) return;
    if (found.instrument) instrument = found.instrument;
    const text2 = found.answer || "";
    put(answer,
      h("div", { class: "row" }, found.instrument ? chip(found.instrument) : null, LEAN[found.view?.label] ? chip(LEAN[found.view.label]) : null, found.data?.real === false ? chip("Simulated, not real", "bad") : null),
      text2.split(/\n+/).map((line) => h("p", { class: "wrap" }, line)), proposalView(found.proposal, ctx),
      found.session_id ? button("All details", () => { close(); location.hash = `#/assistant/${found.session_id}`; }, "small") : null);
    say(text2);
  }

  /** One spoken or typed sentence. */
  async function take(text) {
    hush();
    heard.textContent = text;
    drawFoot();
    const wish = commandOf(text);
    try {
      if (wish.do === "stop") { turn += 1; put(answer); settle(); } else if (wish.do === "open") { location.hash = `#/${wish.page}`; tell(`I opened ${wish.title.toLowerCase()}.`); } else if (wish.do === "chart") {
        const symbol = await find(wish.name);
        if (symbol) { instrument = symbol; location.hash = `#/charts/${encodeURIComponent(symbol)}`; tell(`Here is the chart of ${wish.name}.`); } else tell(`I do not know an instrument called ${wish.name}.`);
      } else if (wish.do === "draft") await prepare(wish);
      else await question(text);
    } catch (error) {
      put(answer, problem(error));
      mood("alert", "That did not work");
    }
    drawFoot();
  }

  async function begin(keep) {
    hush();
    guard?.drop();
    guard = null;
    heard.textContent = "";
    mood("listening", "Listening");
    try {
      const running = await listen({ lang: settings().lang, here: ear.here, keep, onText: (text) => { heard.textContent = text; }, onLevel: (level) => orb.level(level) });
      session = running;
      if (letGo) running.stop();
      const text = await running.done;
      if (session === running) session = null;
      if (text) await take(text); else { settle(); if (!keep) state.textContent = "I heard nothing. Try again"; }
    } catch (error) {
      session = null;
      put(answer, problem(error));
      mood("alert", "The microphone did not work");
    }
  }

  let letGo = false;
  async function open() {
    panel.hidden = false;
    ear = await hearing();
    drawFoot();
  }
  /** The button went down. Whatever is being said stops at once. */
  async function press() {
    hush();
    letGo = false;
    if (session) { session.stop(); return; }
    await open();
    if (!ear.supported) { settle(); typed.focus(); return; }
    if (settings().agreed !== (ear.here ? "here" : ear.service)) { if (await agree(ear)) { drawFoot(); settle(); } return; }
    await begin(true);
  }
  /** The button came up. After a short tap it goes on until the person stops speaking. */
  function release(short) {
    if (short && session) { const running = session; let last = Date.now(); let seen = ""; const wait = setInterval(() => { if (session !== running) { clearInterval(wait); return; } if (heard.textContent !== seen) { seen = heard.textContent; last = Date.now(); } if (Date.now() - last > (seen ? 1600 : 8000)) { clearInterval(wait); running.stop(); } }, 200); return; }
    letGo = true;
    session?.stop();
  }

  /** The wake word works only where speech is recognized on this computer, so nothing is sent anywhere all day long. */
  async function watch() {
    if (guard || session || !settings().wake || document.hidden) return;
    ear ||= await hearing();
    if (!ear.here || settings().agreed !== "here") return;
    talkButton.classList.add("armed");
    try {
      const running = await listen({ lang: settings().lang, here: true, keep: true, onText: (text, final) => {
        const match = text.match(WAKE);
        if (!match || (match[1] && !final)) return;
        running.drop();
        guard = null;
        panel.hidden = false;
        drawFoot();
        if (match[1].split(" ").length > 1) take(match[1]); else begin(false);
      } });
      guard = running;
      await running.done;
      if (guard === running) { guard = null; setTimeout(watch, 400); }
    } catch { guard = null; }
    if (!settings().wake) talkButton.classList.remove("armed");
  }

  function close() {
    turn += 1;
    hush();
    session?.drop();
    session = null;
    panel.hidden = true;
    mood("idle", "");
    watch();
  }
  const changed = () => { if (!settings().wake) { guard?.drop(); guard = null; talkButton.classList.remove("armed"); } hearing().then((next) => { ear = next; drawFoot(); watch(); }); };
  window.addEventListener("voicechange", changed);
  window.speechSynthesis?.addEventListener?.("voiceschanged", drawFoot);
  document.addEventListener("visibilitychange", () => { if (document.hidden) { guard?.drop(); guard = null; } else watch(); });
  mood("idle", "");
  watch();
  return { press, release, close, take: async (text) => { await open(); await take(text); }, stop() { close(); orb.stop(); window.removeEventListener("voicechange", changed); panel.remove(); } };
}
