import { RoomScene } from './scene.js';
import * as L from './layout.js';
import { fmtFtIn, toIn } from './geometry.js';
import { compass, dayTimeline, fmtClock, localToUtcMs, roomSun, sunPosition } from './sun.js';
import { initAgent } from './agent.js';
import { floorShort, floorTitle, typeName } from './labels.js';

const START = { hall: 'broadway', room: '1322' }; // shown when the address names no room
const PREFS = 'rx:v2:prefs';                      // settings, shared by every hall
const storeKey = (hall) => `rx:v2:${hall}`;       // furniture layouts, kept per hall
const SCORE_RAMP = ['#84b9f3', '#519ced', '#257de0', '#1b64be', '#0e3d7e'];
const SCORE_TEXT = {
  5: '4 h or more of direct sun on the March equinox',
  4: '3 to 4 h of direct sun on the March equinox',
  3: '1.5 to 3 h of direct sun on the March equinox',
  2: 'Under 1.5 h of direct sun on the March equinox',
  1: 'No direct sun on the March equinox',
};
const BADGE = {
  plan: ['Plan', "Printed on Columbia's official floor plan"],
  drawn: ['Drawn', "Measured from the official floor plan drawing"],
  est: ['Estimate', 'Calculated from public data; not measured in the room'],
  assumed: ['Assumed', 'Not in any source. Change it under "Assumptions"'],
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const badge = (k) => `<span class="badge ${k}" title="${esc(BADGE[k][1])}">${BADGE[k][0]}</span>`;
const fmtH = (h) => {
  if (h == null) return '—';
  const m = Math.round(h * 60);
  if (!m) return 'none';
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ''}`;
};

const read = (key) => { try { return JSON.parse(localStorage.getItem(key) || '{}'); } catch { return {}; } };
function write(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage full or blocked: the page still works */ }
}
const saved = localStorage.getItem(PREFS) ? read(PREFS) : read(storeKey(START.hall)); // before v2 prefs lived with Broadway's layouts
const state = {
  halls: [], hall: null, data: null, roomId: null, ctx: null, items: [], selectedId: null,
  auto: null, // the untouched auto-arranged layout as JSON; a layout equal to it is not worth saving
  grid: saved.grid || 0.5, view: '3d',
  assume: { ceiling: 9, sill: 2.5, head: 7.5, ...(saved.assume || {}) },
  showWalk: saved.showWalk ?? true, showDims: saved.showDims ?? true,
  date: null, minutes: 900, status: new Map(), walk: null, timeline: [], playing: null,
};

const scene = new RoomScene($('viewport'), {
  onSelect: (id) => select(id),
  onDrag: (id, x0, z0) => moveItem(id, x0, z0),
  onDragEnd: () => update(),
  onHover: (p) => hover(p),
  onFloorClick: (p) => floorClick(p),
  onEmptyClick: () => select(null),
  onCompass: (deg) => { $('needle').setAttribute('transform', `rotate(${deg})`); },
});

// What Agent Shaft gets to see: the room id (the server looks up the facts itself) and the
// student's current layout and assumptions. Furniture sizes are typical, not Columbia's.
const r2 = (v) => Math.round(v * 100) / 100;
function agentContext() {
  const { ctx, items, status } = state;
  const floor = L.openFloor(ctx, items);
  return {
    hall: state.hall, hallName: state.data.hall_name, room: state.roomId, roomData: state.data.rooms[state.roomId],
    assume: state.assume,
    layout: {
      furniture: items.map((it) => {
        const [fw, fd] = L.footprint(it);
        const st = status.get(it.id);
        return {
          name: it.name, size: `${fmtFtIn(it.w)} × ${fmtFtIn(it.d)}`, height: fmtFtIn(it.h),
          ...(it.type === 'bed' ? { space_under_bed: fmtFtIn(L.bedUnderside(it)) } : {}),
          corner_x_ft: r2(it.x0), corner_z_ft: r2(it.z0), footprint_ft: [r2(fw), r2(fd)],
          fits: st?.ok ?? true, notes: st ? [...st.errors, ...st.warnings] : [],
        };
      }),
      checks: [...$('checks').querySelectorAll('.check span:last-child')].map((n) => n.textContent),
      open_floor_sf: Math.round(floor.free), total_floor_sf: Math.round(floor.total),
      sun_view_shown: `${state.date} ${fmtClock(state.minutes)}`,
    },
  };
}
const agent = initAgent({ getContext: agentContext });

// ------------------------------------------------------------------ persistence
function persist() {
  write(PREFS, { grid: state.grid, assume: state.assume, showWalk: state.showWalk, showDims: state.showDims });
  const all = read(storeKey(state.hall));
  all.layouts = all.layouts || {};
  // only layouts the student changed are kept; an untouched room is arranged afresh next time
  if (JSON.stringify(state.items) === state.auto) delete all.layouts[state.roomId];
  else all.layouts[state.roomId] = state.items;
  all.last = state.roomId;
  write(storeKey(state.hall), { last: all.last, layouts: all.layouts });
}
const savedLayout = (id) => read(storeKey(state.hall)).layouts?.[id];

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

async function boot() {
  try {
    state.halls = (await fetch('/data/halls.json').then((res) => res.json())).halls;
  } catch {
    $('hint').textContent = 'Could not load the list of halls. Reload the page to try again.';
    return;
  }
  $('hallSel').innerHTML = state.halls.map((h) => `<option value="${esc(h.hall)}">${esc(h.name)}</option>`).join('');
  $('hallSel').onchange = () => openHall($('hallSel').value);
  $('floorSel').onchange = () => loadRoom(roomsOn($('floorSel').value)[0].room);
  $('roomSel').onchange = () => loadRoom($('roomSel').value);
  window.addEventListener('hashchange', () => {
    const want = fromAddress();
    if (want && (want.hall !== state.hall || (want.room && want.room !== state.roomId))) openHall(want.hall, want.room);
  });
  const want = fromAddress() || START;
  await openHall(want.hall, want.room);
}

let opening = 0;
async function openHall(hall, roomId) {
  const turn = ++opening;
  $('hallSel').value = hall;
  $('hallSel').disabled = $('floorSel').disabled = $('roomSel').disabled = true;
  let data = null;
  try { data = await fetchHall(hall); } catch { /* reported below */ }
  if (turn !== opening) return; // another hall was picked while this one loaded
  $('hallSel').disabled = $('floorSel').disabled = $('roomSel').disabled = false;
  if (!data) {
    const name = state.halls.find((h) => h.hall === hall)?.name || hall;
    $('hint').textContent = `Could not load ${name}. Pick it again to retry.`;
    if (state.hall) $('hallSel').value = state.hall;
    return;
  }
  if (state.playing) $('playBtn').click();
  state.hall = hall;
  state.data = data;
  $('floorSel').innerHTML = floorsOf(data).map((f) => `<option value="${esc(f)}">${esc(floorShort(f))}</option>`).join('');
  state.date = state.date || data.key_dates.march_equinox;
  const known = [roomId, read(storeKey(hall)).last, hall === START.hall ? START.room : null].find((id) => id && data.rooms[id]);
  loadRoom(known || firstRoom(data));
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
  state.selectedId = null;
  $('floorSel').value = floorOf(room);
  $('roomSel').innerHTML = roomsOn(floorOf(room)).map((r) =>
    `<option value="${esc(r.room)}">${esc(r.room)}${r.type ? ` · ${esc(typeName(r.type))}` : ''}</option>`).join('');
  $('roomSel').value = id;
  history.replaceState(null, '', `#${state.hall}/${encodeURIComponent(id)}`);
  document.title = `${id} · ${state.data.hall_name} · Room Explorer`;

  const prior = savedLayout(id)?.filter((i) => L.CATALOG[i.type]);
  state.auto = null;
  if (prior && prior.length) state.items = prior;
  else {
    state.items = L.autoArrange(L.defaultItems(room), state.ctx, state.grid).items;
    state.auto = JSON.stringify(state.items);
  }

  scene.showDims = state.showDims;
  scene.setRoom(state.ctx, state.assume, state.grid);
  scene.setView(state.view);
  // open on a moment with sun in the room, if there is one on this date
  state.timeline = dayTimeline(windows(), state.data, state.date);
  const lit = state.timeline.filter((t) => t.lit && t.m >= 300 && t.m <= 1260);
  state.minutes = lit.length ? lit[Math.floor(lit.length / 2)].m : 720;
  renderRight();
  renderSunbar();
  update();
  agent.setRoom();
}

