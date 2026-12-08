import { RoomScene } from './scene.js';
import * as L from './layout.js';
import { fmtFtIn } from './geometry.js';
import { compass, dayTimeline, fmtClock, localToUtcMs, roomSun, sunPosition } from './sun.js';
import { initAgent } from './agent.js';
import { floorShort, floorTitle, residents, typeName } from './labels.js';
import { createDormPicker } from './dorm-picker.js';
import { initSurvey } from './survey.js';
import { DIR, SCORE_NAME, esc, fmtH, list, roundFt, shortName, streetName } from './words.js';

const START = { hall: 'broadway', room: '1322' }; // shown when the address names no room
const PREFS = 'rx:v2:prefs';                      // settings, shared by every hall
const storeKey = (hall) => `rx:v2:${hall}`;       // the last room seen in each hall
const SHORTLIST = 'rx:shortlist';                 // { rooms: ["broadway/1322", ...] }
const RATINGS = 'rx:ratings';                     // { "broadway/1322": { daylight: 4, ... } }

const SCORE_TEXT = {
  5: '4 hours or more of direct sun on March 20. Meets the European daylight standard.',
  4: '3 to 4 hours of direct sun on March 20. Meets the European daylight standard.',
  3: '1.5 to 3 hours of direct sun on March 20. Just meets the European daylight standard.',
  2: 'Less than 1.5 hours of direct sun on March 20. Below the European daylight standard.',
  1: 'No direct sun on March 20.',
};
const SRC = {
  plan: ['Plan', "Printed on Columbia's official floor plan"],
  drawn: ['Drawn', 'Measured from the official floor plan drawing'],
  est: ['Estimate', 'Calculated from public data, not measured in the room'],
  assumed: ['Assumed', 'Not in any source. Change it under "Assumptions you can change"'],
};
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
const RATE = [['daylight', 'Daylight'], ['noise', 'Noise Level'], ['community', 'Community'], ['amenities', 'Amenities'], ['clean', 'Cleanliness']];

const $ = (id) => document.getElementById(id);
const src = (k) => `<span class="tag src ${k}" title="${esc(SRC[k][1])}">${SRC[k][0]}</span>`;
const mobile = matchMedia('(max-width: 1099px)');
const smooth = () => (matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth');

const read = (key) => { try { return JSON.parse(localStorage.getItem(key) || '{}'); } catch { return {}; } };
function write(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage full or blocked: the page still works */ }
}
const saved = localStorage.getItem(PREFS) ? read(PREFS) : read(storeKey(START.hall)); // before v2 prefs lived with Broadway's layouts
const state = {
  halls: [], hall: null, data: null, first: null, roomId: null, ctx: null, items: [],
  grid: 0.5, view: '3d', // the furniture sits on a 6″ grid
  assume: { ceiling: 9, sill: 2.5, head: 7.5, ...(saved.assume || {}) },
  date: null, minutes: 900, timeline: [], playing: null,
};

const compassEl = document.querySelector('.compass');
// The viewer shows each resident's bed, desk and chair at typical sizes, placed by the app. They can't be moved.
const scene = new RoomScene($('viewport'), {
  onCompass: (deg) => compassEl.style.setProperty('--deg', `${deg}deg`),
});

// What Agent Shaft gets to see: the room id (the server looks up the facts itself), the student's
// assumptions and the furniture the viewer shows. Furniture sizes are typical, not Columbia's.
const r2 = (v) => Math.round(v * 100) / 100;
function agentContext() {
  const { ctx, items } = state;
  const floor = L.openFloor(ctx, items);
  return {
    hall: state.hall, hallName: state.data.hall_name, room: state.roomId, roomData: state.data.rooms[state.roomId],
    assume: state.assume,
    layout: {
      furniture: items.map((it) => {
        const [fw, fd] = L.footprint(it);
        return {
          name: it.name, size: `${fmtFtIn(it.w)} × ${fmtFtIn(it.d)}`, height: fmtFtIn(it.h),
          ...(it.type === 'bed' ? { space_under_bed: fmtFtIn(L.bedUnderside(it)) } : {}),
          corner_x_ft: r2(it.x0), corner_z_ft: r2(it.z0), footprint_ft: [r2(fw), r2(fd)],
        };
      }),
      open_floor_sf: Math.round(floor.free), total_floor_sf: Math.round(floor.total),
      sun_view_shown: `${state.date} ${fmtClock(state.minutes)}`,
    },
  };
}
const agent = initAgent({ getContext: agentContext });

const survey = initSurvey({
  getRoom: () => {
    const r = state.ctx.room;
    return { hall: state.hall, hallName: state.data.hall_name, short: shortName(state.data.hall_name), floor: floorTitle(floorOf(r)), room: r.room };
  },
  onAnother: () => { window.scrollTo({ top: 0, behavior: smooth() }); picker?.open(); },
});

