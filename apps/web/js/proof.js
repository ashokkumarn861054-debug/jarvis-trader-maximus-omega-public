// Asking again who is there, before something that matters: the password, and a code once an authenticator app is set up.
import { api } from "./api.js";
import { field, formDialog, h, input } from "./ui.js";

/** The fields to fill in, and what the server wants from them. */
export async function proof() {
  const { enabled } = await api.get("/auth/second-step");
  const password = input({ type: "password", autocomplete: "current-password", required: true, maxlength: "1024" });
  const code = input({ type: "text", inputmode: "numeric", autocomplete: "one-time-code", pattern: "[0-9 ]{6,7}", maxlength: "7", required: true, placeholder: "123 456", class: "code" });
  return {
    enabled,
    node: h("div", { class: "fields" }, field("Your password", password), enabled ? field("Code from your authenticator app", code) : null),
    values: () => ({ password: password.value, ...(enabled ? { code: code.value.replace(/\s/g, "") } : {}) }),
  };
}

/** A dialog that asks for the proof and then runs something with it. Resolves with the result, or null when cancelled. */
export async function askProof(title, body, run, { label = "Continue", kind = "primary", style = "" } = {}) {
  const who = await proof();
  return formDialog(title, [typeof body === "string" ? h("p", null, body) : body, who.node], { label, kind, style, run: () => run(who.values()) });
}
