// The desktop companion: what it is, how to start it, and the question whether a companion may be connected.
import { api } from "../api.js";
import { mountOrb } from "../orb.js";
import { sigil } from "../sigils.js";
import { button, card, chip, clock, facts, h, load, notice, pageHead, problem, put, table, toast, when } from "../ui.js";

const STATES = [
  ["idle", "Calm", "Nothing needs you. A few pictures a second."],
  ["listening", "Listening", "Windows writes down what you say. Golden rings show it."],
  ["thinking", "Thinking", "Your question is being worked on."],
  ["speaking", "Speaking", "It reads the answer aloud and moves with each word."],
  ["working", "Working", "It shows the step, who is working, and how far they are."],
  ["alert", "Alert", "Something needs you. It says how serious it is and what to do."],
  ["offline", "Asleep or not connected", "Nothing moves, so it costs next to nothing."],
];
const FACES = [["jarvis", "JARVIS", "An orb"], ["ultron", "ULTRON", "A gauge with a visor"], ["optimus", "OPTIMUS PRIME", "Two camera lenses"], ["bumblebee", "BUMBLEBEE", "A scout with feelers"]];
const NAME = "Desktop companion on ";

export async function page(root, params) {
  return params[0] ? decision(root, params[0]) : about(root);
}

/** A companion has asked. The person compares the code and decides. */
async function decision(root, id) {
  const box = h("div");
  put(root, pageHead("Connect the desktop companion", "Only you can allow this, and you can take it back at any time."), h("div", { class: "grid" }, card("Is this your companion?", { wide: "w7 hud" }, box),
    card("What it may do", { wide: "w5" }, h("div", { class: "stack" }, h("ul", { class: "plain" }, ["Read prices, your paper account, notifications, and what is being worked on", "Ask JARVIS and the AI council, like you on the pages"].map((t) => h("li", null, t))),
      h("h3", null, "What it can never do"), h("ul", { class: "plain" }, ["Place, confirm, or cancel an order, on paper or with real money", "Turn an emergency stop on or off, or change a limit", "Read your broker accounts, or make another key"].map((t) => h("li", null, t)))))));
  const ask = () => api.get(`/companion/pairings/${encodeURIComponent(id)}`);
  const answer = async (allow) => {
    try {
      await api.post(`/companion/pairings/${encodeURIComponent(id)}/decision`, { allow });
      put(box, allow ? notice("", "It is connected", "The companion shows it in a moment. You can close this page. To end it later, revoke its key in the settings or on the page Desktop companion.") : notice("warn", "It was not connected", "The companion got no key."),
        h("div", { class: "row" }, h("a", { class: "button", href: "#/companion" }, "About the companion"), h("a", { class: "button primary", href: "#/dashboard" }, "Mission control")));
    } catch (error) { put(box, problem(error, () => load(box, ask, draw))); }
  };
  const draw = (p) => (p.state !== "waiting" ? notice("warn", "This was already answered", "Start the connection again in the companion, if you need to.") : h("div", { class: "stack" },
    h("p", null, "The companion shows a code. Allow it only if it is exactly this one:"),
    h("p", { class: "readout pair-code", "aria-label": `Code ${[...p.code].join(" ")}` }, p.code),
    facts([["Computer", p.device], ["The request ends", clock(p.expires_at)], ["The key ends", "After one year, or when you revoke it"]]),
    h("div", { class: "row" }, button("Allow this companion", () => answer(true), "primary"), button("Refuse", () => answer(false)))));
  await load(box, ask, draw);
}

async function about(root) {
  const canvas = h("canvas", { class: "orb", role: "img", "aria-label": "The hologram" });
  const says = h("p", { class: "muted center", role: "status" });
  const keys = h("div");
  const picks = h("div", { class: "row states", role: "group", "aria-label": "Try a state" });
  put(root, pageHead("Desktop companion", "A small hologram that stays above your windows. It shows what is going on, warns you, and answers questions, also while no page is open."),
    h("div", { class: "grid" },
      card("The hologram", { wide: "w5 hud" }, h("div", { class: "orb-panel" }, canvas, h("span", { class: "orb-name" }, "JARVIS"), says, picks)),
      card("Start it", { wide: "w7" }, h("ol", { class: "steps" },
        h("li", null, h("strong", null, "Start APEX-QUANTUM as usual"), h("p", { class: "muted" }, "With start.bat. The companion needs it for everything that it shows.")),
        h("li", null, h("strong", null, "Double-click companion.bat"), h("p", { class: "muted" }, "It is in the same folder. The first time it installs the part that draws on the desktop, about 80 MB.")),
        h("li", null, h("strong", null, "Press Connect in the companion"), h("p", { class: "muted" }, "A page opens here. Compare the code and allow it. Nothing has to be typed or copied.")),
        h("li", null, h("strong", null, "Right-click the hologram for its menu"), h("p", { class: "muted" }, "Quiet mode, always on top, start with Windows, and your own pictures are there. Drag it to where you want it.")))),
      card("Who it can ask", { wide: "w6", note: "The faces are drawings made for this application. They are not the figures from any film. You can use pictures of your own instead." },
        h("ul", { class: "desks" }, FACES.map(([id, name, look]) => h("li", null, sigil(id), h("div", null, h("strong", null, name), h("span", { class: "sub" }, look)))))),
      card("Your voice", { wide: "w6" }, h("div", { class: "stack" }, h("p", null, "The microphone button of the companion opens the voice typing of Windows (Windows key and H). Windows shows its own sign while it listens and sends your speech to Microsoft to turn it into text. The companion gets only the text."),
        h("p", null, "Answers are read by the voices of Windows on your computer. No text leaves it for that."), h("p", { class: "small muted" }, "A spoken question can never place an order. The companion has no way to do so."))),
      card("Connected companions", { note: "Each has a key of its own that can read and ask, and nothing else." }, keys)));
  const orb = mountOrb(canvas, { points: 420 });
  const show = (id) => {
    orb.state(id);
    says.textContent = STATES.find((s) => s[0] === id)[2];
    for (const node of picks.children) node.setAttribute("aria-pressed", String(node.dataset.state === id));
  };
  put(picks, STATES.map(([id, title]) => h("button", { type: "button", class: "small", dataset: { state: id }, on: { click: () => show(id) } }, title)));
  show("idle");
  const list = () => load(keys, async () => (await api.get("/keys")).filter((k) => k.name.startsWith(NAME)), (rows) => table([
    { title: "Computer", cell: (k) => k.name.slice(NAME.length) }, { title: "State", cell: (k) => (k.revoked ? chip("Revoked", "bad") : chip("Connected", "good")) },
    { title: "Last used", tight: true, cell: (k) => (k.last_used_at ? when(k.last_used_at) : "Never") }, { title: "Ends", tight: true, cell: (k) => (k.expires_at ? when(k.expires_at) : "Never") },
    { title: "", cell: (k) => (k.revoked ? null : button("Disconnect", async () => { await api.remove(`/keys/${k.key_id}`); toast("The companion is disconnected."); await list(); }, "small")) },
  ], rows, { empty: "No companion is connected.", caption: "Companions", cards: true }), { keep: true });
  await list();
  return () => orb.stop();
}
