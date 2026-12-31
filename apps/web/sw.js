// Keeps the page files for a quick start and for a clear message when offline.
// Answers of the API are never stored: they are private, and an old price must not look like a new one.
const CACHE = "apex-quantum-5.0.0";
const SHELL = [
  "/", "/web/css/tokens.css", "/web/css/app.css", "/web/js/theme.js", "/web/js/api.js",
  "/web/js/app.js", "/web/js/brokerage.js", "/web/js/charts.js", "/web/js/frame.js", "/web/js/icons.js", "/web/js/orb.js",
  "/web/js/palette.js", "/web/js/proof.js", "/web/js/ui.js", "/web/assets/icon.svg", "/web/assets/fonts/geist-latin-wght-normal.woff2", "/web/assets/fonts/saira-latin-wght-normal.woff2",
  "/web/manifest.webmanifest"
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((names) => Promise.all(names.filter((n) => n !== CACHE).map((n) => caches.delete(n)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  const page = url.pathname === "/" || url.pathname.startsWith("/web/");
  if (request.method !== "GET" || url.origin !== location.origin || !page) return;
  // The network comes first, so an upgrade shows at once.
  event.respondWith(fetch(request).then((answer) => {
    if (answer.ok) { const copy = answer.clone(); caches.open(CACHE).then((cache) => cache.put(request, copy)); }
    return answer;
  }).catch(() => caches.match(request, { ignoreSearch: true }).then((kept) => kept || Response.error())));
});