const windows = () => state.ctx.windows;

// ------------------------------------------------------------------ furniture state
function update({ editor = true } = {}) {
  const { ctx, items } = state;
  state.walk = L.walkway(ctx, items);
  state.status = new Map(items.map((it) => {
    const st = L.checkItem(it, items, ctx);
    st.warnings.push(...L.windowWarnings(it, ctx, state.assume.sill));
    // with no door on the plan there is no walkway to judge by (renderChecks says so once)
    if (ctx.entry && st.ok && !state.walk.itemReach.get(it.id)) st.warnings.push('Can’t walk up to it from the door');
    return [it.id, st];
  }));
  scene.setItems(items, state.status, state.selectedId);
  scene.setWalkway(state.showWalk ? state.walk : null);
  renderChecks();
  renderList();
  if (editor) renderEditor();
  renderHint();
  persist();
}

function select(id) {
  state.selectedId = id;
  scene.selectedId = id;
  scene.showGhost(null);
  update();
}

const item = (id) => state.items.find((i) => i.id === id);

const chairsOf = (desk) => state.items.filter((i) => i.type === 'chair' && i.deskId === desk.id);

// Move a piece; a desk takes its chair along.
function place(it, x0, z0) {
  const dx = x0 - it.x0, dz = z0 - it.z0;
  it.x0 = x0; it.z0 = z0;
  if (it.type === 'desk') for (const c of chairsOf(it)) { c.x0 = +(c.x0 + dx).toFixed(3); c.z0 = +(c.z0 + dz).toFixed(3); }
}

