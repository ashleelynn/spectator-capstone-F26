# Room Explorer prototype (three.js)

One Broadway Hall room at a time: walls, windows, door and closets from the official
floor plan, a bed and a desk with its chair per resident that you can move on a grid,
and sunlight from the real sun path.

## Run

```bash
npm --prefix web install
npm --prefix web run dev
```

Open http://localhost:5173/#1322 (any room number works after the `#`).

## Rebuild the room data

```bash
.venv/bin/python -I scripts/export_room_models.py --hall broadway
```

Writes `web/public/data/broadway/rooms.json` from `data/geo/broadway/` (plans,
sunlight results, map fit). Run `scripts/sunlight.py` first if those changed.

## Files

- `src/main.js` state, panels, sun bar
- `src/scene.js` three.js scene: walls, openings, furniture, sun light, views
- `src/layout.js` furniture sizes, fit rules, walkway check, auto-arrange
- `src/sun.js` sun position (NOAA equations) and the window sun test
- `src/geometry.js` 2D helpers

Furniture sizes are typical, not Columbia's inventory. Ceiling, sill and window-top
heights are assumptions you can change in the app.
