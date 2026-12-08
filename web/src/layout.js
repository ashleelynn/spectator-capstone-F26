// Furniture, layout rules and the walkway check. Feet throughout.
import {
  add, bbox, centroid, distPointRect, dot, len, mul, norm, pointInPolygon, pointInRect,
  rectInPolygon, rectsOverlap, signedArea, sub,
} from './geometry.js';
import { occupants } from './labels.js';

// Typical sizes, not Columbia's furniture list. w = side to side, d = front to back.
export const CATALOG = {
  bed: { name: 'Twin XL bed', short: 'Bed', w: 41 / 12, d: 82 / 12, h: 2, color: '#a7b0ba',
    hRange: [15 / 12, 66 / 12], note: 'Twin XL mattress is 39″ × 80″; frame adds about 1″ a side.' },
  desk: { name: 'Desk', short: 'Desk', w: 42 / 12, d: 24 / 12, h: 30 / 12, color: '#b48a5a' },
  chair: { name: 'Desk chair', short: 'Chair', w: 19 / 12, d: 20 / 12, h: 33 / 12, color: '#50555e' },
};

const MATTRESS = 8 / 12;
const SLAB = 3 / 12;
export const bedUnderside = (bed) => bed.h - MATTRESS - SLAB;

let nextId = 1;
export function makeItem(type, items = []) {
  const c = CATALOG[type];
  const n = items.filter((i) => i.type === type).length + 1;
  return { id: `i${Date.now().toString(36)}${nextId++}`, type, name: `${c.short} ${n}`,
    w: c.w, d: c.d, h: c.h, rot: 0, x0: 0, z0: 0 };
}

// A desk always comes with its chair; the chair remembers its desk (deskId).
export function deskSet(items) {
  const desk = makeItem('desk', items);
  const chair = { ...makeItem('chair', [...items, desk]), deskId: desk.id };
  return [desk, chair];
}

// A bed and a desk with its chair for each resident the room's type suggests.
export function defaultItems(room) {
  const items = [];
  for (let p = 0; p < occupants(room.type, room.label_sf || room.measured_sf); p++) {
    items.push(makeItem('bed', items));
    items.push(...deskSet(items));
  }
  return items;
}

// rot 0..3 quarter turns; front is local +z.
export const footprint = (it) => (it.rot % 2 ? [it.d, it.w] : [it.w, it.d]);
export const frontDir = (rot) => [[0, 1], [1, 0], [0, -1], [-1, 0]][rot % 4];
export function rectOf(it, x0 = it.x0, z0 = it.z0, rot = it.rot) {
  const [fw, fd] = rot % 2 ? [it.d, it.w] : [it.w, it.d];
  return { minX: x0, minZ: z0, maxX: x0 + fw, maxZ: z0 + fd };
}
const backSide = (rot) => ['minZ', 'minX', 'maxZ', 'maxX'][rot % 4];