// ------------------------------------------------------------------ persistence
function persist() {
  write(PREFS, { ...read(PREFS), assume: state.assume });
  write(storeKey(state.hall), { ...read(storeKey(state.hall)), last: state.roomId });
}
const roomKey = () => `${state.hall}/${state.roomId}`;

// ------------------------------------------------------------------ halls
const hallData = new Map(); // hall id -> promise of its rooms.json
function fetchHall(hall) {
  if (!hallData.has(hall)) {
    hallData.set(hall, fetch(`/data/${hall}/rooms.json`)
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .catch((err) => { hallData.delete(hall); throw err; }));
  }
  return hallData.get(hall);
}

// "#johnjay/1012" names a hall and a room, "#johnjay" a hall. A bare room number such as
// "#1322" is a Broadway room, as in links from when Broadway was the only hall.
function fromAddress() {
  const dec = (s) => { try { return decodeURIComponent(s); } catch { return s; } };
  const raw = location.hash.slice(1);
  if (!raw) return null;
  const cut = raw.indexOf('/');
  const head = dec(cut < 0 ? raw : raw.slice(0, cut));
  if (state.halls.some((h) => h.hall === head)) return { hall: head, room: cut < 0 ? null : dec(raw.slice(cut + 1)) };
  return { hall: START.hall, room: dec(raw) };
}

let picker = null;
async function boot() {
  try {
    state.halls = (await fetch('/data/halls.json').then((res) => res.json())).halls;
  } catch {
    $('hint').textContent = 'Could not load the list of halls. Reload the page to try again.';
    return;
  }
  const total = state.halls.reduce((n, h) => n + h.rooms, 0);
  $('dormMeta').textContent = `${state.halls.length} halls  ·  ${total.toLocaleString('en-US')} rooms`;
  picker = createDormPicker($('dormPicker'), {
    halls: state.halls, labelledBy: 'dormLabel',
    onChange: (hall) => { if (hall !== state.hall) openHall(hall); },
  });
  $('floorSel').onchange = () => loadRoom(roomsOn($('floorSel').value)[0].room);
  $('roomSel').onchange = () => loadRoom($('roomSel').value);
  window.addEventListener('hashchange', () => {
    const want = fromAddress();
    if (want && (want.hall !== state.hall || (want.room && want.room !== state.roomId))) openHall(want.hall, want.room);
  });
  const want = fromAddress() || START;
  await openHall(want.hall, want.room);
  goToSection();
}

let opening = 0;
async function openHall(hall, roomId) {
  const turn = ++opening;
  picker?.set(hall);
  $('floorSel').disabled = $('roomSel').disabled = true;
  let data = null;
  try { data = await fetchHall(hall); } catch { /* reported below */ }
  if (turn !== opening) return; // another hall was picked while this one loaded
  $('floorSel').disabled = $('roomSel').disabled = false;
  if (!data) {
    const name = state.halls.find((h) => h.hall === hall)?.name || hall;
    $('hint').textContent = `Could not load ${name}. Choose it again to retry.`;
    if (state.hall) picker?.set(state.hall);
    return;
  }
  stopPlaying();
  state.hall = hall;
  state.data = data;
  state.first = firstRoom(data);
  $('floorSel').innerHTML = floorsOf(data).map((f) => `<option value="${esc(f)}">${esc(floorShort(f))}</option>`).join('');
  state.date = state.date || data.key_dates.march_equinox;
  const known = [roomId, read(storeKey(hall)).last, hall === START.hall ? START.room : null].find((id) => id && data.rooms[id]);
  loadRoom(known || state.first);
}

// "/?to=reviews#broadway/1322", from the sunlight page's "Rate the daylight", opens on that section.
function goToSection() {
  const to = new URLSearchParams(location.search).get('to');
  if (!to) return;
  history.replaceState(null, '', location.pathname + location.hash);
  const el = $(`sec-${to}`);
  if (!el) return;
  requestAnimationFrame(() => {
    el.scrollIntoView({ block: 'start' });
    if (to === 'reviews') $('ratings').querySelector('input')?.focus({ preventScroll: true });
  });
}

// ------------------------------------------------------------------ rooms
// A room's floor is the label on its plan ("07", "M", "LT1"); `floor` is its storey, used for order.
const floorOf = (r) => r.floor_label ?? String(r.floor);
const byNumber = (a, b) => a.localeCompare(b, undefined, { numeric: true });

function floorsOf(data) {
  const storey = new Map();
  for (const r of Object.values(data.rooms)) if (!storey.has(floorOf(r))) storey.set(floorOf(r), r.floor);
  return [...storey.keys()].sort((a, b) => storey.get(a) - storey.get(b) || byNumber(a, b));
}

function roomsOn(floor) {
  return Object.values(state.data.rooms).filter((r) => floorOf(r) === floor).sort((a, b) => byNumber(a.room, b.room));
}