function moveItem(id, rawX0, rawZ0) {
  const it = item(id);
  const others = state.items.filter((i) => !(it.type === 'desk' && i.deskId === it.id));
  const [x0, z0] = L.snapPosition(it, rawX0, rawZ0, state.grid, state.ctx, others);
  if (x0 === it.x0 && z0 === it.z0) return;
  place(it, x0, z0);
  update({ editor: false });
}

function centeredAt(it, p) {
  const [fw, fd] = L.footprint(it);
  const others = state.items.filter((i) => !(it.type === 'desk' && i.deskId === it.id));
  return L.snapPosition(it, p[0] - fw / 2, p[1] - fd / 2, state.grid, state.ctx, others);
}

function hover(p) {
  const it = item(state.selectedId);
  if (!p || !it) { scene.showGhost(null); return; }
  const [x0, z0] = centeredAt(it, p);
  const r = L.rectOf(it, x0, z0);
  const others = state.items.filter((i) => !(it.type === 'desk' && i.deskId === it.id));
  scene.showGhost(r, L.checkItem(it, others, state.ctx, r).ok);
}

function floorClick(p) {
  const it = item(state.selectedId);
  if (!it) return;
  place(it, ...centeredAt(it, p));
  scene.showGhost(null);
  update({ editor: false });
}

function rotate(it) {
  const r = L.rectOf(it);
  const c = [(r.minX + r.maxX) / 2, (r.minZ + r.maxZ) / 2];
  it.rot = (it.rot + 1) % 4;
  [it.x0, it.z0] = centeredAt(it, c);
  if (it.type === 'desk') { // swing the chair round to the desk's new front
    for (const ch of chairsOf(it)) {
      Object.assign(ch, L.chairSpot(it, ch, state.items, state.ctx, true));
    }
  }
  update();
}

function remove(it) {
  state.items = state.items.filter((i) => i.id !== it.id && !(it.type === 'desk' && i.deskId === it.id));
  state.selectedId = null;
  update();
}

function nudge(dx, dz) {
  const it = item(state.selectedId);
  if (!it) return;
  place(it, +(it.x0 + dx * state.grid).toFixed(3), +(it.z0 + dz * state.grid).toFixed(3));
  update({ editor: false });
}

