# Room Explorer prototype (three.js)

One room at a time, from any of 16 Columbia residence halls: walls, windows, door and
closets from the official floor plan, a bed and a desk with its chair per resident that
you can move on a grid, and sunlight from the real sun path.

## Run

```bash
npm --prefix web install
npm --prefix web run dev
```

Open http://localhost:5173 and pick a hall, floor and room. The address keeps the hall and
room, for example `#johnjay/503`. A bare room number such as `#1322` opens that Broadway room.

## Agent Shaft (OpenRouter)

The chat under the 3D view sends questions to `/api/agent` on the Vite dev server, which
calls an open-weight model through [OpenRouter](https://openrouter.ai) with your key. The key
stays on your computer: the server reads it, and it never reaches the browser.

1. Create a key at openrouter.ai (Settings → Keys) and add a few dollars of credit.
2. Copy `web/.env.example` to `web/.env.local` (gitignored).
3. Paste your key after `OPENROUTER_API_KEY=`.
4. Reload the page. No restart needed: the server re-reads `.env.local` on every question.

The default model is `openai/gpt-oss-120b` (open weights, Apache 2.0). To try another, set
`OPENROUTER_MODEL` to any model id from openrouter.ai/models. An `OPENAI_API_KEY` also works
if you'd rather call OpenAI directly; OpenRouter is used when both are set.

The server sends the model this room's facts from `rooms.json` (sizes, walls, windows, sun
estimates, where each number comes from) plus the student's current furniture layout, and tells
it to say "I don't know" for anything else, such as Wi-Fi, noise or reviews. Code:
`server/agent.js`; it is mounted in `vite.config.js`.

`npm run build` makes a static site with no `/api/agent`. To deploy the chat, move
`server/agent.js` into a serverless function and set `OPENROUTER_API_KEY` in the host's settings.

## Rebuild the room data

```bash
.venv/bin/python -I scripts/export_room_models.py --hall broadway
```

Writes `web/public/data/broadway/rooms.json` from `data/geo/broadway/` (plans,
sunlight results, map fit). Run `scripts/sunlight.py` first if those changed. Each run also
rewrites `web/public/data/halls.json`, the list behind the Hall menu, from the halls exported so far.

## Files

- `src/main.js` state, panels, sun bar
- `src/scene.js` three.js scene: walls, openings, furniture, sun light, views
- `src/layout.js` furniture sizes, fit rules, walkway check, auto-arrange
- `src/sun.js` sun position (NOAA equations) and the window sun test
- `src/geometry.js` 2D helpers
- `src/labels.js` what the plans' room types and floor labels mean
- `src/agent.js` Agent Shaft chat panel
- `server/agent.js` `/api/agent` route that calls the model (server only)

Furniture sizes are typical, not Columbia's inventory. Ceiling, sill and window-top
heights are assumptions you can change in the app.
