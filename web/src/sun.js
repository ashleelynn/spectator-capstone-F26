// Sun position (NOAA solar calculator equations) and the window test used by
// scripts/sunlight.py: the sun reaches a window when it is within VIEW_HALF_DEG of
// the window's facing and higher than the skyline (horizon profile) in that direction.

const D2R = Math.PI / 180;
const R2D = 180 / Math.PI;
const mod = (a, n) => ((a % n) + n) % n;

function refraction(el) {
  // NOAA approximation of atmospheric refraction, degrees (pvlib reports apparent elevation too)
  if (el > 85) return 0;
  const te = Math.tan(el * D2R);
  let r;
  if (el > 5) r = 58.1 / te - 0.07 / te ** 3 + 0.000086 / te ** 5;
  else if (el > -0.575) r = 1735 + el * (-518.2 + el * (103.4 + el * (-12.79 + el * 0.711)));
  else r = -20.774 / te;
  return r / 3600;
}

/** Sun azimuth (degrees clockwise from true north) and apparent elevation at a UTC time. */
export function sunPosition(ms, lat, lon) {
  const jd = ms / 86400000 + 2440587.5;
  const T = (jd - 2451545.0) / 36525;
  const L0 = mod(280.46646 + T * (36000.76983 + T * 0.0003032), 360);
  const M = (357.52911 + T * (35999.05029 - 0.0001537 * T)) * D2R;
  const e = 0.016708634 - T * (0.000042037 + 0.0000001267 * T);
  const C = Math.sin(M) * (1.914602 - T * (0.004817 + 0.000014 * T))
    + Math.sin(2 * M) * (0.019993 - 0.000101 * T) + Math.sin(3 * M) * 0.000289;
  const omega = (125.04 - 1934.136 * T) * D2R;
  const lambda = (L0 + C - 0.00569 - 0.00478 * Math.sin(omega)) * D2R;
  const eps0 = 23 + (26 + (21.448 - T * (46.815 + T * (0.00059 - T * 0.001813))) / 60) / 60;
  const eps = (eps0 + 0.00256 * Math.cos(omega)) * D2R;
  const decl = Math.asin(Math.sin(eps) * Math.sin(lambda));
  const y = Math.tan(eps / 2) ** 2;
  const L0r = L0 * D2R;
  const eqTime = 4 * R2D * (y * Math.sin(2 * L0r) - 2 * e * Math.sin(M)
    + 4 * e * y * Math.sin(M) * Math.cos(2 * L0r) - 0.5 * y * y * Math.sin(4 * L0r) - 1.25 * e * e * Math.sin(2 * M));
  const tst = mod(mod(ms / 60000, 1440) + eqTime + 4 * lon, 1440);
  const ha = (tst / 4 - 180) * D2R;
  const latr = lat * D2R;
  const cosZ = Math.sin(latr) * Math.sin(decl) + Math.cos(latr) * Math.cos(decl) * Math.cos(ha);
  const zen = Math.acos(Math.min(1, Math.max(-1, cosZ)));
  const az = mod(R2D * Math.atan2(Math.sin(ha), Math.cos(ha) * Math.sin(latr) - Math.tan(decl) * Math.cos(latr)) + 180, 360);
  const el = 90 - zen * R2D;
  return { az, el: el + refraction(el) };
}

const dtfCache = new Map();
function tzOffsetMin(ms, tz) {
  if (!dtfCache.has(tz)) {
    dtfCache.set(tz, new Intl.DateTimeFormat('en-US', {
      timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
    }));
  }
  const p = Object.fromEntries(dtfCache.get(tz).formatToParts(new Date(ms)).map((x) => [x.type, x.value]));
  return (Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - ms) / 60000;
}

/** UTC milliseconds for a wall-clock time (minutes after midnight) on a date in a time zone. */
export function localToUtcMs(dateStr, minutes, tz) {
  const [y, m, d] = dateStr.split('-').map(Number);
  const guess = Date.UTC(y, m - 1, d, 0, minutes);
  const off1 = tzOffsetMin(guess, tz);
  let ms = guess - off1 * 60000;
  const off2 = tzOffsetMin(ms, tz);
  if (off2 !== off1) ms = guess - off2 * 60000;
  return ms;
}

function interp(x, xs, ys) {
  if (x <= xs[0]) return ys[0];
  if (x >= xs[xs.length - 1]) return ys[ys.length - 1];
  let i = 1;
  while (xs[i] < x) i++;
  const t = (x - xs[i - 1]) / (xs[i] - xs[i - 1]);
  return ys[i - 1] + t * (ys[i] - ys[i - 1]);
}

/** Does direct sun reach this window? reason: night | behind | blocked | lit */
export function windowSun(win, az, el, offsets, halfDeg) {
  if (el <= 0) return { lit: false, reason: 'night' };
  if (win.bearing_deg == null || !win.horizon_profile_deg) return { lit: false, reason: 'unknown' };
  const rel = mod(az - win.bearing_deg + 180, 360) - 180;
  if (Math.abs(rel) > halfDeg) return { lit: false, reason: 'behind', rel };
  const skyline = interp(rel, offsets, win.horizon_profile_deg);
  return { lit: el > skyline, reason: el > skyline ? 'lit' : 'blocked', rel, skyline };
}

export function roomSun(windows, az, el, data) {
  const per = windows.map((w) => windowSun(w, az, el, data.horizon_offsets_deg, data.sun_view_half_deg));
  const litIdx = per.findIndex((r) => r.lit);
  return { lit: litIdx >= 0, per, litIdx };
}

/** Lit flags every stepMin minutes over a local day. */
export function dayTimeline(windows, data, dateStr, stepMin = 5) {
  const [lon, lat] = data.lonlat;
  const out = [];
  for (let m = 0; m <= 1440; m += stepMin) {
    const { az, el } = sunPosition(localToUtcMs(dateStr, m, data.time_zone), lat, lon);
    out.push({ m, el, lit: roomSun(windows, az, el, data).lit });
  }
  return out;
}

const COMPASS = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW'];
export const compass = (deg) => COMPASS[Math.floor((mod(deg, 360) + 11.25) / 22.5) % 16];

export function fmtClock(minutes) {
  const h = Math.floor(minutes / 60) % 24;
  const m = Math.round(minutes % 60);
  const ap = h < 12 ? 'AM' : 'PM';
  return `${((h + 11) % 12) + 1}:${String(m).padStart(2, '0')} ${ap}`;
}