// ------------------------------------------------------------------ room context
export function roomContext(room) {
  const poly = room.polygon_ft;
  const orient = Math.sign(signedArea(poly)) || 1;
  const box = bbox(poly);
  const edges = room.edges.map((e, i) => {
    const a = e.a, b = e.b;
    const L = len(sub(b, a));
    const u = L > 1e-6 ? norm(sub(b, a)) : [1, 0];
    let n = [u[1], -u[0]];
    if (pointInPolygon(add(add(a, mul(u, L / 2)), mul(n, 0.05)), poly)) n = mul(n, -1);
    return { ...e, i, a, b, L, u, n };
  });
  const convex = poly.map((_, i) => {
    const p = edges[(i - 1 + edges.length) % edges.length].u;
    const q = edges[i].u;
    return (p[0] * q[1] - p[1] * q[0]) * orient > 0;
  });

  const openings = [];
  const windows = [];
  for (const e of edges) {
    for (const w of e.windows) {
      const p = add(e.a, mul(e.u, w.from_ft)), q = add(e.a, mul(e.u, w.to_ft));
      windows.push({ ...w, edge: e.i, p, q, mid: mul(add(p, q), 0.5), n: e.n });
    }
    for (const d of e.doors) {
      const p = add(e.a, mul(e.u, d.from_ft)), q = add(e.a, mul(e.u, d.to_ft));
      const hingeAtStart = d.hinge !== 'end';
      const hinge = hingeAtStart ? p : q;
      const toward = hingeAtStart ? e.u : mul(e.u, -1);
      const width = d.to_ft - d.from_ft;
      const inward = mul(e.n, -1);
      openings.push({ ...d, edge: e.i, p, q, mid: mul(add(p, q), 0.5), hinge, toward, width, inward,
        n: e.n, swingIn: d.swing !== 'out' });
    }
  }
  // Keep-clear zones: the quarter circle an in-swinging door sweeps, sampled as points.
  const keepClear = openings.map((o) => {
    const pts = [];
    if (o.swingIn) {
      for (let r = 0.2; r <= o.width + 1e-6; r += 0.2) {
        for (let a = 0; a <= 90; a += 6) {
          const t = (a * Math.PI) / 180;
          pts.push(add(o.hinge, add(mul(o.toward, r * Math.cos(t)), mul(o.inward, r * Math.sin(t)))));
        }
      }
    } else { // out-swinging: keep the doorway itself clear
      for (let s = 0.1; s < o.width; s += 0.2) {
        for (let d = 0.1; d < 2.5; d += 0.2) pts.push(add(o.p, add(mul(sub(o.q, o.p), s / o.width), mul(o.inward, d))));
      }
    }
    return { kind: o.kind, pts, box: bbox(pts) };
  });

  const flush = { minX: [], maxX: [], minZ: [], maxZ: [] };
  for (const e of edges) {
    if (e.L < 0.8) continue;
    if (Math.abs(e.n[0]) > 0.97) (e.n[0] < 0 ? flush.minX : flush.maxX).push((e.a[0] + e.b[0]) / 2);
    if (Math.abs(e.n[1]) > 0.97) (e.n[1] < 0 ? flush.minZ : flush.maxZ).push((e.a[1] + e.b[1]) / 2);
  }
  const area = Math.abs(signedArea(poly));
  const entry = openings.find((o) => o.kind === 'door') || null;
  return { room, poly, box, edges, convex, openings, windows, keepClear, flush, area, entry,
    center: centroid(poly), size: Math.max(box.maxX - box.minX, box.maxZ - box.minZ) };
}

// Which quarter-foot cells of the room's bounding box lie inside its outline. Worked out once
// per room: the walkway and open-floor checks run on every move, and a lounge-sized room has
// over 100,000 cells.
const rasters = new WeakMap();
function raster(ctx, cell) {
  let byCell = rasters.get(ctx);
  if (!byCell) rasters.set(ctx, (byCell = new Map()));
  if (!byCell.has(cell)) {
    const { box, poly } = ctx;
    const cols = Math.ceil((box.maxX - box.minX) / cell);
    const rows = Math.ceil((box.maxZ - box.minZ) / cell);
    const inside = new Uint8Array(cols * rows);
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        if (pointInPolygon([box.minX + (c + 0.5) * cell, box.minZ + (r + 0.5) * cell], poly)) inside[r * cols + c] = 1;
      }
    }
    byCell.set(cell, { cols, rows, inside });
  }
  return byCell.get(cell);
}

// ------------------------------------------------------------------ snapping
function snap1(raw, size, grid, mins, maxs) {
  const g = Math.round(raw / grid) * grid;
  let best = null, bestD = grid * 0.6;
  for (const f of mins) { const d = Math.abs(f - raw); if (d < bestD) { best = f; bestD = d; } }
  for (const f of maxs) { const d = Math.abs(f - size - raw); if (d < bestD) { best = f - size; bestD = d; } }
  return best ?? g;
}

