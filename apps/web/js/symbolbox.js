// A box for an instrument that suggests names while the person types.
import { api, query } from "./api.js";
import { h, input, put, toast } from "./ui.js";

let boxes = 0;
/** ``onPick`` receives the symbol of a chosen suggestion, or the typed text after Enter. */
export function symbolBox({ value = "", label = "Instrument", placeholder = "RELIANCE.NS", onPick = null, required = false } = {}) {
  const id = `suggest-${(boxes += 1)}`;
  const box = input({ type: "text", value, required, maxlength: "40", placeholder, "aria-label": label, autocomplete: "off", spellcheck: "false", role: "combobox", "aria-expanded": "false", "aria-controls": id, "aria-autocomplete": "list" });
  const list = h("div", { class: "suggest", role: "listbox", id });
  list.hidden = true;
  let pause;
  let picked = -1;
  let turn = 0;
  const close = () => { list.hidden = true; picked = -1; box.setAttribute("aria-expanded", "false"); box.removeAttribute("aria-activedescendant"); };
  const choose = (symbol) => { box.value = symbol; close(); box.dispatchEvent(new Event("input", { bubbles: true })); clearTimeout(pause); onPick?.(symbol); };
  box.addEventListener("input", (event) => {
    if (!event.isTrusted) return;
    clearTimeout(pause);
    const text = box.value.trim();
    if (text.length < 2) { close(); return; }
    pause = setTimeout(async () => {
      const mine = (turn += 1);
      try {
        const rows = await api.get(`/markets/instruments${query({ search: text, limit: 8 })}`);
        if (mine !== turn || document.activeElement !== box) return;
        if (!rows.length || (rows.length === 1 && rows[0].symbol === text.toUpperCase())) { close(); return; }
        put(list, rows.map((r, i) => h("a", { href: `#/markets/${encodeURIComponent(r.symbol)}`, id: `${id}-${i}`, role: "option", data: { symbol: r.symbol }, on: { pointerdown: (e) => e.preventDefault(), click: (e) => { e.preventDefault(); choose(r.symbol); } } }, r.symbol, h("small", null, r.name))));
        list.hidden = false;
        picked = -1;
        box.setAttribute("aria-expanded", "true");
      } catch (error) { toast(error.message, "bad"); }
    }, 170);
  });
  box.addEventListener("keydown", (event) => {
    const options = [...list.querySelectorAll("a")];
    if (event.key === "Escape" && !list.hidden) { close(); event.stopPropagation(); }
    else if ((event.key === "ArrowDown" || event.key === "ArrowUp") && !list.hidden) {
      event.preventDefault();
      picked = (picked + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
      options.forEach((o, i) => o.setAttribute("aria-selected", String(i === picked)));
      box.setAttribute("aria-activedescendant", options[picked].id);
    } else if (event.key === "Enter") {
      if (!list.hidden && picked >= 0) { event.preventDefault(); choose(options[picked].dataset.symbol); }
      else if (onPick && box.value.trim()) { event.preventDefault(); clearTimeout(pause); turn += 1; close(); onPick(box.value.trim().toUpperCase()); }
    }
  });
  box.addEventListener("blur", () => { clearTimeout(pause); turn += 1; close(); });
  const node = h("div", { class: "search" }, box, list);
  node.box = box;
  return node;
}