// The room a hall opens on: the first whose type, outline, door and windows all came off the plan.
function firstRoom(data) {
  const complete = (r) => Boolean(r.type) + (!r.status || r.status === 'ok')
    + r.edges.some((e) => e.doors.some((d) => d.kind === 'door')) + r.edges.some((e) => e.windows.some((w) => !w.assumed));
  let best = null;
  for (const f of floorsOf(data)) {
    for (const r of Object.values(data.rooms).filter((x) => floorOf(x) === f).sort((a, b) => byNumber(a.room, b.room))) {
      if (!best || complete(r) > complete(best)) best = r;
    }
  }
  return best.room;
}

function loadRoom(id) {
  const room = state.data.rooms[id];
  state.roomId = id;
  state.ctx = L.roomContext(room);
  $('floorSel').value = floorOf(room);
  $('roomSel').innerHTML = roomsOn(floorOf(room)).map((r) =>
    `<option value="${esc(r.room)}">${esc(r.room)}${r.type ? ` · ${esc(typeName(r.type))}` : ''}</option>`).join('');
  $('roomSel').value = id;
  history.replaceState(null, '', `#${state.hall}/${encodeURIComponent(id)}`);

  state.items = L.autoArrange(L.defaultItems(room), state.ctx, state.grid).items;
  drawRoom();
  scene.setView(state.view);
  // open on a moment with sun in the room, if there is one on this date
  state.timeline = dayTimeline(windows(), state.data, state.date);
  const lit = state.timeline.filter((t) => t.lit && t.m >= LO && t.m <= HI);
  state.minutes = lit.length ? lit[Math.floor(lit.length / 2)].m : 720;
  renderHeader();
  renderSize();
  renderSun();
  renderRatings();
  renderSunbar();
  renderHint();
  persist();
  agent.setRoom();
}

// The room and its furniture, as the viewer shows them.
function drawRoom() {
  scene.setRoom(state.ctx, state.assume, state.grid);
  scene.setItems(state.items, new Map(), null);
}

const windows = () => state.ctx.windows;

// ------------------------------------------------------------------ title, breadcrumb and room links
const REVIEW_NOTE = $('reviewNote').textContent;
function renderHeader() {
  const r = state.ctx.room;
  const hallName = state.data.hall_name;
  const floor = floorOf(r);
  const sf = r.label_sf ?? (r.measured_sf != null ? Math.round(r.measured_sf) : null);
  const link = (id) => `#${esc(state.hall)}/${encodeURIComponent(id)}`;
  const sep = '<span aria-hidden="true">›</span>';
  $('crumbs').innerHTML = `<a href="/hall.html">Explore</a>${sep}<a href="${link(state.first)}">${esc(hallName)}</a>${sep}`
    + `<a href="${link(roomsOn(floor)[0].room)}">${esc(floorTitle(floor))}</a>${sep}<span aria-current="page">Room ${esc(r.room)}</span>`;
  $('roomTitle').textContent = `Room ${r.room}`;
  $('roomSub').textContent = [hallName, floorTitle(floor), r.type ? typeName(r.type) : null, sf ? `${sf} sq ft` : null]
    .filter(Boolean).join('  ·  ');
  document.title = `Room ${r.room} · ${hallName} · the Shaft`;
  $('methodLink').href = `/sunlight.html#${state.hall}/${encodeURIComponent(r.room)}`;
  $('reviewsLead').textContent = `Be the first to review ${hallName}`;
  $('reviewsText').textContent = `Lived in ${shortName(hallName)} ${r.room}? Rate the room so the next student knows what to expect.`;
  $('reviewNote').textContent = REVIEW_NOTE;
  renderShortlist();
}

const shortlist = () => (Array.isArray(read(SHORTLIST).rooms) ? read(SHORTLIST).rooms : []);
function renderShortlist() {
  const on = shortlist().includes(roomKey());
  $('shortlistBtn').setAttribute('aria-pressed', String(on));
  $('shortlistBtn').textContent = on ? 'On your shortlist' : 'Add to shortlist';
}
$('shortlistBtn').onclick = () => {
  const rooms = shortlist();
  const k = roomKey();
  write(SHORTLIST, { rooms: rooms.includes(k) ? rooms.filter((x) => x !== k) : [...rooms, k] });
  renderShortlist();
};

// ------------------------------------------------------------------ viewer hint
function renderHint() {
  const sep = '  ·  ';
  $('hint').textContent = state.view === 'eye'
    ? `Drag to look around${sep}Click the floor to step there`
    : `${state.view === 'plan' ? 'Drag to pan' : 'Drag to turn'}${sep}Scroll to zoom`;
}

