// The hologram: a sphere of points inside two instrument rings and one orbit. It shows a state and nothing else.
// It draws at most 30 pictures a second, stops while nobody can see it, and stands still when motion is not wanted.

const TAU = Math.PI * 2;
const STATES = {
  idle: { turn: 0.16, swell: 0.045, ring: 0.1, bright: 0.86 },
  listening: { turn: 0.24, swell: 0.12, ring: 0.3, bright: 1, tint: "--gold" },
  thinking: { turn: 0.95, swell: 0.08, ring: 1.15, bright: 1 },
  working: { turn: 0.62, swell: 0.065, ring: 0.7, bright: 0.96 },
  speaking: { turn: 0.32, swell: 0.16, ring: 0.36, bright: 1 },
  alert: { turn: 0.42, swell: 0.13, ring: 0.5, bright: 1, tint: "--bad" },
  offline: { turn: 0.03, swell: 0.015, ring: 0.02, bright: 0.42, tint: "--ink-3" },
};

function sphere(count) {
  const golden = Math.PI * (3 - Math.sqrt(5));
  return Array.from({ length: count }, (_, i) => {
    const y = 1 - (2 * (i + 0.5)) / count;
    const r = Math.sqrt(1 - y * y);
    return [Math.cos(golden * i) * r, y, Math.sin(golden * i) * r];
  });
}

function channels(value) {
  const hex = value.trim();
  const full = hex.length === 4 ? [...hex.slice(1)].map((c) => c + c).join("") : hex.slice(1);
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16) || 0).join(",");
}

