// The marks of the council: four AI identities and four desks. All drawn for this application on a 64-unit grid.
// They stand for a role, not for a figure from a film, and the real product is always written beside them.
import { s } from "./ui.js";

const TAU = Math.PI * 2;
const at = (r, turn, c = 32) => [c + r * Math.cos(turn * TAU), c + r * Math.sin(turn * TAU)];
const n = (value) => Number(value.toFixed(2));
const path = (d, extra = {}) => s("path", { d, ...extra });
const ring = (r, extra = {}) => s("circle", { cx: 32, cy: 32, r, ...extra });

/** A part of a circle, given in turns: 0 is right, 0.25 is down. */
function arc(r, from, to, extra) {
  const [x1, y1] = at(r, from);
  const [x2, y2] = at(r, to);
  return path(`M${n(x1)} ${n(y1)}A${r} ${r} 0 ${to - from > 0.5 ? 1 : 0} 1 ${n(x2)} ${n(y2)}`, extra);
}
const polygon = (r, sides, turn = 0) => `M${Array.from({ length: sides }, (_, i) => at(r, turn + i / sides).map(n).join(" ")).join("L")}Z`;
const dot = (r, turn, size) => { const [cx, cy] = at(r, turn); return s("circle", { cx: n(cx), cy: n(cy), r: size, class: "fill" }); };

const MARKS = {
  // The coordinator: orbits around one point.
  jarvis: () => [
    s("g", { class: "turn" }, arc(27, 0.03, 0.3), arc(27, 0.36, 0.63), arc(27, 0.69, 0.97), dot(27, 0.33, 2.2), dot(27, 0.66, 2.2), dot(27, 0, 2.2)),
    s("g", { class: "turn back" }, arc(18.500, 0.1, 0.55, { "stroke-width": 2.6 }), arc(18.500, 0.62, 1.02, { opacity: 0.5 })),
    ring(10), s("circle", { cx: 32, cy: 32, r: 4.500, class: "fill" }),
  ],
  // The auditor: a tested piece under a measuring frame.
  ultron: () => [
    path(polygon(28, 6, 0.25 / 1.5)), path(polygon(19, 6, 0), { opacity: 0.55 }),
    path("M32 4v11M32 49v11M7.800 18l9.500 5.500M46.700 40.500l9.500 5.500M56.200 18l-9.500 5.500M17.300 40.500 7.800 46", { opacity: 0.8 }),
    s("g", { class: "beat" }, path("M22 32l7 7 13-14", { "stroke-width": 3.2 })),
  ],
  // The reader of charts and pictures: a lens over three candles.
  optimus: () => [
    path("M4 32C10 18.500 20.500 12 32 12s22 6.500 28 20c-6 13.500-16.500 20-28 20S10 45.500 4 32z"), ring(14.500, { opacity: 0.65 }),
    s("g", { class: "beat" }, path("M25 27v14M32 22v18M39 25v13", { opacity: 0.8 }), path("M25 30v7M32 26v9M39 28v6", { "stroke-width": 4.200, "stroke-linecap": "butt" })),
    path("M4 14v-4h5M60 14v-4h-5M4 50v4h5M60 50v4h-5"),
  ],
  // The one who searches the web: a cell with a trail to its finds.
  bumblebee: () => [
    path(polygon(13, 6, 0.25 / 1.5)), s("g", { class: "turn" }, arc(21, 0.02, 0.24), arc(21, 0.52, 0.74), arc(28, 0.27, 0.49), arc(28, 0.77, 0.99), dot(28, 0.02, 2.4), dot(28, 0.52, 2.4), dot(21, 0.27, 2.4), dot(21, 0.77, 2.4)),
    path("M32 25.500v13M26.400 28.800l11.200 6.500M37.600 28.800l-11.200 6.500", { opacity: 0.8 }),
  ],
  technical: () => [ring(28, { opacity: 0.4 }), path("M18 20v24M30 14v26M42 24v22"), path("M18 26v12M30 20v13M42 30v10", { "stroke-width": 6, "stroke-linecap": "butt" })],
  statistics: () => [ring(28, { opacity: 0.4 }), path("M14 44h36M16 43c8 0 9-24 16-24s8 24 16 24"), path("M32 19v25", { "stroke-dasharray": "3 3" })],
  market: () => [ring(28, { opacity: 0.4 }), ring(17), path("M15 32h34M32 15c-9 9-9 25 0 34M32 15c9 9 9 25 0 34")],
  risk: () => [ring(28, { opacity: 0.4 }), path("M32 14l15 5.500v10.500c0 10-6.500 16-15 19-8.500-3-15-9-15-19V19.500z"), path("M32 24v11M32 41v.1", { "stroke-width": 3 })],
};

export const sigil = (id) => s("svg", { viewBox: "0 0 64 64", class: `sigil ${id}`, "aria-hidden": "true" }, (MARKS[id] || MARKS.risk)());