// ------------------------------------------------------------------ 01 · How big is it?
function renderSize() {
  const r = state.ctx.room;
  const { box } = state.ctx;
  const wins = windows();
  const door = state.ctx.entry;
  const closets = state.ctx.openings.filter((o) => o.kind === 'closet').length;
  const sf = r.label_sf ?? (r.measured_sf != null ? Math.round(r.measured_sf) : null);
  const type = r.type ? typeName(r.type) : 'Not labeled';
  const who = residents(r.type);
  $('bigNumbers').innerHTML = `
    <div class="big">
      <div class="big-value"><span class="big-num">${sf ?? '—'}</span><span class="big-unit">sq ft</span></div>
      <span class="big-cap">${r.label_sf ? 'Floor area, printed on the plan' : 'Floor area, traced from the plan'}</span>
    </div>
    <div class="big">
      <div class="big-value"><span class="big-num${type.length > 8 ? ' long' : ''}">${esc(type)}</span></div>
      <span class="big-cap">${who ? `${who} resident${who > 1 ? 's' : ''}` : 'Room type, from the plan'}</span>
    </div>`;

  const facing = [...new Set(wins.map((w) => w.facing).filter(Boolean))];
  const streets = [...new Set(wins.map((w) => w.faces_street).filter(Boolean).map(streetName))];
  const guessed = wins.length > 0 && wins.every((w) => w.assumed); // the plan shows no window for this room
  const winText = wins.length
    ? `${wins.length} · ${guessed ? 'taken to face' : 'faces'} ${facing.join(', ')} · ${wins.map((w) => fmtFtIn(w.to_ft - w.from_ft)).join(' + ')} wide`
    : 'None found on the plan';
  const flags = (r.status && r.status !== 'ok' ? `<p class="flag">Outline ${esc(r.status)}. Treat this room’s shape with care.</p>` : '')
    + (r.type ? '' : '<p class="flag">The plan gives this room a number but no type. It may be a shared space, such as a lounge or a suite’s common room, and not a bedroom.</p>');
  $('roomFacts').innerHTML = `${flags}
    <dl class="facts">
      <dt>Floor area</dt><dd>${r.label_sf ? `${r.label_sf} sq ft` : 'Not printed on the plan'}</dd><dd>${src('plan')}</dd>
      <dt>Traced area</dt><dd>${r.measured_sf ?? '—'} sq ft</dd><dd>${src('drawn')}</dd>
      <dt>Overall size</dt><dd>${fmtFtIn(box.maxX - box.minX)} × ${fmtFtIn(box.maxZ - box.minZ)}</dd><dd>${src('drawn')}</dd>
      <dt>Windows</dt><dd>${esc(winText)}</dd><dd>${src(guessed ? 'assumed' : 'drawn')}</dd>
      ${streets.length ? `<dt>Looks onto</dt><dd>${esc(list(streets))}</dd><dd>${src('est')}</dd>` : ''}
      <dt>Door</dt><dd>${door ? `${fmtFtIn(door.width)} wide, opens ${door.swingIn ? 'into the room' : 'outward'}` : 'Not found'}</dd><dd>${src('drawn')}</dd>
      <dt>Closets</dt><dd>${closets || 'None found'}</dd><dd>${src('drawn')}</dd>
      <dt>Floor level</dt><dd>About ${Math.round(r.floor_above_ground_ft_est)} ft above the street</dd><dd>${src('est')}</dd>
      <dt>Ceiling</dt><dd id="ceilFact">${fmtFtIn(state.assume.ceiling)}</dd><dd>${src('assumed')}</dd>
    </dl>
    <div class="assume">
      <p class="assume-title">Assumptions you can change</p>
      ${slider('ceiling', 'Ceiling height', 7.5, 11, 0.25)}
      ${slider('sill', 'Window sill height', 0.5, 4, 0.25)}
      ${slider('head', 'Top of window', 5.5, 10, 0.25)}
      <p class="sources">No source gives these for this room. Floors here are about ${r.floor_to_floor_ft_est} ft apart (estimate), which caps the ceiling height.</p>
    </div>
    <p class="sources">Shape, windows, door and closets: Columbia Housing floor plan (${esc(r.source_file.split('/').slice(-2).join('/'))}).
      North and building heights: NYC Open Data building footprints. Furniture sizes are typical, not Columbia’s inventory.</p>`;
  $('roomFacts').querySelectorAll('input[data-assume]').forEach((inp) => {
    inp.oninput = () => {
      state.assume[inp.dataset.assume] = +inp.value;
      if (state.assume.head > state.assume.ceiling - 0.25) state.assume.head = state.assume.ceiling - 0.25;
      if (state.assume.sill > state.assume.head - 1) state.assume.sill = state.assume.head - 1;
      syncAssume();
      drawRoom();
      persist();
    };
  });
}

function slider(k, name, min, max, step) {
  return `<label><span>${name}</span><b>${fmtFtIn(state.assume[k])}</b>
    <input type="range" data-assume="${k}" min="${min}" max="${max}" step="${step}" value="${state.assume[k]}"></label>`;
}

// One slider can push another (the top of the window stays under the ceiling); show every value as it now is.
function syncAssume() {
  $('roomFacts').querySelectorAll('input[data-assume]').forEach((inp) => {
    const v = state.assume[inp.dataset.assume];
    if (+inp.value !== v) inp.value = v;
    inp.previousElementSibling.textContent = fmtFtIn(v);
  });
  $('ceilFact').textContent = fmtFtIn(state.assume.ceiling);
}


