// Agent Shaft chat card under the room viewer. Talks to /api/agent on the dev server,
// which holds the API key. Nothing secret lives in this file.

const $ = (id) => document.getElementById(id);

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
  const log = $('agentLog');
  const form = $('agentForm');
  const input = $('agentInput');
  const sendBtn = $('agentSend');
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

  // Figma "Ask Agent Shaft" (77:281): a greeting, then suggested questions in rows by topic.
  function render() {
    const ctx = getContext();
    log.replaceChildren();
    log.append(el('div', 'msg bot hello', `Hi, I’m Agent Shaft. Ask me anything about Room ${roomId} that this page doesn’t cover. Here are some ideas:`));
    for (const [label, qs] of starters(ctx.roomData)) {
      const row = el('div', 'suggest');
      row.append(el('span', 'suggest-label', label));
      const chips = el('div', 'suggest-chips');
      for (const q of qs) {
        const chip = el('button', 'chip', q);
        chip.type = 'button';
        chip.disabled = busy;
        chip.onclick = () => ask(q);
        chips.append(chip);
      }
      row.append(chips);
      log.append(row);
    }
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
      $('agentSub').textContent = `Questions about Room ${roomId} that this page doesn’t answer`;
      render();
    },
    focus() { input.focus({ preventScroll: true }); },
  };
}