// ------------------------------------------------------------------ left panel
function renderChecks() {
  const { items, status, walk, ctx } = state;
  const bad = items.filter((i) => !status.get(i.id).ok);
  const unreach = ctx.entry ? items.filter((i) => status.get(i.id).ok && !walk.itemReach.get(i.id)) : [];
  const floor = L.openFloor(ctx, items);
  const rows = [];
  rows.push(bad.length
    ? ['bad', '✕', `${bad.map((i) => i.name).join(', ')} ${bad.length > 1 ? "don't" : "doesn't"} fit where ${bad.length > 1 ? 'they are' : 'it is'}`]
    : ['good', '✓', `All ${items.length} pieces fit`]);
  if (!ctx.entry) rows.push(['warn', '!', 'No door found on the plan, so the walkway can’t be checked']);
  else if (!walk.entryOpen) rows.push(['bad', '✕', 'Something blocks the way in from the door']);
  else rows.push(unreach.length
    ? ['warn', '!', `You can’t reach ${unreach.map((i) => i.name).join(', ')} on an 18″ path from the door`]
    : ['good', '✓', 'An 18″ path from the door reaches every piece']);
  rows.push(['good', '◻', `Open floor: ${Math.round(floor.free)} of ${Math.round(floor.total)} sf (${Math.round((100 * floor.free) / floor.total)}%)`]);
  $('checks').innerHTML = rows.map(([k, m, t]) => `<div class="check ${k}"><span class="mark">${m}</span><span>${esc(t)}</span></div>`).join('');
}

function renderList() {
  $('itemList').innerHTML = state.items.map((it) => {
    const st = state.status.get(it.id);
    const [fw, fd] = [it.w, it.d];
    const msg = st.errors[0] ? `<div class="state bad">${esc(st.errors[0])}</div>`
      : st.warnings[0] ? `<div class="state warn">${esc(st.warnings[0])}</div>` : '';
    return `<li data-id="${it.id}" class="${it.id === state.selectedId ? 'on' : ''}">
      <span class="swatch" style="background:${L.CATALOG[it.type].color}"></span>
      <span>${esc(it.name)}</span><span class="dims">${fmtFtIn(fw)} × ${fmtFtIn(fd)}</span>${msg}</li>`;
  }).join('');
  $('itemList').querySelectorAll('li').forEach((li) => { li.onclick = () => select(li.dataset.id); });
}

function renderEditor() {
  const it = item(state.selectedId);
  if (!it) { $('editor').innerHTML = ''; return; }
  const c = L.CATALOG[it.type];
  const isBed = it.type === 'bed';
  $('editor').innerHTML = `<div class="editor">
    <div class="row" style="justify-content:space-between"><h3>${esc(it.name)}</h3><span class="muted">${esc(c.name)}</span></div>
    <div class="fields">
      <label>Width (in)<input type="number" min="6" max="144" step="1" data-k="w" value="${toIn(it.w)}"></label>
      <label>Depth (in)<input type="number" min="6" max="144" step="1" data-k="d" value="${toIn(it.d)}"></label>
      <label>${isBed ? 'Top (in)' : 'Height (in)'}<input type="number" min="1" max="96" step="1" data-k="h" value="${toIn(it.h)}"></label>
    </div>
    ${isBed ? `<div class="bedh"><label for="bedRange">Bed height <b id="bedH">${fmtFtIn(it.h)}</b> <span>to the mattress top</span></label>
      <input type="range" min="${toIn(c.hRange[0])}" max="${toIn(c.hRange[1])}" step="1" id="bedRange" value="${toIn(it.h)}"></div>
      <p class="note">Raise it above about 4′ 6″ and a desk fits underneath.</p>` : ''}
    <div class="row">
      <button class="btn" id="rotBtn" title="R">Rotate 90°</button>
      ${it.type === 'chair' ? '' : `<button class="btn" id="dupBtn">${it.type === 'desk' ? 'Add another desk' : 'Add another bed'}</button>`}
      <button class="btn ghost danger" id="delBtn" title="Delete">Remove</button>
    </div>
    ${c.note ? `<p class="note">${esc(c.note)}</p>` : ''}
  </div>`;
  $('editor').querySelectorAll('input[data-k]').forEach((inp) => {
    inp.oninput = () => {
      const v = Math.max(+inp.min, Math.min(+inp.max, +inp.value || 0));
      it[inp.dataset.k] = v / 12;
      if (isBed && inp.dataset.k === 'h') { $('bedRange').value = v; $('bedH').textContent = fmtFtIn(it.h); }
      update({ editor: false });
    };
  });
  if (isBed) {
    $('bedRange').oninput = (e) => {
      it.h = +e.target.value / 12;
      $('bedH').textContent = fmtFtIn(it.h);
      $('editor').querySelector('input[data-k="h"]').value = e.target.value;
      update({ editor: false });
    };
  }
  $('rotBtn').onclick = () => rotate(it);
  $('delBtn').onclick = () => remove(it);
  if ($('dupBtn')) $('dupBtn').onclick = () => addPiece(it.type, { w: it.w, d: it.d, h: it.h });
}

