// Agent Shaft: answers questions about one room with an LLM via OpenRouter (or OpenAI).
// Runs on the server only (Vite dev/preview middleware). The API key never reaches the browser.

import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { floorTitle, residents, typeName } from '../src/labels.js';

const MAX_BODY = 64 * 1024;
const MAX_TURNS = 12;
const MAX_CHARS = 1500;

const fmtFtIn = (ft) => {
  let f = Math.floor(ft + 1e-9);
  let i = Math.round((ft - f) * 12);
  if (i === 12) { f += 1; i = 0; }
  return i ? `${f}′ ${i}″` : `${f}′`;
};
const fmtH = (h) => {
  if (h == null) return 'unknown';
  const m = Math.round(h * 60);
  if (!m) return 'none';
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ''}`;
};
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const INSTRUCTIONS = `You are Agent Shaft, the helper on a student-built room explorer for Columbia University housing.
This tool is not run by Columbia Housing. You answer questions about ONE room, using only the ROOM FACTS
and CURRENT LAYOUT below, plus widely known general sizes (for example a typical mini fridge), which you
must call "typical".

Rules:
- Never make up measurements, sun hours, reviews, ratings, noise, Wi-Fi quality, heating, prices, rules or
  availability. If the facts below do not answer the question, say you don't know and name who would
  (Columbia Housing, Residential Life, or current residents).
- There are no student reviews for any room yet. Say so when asked about noise, Wi-Fi, neighbours or what
  living there is like.
- Facts marked (estimate) or (assumed) must keep that word in your answer.
- Sun figures are clear-sky estimates: clouds, blinds and trees reduce them.
- Furniture in the layout uses typical sizes the student can change; it is not Columbia's inventory.
- For "will X fit" questions, compare the item's size with the free floor and walls, give your best
  judgement, and suggest adding or moving it in the planner on the left to check.
- Answer in under 90 words. Lead with the direct answer, then the reason. Use feet and inches like 5′ 11″.
  Plain sentences, no headings or tables.
- If the question is not about this room or Columbia housing, say briefly that you can only help with this room.`;

const roomsCache = new Map();
async function loadRooms(root, hall) {
  if (!/^[a-z0-9_-]{1,40}$/.test(hall)) throw new UserError('Unknown hall.');
  if (!roomsCache.has(hall)) {
    const file = path.join(root, 'public', 'data', hall, 'rooms.json');
    roomsCache.set(hall, readFile(file, 'utf8').then(JSON.parse).catch(() => {
      roomsCache.delete(hall);
      throw new UserError('Unknown hall.');
    }));
  }
  return roomsCache.get(hall);
}

class UserError extends Error {
  constructor(message, status = 400) { super(message); this.status = status; }
}

function roomFacts(data, room, hallName, assume) {
  const xs = room.polygon_ft.map((p) => p[0]);
  const zs = room.polygon_ft.map((p) => p[1]);
  const w = Math.max(...xs) - Math.min(...xs);
  const d = Math.max(...zs) - Math.min(...zs);
  const lines = [];
  const floor = floorTitle(room.floor_label ?? room.floor);
  lines.push(`Hall: ${hallName}. Room ${room.room}, ${floor[0].toLowerCase()}${floor.slice(1)}.`);
  const people = residents(room.type);
  lines.push(room.type
    ? `Type: ${typeName(room.type)} (${people ? `${people} resident${people === 1 ? '' : 's'}` : 'number of residents not known'}).`
    : 'Type: not shown on the plan.');
  if (room.label_sf) lines.push(`Floor area: ${room.label_sf} sq ft (printed on Columbia's floor plan).`);
  if (room.measured_sf) lines.push(`Traced outline area: ${Math.round(room.measured_sf)} sq ft.`);
  lines.push(`Overall footprint: about ${fmtFtIn(w)} wide by ${fmtFtIn(d)} deep; the outline is not a perfect rectangle.`);

  const walls = [];
  for (const [i, e] of room.edges.entries()) {
    if (e.length_ft < 1) continue;
    const pt = (p) => `(${p[0]}, ${p[1]})`;
    const at = (o) => `${o.from_ft}–${o.to_ft} ft from the wall's first corner`;
    const parts = [`wall ${i + 1} ${pt(e.a)} to ${pt(e.b)}: ${fmtFtIn(e.length_ft)}${e.exterior ? ', outside wall' : ''}`];
    for (const win of e.windows) {
      parts.push(`window ${fmtFtIn(win.to_ft - win.from_ft)} wide at ${at(win)}, facing ${win.facing}${win.faces_street ? ` onto ${win.faces_street}` : ''}${
        win.assumed ? ' (assumed: the plan shows no window for this room, so its place, width and direction are a guess)' : ''}`);
      const ob = win.horizon_obstacle;
      if (ob && ob.distance_ft) {
        parts.push(`nearest building in view is about ${Math.round(ob.distance_ft)} ft away and its roof is ${ob.roof_above_window_ft} ft above the window (estimate)`);
      }
    }
    for (const door of e.doors) {
      parts.push(`${door.kind === 'closet' ? 'closet door' : 'entry door'} ${fmtFtIn(door.to_ft - door.from_ft)} wide at ${at(door)}, swings ${door.swing}`);
    }
    walls.push(parts.join('; '));
  }
  lines.push(`Walls in order around the room, corners as (x, z) in feet from the top-left of the plan, x across and z down (from Columbia's floor plan drawing): ${walls.join(' | ')}.`);
  if (room.closets?.length) {
    lines.push(`Closets: ${room.closets.length}, ${room.closets.map((c) => `${c.area_sf} sq ft`).join(' and ')} of floor each.`);
  }
  lines.push(`Ceiling height: ${fmtFtIn(assume.ceiling)} (assumed). Window sill: ${fmtFtIn(assume.sill)} (assumed). Window top: ${fmtFtIn(assume.head)} (assumed).`);
  if (room.floor_above_ground_ft_est) lines.push(`Floor height above the street: about ${room.floor_above_ground_ft_est} ft (estimate).`);

  const s = room.sun;
  if (s) {
    lines.push(`Sun score: ${s.sun_score_est} of 5, ${s.sun_score_label} (estimate).`);
    lines.push(`Direct sun on the March equinox: ${fmtH(s.sun_hours_march_equinox_est)}${s.sun_times_march_equinox_est?.length ? `, ${s.sun_times_march_equinox_est.join(', ')}` : ''} (estimate).`);
    lines.push(`June solstice: ${fmtH(s.sun_hours_june_solstice_est)}. December solstice: ${fmtH(s.sun_hours_december_solstice_est)}. Yearly daily average: ${fmtH(s.sun_hours_daily_avg_year_est)} (estimates).`);
    if (s.sun_hours_daily_avg_by_month_est) {
      lines.push(`Daily average by month (estimate): ${s.sun_hours_daily_avg_by_month_est.map((h, i) => `${MONTHS[i]} ${fmtH(h)}`).join(', ')}.`);
    }
  } else {
    lines.push('Sun: no estimate for this room.');
  }
  lines.push('Times are New York local time.');
  if (data.provenance) {
    lines.push(`Where the numbers come from: ${Object.entries(data.provenance).map(([k, v]) => `${k}: ${v}`).join('; ')}.`);
  }
  lines.push('Not known: Wi-Fi, noise, heating and cooling, furniture Columbia provides, prices, availability, and what can be hung on walls or doors.');
  return lines.join('\n');
}

