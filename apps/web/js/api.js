// Calls to the server. The session is in a cookie that scripts cannot read, so nothing secret is kept here.

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.detail || `The server answered ${status}.`);
    this.status = status;
    this.code = body?.error || `HTTP_${status}`;
    this.reasons = body?.reasons || [];
    this.body = body || {};
  }
}

let signedOut = () => {};
export function onSignedOut(callback) {
  signedOut = callback;
}

async function call(method, path, { json, form, signal, raw = false } = {}) {
  // The server refuses changes without this header, because another site cannot add it.
  const headers = { "X-Apex-Client": "web" };
  let body;
  if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  } else if (form) {
    body = form;
  }
  let answer;
  try {
    answer = await fetch(`/api/v1${path}`, { method, headers, body, signal, credentials: "same-origin" });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(0, { error: "OFFLINE", detail: "The server cannot be reached. Check your connection." });
  }
  if (answer.ok && raw) return answer.blob();
  const text = await answer.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: "The server sent an unreadable answer." };
  }
  if (answer.ok) return data;
  if (answer.status === 401 && !path.startsWith("/auth/login") && data?.error !== "INVALID_CREDENTIALS") signedOut();
  throw new ApiError(answer.status, data);
}

export const api = {
  get: (path, options) => call("GET", path, options),
  post: (path, json = {}, options) => call("POST", path, { ...options, json }),
  put: (path, json = {}, options) => call("PUT", path, { ...options, json }),
  remove: (path, json, options) => call("DELETE", path, { ...options, json }),
  upload: (path, form, options) => call("POST", path, { ...options, form }),
  uploadForImage: (path, form, options) => call("POST", path, { ...options, form, raw: true }),
  image: (path, options) => call("GET", path, { ...options, raw: true }),
  file: (path, options) => call("GET", path, { ...options, raw: true }),
};

export function query(values) {
  const parts = new URLSearchParams();
  for (const [name, value] of Object.entries(values)) {
    if (value !== undefined && value !== null && value !== "") parts.set(name, value);
  }
  const text = parts.toString();
  return text ? `?${text}` : "";
}

/** Live prices for one instrument, reconnecting by itself. Returns a function that stops it. */
export function streamPrice(symbol, listener) {
  let socket = null;
  let timer = null;
  let stopped = false;
  let failures = 0;
  let heard = 0;
  const lost = () => {
    if (stopped) return;
    failures += 1;
    listener({ type: "status", state: "reconnecting", detail: "The live connection was lost. Trying again." });
    timer = setTimeout(open, Math.min(30000, 500 * 2 ** failures));
  };
  const open = () => {
    clearTimeout(timer);
    timer = null;
    heard = Date.now();
    const scheme = location.protocol === "https:" ? "wss:" : "ws:";
    socket = new WebSocket(`${scheme}//${location.host}/api/v1/ws/stream/${encodeURIComponent(symbol)}`);
    socket.onmessage = (message) => {
      failures = 0;
      heard = Date.now();
      const event = JSON.parse(message.data);
      if (event.type !== "heartbeat") listener(event);
      if (event.type === "error") stopped = true;
    };
    socket.onclose = lost;
  };
  // The server says something every 15 seconds. A silent connection, as after the computer slept, is opened again.
  const silence = setInterval(() => {
    if (stopped || timer !== null || Date.now() - heard < 45000) return;
    socket.onclose = null;
    socket.close();
    lost();
  }, 5000);
  const back = () => { if (!document.hidden && !stopped && timer !== null) open(); };
  document.addEventListener("visibilitychange", back);
  open();
  return () => {
    stopped = true;
    clearTimeout(timer);
    clearInterval(silence);
    document.removeEventListener("visibilitychange", back);
    socket?.close();
  };
}
