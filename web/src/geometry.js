// Small 2D helpers on the floor plane. Points are [x, z] in feet.

export const EPS = 1e-6;

// Called millions of times when furniture is auto-arranged in a large room, so it reads the
// coordinates by index: array destructuring here is several times slower in some browsers.
export function pointInPolygon(p, poly) {
  const x = p[0], z = p[1];
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const a = poly[i], b = poly[j];
    if ((a[1] > z) !== (b[1] > z) && x < ((b[0] - a[0]) * (z - a[1])) / (b[1] - a[1]) + a[0]) inside = !inside;
  }
  return inside;
}

export function signedArea(poly) {
  let a = 0;
  for (let i = 0; i < poly.length; i++) {
    const [x1, z1] = poly[i];
    const [x2, z2] = poly[(i + 1) % poly.length];
    a += x1 * z2 - x2 * z1;
  }
  return a / 2;
}

export function bbox(poly) {
  const xs = poly.map((p) => p[0]);
  const zs = poly.map((p) => p[1]);
  return { minX: Math.min(...xs), minZ: Math.min(...zs), maxX: Math.max(...xs), maxZ: Math.max(...zs) };
}

export function centroid(poly) {
  let cx = 0, cz = 0;
  for (const [x, z] of poly) { cx += x; cz += z; }
  return [cx / poly.length, cz / poly.length];
}

// Does segment a-b pass through the interior of axis-aligned rect r? (Liang-Barsky)
export function segmentHitsRect(a, b, r) {
  let t0 = 0, t1 = 1;
  const dx = b[0] - a[0], dz = b[1] - a[1];
  const p = [-dx, dx, -dz, dz];
  const q = [a[0] - r.minX, r.maxX - a[0], a[1] - r.minZ, r.maxZ - a[1]];
  for (let i = 0; i < 4; i++) {
    if (Math.abs(p[i]) < EPS) {
      if (q[i] <= 0) return false;
    } else {
      const t = q[i] / p[i];
      if (p[i] < 0) { if (t > t1) return false; if (t > t0) t0 = t; }
      else { if (t < t0) return false; if (t < t1) t1 = t; }
    }
  }
  return t1 - t0 > EPS;
}

export function inset(r, d) {
  return { minX: r.minX + d, minZ: r.minZ + d, maxX: r.maxX - d, maxZ: r.maxZ - d };
}

// Rect fully inside the polygon. The tolerance (about 1.5 in) matches how precisely the
// outlines were traced (simplified at 0.3 ft), so pieces pushed against a wall count as fitting.
export function rectInPolygon(r, poly, tol = 0.12) {
  const s = inset(r, tol);
  const corners = [[s.minX, s.minZ], [s.maxX, s.minZ], [s.maxX, s.maxZ], [s.minX, s.maxZ]];
  if (!corners.every((c) => pointInPolygon(c, poly))) return false;
  for (let i = 0; i < poly.length; i++) {
    if (segmentHitsRect(poly[i], poly[(i + 1) % poly.length], s)) return false;
  }
  return true;
}

export function rectsOverlap(a, b, tol = 0.02) {
  return a.minX < b.maxX - tol && b.minX < a.maxX - tol && a.minZ < b.maxZ - tol && b.minZ < a.maxZ - tol;
}

export function pointInRect([x, z], r) {
  return x > r.minX && x < r.maxX && z > r.minZ && z < r.maxZ;
}

export function distPointRect([x, z], r) {
  const dx = Math.max(r.minX - x, 0, x - r.maxX);
  const dz = Math.max(r.minZ - z, 0, z - r.maxZ);
  return Math.hypot(dx, dz);
}

export const add = (a, b) => [a[0] + b[0], a[1] + b[1]];
export const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
export const mul = (a, k) => [a[0] * k, a[1] * k];
export const len = (a) => Math.hypot(a[0], a[1]);
export const norm = (a) => { const l = len(a) || 1; return [a[0] / l, a[1] / l]; };
export const dot = (a, b) => a[0] * b[0] + a[1] * b[1];

// 13.5 -> 13′ 6″
export function fmtFtIn(ft) {
  let f = Math.floor(ft + 1e-9);
  let i = Math.round((ft - f) * 12);
  if (i === 12) { f += 1; i = 0; }
  return i ? `${f}′ ${i}″` : `${f}′`;
}

export const toIn = (ft) => Math.round(ft * 12);