function renderHint() {
  const el = $('hint');
  if (state.view === 'eye') {
    el.innerHTML = 'Drag to look around · click the floor to step there';
  } else if (state.selectedId) {
    el.innerHTML = `<b>${esc(item(state.selectedId)?.name || '')}</b>: click a grid square to move it there, or drag it ·
      <kbd>R</kbd> rotate · <kbd>←↑↓→</kbd> nudge · <kbd>Del</kbd> remove · <kbd>Esc</kbd> done`;
  } else {
    el.innerHTML = state.view === 'plan'
      ? 'Click a piece of furniture to select it · drag empty space to pan · scroll to zoom'
      : 'Click a piece of furniture to select it · drag empty space to orbit · scroll to zoom';
  }
}

// ------------------------------------------------------------------ right panel
function renderRight() {
  const r = state.ctx.room;
  const { box } = state.ctx;
  const wins = state.ctx.windows;
  const door = state.ctx.entry;
  const closets = state.ctx.openings.filter((o) => o.kind === 'closet').length;
  const s = r.sun || {};
  const score = s.sun_score_est;
  const facing = [...new Set(wins.map((w) => w.facing).filter(Boolean))];
  const title = (t) => t.toLowerCase().replace(/\b([a-z])/g, (c) => c.toUpperCase()).replace(/\b(\d+)(St|Ave)\b/g, '$1 $2');
  const streets = [...new Set(wins.map((w) => w.faces_street).filter(Boolean).map(title))];
  const guessed = wins.length > 0 && wins.every((w) => w.assumed); // the plan shows no window for this room
  const winText = wins.length
    ? `${wins.length} · ${guessed ? 'taken to face' : 'faces'} ${facing.join(', ')} · ${wins.map((w) => fmtFtIn(w.to_ft - w.from_ft)).join(' + ')} wide`
    : 'None found on the plan';
  const sunNote = guessed
    ? 'This room’s windows are not on its plan. One is assumed in the middle of its longest outside wall, so these hours are a rough guide. '
    : wins.length ? '' : 'No window was found on this room’s plan, so no sun could be worked out for it. ';
  const flag = (r.status && r.status !== 'ok' ? `<div class="flag">Outline ${esc(r.status)}. Treat this room’s shape with care.</div>` : '')
    + (r.type ? '' : '<div class="flag">The plan gives this room a number but no type. It may be a shared space, such as a lounge or a suite’s common room, and not a bedroom.</div>');
  $('right').innerHTML = `
    <div class="room-head">
      <div class="eyebrow">${esc(state.data.hall_name)} · ${esc(floorTitle(floorOf(r)))}</div>
      <h1>${esc(r.room)} <span>${esc(typeName(r.type))}</span></h1>
      ${flag}
    </div>
    <div class="card">
      <h2>The room</h2>
      <dl class="facts">
        <dt>Floor area</dt><dd>${r.label_sf ? `${r.label_sf} sf` : 'Not printed on the plan'}</dd><dd>${badge('plan')}</dd>
        <dt>Traced area</dt><dd>${r.measured_sf ?? '—'} sf</dd><dd>${badge('drawn')}</dd>
        <dt>Overall size</dt><dd>${fmtFtIn(box.maxX - box.minX)} × ${fmtFtIn(box.maxZ - box.minZ)}</dd><dd>${badge('drawn')}</dd>
        <dt>Windows</dt><dd>${esc(winText)}</dd><dd>${badge(guessed ? 'assumed' : 'drawn')}</dd>
        ${streets.length ? `<dt>Looks onto</dt><dd>${esc(streets.join(', '))}</dd><dd>${badge('est')}</dd>` : ''}
        <dt>Door</dt><dd>${door ? `${fmtFtIn(door.width)} wide, opens ${door.swingIn ? 'into the room' : 'outward'}` : 'Not found'}</dd><dd>${badge('drawn')}</dd>
        <dt>Closets</dt><dd>${closets || 'None found'}</dd><dd>${badge('drawn')}</dd>
        <dt>Floor level</dt><dd>About ${Math.round(r.floor_above_ground_ft_est)} ft above the street</dd><dd>${badge('est')}</dd>
        <dt>Ceiling</dt><dd>${fmtFtIn(state.assume.ceiling)}</dd><dd>${badge('assumed')}</dd>
      </dl>
    </div>
    <div class="card">
      <h2>Direct sun</h2>
      <div class="score">
        <div class="big">${score ?? '—'}<small>/5</small></div>
        <div style="flex:1">
          <div class="meter">${SCORE_RAMP.map((c, i) => `<i style="${i < score ? `background:${SCORE_RAMP[score - 1]}` : ''}"></i>`).join('')}</div>
          <div class="muted small" style="margin-top:4px">${esc(SCORE_TEXT[score] || '')}</div>
        </div>
        ${badge('est')}
      </div>
      <div class="hours">
        <span>Mar 20</span><span>${fmtH(s.sun_hours_march_equinox_est)}</span>
        <span>Jun 21</span><span>${fmtH(s.sun_hours_june_solstice_est)}</span>
        <span>Dec 21</span><span>${fmtH(s.sun_hours_december_solstice_est)}</span>
        <span>Average day, all year</span><span>${fmtH(s.sun_hours_daily_avg_year_est)}</span>
      </div>
      <div class="chart" id="monthChart"></div>
      <p class="sources" style="margin-top:8px">${sunNote}Clear sky assumed. Uses the window's direction and the heights of buildings within 600 ft (NYC Open Data). Trees, weather and blinds are not included.</p>
    </div>
    <details class="card">
      <summary>Assumptions you can change</summary>
      <div class="assume">
        ${slider('ceiling', 'Ceiling height', 7.5, 11, 0.25)}
        ${slider('sill', 'Window sill height', 0.5, 4, 0.25)}
        ${slider('head', 'Top of window', 5.5, 10, 0.25)}
        <p class="sources">No source gives these for this room. Floors here are about ${r.floor_to_floor_ft_est} ft apart (estimate), which caps the ceiling height.</p>
      </div>
    </details>
    <p class="sources">Shape, windows, door and closets: Columbia Housing floor plan (${esc(r.source_file.split('/').slice(-2).join('/'))}).
      North and building heights: NYC Open Data building footprints. Furniture sizes are typical, not Columbia’s inventory.</p>`;
  monthChart(s.sun_hours_daily_avg_by_month_est || []);
  $('right').querySelectorAll('input[data-assume]').forEach((inp) => {
    inp.oninput = () => {
      const k = inp.dataset.assume;
      state.assume[k] = +inp.value;
      if (state.assume.head > state.assume.ceiling - 0.25) state.assume.head = state.assume.ceiling - 0.25;
      if (state.assume.sill > state.assume.head - 1) state.assume.sill = state.assume.head - 1;
      inp.previousElementSibling.textContent = fmtFtIn(state.assume[k]);
      scene.setRoom(state.ctx, state.assume, state.grid);
      update();
    };
    inp.onchange = () => renderRight();
  });
}