export function snapPosition(it, rawX0, rawZ0, grid, ctx, items) {
  const [fw, fd] = footprint(it);
  const mins = { x: [...ctx.flush.minX], z: [...ctx.flush.minZ] };
  const maxs = { x: [...ctx.flush.maxX], z: [...ctx.flush.maxZ] };
  for (const o of items) {
    if (o.id === it.id) continue;
    const r = rectOf(o);
    mins.x.push(r.maxX); maxs.x.push(r.minX); mins.z.push(r.maxZ); maxs.z.push(r.minZ);
  }
  return [snap1(rawX0, fw, grid, mins.x, maxs.x), snap1(rawZ0, fd, grid, mins.z, maxs.z)];
}

// ------------------------------------------------------------------ rules
function stacksUnder(a, b) {
  // a lofted bed may sit over b if b fits beneath it
  return a.type === 'bed' && b.type !== 'bed' && bedUnderside(a) >= b.h + 0.1;
}

function allowedOverlap(a, b) {
  const pair = new Set([a.type, b.type]);
  if (pair.has('chair') && pair.has('desk')) return true; // chair tucked under the desk
  return stacksUnder(a, b) || stacksUnder(b, a);
}

export function checkItem(it, items, ctx, at = null) {
  const r = at || rectOf(it);
  const errors = [], warnings = [];
  if (!rectInPolygon(r, ctx.poly)) errors.push('Runs into a wall or outside the room');
  for (const o of items) {
    if (o.id === it.id) continue;
    if (rectsOverlap(r, rectOf(o)) && !allowedOverlap(it, o)) errors.push(`Overlaps ${o.name}`);
  }
  ctx.keepClear.forEach((k) => {
    // the zone's bounding box first: a merged outline can have a dozen doors, each with hundreds of points
    if (k.pts.length && rectsOverlap(r, k.box, 0) && k.pts.some((p) => pointInRect(p, r))) {
      const msg = k.kind === 'closet' ? 'Blocks a closet door' : 'Blocks the room door';
      if (!errors.includes(msg)) errors.push(msg);
    }
  });
  return { ok: errors.length === 0, errors, warnings };
}

export function windowWarnings(it, ctx, sill) {
  if (it.h <= sill) return [];
  const r = rectOf(it);
  for (const w of ctx.windows) {
    for (let t = 0.1; t <= 0.9; t += 0.2) {
      const p = add(w.p, mul(sub(w.q, w.p), t));
      if (distPointRect(p, r) < 1.0) return ['Taller than the window sill, in front of the window'];
    }
  }
  return [];
}