// ------------------------------------------------------------------ 02 · How much sun does it get?
function renderSun() {
  const r = state.ctx.room;
  const s = r.sun || {};
  const score = s.sun_score_est;
  $('sunTile').innerHTML = score
    ? `<div class="score"><span class="score-num">${score}</span><span class="score-of">/5</span></div>
      <div class="score-detail">
        <span class="score-name">${SCORE_NAME[score]}</span>
        <div class="meter" aria-hidden="true">${[1, 2, 3, 4, 5].map((i) => `<i class="${i <= score ? 'on' : ''}"></i>`).join('')}</div>
        <p class="score-text">${esc(SCORE_TEXT[score])}</p>
      </div>`
    : `<div class="score-detail"><span class="score-name">No score</span>
        <p class="score-text">No window was found on this room’s plan, so no sun could be worked out for it.</p></div>`;
  $('sunHours').innerHTML = [
    ['Mar 20', s.sun_hours_march_equinox_est], ['Jun 21', s.sun_hours_june_solstice_est],
    ['Dec 21', s.sun_hours_december_solstice_est], ['Average day, all year', s.sun_hours_daily_avg_year_est],
  ].map(([t, v]) => `<dt>${t}</dt><dd>${fmtH(v)}</dd>`).join('');
  monthChart(s.sun_hours_daily_avg_by_month_est || []);
  $('sunStory').textContent = sunStory(s);
}

// Bars as drawn in the design: 12 bars 24 wide on a 43 pitch, 20 px to the hour, grid lines every 2 h.
function monthChart(vals) {
  const el = $('monthChart');
  const has = vals.length === 12;
  el.hidden = el.previousElementSibling.hidden = !has;
  if (!has) { el.innerHTML = ''; return; }
  const base = 168, maxV = Math.max(...vals), minV = Math.min(...vals);
  const k = maxV <= 7.2 ? 20 : 144 / maxV; // px per hour
  const step = maxV <= 7.2 ? 2 : maxV <= 14.4 ? 4 : 6;
  const y = (v) => base - v * k;
  const grid = [];
  for (let h = step; y(h) >= 16; h += step) grid.push(h);
  const iMax = vals.indexOf(maxV), iMin = vals.indexOf(minV);
  const short = (v) => `${Math.round(v * 10) / 10} h`;
  const bars = vals.map((v, i) => {
    const x = 53.5 + i * 43, w = 24, top = y(v), r = Math.min(4, base - top);
    const path = v > 0
      ? `M${x},${base}V${top + r}Q${x},${top} ${x + r},${top}H${x + w - r}Q${x + w},${top} ${x + w},${top + r}V${base}Z`
      : '';
    const label = maxV > 0 && iMax !== iMin && (i === iMax || i === iMin)
      ? `<text x="${x + w / 2}" y="${top - 8}" text-anchor="middle" font-size="14" font-weight="600" fill="#404040">${short(v)}</text>` : '';
    return `<g class="bar" data-i="${i}"><rect class="hit" x="${x - 9.5}" y="0" width="43" height="200"/>`
      + `${path ? `<path d="${path}" fill="#73a6e0"/>` : ''}${label}`
      + `<text x="${x + w / 2}" y="192" text-anchor="middle" font-size="15" fill="#707070">${MONTHS[i][0]}</text></g>`;
  }).join('');
  const lines = grid.map((h) => `<line x1="40" x2="560" y1="${y(h)}" y2="${y(h)}" stroke="#ebe8e2"/>`
    + `<text x="0" y="${y(h) + 5}" font-size="14" fill="#707070">${h} h</text>`).join('');
  const said = vals.map((v, i) => `${MONTHS[i]} ${fmtH(v)}`).join(', ');
  el.innerHTML = `<svg viewBox="0 0 560 200" role="img" aria-label="Average direct sun per day, by month: ${esc(said)}">
      ${lines}<line x1="40" x2="560" y1="${base}" y2="${base}" stroke="#c4c4c4"/>${bars}
    </svg><div class="chart-tip"></div>`;
  const tip = el.querySelector('.chart-tip');
  el.querySelectorAll('.bar').forEach((g) => {
    g.onmouseenter = () => {
      const i = +g.dataset.i;
      const box = el.querySelector('svg').getBoundingClientRect();
      tip.textContent = `${MONTHS[i]} · ${fmtH(vals[i])} a day`;
      tip.style.display = 'block';
      tip.style.left = `${((53.5 + i * 43 + 12) / 560) * box.width}px`;
      tip.style.top = `${(Math.min(y(vals[i]), base - 2) / 200) * box.height}px`;
    };
    g.onmouseleave = () => { tip.style.display = 'none'; };
  });
}

