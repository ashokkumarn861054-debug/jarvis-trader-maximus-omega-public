// Speech in and out through what the browser offers. The application never receives a recording, only the text.
import { words } from "./ui.js";

const DEFAULTS = { lang: "en-IN", voice: "", rate: 1, aloud: true, where: "service", agreed: "", wake: false };
export const LANGUAGES = [["en-IN", "English (India)"], ["en-GB", "English (United Kingdom)"], ["en-US", "English (United States)"], ["en-AU", "English (Australia)"]];
/** Words that a general speech model often mishears. */
const NAMES = ["Reliance", "Nifty", "Bank Nifty", "Infosys", "TCS", "HDFC Bank", "Bitcoin", "Ethereum", "stop loss", "JARVIS"];
const PROBLEMS = {
  "not-allowed": "The microphone is blocked for this page. Click the sign beside the address and allow it.",
  "service-not-allowed": "This browser does not offer speech recognition here. You can type instead.",
  "audio-capture": "No microphone was found.",
  network: "The speech service could not be reached.",
  "language-not-supported": "This language cannot be recognized here. Choose another one in the settings.",
};
const PAGES = {
  dashboard: ["mission control", "dashboard", "home"], markets: ["markets", "market overview"], charts: ["charts", "chart workspace"], trade: ["paper trading", "trading", "positions"],
  brokers: ["brokers"], portfolio: ["portfolio"], risk: ["risk center", "risk", "limits"], assistant: ["assistant", "ask jarvis"], council: ["council", "ai council"], agents: ["agents"],
  lab: ["strategy lab", "lab", "strategies"], news: ["news", "news and events", "calendar"], screenshot: ["chart picture", "screenshot"], alerts: ["alerts", "notifications"], system: ["system health", "system"], settings: ["settings"],
};

const Engine = () => window.SpeechRecognition || window.webkitSpeechRecognition || null;
/** On phones only one program at a time may use the microphone, so there is no level meter beside the recognizer. */
const oneListener = () => /Android|iPhone|iPad/.test(navigator.userAgent);

export function settings() {
  try { return { ...DEFAULTS, ...JSON.parse(localStorage.getItem("voice") || "{}") }; } catch { return { ...DEFAULTS }; }
}
export function change(next) {
  const now = { ...settings(), ...next };
  localStorage.setItem("voice", JSON.stringify(now));
  window.dispatchEvent(new Event("voicechange"));
  return now;
}

/** The company whose service this browser uses when speech is not recognized on this computer. */
export function service() {
  const agent = navigator.userAgent;
  return /Edg\//.test(agent) ? "Microsoft" : /Chrome\//.test(agent) ? "Google" : /Safari\//.test(agent) ? "Apple" : "the maker of this browser";
}

let probe = null;
/**
 * Whether the browser can recognize a language on this computer. In some browsers this very question ends the page
 * (seen in Chromium 159), so a mark is left while it is asked. If the mark is still there later, nobody asks again.
 */
async function onThisComputer(engine, lang) {
  if (!engine.available || localStorage.getItem("voice-asking")) return "unavailable";
  localStorage.setItem("voice-asking", lang);
  try { return await engine.available({ langs: [lang], processLocally: true }); } catch { return "unavailable"; } finally { localStorage.removeItem("voice-asking"); }
}

/** Where speech in a language can become text: on this computer when the person chose that, through a service, or not at all. */
export async function hearing(lang = settings().lang) {
  const engine = Engine();
  if (!engine) return { supported: false, local: "unavailable", here: false };
  let local = "";
  if (settings().where === "here") {
    probe ||= onThisComputer(engine, lang).finally(() => { probe = null; });
    local = await probe;
  }
  return { supported: true, local, here: local === "available", service: service() };
}
export const install = (lang) => Engine().install({ langs: [lang], processLocally: true });

/** How loud it is, from 0 to 1, about 16 times a second. The sound itself is not kept anywhere. */
async function meter(onLevel) {
  if (!navigator.mediaDevices?.getUserMedia || oneListener()) return () => {};
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  const audio = new AudioContext();
  const analyser = audio.createAnalyser();
  analyser.fftSize = 512;
  audio.createMediaStreamSource(stream).connect(analyser);
  const wave = new Uint8Array(analyser.fftSize);
  const beat = setInterval(() => {
    analyser.getByteTimeDomainData(wave);
    onLevel(Math.min(1, Math.sqrt(wave.reduce((sum, v) => sum + ((v - 128) / 128) ** 2, 0) / wave.length) * 4));
  }, 60);
  return () => { clearInterval(beat); for (const track of stream.getTracks()) track.stop(); audio.close(); onLevel(0); };
}

