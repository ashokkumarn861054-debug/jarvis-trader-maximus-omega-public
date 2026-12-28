// The API reference, drawn from the server's own description of its routes.
import { chip, h, input, problem, put, table } from "./ui.js";

const root = document.getElementById("docs");
const nameOf = (ref) => ref.split("/").pop();

function typeOf(schema) {
  if (!schema) return "";
  if (schema.$ref) return nameOf(schema.$ref);
  if (schema.anyOf) return schema.anyOf.map(typeOf).filter((t) => t !== "null").join(" or ") + (schema.anyOf.some((s) => s.type === "null") ? ", optional" : "");
  if (schema.type === "array") return `list of ${typeOf(schema.items)}`;
  if (schema.enum) return schema.enum.join(" | ");
  return schema.type || "any";
}

function fields(schema, all) {
  const found = schema?.$ref ? all[nameOf(schema.$ref)] : schema;
  if (!found?.properties) return null;
  const needed = new Set(found.required || []);
  return table([
    { title: "Field", cell: ([name]) => h("code", null, name) },
    { title: "Type", cell: ([, value]) => typeOf(value) },
    { title: "Needed", cell: ([name]) => (needed.has(name) ? "Yes" : "No") },
    { title: "Default", cell: ([, value]) => (value.default === undefined ? "" : h("code", null, JSON.stringify(value.default))) },
  ], Object.entries(found.properties));
}

try {
  const answer = await fetch("/api/openapi.json");
  if (!answer.ok) throw new Error(`The server answered ${answer.status}.`);
  const spec = await answer.json();
  const groups = new Map();
  for (const [path, methods] of Object.entries(spec.paths)) {
    for (const [method, route] of Object.entries(methods)) {
      const group = route.tags?.[0] || "Other";
      if (!groups.has(group)) groups.set(group, []);
      const node = h("details", { class: "card" }, h("summary", null, chip(method.toUpperCase(), method === "get" ? "fact" : method === "delete" ? "bad" : "warn"), " ", h("code", null, path), " ", h("span", { class: "muted" }, route.summary)),
        h("div", { class: "stack" }, route.description ? h("p", null, route.description) : null,
          route.parameters?.length ? [h("h3", null, "Parameters"), table([{ title: "Name", cell: (p) => h("code", null, p.name) }, { title: "In", cell: (p) => p.in }, { title: "Type", cell: (p) => typeOf(p.schema) }, { title: "Needed", cell: (p) => (p.required ? "Yes" : "No") }], route.parameters.filter((p) => p.in !== "header" && p.in !== "cookie"))] : null,
          route.requestBody ? [h("h3", null, "Body"), Object.entries(route.requestBody.content).map(([type, body]) => [h("p", { class: "small muted" }, type), fields(body.schema, spec.components?.schemas || {})])] : null));
      groups.get(group).push({ text: `${method} ${path} ${route.summary} ${route.description || ""}`.toLowerCase(), node });
    }
  }
  const search = input({ type: "search", placeholder: "Search the routes", "aria-label": "Search the routes" });
  const sections = [...groups].map(([group, routes]) => ({ routes, node: h("section", { class: "stack" }, h("h2", null, group), routes.map((r) => r.node)) }));
  search.addEventListener("input", () => {
    const text = search.value.trim().toLowerCase();
    for (const { routes, node } of sections) {
      let shown = 0;
      for (const r of routes) { r.node.hidden = !r.text.includes(text); shown += r.node.hidden ? 0 : 1; }
      node.hidden = !shown;
    }
  });
  put(root, h("div", { class: "stack" }, h("div", { class: "page-head" }, h("h1", null, `${spec.info.title}: API reference`), h("p", null, spec.info.description, " Send your API key in the ", h("code", null, "X-API-Key"), " header, or a token from ", h("code", null, "/api/v1/auth/login"), " as a bearer token."), h("p", null, h("a", { href: "/" }, "Back to the workstation"), " · ", h("a", { href: "/api/openapi.json" }, "OpenAPI file"))), search, sections.map((s) => s.node)));
} catch (error) {
  put(root, h("h1", null, "API reference"), problem(error, () => location.reload()));
}