// A plain-words account of the score: which way the windows face, when the sun comes in on
// March 20, and the tallest thing out the window (horizon_obstacle is the obstacle at the highest angle).
function sunStory(s) {
  const wins = windows();
  if (!wins.length) return 'No window was found on this room’s plan, so we could not work out its sun. If it has one, tell us below under “Does this look right?”';
  const guessed = wins.every((w) => w.assumed);
  const faces = [...new Set(wins.map((w) => DIR[w.facing] || w.facing).filter(Boolean))];
  const streets = [...new Set(wins.map((w) => w.faces_street).filter(Boolean).map(streetName))];
  const parts = [];
  if (guessed) {
    parts.push(`This room’s windows are not on its plan, so we assumed one in the middle of its longest outside wall, facing ${list(faces)}. Treat these hours as a rough guide.`);
  } else {
    parts.push(`${wins.length > 1 ? `Its ${wins.length} windows face` : 'Its window faces'} ${list(faces)}${streets.length ? `, onto ${list(streets)}` : ''}.`);
  }
  const spans = (s.sun_times_march_equinox_est || []).map((t) => t.split('-').map((hm) => {
    const [h, m] = hm.split(':').map(Number);
    return h * 60 + m;
  }));
  if (spans.length) {
    parts.push(`On March 20 the sun reaches the room ${partOfDay(spans[0][0], spans.at(-1)[1])}, from about ${spans.map(([a, b]) => `${fmtClock(a)} to ${fmtClock(b)}`).join(' and ')}.`);
  } else if (s.sun_score_est) {
    parts.push('On March 20 no direct sun reaches the window.');
  }
  if (!guessed) parts.push(obstacleText(wins, faces.length > 1));
  return parts.filter(Boolean).join(' ');
}

function partOfDay(start, end) {
  if (end <= 12 * 60 + 30) return 'in the morning';
  if (start >= 17 * 60) return 'in the evening';
  if (start >= 12 * 60) return end > 17 * 60 + 30 ? 'in the afternoon and evening' : 'in the afternoon';
  if (start < 11 * 60 && end > 13 * 60) return 'from the morning into the afternoon';
  return 'around midday';
}

function obstacleText(wins, several) {
  const seen = wins.filter((w) => !w.assumed && w.horizon_obstacle);
  if (!seen.length) return '';
  const w = seen.reduce((a, b) => (b.horizon_obstacle.angle_deg > a.horizon_obstacle.angle_deg ? b : a));
  const o = w.horizon_obstacle;
  const dir = DIR[w.facing] || w.facing;
  if (o.roof_above_window_ft <= 0 || o.angle_deg <= 0) {
    return several
      ? `Out the ${dir} window, no nearby roof rises above the window, so nothing blocks the sun from that side.`
      : 'No nearby roof straight out that way rises above the window, so nothing blocks the sun from that side.';
  }
  const d = roundFt(o.distance_ft);
  const h = Math.max(1, Math.round(o.roof_above_window_ft));
  const what = o.same_building ? 'thing' : 'roof';
  const subject = several ? `Out the ${dir} window, the highest ${what}` : `The highest ${what} straight out that way`;
  const effect = o.angle_deg < 10 ? 'so it blocks very little'
    : o.angle_deg < 25 ? 'so it blocks the sun only when the sun is low'
      : `so it blocks the sun until the sun is about ${Math.round(o.angle_deg)}° up`;
  return `${subject} is ${o.same_building ? 'another part of this building, ' : ''}about ${d} ft off and ${o.angle_deg < 10 ? 'only ' : ''}about ${h} ft above the window, ${effect}.`;
}

// ------------------------------------------------------------------ 05 · What do residents say?
const starW = (n) => `${n ? ((n * 34 - 6) / 164) * 100 : 0}%`; // star n ends at n × 34 − 6 of the 164-wide row
const myRatings = () => read(RATINGS)[roomKey()] || {};

function renderRatings() {
  const mine = myRatings();
  $('ratings').innerHTML = RATE.map(([k, name]) => `
    <div class="rating">
      <span class="rating-label" id="rate-${k}">${name}</span>
      <fieldset class="stars" style="--w:${starW(mine[k])}" aria-labelledby="rate-${k}" data-k="${k}">
        <img src="/img/stars-empty.svg" width="164" height="28" alt="" />
        <span class="stars-fill"></span>
        ${[1, 2, 3, 4, 5].map((n) => `<label style="left:${(((n - 1) * 34) / 164) * 100}%">`
          + `<input type="radio" name="rate-${k}" value="${n}"${mine[k] === n ? ' checked' : ''} aria-label="${n} of 5 stars" /></label>`).join('')}
      </fieldset>
    </div>`).join('');
  $('ratings').querySelectorAll('.stars').forEach((fs) => {
    const k = fs.dataset.k;
    const shown = () => starW(myRatings()[k]);
    fs.querySelectorAll('label').forEach((lab, i) => { lab.onmouseenter = () => fs.style.setProperty('--w', starW(i + 1)); });
    fs.onmouseleave = () => fs.style.setProperty('--w', shown());
    fs.querySelectorAll('input').forEach((inp) => {
      inp.onchange = () => {
        const all = read(RATINGS);
        all[roomKey()] = { ...(all[roomKey()] || {}), [k]: +inp.value };
        write(RATINGS, all);
        fs.style.setProperty('--w', shown());
        renderResidents();
      };
    });
  });
  renderResidents();
}