// ------------------------------------------------------------------ walkway
// Grid search from the room door: which furniture can you walk up to on a path at
// least pathFt wide? Chairs don't block: you push them in.
export function walkway(ctx, items, pathFt = 1.5, cell = 0.25) {
  const { box } = ctx;
  const { cols, rows, inside } = raster(ctx, cell);
  const N = cols * rows;
  const blocked = new Uint8Array(N);
  for (let i = 0; i < N; i++) blocked[i] = inside[i] ? 0 : 1;
  for (const it of items) { // furniture blocks the cells whose centres it covers
    if (it.type === 'chair' || (it.type === 'bed' && bedUnderside(it) >= 6)) continue;
    const r = rectOf(it);
    const c0 = Math.max(0, Math.floor((r.minX - box.minX) / cell - 0.5)), c1 = Math.min(cols - 1, Math.ceil((r.maxX - box.minX) / cell - 0.5));
    const r0 = Math.max(0, Math.floor((r.minZ - box.minZ) / cell - 0.5)), r1 = Math.min(rows - 1, Math.ceil((r.maxZ - box.minZ) / cell - 0.5));
    for (let rI = r0; rI <= r1; rI++) {
      for (let c = c0; c <= c1; c++) {
        if (pointInRect([box.minX + (c + 0.5) * cell, box.minZ + (rI + 0.5) * cell], r)) blocked[rI * cols + c] = 1;
      }
    }
  }
  // chamfer distance (in cells) to the nearest blocked cell
  const INF = 1e9;
  const dist = new Float32Array(N).fill(INF);
  for (let i = 0; i < N; i++) if (blocked[i]) dist[i] = 0;
  const at = (r, c) => (r < 0 || c < 0 || r >= rows || c >= cols ? 0 : dist[r * cols + c]);
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const i = r * cols + c;
      if (!dist[i]) continue;
      dist[i] = Math.min(dist[i], at(r - 1, c) + 1, at(r, c - 1) + 1, at(r - 1, c - 1) + 1.414, at(r - 1, c + 1) + 1.414);
    }
  }
  for (let r = rows - 1; r >= 0; r--) {
    for (let c = cols - 1; c >= 0; c--) {
      const i = r * cols + c;
      if (!dist[i]) continue;
      dist[i] = Math.min(dist[i], at(r + 1, c) + 1, at(r, c + 1) + 1, at(r + 1, c + 1) + 1.414, at(r + 1, c - 1) + 1.414);
    }
  }
  const need = pathFt / 2 / cell; // clearance from cell centre, in cells
  const walk = new Uint8Array(N);
  for (let i = 0; i < N; i++) walk[i] = dist[i] - 0.5 >= need ? 1 : 0;

  const reach = new Uint8Array(N);
  const queue = [];
  if (ctx.entry) {
    const start = add(ctx.entry.mid, mul(ctx.entry.inward, pathFt / 2 + 0.3));
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const i = r * cols + c;
        const p = [box.minX + (c + 0.5) * cell, box.minZ + (r + 0.5) * cell];
        if (walk[i] && len(sub(p, start)) <= 0.9) { reach[i] = 1; queue.push(i); }
      }
    }
  }
  while (queue.length) {
    const i = queue.pop();
    const r = Math.floor(i / cols), c = i % cols;
    for (const [dr, dc] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const rr = r + dr, cc = c + dc;
      if (rr < 0 || cc < 0 || rr >= rows || cc >= cols) continue;
      const j = rr * cols + cc;
      if (walk[j] && !reach[j]) { reach[j] = 1; queue.push(j); }
    }
  }
  const reachCells = [];
  for (let i = 0; i < N; i++) if (reach[i]) reachCells.push([box.minX + ((i % cols) + 0.5) * cell, box.minZ + (Math.floor(i / cols) + 0.5) * cell]);
  const itemReach = new Map();
  for (const it of items) {
    const r = rectOf(it);
    const lim = pathFt / 2 + 0.45;
    itemReach.set(it.id, reachCells.some((p) => distPointRect(p, r) <= lim));
  }
  // something under a lofted bed is reached from the bed's open side
  for (const it of items) {
    if (itemReach.get(it.id)) continue;
    const loft = items.find((b) => b.id !== it.id && stacksUnder(b, it) && rectsOverlap(rectOf(b), rectOf(it)));
    if (loft && itemReach.get(loft.id)) itemReach.set(it.id, true);
  }
  return { cols, rows, cell, reach, itemReach, entryOpen: reachCells.length > 0 };
}

// ------------------------------------------------------------------ auto-arrange
function wallTouch(r, ctx, items, selfId) {
  const sides = {
    minX: [[r.minX, r.minZ], [r.minX, r.maxZ], [-1, 0]],
    maxX: [[r.maxX, r.minZ], [r.maxX, r.maxZ], [1, 0]],
    minZ: [[r.minX, r.minZ], [r.maxX, r.minZ], [0, -1]],
    maxZ: [[r.minX, r.maxZ], [r.maxX, r.maxZ], [0, 1]],
  };
  const out = {};
  for (const [k, [a, b, n]] of Object.entries(sides)) {
    const L = len(sub(b, a));
    let hit = 0, steps = Math.max(1, Math.round(L / 0.25));
    for (let s = 0; s < steps; s++) {
      const p = add(add(a, mul(sub(b, a), (s + 0.5) / steps)), mul(n, 0.15));
      if (!pointInPolygon(p, ctx.poly)) hit++;
    }
    out[k] = (hit / steps) * L;
  }
  return out;
}