function slider(k, name, min, max, step) {
  return `<label><span>${name}</span><b>${fmtFtIn(state.assume[k])}</b>
    <input type="range" data-assume="${k}" min="${min}" max="${max}" step="${step}" value="${state.assume[k]}"></label>`;
}

function monthChart(vals) {
  const el = $('monthChart');
  if (!vals.length) { el.innerHTML = ''; return; }
  const W = 296, H = 118, top = 16, bottom = 18, left = 4;
  const max = Math.max(1, Math.ceil(Math.max(...vals)));
  const bw = (W - left) / 12;
  const barW = Math.min(14, bw - 6);
  const y = (v) => top + (H - top - bottom) * (1 - v / max);
  const months = 'JFMAMJJASOND';
  const names = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  const bars = vals.map((v, i) => {
    const x = left + i * bw + (bw - barW) / 2;
    const y0 = H - bottom, y1 = y(v);
    const r = Math.min(3, barW / 2, y0 - y1);
    const path = v > 0
      ? `M${x},${y0} L${x},${y1 + r} Q${x},${y1} ${x + r},${y1} L${x + barW - r},${y1} Q${x + barW},${y1} ${x + barW},${y1 + r} L${x + barW},${y0} Z`
      : '';
    return `<g class="bar" data-i="${i}">
      <rect x="${left + i * bw}" y="${top}" width="${bw}" height="${H - top}" fill="transparent"/>
      ${path ? `<path d="${path}" fill="#257de0"/>` : ''}
      <text x="${x + barW / 2}" y="${H - 4}" text-anchor="middle" font-size="10" fill="#666">${months[i]}</text>
      <title>${names[i]}: ${fmtH(v)} a day on average (estimate)</title></g>`;
  }).join('');
  el.innerHTML = `<div class="muted small" style="margin-bottom:4px">Average direct sun per day, by month</div>
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Average hours of direct sun per day for each month">
      <line x1="${left}" x2="${W}" y1="${y(max)}" y2="${y(max)}" stroke="#e6e3dd" stroke-dasharray="3 3"/>
      <text x="${W}" y="${y(max) - 4}" text-anchor="end" font-size="10" fill="#666">${max} h</text>
      ${bars}
      <line x1="${left}" x2="${W}" y1="${H - bottom}" y2="${H - bottom}" stroke="#bdbdbd"/>
    </svg><div class="tip"></div>`;
  const tip = el.querySelector('.tip');
  el.querySelectorAll('.bar').forEach((g) => {
    g.onmouseenter = () => {
      const i = +g.dataset.i;
      tip.textContent = `${names[i]} · ${fmtH(vals[i])}/day`;
      tip.style.display = 'block';
      const svg = el.querySelector('svg').getBoundingClientRect();
      tip.style.left = `${((left + i * bw + bw / 2) / W) * svg.width}px`;
      tip.style.top = `${(y(vals[i]) / H) * svg.height + 18}px`;
    };
    g.onmouseleave = () => { tip.style.display = 'none'; };
  });
}