function layoutFacts(layout) {
  if (!layout || typeof layout !== 'object') return 'No layout shared.';
  const text = JSON.stringify(layout);
  if (text.length > 8000) return 'Layout too large to share.';
  return `Coordinates are feet from the room's top-left corner on the plan (x across, z down).\n${text}`;
}

function clean(messages) {
  if (!Array.isArray(messages)) throw new UserError('No question received.');
  const out = messages
    .filter((m) => m && (m.role === 'user' || m.role === 'assistant') && typeof m.content === 'string' && m.content.trim())
    .slice(-MAX_TURNS)
    .map((m) => ({ role: m.role, content: m.content.slice(0, MAX_CHARS) }));
  if (!out.length || out[out.length - 1].role !== 'user') throw new UserError('No question received.');
  return out;
}

const DEFAULT_OPENROUTER_MODEL = 'openai/gpt-oss-120b'; // open-weight (Apache 2.0)
const DEFAULT_OPENAI_MODEL = 'gpt-5-mini';
const trim = (u) => u.replace(/\/+$/, '');
const v1 = (u) => (trim(u).endsWith('/v1') ? trim(u) : `${trim(u)}/v1`);

// Picks the provider from whichever key is in web/.env.local. OpenRouter wins if both are set.
// *_BASE_URL overrides exist for testing against a local stand-in server.
function provider(raw) {
  const env = Object.fromEntries(Object.entries(raw).map(([k, v]) => [k, String(v ?? '').trim()]));
  if (env.OPENROUTER_API_KEY) {
    return {
      name: 'OpenRouter', style: 'chat', key: env.OPENROUTER_API_KEY, keyVar: 'OPENROUTER_API_KEY', modelVar: 'OPENROUTER_MODEL',
      model: env.OPENROUTER_MODEL || DEFAULT_OPENROUTER_MODEL,
      url: `${trim(env.OPENROUTER_BASE_URL || 'https://openrouter.ai/api/v1')}/chat/completions`,
    };
  }
  if (env.OPENAI_API_KEY) {
    return {
      name: 'OpenAI', style: 'responses', key: env.OPENAI_API_KEY, keyVar: 'OPENAI_API_KEY', modelVar: 'OPENAI_MODEL',
      model: env.OPENAI_MODEL || DEFAULT_OPENAI_MODEL,
      url: `${v1(env.OPENAI_BASE_URL || 'https://api.openai.com')}/responses`,
    };
  }
  return null;
}