/** Draw the hologram on a canvas. ``tint`` is a colour name of the design or a hex colour. */
export function mountOrb(canvas, { tint = "--accent", points = 420, state = "idle" } = {}) {
  const pen = canvas.getContext("2d");
  const cloud = sphere(points);
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  let name = STATES[state] ? state : "idle";
  let now = { ...STATES[name] };
  let level = 0;
  let spin = 0.6;
  let ring = 0;
  let time = 0;
  let last = 0;
  let frame = 0;
  let seen = true;
  let colors = {};

  const readColors = () => {
    const style = getComputedStyle(document.documentElement);
    const find = (key) => channels(key.startsWith("--") ? style.getPropertyValue(key) || "#58d0ff" : key);
    colors = { base: find(tint), gold: find("--gold"), core: document.documentElement.dataset.theme === "light" ? "255,255,255" : "232,248,255" };
    for (const item of Object.values(STATES)) if (item.tint) colors[item.tint] = find(item.tint);
  };

  function draw() {
    const box = canvas.getBoundingClientRect();
    if (!box.width) return;
    const scale = Math.min(2, devicePixelRatio || 1);
    const size = Math.round(Math.min(box.width, box.height || box.width) * scale);
    if (canvas.width !== size || canvas.height !== size) { canvas.width = size; canvas.height = size; }
    const c = size / 2;
    const r = size * 0.27;
    const color = STATES[name].tint ? colors[STATES[name].tint] : colors.base;
    pen.clearRect(0, 0, size, size);
    const glow = pen.createRadialGradient(c, c, 0, c, c, r * 1.75);
    glow.addColorStop(0, `rgba(${color},${0.3 * now.bright})`);
    glow.addColorStop(0.45, `rgba(${color},${0.1 * now.bright})`);
    glow.addColorStop(1, `rgba(${color},0)`);
    pen.fillStyle = glow;
    pen.fillRect(0, 0, size, size);

    // Instrument rings: ticks that turn against each other, and three arcs.
    pen.save();
    pen.translate(c, c);
    pen.lineCap = "butt";
    for (let i = 0; i < 90; i += 1) {
      const a = (i / 90) * TAU + ring * 0.5;
      const long = i % 15 === 0;
      const inner = size * (long ? 0.434 : 0.45);
      pen.strokeStyle = `rgba(${color},${(long ? 0.8 : 0.32) * now.bright})`;
      pen.lineWidth = scale * (long ? 1.6 : 1);
      pen.beginPath();
      pen.moveTo(Math.cos(a) * inner, Math.sin(a) * inner);
      pen.lineTo(Math.cos(a) * size * 0.465, Math.sin(a) * size * 0.465);
      pen.stroke();
    }
    pen.lineWidth = scale * 2;
    for (let i = 0; i < 3; i += 1) {
      const from = (i / 3) * TAU - ring;
      pen.strokeStyle = `rgba(${i === 0 ? colors.gold : color},${(i === 0 ? 0.9 : 0.5) * now.bright})`;
      pen.beginPath();
      pen.arc(0, 0, size * 0.405, from, from + TAU * (i === 0 ? 0.11 : 0.2));
      pen.stroke();
    }
    pen.strokeStyle = `rgba(${color},${0.16 * now.bright})`;
    pen.lineWidth = scale;
    pen.beginPath();
    pen.arc(0, 0, size * 0.405, 0, TAU);
    pen.stroke();
    pen.restore();

    // The sphere. A point's own radius waves, more so while it speaks or listens.
    const tilt = 0.42;
    const swell = now.swell * (1 + level * 2.6);
    const [cs, sn, ct, st] = [Math.cos(spin), Math.sin(spin), Math.cos(tilt), Math.sin(tilt)];
    const orbitAt = time * 1.25;
    const orbit = (a) => { const [x, y] = [Math.cos(a) * r * 1.42, Math.sin(a) * r * 0.4]; return [c + x * 0.966 + y * 0.259, c - x * 0.259 + y * 0.966, Math.sin(a)]; };
    const arc = (from, to, alpha) => {
      pen.beginPath();
      for (let k = 0; k <= 40; k += 1) { const [x, y] = orbit(from + ((to - from) * k) / 40); if (k) pen.lineTo(x, y); else pen.moveTo(x, y); }
      pen.strokeStyle = `rgba(${colors.gold},${alpha * now.bright})`;
      pen.lineWidth = scale * 1.3;
      pen.stroke();
    };
    arc(Math.PI, TAU, 0.22);
    for (const [x0, y0, z0] of cloud) {
      const wave = 1 + swell * Math.sin(3.1 * x0 + time * 1.7) * Math.cos(2.6 * y0 - time * 1.2) + swell * 0.6 * Math.sin(5.3 * z0 + time * 2.3);
      const x1 = x0 * cs + z0 * sn;
      const z1 = z0 * cs - x0 * sn;
      const y2 = y0 * ct - z1 * st;
      const z2 = z1 * ct + y0 * st;
      const near = (z2 + 1) / 2;
      const depth = 1 / (1.55 - z2 * 0.42);
      const spot = scale * (0.55 + near * 1.35) * (size / scale > 150 ? 1 : 0.72);
      pen.fillStyle = `rgba(${near > 0.86 ? colors.core : color},${(0.1 + near * near * 0.86) * now.bright})`;
      pen.beginPath();
      pen.arc(c + x1 * r * wave * depth * 1.5, c + y2 * r * wave * depth * 1.5, spot, 0, TAU);
      pen.fill();
    }
    arc(0, Math.PI, 0.72);
    const [ex, ey, front] = orbit(orbitAt);
    pen.fillStyle = `rgba(${colors.gold},${front > 0 ? 1 : 0.32})`;
    pen.beginPath();
    pen.arc(ex, ey, scale * (front > 0 ? 3.1 : 2), 0, TAU);
    pen.fill();
  }

  function step(at) {
    frame = 0;
    if (!seen || document.hidden || !canvas.isConnected) return;
    const passed = Math.min(0.1, (at - last) / 1000);
    if (passed >= 0.032) {
      last = at;
      const goal = STATES[name];
      for (const key of ["turn", "swell", "ring", "bright"]) now[key] += (goal[key] - now[key]) * Math.min(1, passed * 4);
      spin += now.turn * passed;
      ring += now.ring * passed;
      time += passed * (0.6 + now.turn);
      draw();
    }
    frame = requestAnimationFrame(step);
  }
  const wake = () => {
    if (still.matches) { now = { ...STATES[name] }; draw(); } else if (!frame) { last = performance.now(); frame = requestAnimationFrame(step); }
  };
  const themed = () => { readColors(); draw(); };
  const watcher = new IntersectionObserver((entries) => { seen = entries.some((e) => e.isIntersecting); if (seen) wake(); });
  const sized = new ResizeObserver(() => draw());
  readColors();
  watcher.observe(canvas);
  sized.observe(canvas);
  window.addEventListener("themechange", themed);
  document.addEventListener("visibilitychange", wake);
  still.addEventListener("change", wake);
  draw();
  wake();
  return {
    state(next) { if (!STATES[next] || next === name) return; name = next; canvas.dataset.state = next; wake(); },
    level(value) { level = Math.max(0, Math.min(1, value)); },
    stop() {
      cancelAnimationFrame(frame);
      seen = false;
      watcher.disconnect();
      sized.disconnect();
      window.removeEventListener("themechange", themed);
      document.removeEventListener("visibilitychange", wake);
      still.removeEventListener("change", wake);
    },
  };
}