// The "Residents say" box in the sun section shows the student's own daylight rating, once there is one.
const RESIDENTS_TEXT = document.querySelector('.residents-text').textContent;
function renderResidents() {
  const n = myRatings().daylight;
  document.querySelector('.residents-text').textContent = n
    ? `You rated the daylight ${n} of 5. Your rating is saved in this browser only.`
    : RESIDENTS_TEXT;
  $('rateDaylightBtn').textContent = n ? 'Change your rating' : 'Rate the daylight';
}

$('rateDaylightBtn').onclick = () => {
  $('sec-reviews').scrollIntoView({ behavior: smooth(), block: 'start' });
  $('ratings').querySelector('input[name="rate-daylight"]:checked, input[name="rate-daylight"]')?.focus({ preventScroll: true });
};
$('reviewBtn').onclick = () => {
  if (Object.keys(myRatings()).length) {
    $('reviewNote').textContent = 'Thanks. Your stars are saved in this browser. Written reviews aren’t part of this prototype yet.';
  } else {
    $('reviewNote').textContent = 'Choose some stars above first.';
    $('ratings').querySelector('input')?.focus();
  }
};

// ------------------------------------------------------------------ 06 · Does this look right?
$('improveBtn').onclick = () => survey.open();

// ------------------------------------------------------------------ sun timeline
const LO = 300, HI = 1260; // 5 AM to 9 PM
const pct = (m) => ((m - LO) / (HI - LO)) * 100;
const hourLabel = (m) => `${(Math.floor(m / 60) + 11) % 12 + 1} ${m < 720 ? 'AM' : 'PM'}`;
$('ticks').innerHTML = [360, 540, 720, 900, 1080, 1260].map((m) => `<span style="left:${pct(m)}%">${hourLabel(m)}</span>`).join('');

function renderSunbar() {
  const kd = state.data.key_dates;
  const today = new Date().toLocaleDateString('en-CA', { timeZone: state.data.time_zone });
  const opts = [['Mar 20', kd.march_equinox], ['Jun 21', kd.june_solstice], ['Dec 21', kd.december_solstice], ['Today', today]];
  $('dateSeg').innerHTML = opts.map(([t, d]) => {
    const on = d === state.date;
    return `<button type="button" data-d="${d}" class="${on ? 'on' : ''}" aria-pressed="${on}">${t}</button>`;
  }).join('');
  $('dateSeg').querySelectorAll('button').forEach((b) => { b.onclick = () => setDate(b.dataset.d); });
  $('dateIn').value = state.date;
  $('timeIn').value = state.minutes;
  paintTimeline();
  updateSun();
}

function setDate(d) {
  state.date = d;
  state.timeline = dayTimeline(windows(), state.data, d);
  renderSunbar();
}

// The yellow runs on the track are the times of day the sun reaches the room.
function paintTimeline() {
  const runs = [];
  let start = null;
  for (const t of state.timeline) {
    if (t.m < LO || t.m > HI) continue;
    if (t.lit && start == null) start = t.m;
    if (!t.lit && start != null) { runs.push([start, t.m]); start = null; }
  }
  if (start != null) runs.push([start, HI]);
  $('litbar').innerHTML = runs.map(([a, b]) => `<span style="left:${pct(a)}%;width:${pct(b) - pct(a)}%"></span>`).join('');
}

function updateSun() {
  const { data, ctx } = state;
  const [lon, lat] = data.lonlat;
  const { az, el } = sunPosition(localToUtcMs(state.date, state.minutes, data.time_zone), lat, lon);
  const rs = roomSun(windows(), az, el, data);
  const n = ctx.room.north_dir;
  const e = [-n[1], n[0]];
  const ca = Math.cos((az * Math.PI) / 180), sa = Math.sin((az * Math.PI) / 180), ce = Math.cos((el * Math.PI) / 180);
  scene.setSun({ x: ce * (ca * n[0] + sa * e[0]), y: Math.sin((el * Math.PI) / 180), z: ce * (ca * n[1] + sa * e[1]) }, rs.lit, rs.per.map((x) => x.lit));

  const total = state.timeline.filter((t) => t.lit).length * 5 / 60;
  const where = `The sun is ${Math.max(0, Math.round(el))}° up in the ${compass(az)}`;
  let status;
  if (el <= 0) status = '<span class="why">The sun is down</span>';
  else if (rs.lit) status = `<span class="lit" title="${where}">Sun is shining in</span>`;
  else if (!windows().length) status = '<span class="why">No windows on the plan</span>';
  else {
    const w = rs.per.find((p) => p.reason === 'blocked');
    status = w
      ? `<span class="why" title="${where}. Nearby roofs reach ${Math.round(w.skyline)}° up that way.">Blocked by nearby buildings</span>`
      : `<span class="why" title="${where}. This room faces ${esc(list(windows().map((x) => x.facing)))}.">Sun is behind the building</span>`;
  }
  $('sunReadout').innerHTML = `<span class="time">${fmtClock(state.minutes)}</span>${status}`
    + `<span class="total">${total ? `About ${fmtH(total)} of direct sun (estimate)` : 'No direct sun this day (estimate)'}</span>`;
  $('nowMark').style.left = `${pct(state.minutes)}%`;
  $('timeIn').setAttribute('aria-valuetext', fmtClock(state.minutes));
}