function score(it, r, rot, ctx, placed) {
  const t = wallTouch(r, ctx, placed, it.id);
  const back = t[backSide(rot)];
  const c = [(r.minX + r.maxX) / 2, (r.minZ + r.maxZ) / 2];
  const door = ctx.entry ? len(sub(c, ctx.entry.mid)) : 0;
  const nearWin = ctx.windows.length ? Math.min(...ctx.windows.map((w) => len(sub(c, w.mid)))) : 10;
  let s = 0;
  if (it.type === 'bed') {
    const long = rot % 2 ? Math.max(t.minZ, t.maxZ) : Math.max(t.minX, t.maxX);
    s = 3 * long + 1.5 * back + 0.5 * door;
    for (const o of placed) if (o.type === 'bed') s += 0.6 * len(sub(c, centerOf(o))); // spread beds apart
  } else if (it.type === 'desk') {
    s = 3 * back + 1.2 * Math.max(0, 7 - nearWin) - (back < 1 ? 8 : 0);
    // leave room in front for the chair
    const f = frontDir(rot);
    const front = add(c, mul(f, (rot % 2 ? r.maxX - r.minX : r.maxZ - r.minZ) / 2 + 1.2));
    if (!pointInPolygon(front, ctx.poly) || placed.some((o) => pointInRect(front, rectOf(o)))) s -= 10;
  } else {
    s = 2 * back + 0.5 * (t.minX + t.maxX + t.minZ + t.maxZ) - (back < 0.5 ? 6 : 0);
  }
  if (it.h > 2.5 && nearWin < 2) s -= 6;
  return s;
}

const centerOf = (it) => { const r = rectOf(it); return [(r.minX + r.maxX) / 2, (r.minZ + r.maxZ) / 2]; };

const MAX_SPOTS = 4000; // grid positions tried per rotation when placing a piece automatically

function candidates(it, ctx, grid) {
  const out = [];
  // In a very large room every grid square is too many places to score; try every 2nd, 3rd ... square.
  const { box } = ctx;
  const step = grid * Math.max(1, Math.ceil(Math.sqrt(((box.maxX - box.minX) * (box.maxZ - box.minZ)) / (grid * grid * MAX_SPOTS))));
  for (let rot = 0; rot < 4; rot++) {
    const [fw, fd] = rot % 2 ? [it.d, it.w] : [it.w, it.d];
    const xs = new Set(), zs = new Set();
    for (let x = Math.ceil(box.minX / grid) * grid; x + fw <= box.maxX + 1e-6; x += step) xs.add(+x.toFixed(3));
    for (let z = Math.ceil(box.minZ / grid) * grid; z + fd <= box.maxZ + 1e-6; z += step) zs.add(+z.toFixed(3));
    ctx.flush.minX.forEach((v) => xs.add(v)); ctx.flush.maxX.forEach((v) => xs.add(v - fw));
    ctx.flush.minZ.forEach((v) => zs.add(v)); ctx.flush.maxZ.forEach((v) => zs.add(v - fd));
    for (const x of xs) for (const z of zs) out.push({ rot, x0: x, z0: z });
  }
  return out;
}

// Put a chair at the front of its desk: tucked in if it fits, else pulled out a little.
// With force, return the tucked spot even if it breaks a rule (so it stays with the desk).
export function chairSpot(desk, chair, others, ctx, force = false) {
  const f = frontDir(desk.rot);
  const dc = centerOf(desk);
  const rot = (desk.rot + 2) % 4;
  const [fw, fd] = rot % 2 ? [chair.d, chair.w] : [chair.w, chair.d];
  const depth = rot % 2 ? fw : fd;
  let first = null;
  for (const tuck of [0.4, 0, -0.4]) {
    const cc = add(dc, mul(f, desk.d / 2 + depth / 2 - tuck));
    const cand = { ...chair, rot, x0: +(cc[0] - fw / 2).toFixed(3), z0: +(cc[1] - fd / 2).toFixed(3), deskId: desk.id };
    first = first || cand;
    if (checkItem(cand, others.filter((o) => o.id !== chair.id && o.id !== desk.id).concat(desk), ctx).ok) return cand;
  }
  return force ? first : null;
}

