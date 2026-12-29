// The page a broker sends the person back to. The one-time answer leaves the address bar before anything else happens.
import { api } from "./api.js";
import { h, problem, put } from "./ui.js";

const { state = "", ...answer } = Object.fromEntries(new URLSearchParams(location.search));
history.replaceState(null, "", location.pathname);

const box = document.getElementById("callback");
const back = (text = "Open the Brokers page") => h("a", { class: "button primary", href: "/#/brokers" }, text);

if (!state) {
  put(box, h("h1", null, "Nothing to finish"), h("p", null, "This page is only for the moment when a broker sends you back after a sign-in."), back());
} else {
  api.post("/brokers/sign-in", { state, answer }).then((account) => {
    put(box, h("h1", null, `Signed in to ${account.broker_title}`), h("p", null, `${account.label} ${account.hint}: ${account.badge.toLowerCase()}. ${account.meaning}`),
      account.reconciled ? h("p", { class: "muted" }, "Holdings and orders were compared, and they agree.") : h("p", { class: "muted" }, "Look at the account: its record needs your attention before it can take orders."),
      h("a", { class: "button primary", href: `/#/brokers/${encodeURIComponent(account.id)}` }, "Open the account"));
    document.title = "Signed in";
  }).catch((error) => {
    document.title = "The sign-in did not finish";
    put(box, h("h1", null, "The sign-in did not finish"),
      error.status === 401 ? h("p", null, "Your session here has ended. Sign in to APEX-QUANTUM first, and then start again from the Brokers page.") : problem(error), back("Try again from the Brokers page"));
  });
}
