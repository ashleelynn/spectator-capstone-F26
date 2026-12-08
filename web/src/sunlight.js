// Method page (114:194). The room in the address (#broadway/1322) fills the breadcrumb and the links back
// to it; the step diagrams are a fixed Broadway Hall example. The rail follows the scroll.
import { floorTitle } from './labels.js';
import { esc } from './words.js';

const START = { hall: 'broadway', room: '1322' };
const $ = (id) => document.getElementById(id);
const byNumber = (a, b) => a.localeCompare(b, undefined, { numeric: true });
const floorOf = (r) => r.floor_label ?? String(r.floor);

let halls = [];
function fromAddress() {
  let raw = location.hash.slice(1);
  try { raw = decodeURIComponent(raw); } catch { /* keep it as typed */ }
  const [hall, room] = raw.split('/');
  return halls.some((h) => h.hall === hall) ? { hall, room: room || null } : null;
}

// With no room named, link back to the hall's first room that has a window on its plan.
function pickRoom(data, id) {
  if (id && data.rooms[id]) return data.rooms[id];
  const rooms = Object.values(data.rooms).sort((a, b) => a.floor - b.floor || byNumber(a.room, b.room));
  return rooms.find((r) => r.edges.some((e) => e.windows.some((w) => !w.assumed))) || rooms[0];
}

let turn = 0;
async function render() {
  const mine = ++turn;
  const want = fromAddress() || START;
  let data;
  try {
    data = await fetch(`/data/${want.hall}/rooms.json`).then((res) => (res.ok ? res.json() : Promise.reject(new Error(res.status))));
  } catch {
    return; // the page still reads as a method page, with links to the explorer
  }
  if (mine !== turn) return;
  const r = pickRoom(data, want.room);
  const hall = want.hall;
  const roomLink = `/#${hall}/${encodeURIComponent(r.room)}`;
  const floor = floorOf(r);
  const firstOnFloor = Object.values(data.rooms).filter((x) => floorOf(x) === floor).sort((a, b) => byNumber(a.room, b.room))[0];
  const sep = '<span aria-hidden="true">›</span>';

  $('crumbs').innerHTML = `<a href="/hall.html">Explore</a>${sep}<a href="/#${esc(hall)}">${esc(data.hall_name)}</a>${sep}`
    + `<a href="/#${esc(hall)}/${encodeURIComponent(firstOnFloor.room)}">${esc(floorTitle(floor))}</a>${sep}`
    + `<a href="${roomLink}">Room ${esc(r.room)}</a>${sep}<span aria-current="page">How we estimate sunlight</span>`;
  $('backBtn').href = roomLink;
  $('backBtn').textContent = `Back to Room ${r.room}`;
  $('rateBtn').href = `/?to=reviews#${hall}/${encodeURIComponent(r.room)}`;
  document.title = `How we estimate sunlight · Room ${r.room} · the Shaft`;
}

// ------------------------------------------------------------------ rail: "On this page" follows the scroll
const links = [...document.querySelectorAll('#railLinks a')];
const sections = links.map((a) => $(a.dataset.target)).filter((el) => el.closest('.method-article'));
function spy() {
  const line = innerHeight * 0.3;
  const atEnd = innerHeight + scrollY >= document.documentElement.scrollHeight - 2;
  let cur = sections[0];
  if (atEnd) cur = sections.at(-1);
  else for (const el of sections) if (el.getBoundingClientRect().top <= line) cur = el;
  for (const a of links) {
    if (a.dataset.target === cur.id) a.setAttribute('aria-current', 'true');
    else a.removeAttribute('aria-current');
  }
}
let queued = false;
addEventListener('scroll', () => {
  if (queued) return;
  queued = true;
  requestAnimationFrame(() => { queued = false; spy(); });
}, { passive: true });
addEventListener('resize', spy);
// The address names the room, so these links scroll instead of changing it.
for (const a of links) {
  a.onclick = (ev) => {
    ev.preventDefault();
    const el = $(a.dataset.target);
    el.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
    el.setAttribute('tabindex', '-1');
    el.focus({ preventScroll: true });
  };
}

addEventListener('hashchange', () => { if (fromAddress()) render(); });
fetch('/data/halls.json').then((res) => res.json()).then((j) => { halls = j.halls; render(); }).catch(() => {});
spy();
