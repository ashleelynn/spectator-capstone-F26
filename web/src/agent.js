// Agent Shaft chat panel under the 3D view. Talks to /api/agent on the dev server,
// which holds the API key. Nothing secret lives in this file.

const $ = (id) => document.getElementById(id);
const OPEN_KEY = 'rx:agentOpen';

const titleCase = (s) => s.toLowerCase().replace(/\b[a-z]/g, (c) => c.toUpperCase());

function streetOf(room) {
  for (const e of room?.edges || []) for (const w of e.windows || []) if (w.faces_street) return titleCase(w.faces_street);
  return null;
}

function starters(room) {
  const street = streetOf(room);
  return [
    ['Size', ['Will a mini fridge fit next to my desk?', 'Can I hang a full-length mirror on the door?']],
    ['Sun', ['Will the sun hit my desk while I study?', 'Do I need blackout curtains?']],
    ['Reviews', [street ? `Can you hear ${street} traffic at night?` : 'Is it noisy at night?', 'How’s the Wi-Fi in this room?']],
  ];
}

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

export function initAgent({ getContext }) {
  const box = $('agent');
  const log = $('agentLog');
  const form = $('agentForm');
  const input = $('agentInput');
  const sendBtn = $('agentSend');
  const toggle = $('agentToggle');
  const status = $('agentStatus');
  const threads = new Map(); // "hall/room" -> [{role, content}]
  let roomId = null;         // room number, for the greeting
  let roomKey = null;
  const keyOf = (ctx) => `${ctx.hall}/${ctx.room}`;
  let busy = false;

  const thread = (id) => {
    if (!threads.has(id)) threads.set(id, []);
    return threads.get(id);
  };

  function setOpen(open) {
    box.classList.toggle('closed', !open);
    toggle.textContent = open ? 'Hide' : 'Show';
    toggle.setAttribute('aria-expanded', String(open));
    localStorage.setItem(OPEN_KEY, open ? '1' : '0');
  }
  setOpen(localStorage.getItem(OPEN_KEY) !== '0');
  toggle.onclick = () => setOpen(box.classList.contains('closed'));

  function render() {
    const ctx = getContext();
    log.replaceChildren();
    const hello = el('div', 'msg bot');
    hello.append(`Hi, I’m Agent Shaft. Ask me about Room ${roomId}: what fits, when the sun comes in, or what the page doesn’t show. There are no student reviews yet, so I’ll say when I don’t know.`);
    const dl = el('dl', 'starters');
    for (const [label, qs] of starters(ctx.roomData)) {
      dl.append(el('dt', null, label));
      const dd = el('dd');
      for (const q of qs) {
        const chip = el('button', 'chip', q);
        chip.type = 'button';
        chip.disabled = busy;
        chip.onclick = () => ask(q);
        dd.append(chip);
      }
      dl.append(dd);
    }
    hello.append(dl);
    log.append(hello);
    for (const m of thread(roomKey)) {
      log.append(el('div', `msg ${m.role === 'user' ? 'me' : m.role === 'error' ? 'err' : 'bot'}`, m.content));
    }
    if (busy) log.append(el('div', 'msg bot typing', 'Thinking'));
    input.disabled = busy;
    sendBtn.disabled = busy;
    log.scrollTop = thread(roomKey).length || busy ? log.scrollHeight : 0;
  }

  async function ask(question) {
    const q = question.trim();
    if (!q || busy) return;
    const ctx = getContext();
    const list = thread(keyOf(ctx));
    list.push({ role: 'user', content: q });
    busy = true;
    input.value = '';
    render();
    try {
      const res = await fetch('/api/agent', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          hall: ctx.hall,
          hallName: ctx.hallName,
          room: ctx.room,
          assume: ctx.assume,
          layout: ctx.layout,
          messages: list.filter((m) => m.role !== 'error'),
        }),
      });
      const json = await res.json().catch(() => ({ error: `The server answered ${res.status} without JSON. Restart the dev server so it loads vite.config.js.` }));
      if (!res.ok || json.error) list.push({ role: 'error', content: json.error || `Server error ${res.status}` });
      else list.push({ role: 'assistant', content: json.text });
    } catch {
      list.push({ role: 'error', content: 'Could not reach the dev server. Is `npm run dev` still running?' });
    }
    busy = false;
    render();
    if (keyOf(ctx) === roomKey) input.focus();
  }

  form.onsubmit = (e) => { e.preventDefault(); ask(input.value); };

  fetch('/api/agent/status')
    .then((r) => (r.ok ? r.json() : Promise.reject()))
    .then((s) => {
      status.hidden = s.configured;
      status.textContent = 'Not connected';
      status.title = 'Add OPENROUTER_API_KEY to web/.env.local, then reload this page.';
    })
    .catch(() => {
      status.hidden = false;
      status.textContent = 'No server';
      status.title = 'Agent Shaft needs the Vite dev server (npm run dev). A static build has no /api/agent.';
    });

  return {
    setRoom() { // the page moved to another room; getContext() says which
      const ctx = getContext();
      roomId = ctx.room;
      roomKey = keyOf(ctx);
      render();
    },
  };
}