export function autoArrange(items, ctx, grid = 0.5) {
  const order = { bed: 0, desk: 1, chair: 2 };
  const todo = [...items].sort((a, b) => order[a.type] - order[b.type]);
  const placed = [];
  const unplaced = [];
  const fits = (cand, list) => checkItem(cand, list, ctx).ok;
  // no door on the plan: nothing can be reached from it, so the best-scoring spot is taken as it was before
  const allReach = (list) => { if (!ctx.entry) return true; const w = walkway(ctx, list); return list.every((i) => w.itemReach.get(i.id)); };

  for (const it of todo) {
    let chosen = null;
    if (it.type === 'chair') {
      const free = placed.filter((o) => o.type === 'desk' && !placed.some((c) => c.type === 'chair' && c.deskId === o.id));
      const own = free.find((d) => d.id === it.deskId);
      for (const desk of own ? [own, ...free.filter((d) => d !== own)] : free) {
        chosen = chairSpot(desk, it, placed, ctx);
        if (chosen) break;
      }
    }
    if (!chosen) {
      const scored = [];
      for (const c of candidates(it, ctx, grid)) {
        const cand = { ...it, ...c };
        if (!fits(cand, placed)) continue;
        scored.push({ cand, s: score(it, rectOf(cand), c.rot, ctx, placed) });
      }
      scored.sort((a, b) => b.s - a.s);
      for (const { cand } of scored.slice(0, 50)) {
        if (allReach([...placed, cand])) { chosen = cand; break; }
      }
      if (!chosen && scored.length) chosen = scored[0].cand;
    }
    if (chosen) placed.push(chosen);
    else unplaced.push(it);
  }
  // Pieces that fit nowhere wait beside the room, marked as not fitting.
  let x = ctx.box.maxX + 2, z = ctx.box.minZ;
  for (const it of unplaced) {
    const [fw, fd] = footprint(it);
    placed.push({ ...it, x0: x, z0: z });
    z += fd + 0.5;
    if (z > ctx.box.maxZ) { z = ctx.box.minZ; x += fw + 0.5; }
  }
  return { items: placed, unplaced: unplaced.map((i) => i.name) };
}

// Place one new piece without moving the others. Falls back to beside the room.
export function placeOne(it, items, ctx, grid = 0.5) {
  const scored = [];
  for (const c of candidates(it, ctx, grid)) {
    const cand = { ...it, ...c };
    if (!checkItem(cand, items, ctx).ok) continue;
    scored.push({ cand, s: score(it, rectOf(cand), c.rot, ctx, items) });
  }
  scored.sort((a, b) => b.s - a.s);
  if (!ctx.entry && scored.length) return { item: scored[0].cand, fits: true }; // no door on the plan: no walkway to keep clear
  const before = walkway(ctx, items).itemReach;
  for (const { cand } of scored.slice(0, 40)) {
    const list = [...items, cand];
    const w = walkway(ctx, list);
    // the new piece is reachable and nothing that was reachable stops being so
    if (list.every((i) => w.itemReach.get(i.id) || (i.id !== cand.id && !before.get(i.id)))) return { item: cand, fits: true };
  }
  if (scored.length) return { item: scored[0].cand, fits: true };
  const x = Math.max(ctx.box.maxX, ...items.map((o) => rectOf(o).maxX)) + 1.5;
  return { item: { ...it, x0: x, z0: ctx.box.minZ }, fits: false };
}

// Open floor: room area not covered by furniture.
export function openFloor(ctx, items, cell = 0.25) {
  const { box } = ctx;
  const { cols, rows, inside } = raster(ctx, cell);
  const solid = items.map((i) => rectOf(i));
  let free = 0, total = 0;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      if (!inside[r * cols + c]) continue;
      total++;
      const p = [box.minX + (c + 0.5) * cell, box.minZ + (r + 0.5) * cell];
      if (!solid.some((s) => pointInRect(p, s))) free++;
    }
  }
  return { free: free * cell * cell, total: total * cell * cell };
}