// OpenRouter speaks the Chat Completions format; OpenAI gets the Responses format.
function requestBody(p, instructions, input) {
  if (p.style === 'chat') {
    return {
      model: p.model,
      messages: [{ role: 'system', content: instructions }, ...input],
      max_tokens: 2000,
      reasoning: { effort: 'low', exclude: true }, // ignored by models that don't reason
    };
  }
  return { model: p.model, instructions, input, max_output_tokens: 2000, store: false };
}

function answerText(p, json) {
  if (p.style === 'chat') {
    const c = json.choices?.[0]?.message?.content;
    if (Array.isArray(c)) return c.map((part) => part.text || '').join('').trim();
    return String(c || '').trim();
  }
  const parts = [];
  for (const item of json.output || []) {
    if (item.type !== 'message') continue;
    for (const c of item.content || []) if (c.type === 'output_text' && c.text) parts.push(c.text);
  }
  return parts.join('\n').trim();
}

async function askModel(p, instructions, input) {
  const res = await fetch(p.url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${p.key}` },
    body: JSON.stringify(requestBody(p, instructions, input)),
    signal: AbortSignal.timeout(60_000),
  });
  const json = await res.json().catch(() => ({}));
  if (!res.ok || json.error) {
    const why = json?.error?.message || `HTTP ${res.status}`;
    const status = res.ok ? json.error.code : res.status;
    if (status === 401) throw new UserError(`${p.name} rejected the API key. Check ${p.keyVar} in web/.env.local.`, 502);
    if (status === 402) throw new UserError(`${p.name} says: ${why} Add credit to your ${p.name} account.`, 502);
    if (status === 429) throw new UserError(`${p.name} says: ${why} (rate limit or no credit left). Wait a minute and try again.`, 502);
    if (status === 404 || status === 400) throw new UserError(`${p.name} says: ${why} If the model is the problem, set ${p.modelVar} in web/.env.local.`, 502);
    throw new UserError(`${p.name} error: ${why}`, 502);
  }
  const text = answerText(p, json);
  if (!text) throw new UserError('The model returned no answer. Try again, or raise max_tokens in web/server/agent.js.', 502);
  return text;
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (c) => {
      size += c.length;
      if (size > MAX_BODY) { reject(new UserError('Request too large.', 413)); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => {
      try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')); }
      catch { reject(new UserError('Bad JSON.')); }
    });
    req.on('error', reject);
  });
}

function send(res, status, body) {
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.setHeader('Cache-Control', 'no-store');
  res.end(JSON.stringify(body));
}

// Block other websites from spending your credit through a page you happen to have open.
function sameOrigin(req) {
  const origin = req.headers.origin;
  if (!origin) return true;
  try { return new URL(origin).host === req.headers.host; } catch { return false; }
}

// Connect-style middleware for /api/agent. getEnv() is called per request so edits to .env.local apply at once.
export function agentMiddleware({ root, getEnv }) {
  return async (req, res, next) => {
    const url = (req.url || '').split('?')[0];
    if (url !== '/api/agent' && url !== '/api/agent/status') return next();
    const env = getEnv();
    try {
      if (!sameOrigin(req)) throw new UserError('Requests from other sites are not allowed.', 403);
      if (url === '/api/agent/status') {
        if (req.method !== 'GET') throw new UserError('Use GET.', 405);
        const p = provider(env);
        return send(res, 200, { configured: Boolean(p), provider: p?.name || null, model: p?.model || null });
      }
      if (req.method !== 'POST') throw new UserError('Use POST.', 405);
      if (!String(req.headers['content-type'] || '').includes('application/json')) throw new UserError('Send JSON.', 415);
      const p = provider(env);
      if (!p) throw new UserError('Agent Shaft is not connected yet. Add OPENROUTER_API_KEY to web/.env.local (see web/README.md).', 503);
      const body = await readJson(req);
      const hall = String(body.hall || '');
      const data = await loadRooms(root, hall);
      const room = data.rooms?.[String(body.room || '')];
      if (!room) throw new UserError('Unknown room.');
      const a = body.assume || {};
      const num = (v, lo, hi, dflt) => (Number.isFinite(+v) && +v >= lo && +v <= hi ? +v : dflt);
      const assume = { ceiling: num(a.ceiling, 6, 20, 9), sill: num(a.sill, 0, 6, 2.5), head: num(a.head, 3, 12, 7.5) };
      const hallName = String(body.hallName || hall).slice(0, 60);
      const instructions = `${INSTRUCTIONS}\n\nROOM FACTS\n${roomFacts(data, room, hallName, assume)}\n\nCURRENT LAYOUT (from the student's planner)\n${layoutFacts(body.layout)}`;
      const text = await askModel(p, instructions, clean(body.messages));
      send(res, 200, { text });
    } catch (err) {
      if (err instanceof UserError) return send(res, err.status, { error: err.message });
      const timeout = err?.name === 'TimeoutError';
      console.error('[agent]', err?.message || err);
      send(res, 502, { error: timeout ? 'The model took too long to answer. Try again.' : 'Could not reach the model provider. Check your internet connection.' });
    }
  };
}
