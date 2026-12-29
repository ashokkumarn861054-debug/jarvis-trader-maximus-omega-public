// One place to reach everything: pages, actions, instruments, and a question to the assistant. Ctrl K or / opens it.
import { api, query } from "./api.js";
import { icon } from "./icons.js";
import { h, input, put } from "./ui.js";

export const go = (page) => { location.hash = `#/${page}`; };
export const openInstrument = (symbol) => go(`markets/${encodeURIComponent(symbol)}`);

/** ``pages`` are [id, title, words]; ``actions`` are { title, hint, icon, run, when }. */
export function palette({ pages, actions }) {
  let open = null;
  return function show(start = "") {
    if (open) return;
    const box = input({ type: "search", placeholder: "Find an instrument, a page, or an action, or ask a question", "aria-label": "Find anything", autocomplete: "off", spellcheck: "false", role: "combobox", "aria-expanded": "true", "aria-controls": "palette-results", maxlength: "300" });
    const results = h("div", { class: "results", id: "palette-results", role: "listbox" });
    const dialog = h("dialog", { class: "palette", "aria-label": "Find anything" },
      h("div", { class: "ask-line" }, icon("search"), box, h("kbd", null, "Esc")), results,
      h("div", { class: "keys", "aria-hidden": "true" }, h("span", null, "↑ ↓ choose"), h("span", null, "Enter open"), h("span", null, "Ctrl K anywhere")));
    let items = [];
    let picked = 0;
    let turn = 0;
    let pause;
    let answered = null;
    const close = () => { clearTimeout(pause); dialog.close(); dialog.remove(); open = null; };
    const run = (item) => { close(); item.run(); };
    const mark = () => [...results.querySelectorAll("a")].forEach((node, i) => { node.setAttribute("aria-selected", String(i === picked)); if (i === picked) { box.setAttribute("aria-activedescendant", node.id); node.scrollIntoView({ block: "nearest" }); } });
    const draw = (groups) => {
      items = groups.flatMap(([, list]) => list);
      picked = Math.min(picked, Math.max(0, items.length - 1));
      let at = 0;
      put(results, groups.filter(([, list]) => list.length).map(([title, list]) => [h("h3", null, title), list.map((item) => {
        const mine = at;
        at += 1;
        return h("a", { id: `found-${mine}`, href: item.href || "#", role: "option", on: { click: (event) => { event.preventDefault(); run(item); }, pointermove: () => { if (picked !== mine) { picked = mine; mark(); } } } }, icon(item.icon || "arrow"), h("span", null, item.title), item.hint ? h("small", null, item.hint) : null);
      })]));
      mark();
    };
    const find = async () => {
      const text = box.value.trim();
      const low = text.toLowerCase();
      const mine = (turn += 1);
      const fits = (words) => !low || low.split(/\s+/).every((part) => words.toLowerCase().includes(part));
      const known = [
        ["Pages", pages.filter(([, title, words]) => fits(`${title} ${words || ""}`)).slice(0, low ? 6 : 20).map(([id, title]) => ({ title, icon: id, href: `#/${id}`, run: () => go(id) }))],
        ["Actions", actions.filter((a) => (!a.when || a.when()) && fits(`${a.title} ${a.words || ""}`)).map((a) => a)],
      ];
      const question = text.length > 5 ? [["Ask", [{ title: `Ask JARVIS: ${text}`, icon: "assistant", run: () => { sessionStorage.setItem("question", text); if (location.hash === "#/assistant") window.dispatchEvent(new HashChangeEvent("hashchange")); else go("assistant"); } }]]] : [];
      draw([...known, ...question]);
      if (!text) { answered = text; return; }
      try {
        const rows = await api.get(`/markets/instruments${query({ search: text, limit: 7 })}`);
        if (mine !== turn || !open) return;
        const found = rows.map((r) => ({ title: r.symbol, hint: r.name, icon: "charts", href: `#/markets/${encodeURIComponent(r.symbol)}`, run: () => openInstrument(r.symbol) }));
        // Somebody who types a name of a share wants the share first.
        draw([["Instruments", found], ...known, ...question]);
      } catch { /* The pages and actions stay usable without the server. */ }
      if (mine === turn) answered = text;
    };
    // Somebody who types fast and presses Enter means what they typed, not what the list showed before.
    const enter = async () => {
      if (answered !== box.value.trim()) { clearTimeout(pause); picked = 0; await find(); }
      if (open && items[picked]) run(items[picked]);
    };
    box.addEventListener("input", () => { picked = 0; clearTimeout(pause); pause = setTimeout(find, 130); });
    dialog.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); if (items.length) { picked = (picked + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length; mark(); } }
      else if (event.key === "Enter") { event.preventDefault(); enter(); }
    });
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
    dialog.addEventListener("click", (event) => { if (event.target === dialog) close(); });
    document.body.append(dialog);
    open = dialog;
    dialog.showModal();
    box.value = start;
    box.focus();
    find();
  };
}