$('timeIn').oninput = (e) => { state.minutes = +e.target.value; updateSun(); };
$('dateIn').onchange = (e) => { if (e.target.value) setDate(e.target.value); };

function stopPlaying() {
  if (!state.playing) return;
  clearInterval(state.playing);
  state.playing = null;
  $('playBtn').setAttribute('aria-pressed', 'false');
  $('playLabel').textContent = 'Play sunlight';
}
$('playBtn').onclick = () => {
  if (state.playing) { stopPlaying(); return; }
  if (state.minutes >= HI - 5) state.minutes = LO;
  $('playBtn').setAttribute('aria-pressed', 'true');
  $('playLabel').textContent = 'Pause sunlight';
  state.playing = setInterval(() => {
    state.minutes = Math.min(HI, state.minutes + 5);
    $('timeIn').value = state.minutes;
    updateSun();
    if (state.minutes >= HI) stopPlaying();
  }, 50);
};

// ------------------------------------------------------------------ viewer: views, padding, full screen
function setView(view, again = false) {
  if (view === state.view && !again) return;
  state.view = view;
  $('viewSeg').querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.view === view)));
  scene.setView(view);
  renderHint();
}
$('viewSeg').querySelectorAll('button').forEach((b) => { b.onclick = () => setView(b.dataset.view); });
$('doorBtn').onclick = () => setView('eye', true);

// The room is framed in the part of the viewer the controls leave clear. They are sized in rem,
// so they grow and shrink with the window: measure them.
function updatePads() {
  const v = $('viewer').getBoundingClientRect();
  if (!v.height) return;
  const top = (mobile.matches ? $('viewSeg') : compassEl).getBoundingClientRect().bottom - v.top + 8;
  const bottom = v.bottom - $('sunbar').getBoundingClientRect().top + 8;
  scene.setPadding(Math.max(0, top), Math.max(0, bottom));
}
const ro = new ResizeObserver(updatePads);
ro.observe($('viewer'));
ro.observe($('sunbar'));

$('fullBtn').onclick = () => {
  const v = $('viewer');
  if (document.fullscreenElement || document.webkitFullscreenElement) (document.exitFullscreen || document.webkitExitFullscreen).call(document);
  else (v.requestFullscreen || v.webkitRequestFullscreen)?.call(v);
};
for (const ev of ['fullscreenchange', 'webkitfullscreenchange']) {
  document.addEventListener(ev, () => {
    const on = Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    $('fullBtn').setAttribute('aria-label', on ? 'Exit full screen' : 'Full screen');
  });
}

// ------------------------------------------------------------------ pinned viewer follows the sections (72:287)
// The section that has crossed a line 30% down the window is the active one. Its view (plan for the size,
// 3D for sun, eye level for walking in) is shown; a view chosen by hand lasts until the next section.
const cards = [...document.querySelectorAll('.room-card')];
let activeCard = null;
function spy() {
  const line = mobile.matches ? $('viewer').offsetHeight + 16 : innerHeight * 0.3; // on phones: just under the viewer once it is pinned to the top
  const atEnd = innerHeight + scrollY >= document.documentElement.scrollHeight - 2;
  let cur = null;
  if (atEnd) cur = cards.at(-1);
  else for (const c of cards) if (c.getBoundingClientRect().top <= line) cur = c;
  if (cur === activeCard) return;
  activeCard?.classList.remove('is-active');
  activeCard = cur;
  cur?.classList.add('is-active');
  const view = cur ? cur.dataset.view : '3d';
  if (view && state.ctx) setView(view);
}
let spyQueued = false;
const queueSpy = () => {
  if (spyQueued) return;
  spyQueued = true;
  requestAnimationFrame(() => { spyQueued = false; spy(); });
};
addEventListener('scroll', queueSpy, { passive: true });
addEventListener('resize', queueSpy);

// ------------------------------------------------------------------ title buttons
$('askBtn').onclick = () => {
  if (mobile.matches) $('agent').scrollIntoView({ behavior: smooth(), block: 'start' });
  else {
    // the chat sits under the pinned viewer and comes into view where the sections end
    const grid = document.querySelector('.room-grid').getBoundingClientRect();
    window.scrollTo({ top: scrollY + grid.bottom - innerHeight + 24, behavior: smooth() });
  }
  agent.focus();
};

boot().then(() => { updatePads(); spy(); });

// For checking every room from the browser console while developing; not in the built site.
if (import.meta.env.DEV) window.__rx = { state, scene, openHall, loadRoom, setView };
