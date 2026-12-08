// "Choose a dorm" dropdown: a button that opens a searchable list of the halls in halls.json.
// Keyboard: ↓ or Enter opens it, type to filter, ↑↓ to move, Enter to choose, Esc to close.

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const plural = (n, one, many) => `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`;
export const hallMeta = (h) => `${plural(h.rooms, 'room', 'rooms')} · ${plural(h.floors, 'floor', 'floors')}`;

let uid = 0;

export function createDormPicker(root, { halls, value = null, labelledBy = null, placeholder = 'Choose a dorm', onChange }) {
  const id = `dorm${++uid}`;
  root.innerHTML = `
    <button type="button" class="picker-btn" id="${id}-btn" aria-haspopup="listbox" aria-expanded="false"
      ${labelledBy ? `aria-labelledby="${labelledBy} ${id}-btn"` : ''}></button>
    <div class="picker-panel" id="${id}-panel" hidden>
      <input class="picker-search" type="text" role="combobox" aria-expanded="true" aria-autocomplete="list"
        aria-controls="${id}-list" autocomplete="off" spellcheck="false"
        placeholder="Search ${halls.length} halls" aria-label="Search halls" />
      <ul class="picker-list" id="${id}-list" role="listbox" aria-label="Halls"></ul>
    </div>`;
  const btn = root.querySelector('.picker-btn');
  const panel = root.querySelector('.picker-panel');
  const search = root.querySelector('.picker-search');
  const list = root.querySelector('.picker-list');
  let current = value;
  let shown = halls;
  let active = 0;

  function renderButton() {
    const h = halls.find((x) => x.hall === current);
    btn.innerHTML = h
      ? `<span class="name">${esc(h.name)}</span><span class="picker-meta">${esc(hallMeta(h))}</span>`
      : `<span class="placeholder">${esc(placeholder)}</span>`;
  }

  function renderList() {
    const q = search.value.trim().toLowerCase();
    shown = halls.filter((h) => !q || h.name.toLowerCase().includes(q) || h.hall.includes(q.replace(/\s+/g, '')));
    active = Math.max(0, Math.min(active, shown.length - 1));
    list.innerHTML = shown.length
      ? shown.map((h, i) => `<li class="picker-option${i === active ? ' active' : ''}" role="option" id="${id}-${esc(h.hall)}"
          data-hall="${esc(h.hall)}" aria-selected="${h.hall === current}">
          <span class="name">${esc(h.name)}</span>
          ${h.hall === current ? '<span class="tag">Viewing</span>' : ''}
          <span class="meta">${esc(hallMeta(h))}</span></li>`).join('')
      : `<li class="picker-empty" role="presentation">No hall matches “${esc(search.value.trim())}”</li>`;
    if (shown.length) search.setAttribute('aria-activedescendant', `${id}-${shown[active].hall}`);
    else search.removeAttribute('aria-activedescendant');
  }

  function moveTo(i) {
    if (!shown.length) return;
    active = (i + shown.length) % shown.length;
    list.querySelectorAll('.picker-option').forEach((li, k) => li.classList.toggle('active', k === active));
    search.setAttribute('aria-activedescendant', `${id}-${shown[active].hall}`);
    list.children[active]?.scrollIntoView({ block: 'nearest' });
  }

  function open() {
    if (!panel.hidden) return;
    panel.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
    search.value = '';
    active = Math.max(0, halls.findIndex((h) => h.hall === current));
    renderList();
    list.children[active]?.scrollIntoView({ block: 'nearest' });
    search.focus();
    document.addEventListener('pointerdown', outside, true);
  }

  function close(refocus = true) {
    if (panel.hidden) return;
    panel.hidden = true;
    btn.setAttribute('aria-expanded', 'false');
    document.removeEventListener('pointerdown', outside, true);
    if (refocus) btn.focus();
  }

  function outside(ev) { if (!root.contains(ev.target)) close(false); }

  function choose(hall) {
    close();
    if (hall === current) return;
    current = hall;
    renderButton();
    onChange?.(hall);
  }

  btn.onclick = () => (panel.hidden ? open() : close());
  btn.onkeydown = (ev) => {
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') { ev.preventDefault(); open(); }
  };
  search.oninput = () => { active = 0; renderList(); };
  search.onkeydown = (ev) => {
    if (ev.key === 'ArrowDown') { ev.preventDefault(); moveTo(active + 1); }
    else if (ev.key === 'ArrowUp') { ev.preventDefault(); moveTo(active - 1); }
    else if (ev.key === 'Home' && !search.value) { ev.preventDefault(); moveTo(0); }
    else if (ev.key === 'End' && !search.value) { ev.preventDefault(); moveTo(shown.length - 1); }
    else if (ev.key === 'Enter') { ev.preventDefault(); if (shown[active]) choose(shown[active].hall); }
    else if (ev.key === 'Escape') { ev.preventDefault(); close(); }
    else if (ev.key === 'Tab') close(false);
  };
  list.onpointermove = (ev) => {
    const li = ev.target.closest('.picker-option');
    if (li) { const i = [...list.children].indexOf(li); if (i !== active) moveTo(i); }
  };
  list.onclick = (ev) => {
    const li = ev.target.closest('.picker-option');
    if (li) choose(li.dataset.hall);
  };

  renderButton();
  return {
    set(hall) { current = hall; renderButton(); if (!panel.hidden) renderList(); },
    open,
    close,
    focus() { btn.focus(); },
  };
}