// ------------------------------------------------------------------ sun bar
function renderSunbar() {
  const kd = state.data.key_dates;
  const today = new Date().toLocaleDateString('en-CA', { timeZone: state.data.time_zone });
  const opts = [['Mar 20', kd.march_equinox], ['Jun 21', kd.june_solstice], ['Dec 21', kd.december_solstice], ['Today', today]];
  $('dateSeg').innerHTML = opts.map(([t, d]) => `<button data-d="${d}" class="${d === state.date ? 'on' : ''}">${t}</button>`).join('');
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

function paintTimeline() {
  const lo = 300, hi = 1260;
  const tl = state.timeline.filter((t) => t.m >= lo && t.m <= hi);
  const col = (t) => (t.lit ? '#f2b33d' : t.el > 0 ? '#e6e1d7' : '#c8c4bb');
  const stops = [];
  tl.forEach((t, i) => {
    const a = ((t.m - lo) / (hi - lo)) * 100;
    const b = i + 1 < tl.length ? ((tl[i + 1].m - lo) / (hi - lo)) * 100 : 100;
    stops.push(`${col(t)} ${a.toFixed(2)}%`, `${col(t)} ${b.toFixed(2)}%`);
  });
  $('litbar').style.background = `linear-gradient(90deg, ${stops.join(',')})`;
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
  let why;
  if (el <= 0) why = 'The sun is down';
  else if (rs.lit) why = '<span class="lit">☀ Sun is shining in</span>';
  else if (!windows().length) why = 'No windows on the plan';
  else {
    const w = rs.per.find((p) => p.reason === 'blocked');
    why = w
      ? `Blocked by nearby buildings (skyline ${Math.round(w.skyline)}° up that way)`
      : `Sun is behind the building (this room faces ${windows().map((x) => x.facing).join(', ')})`;
  }
  $('sunReadout').innerHTML = `<b>${fmtClock(state.minutes)}</b> · sun ${Math.max(0, Math.round(el))}° up in the ${compass(az)} · ${why}
    <span class="muted"> · ${fmtH(total)} of direct sun this day ${badge('est')}</span>`;
}

$('timeIn').oninput = (e) => { state.minutes = +e.target.value; updateSun(); };
$('dateIn').onchange = (e) => { if (e.target.value) setDate(e.target.value); };
$('playBtn').onclick = () => {
  if (state.playing) { clearInterval(state.playing); state.playing = null; $('playBtn').textContent = '▶'; return; }
  if (state.minutes >= 1255) state.minutes = 300;
  $('playBtn').textContent = '❚❚';
  state.playing = setInterval(() => {
    state.minutes = Math.min(1260, state.minutes + 5);
    $('timeIn').value = state.minutes;
    updateSun();
    if (state.minutes >= 1260) $('playBtn').click();
  }, 50);
};

// ------------------------------------------------------------------ controls
$('viewSeg').querySelectorAll('button').forEach((b) => {
  b.onclick = () => {
    state.view = b.dataset.view;
    $('viewSeg').querySelectorAll('button').forEach((x) => x.setAttribute('aria-selected', String(x === b)));
    scene.setView(state.view);
    renderHint();
  };
});

function renderGridSeg() {
  $('gridSeg').querySelectorAll('button').forEach((b) => b.classList.toggle('on', +b.dataset.grid === state.grid));
}
$('gridSeg').querySelectorAll('button').forEach((b) => {
  b.onclick = () => {
    state.grid = +b.dataset.grid;
    renderGridSeg();
    scene.setRoom(state.ctx, state.assume, state.grid);
    update();
  };
});
renderGridSeg();

$('walkChk').checked = state.showWalk;
$('walkChk').onchange = (e) => { state.showWalk = e.target.checked; update(); };
$('dimChk').checked = state.showDims;
$('dimChk').onchange = (e) => { state.showDims = scene.showDims = e.target.checked; persist(); };

// Add a bed, or a desk with its chair, in the best free spot.
function addPiece(type, size = {}) {
  const [main, chair] = type === 'desk' ? L.deskSet(state.items) : [L.makeItem('bed', state.items)];
  Object.assign(main, size);
  const { item: placed, fits } = L.placeOne(main, state.items, state.ctx, state.grid);
  if (!fits) placed.name += ' (no room)';
  state.items.push(placed);
  if (chair) {
    const spot = L.chairSpot(placed, chair, state.items, state.ctx)
      || L.placeOne(chair, state.items, state.ctx, state.grid).item;
    state.items.push({ ...spot, deskId: placed.id });
  }
  select(placed.id);
}
$('addSel').innerHTML = '<option value="bed">Twin XL bed</option><option value="desk">Desk + chair</option>';
$('addBtn').onclick = () => addPiece($('addSel').value);
$('autoBtn').onclick = () => {
  const { items } = L.autoArrange(state.items, state.ctx, state.grid);
  state.items = items;
  update();
};
$('resetBtn').onclick = () => {
  state.items = L.autoArrange(L.defaultItems(state.ctx.room), state.ctx, state.grid).items;
  state.auto = JSON.stringify(state.items);
  state.selectedId = null;
  update();
};

window.addEventListener('keydown', (ev) => {
  if (ev.target.closest('input, select, textarea')) return;
  const it = item(state.selectedId);
  if (ev.key === 'Escape') return select(null);
  if (!it) return;
  if (ev.key === 'r' || ev.key === 'R') { rotate(it); ev.preventDefault(); }
  if (ev.key === 'Delete' || ev.key === 'Backspace') { remove(it); ev.preventDefault(); }
  const arrows = { ArrowUp: [0, 1], ArrowDown: [0, -1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };
  if (arrows[ev.key]) {
    ev.preventDefault();
    // move relative to the screen: up = away from the viewer
    const f = state.view === 'plan' ? [0, -1] : (() => {
      const v = scene.camera.getWorldDirection(scene.camera.position.clone());
      return Math.abs(v.x) > Math.abs(v.z) ? [Math.sign(v.x), 0] : [0, Math.sign(v.z)];
    })();
    const right = [-f[1], f[0]];
    const [a, b] = arrows[ev.key];
    nudge(right[0] * a + f[0] * b, right[1] * a + f[1] * b);
  }
});

boot();

// For checking every room from the browser console while developing; not in the built site.
if (import.meta.env.DEV) window.__rx = { state, scene, openHall, loadRoom };