/** Listen until ``stop`` is called or, without ``keep``, until the person stops speaking. ``done`` gives the text. */
export async function listen({ lang, here, keep = false, onText = () => {}, onLevel = () => {} }) {
  let close = () => {};
  try { close = await meter(onLevel); } catch (error) { throw new Error(PROBLEMS[error.name === "NotFoundError" ? "audio-capture" : "not-allowed"], { cause: error }); }
  const engine = new (Engine())();
  Object.assign(engine, { lang, interimResults: true, continuous: keep, maxAlternatives: 1 });
  if (here) {
    engine.processLocally = true;
    if (window.SpeechRecognitionPhrase) try { engine.phrases = NAMES.map((name) => new window.SpeechRecognitionPhrase(name, 3)); } catch { /* It works without the hints. */ }
  }
  let heard = "";
  let fault = "";
  const done = new Promise((resolve, reject) => {
    engine.onresult = (event) => {
      heard = [...event.results].map((r) => r[0].transcript).join(" ").replace(/\s+/g, " ").trim();
      onText(heard, [...event.results].every((r) => r.isFinal));
    };
    engine.onerror = (event) => { fault = event.error; };
    engine.onend = () => {
      close();
      if (fault === "aborted") resolve("");
      else if (heard || !fault || fault === "no-speech") resolve(heard);
      else reject(new Error(PROBLEMS[fault] || `Listening failed (${fault}).`));
    };
  });
  try { engine.start(); } catch (error) { close(); throw error; }
  return { done, stop: () => engine.stop(), drop: () => { heard = ""; fault = "aborted"; engine.abort(); } };
}

export const canSpeak = () => "speechSynthesis" in window;
/** Voices for a language. Those that work on this computer come first. */
export function voices(lang = settings().lang) {
  const all = canSpeak() ? speechSynthesis.getVoices() : [];
  const rank = (v) => (v.localService ? 0 : 2) + (v.lang.replace("_", "-") === lang ? 0 : 1);
  return all.filter((v) => v.lang.slice(0, 2) === lang.slice(0, 2)).sort((a, b) => rank(a) - rank(b));
}
export function chosenVoice() {
  const { voice } = settings();
  const all = voices();
  return all.find((v) => v.voiceURI === voice) || all.find((v) => v.localService) || null;
}

/** An answer as a person would read it out: signs and symbols become words. */
export function speakable(text, sentences = 6) {
  const plain = String(text || "").replace(/^- /gm, "").replace(/\b([A-Z&]{2,})\.(NS|BO)\b/g, "$1").replace(/₹\s?/g, "rupees ").replace(/\$\s?/g, "dollars ").replace(/%/g, " percent")
    .replace(/[▲▼▬•*_#`]/g, " ").replace(/\n+/g, " ").replace(/\s+/g, " ").trim();
  const parts = plain.match(/[^.!?]+(?:[.!?](?!\s|$)[^.!?]*)*[.!?]*/g)?.map((x) => x.trim()).filter(Boolean) || [];
  return parts.length > sentences ? [...parts.slice(0, sentences), "The rest is on the screen."] : parts;
}

/** Read sentences aloud, one after the other. Returns a function that stops at once. */
export function speak(parts, { onBeat = () => {}, onEnd = () => {} } = {}) {
  if (!canSpeak() || !parts.length) { onEnd(); return () => {}; }
  speechSynthesis.cancel();
  const { lang, rate } = settings();
  const voice = chosenVoice();
  let over = false;
  const end = () => { if (!over) { over = true; onEnd(); } };
  parts.forEach((part, i) => {
    const line = new SpeechSynthesisUtterance(part);
    Object.assign(line, { lang: voice?.lang || lang, rate, voice });
    line.onboundary = () => onBeat();
    line.onstart = () => onBeat();
    if (i === parts.length - 1) line.onend = end;
    line.onerror = end;
    speechSynthesis.speak(line);
  });
  return () => { speechSynthesis.cancel(); end(); };
}

const NUMBER = "(\\d[\\d,]*(?:\\.\\d+)?)";
const ORDER = new RegExp(`^(?:please )?(?:prepare |make |draft )?(?:an? )?(?:order to )?(buy|sell)(?: order)?(?: for)? ${NUMBER} (?:shares? |units? |lots? )?(?:of )?(.+?)(?: (?:at|limit) ${NUMBER})?(?: (?:with |and )?(?:an? )?stop(?: ?loss)?(?: at| of)? ${NUMBER})?$`, "i");
const amount = (text) => (text ? Number(text.replaceAll(",", "")) : null);

/** What a spoken sentence asks for. An order is only ever a filled-in form: nothing here can send one. */
export function commandOf(said) {
  const text = said.trim().replace(/[.?!]+$/, "").replace(/^(?:hey |ok |okay )?jarvis[,:]? /i, "");
  if (/^(?:stop|quiet|be quiet|cancel|never ?mind|enough|thank you|thanks)$/i.test(text)) return { do: "stop" };
  const order = text.match(ORDER);
  if (order) return { do: "draft", side: order[1].toUpperCase(), quantity: amount(order[2]), name: order[3].trim(), limit: amount(order[4]), stop: amount(order[5]) };
  const chart = text.match(/^(?:open|show|show me) (?:the )?chart (?:of|for) (.+)$/i);
  if (chart) return { do: "chart", name: chart[1] };
  const open = text.match(/^(?:open|show|show me|go to|take me to) (?:the |my )?(.+?)(?: page)?$/i);
  const target = open && Object.entries(PAGES).find(([, names]) => names.includes(open[1].toLowerCase()));
  if (target) return { do: "open", page: target[0], title: words(target[1][0]) };
  return { do: "ask", text: said.trim() };
}
