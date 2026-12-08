# Room Explorer

**See a Columbia residence hall room before you move in: its real shape, its size, and when the sun comes in.**

Room Explorer turns Columbia Housing's official floor plans into 3D rooms you can walk around in, with sunlight worked out from the real sun path and the heights of the buildings around each window.

> Student prototype. Not an official Columbia Housing tool.

![Room Explorer showing Broadway Hall room 1322 in 3D, with the furniture list on the left, room facts and a sun score on the right, and the Agent Shaft chat below](docs/images/hero.png)

## What you can do

- **Pick any room** in 16 halls: choose the hall from the searchable **Choose a dorm** list, then the floor and room. Walls, windows, the door and closets come from the official plan.
- **Watch the sun move.** Choose a date and time, or press play, to see where direct sun lands in the room.
- **See where each number comes from.** Every fact has a tag: **Plan** (printed on Columbia's plan), **Drawn** (measured from the drawing), **Estimate** (calculated from public data) or **Assumed** (yours to change).
- **Ask Agent Shaft** about anything the page doesn't show. The chat only uses this room's data and says "I don't know" for the rest.

## Three ways to look at a room

| 3D | Plan | Eye level |
| :---: | :---: | :---: |
| ![3D view of room 1322](docs/images/view-3d.png) | ![Top-down plan view of room 1322 with closets, door swing and wall lengths](docs/images/view-plan.png) | ![Eye-level view of room 1322 looking toward the window](docs/images/view-eye.png) |
| Orbit around the room. Each resident's bed, desk and chair are shown at typical sizes. | Top-down, like the official plan, with wall lengths. | Stand in the room. Click the floor to step there. |

The yellow quarter circles are door swings.

## Sunlight through the day

Room 1322 on floor 13 faces west-northwest over Broadway. On the June solstice:

| 1:00 PM | 5:00 PM | 7:30 PM |
| :---: | :---: | :---: |
| ![Room 1322 at 1 PM with no direct sun](docs/images/sun-1pm.png) | ![Room 1322 at 5 PM with sun across the bed](docs/images/sun-5pm.png) | ![Room 1322 at 7:30 PM with low evening sun](docs/images/sun-7pm.png) |
| Sun 73° up in the south, behind the building | Sun 37° up in the west, shining in | Sun 9° up in the WNW, still shining in |

The app estimates 6 h 15 min of direct sun that day. Every room also gets a score from 1 to 5, based on direct sun on the March equinox. The bands follow EN 17037, the European daylight standard.

## How the room data is made

The scripts in [`scripts/`](scripts) turn Columbia's floor plans into the `rooms.json` files the web app reads.

### 1. Read the floor plans

[`extract_rooms.py`](scripts/extract_rooms.py) finds walls, room outlines, room numbers and square footage in each plan (vector PDFs or images). It reads text with macOS Vision OCR. The plan's own square-footage labels set the scale. Windows are found where glazing lines break an outside wall.

<p align="center"><img src="data/geo/broadway/plans/floor_13.png" alt="Broadway Hall floor 13 as read from the plan: each room outline in its own colour, with windows marked in yellow" width="480"></p>

*Broadway Hall, floor 13. Each colour is one room. Yellow marks windows.*

### 2. Place each floor on the map

[`georeference_rooms.py`](scripts/georeference_rooms.py) fits each floor's outline onto the building's footprint from NYC Open Data. This gives true north and shows what every window looks out on.

<p align="center"><img src="data/geo/broadway/check_floor_13.png" alt="Broadway Hall floor 13 placed on the NYC building footprint, with arrows showing the direction each window faces and roof heights of neighbouring buildings" width="640"></p>

*Floor 13 placed on the NYC footprint. Arrows show which way each window faces. Red means a building rises more than 20° above the window. Grey numbers are roof elevations in feet.*

### 3. Work out the sunlight

[`sunlight.py`](scripts/sunlight.py) builds a horizon for every window from the heights of nearby buildings. It then checks the sun's position every 10 minutes through the year.

![Broadway Hall sun scores by room on floors 3, 8 and 13, and median hours of direct sun per floor grouped by the street each room faces](data/geo/broadway/sun_check.png)

*Sun score for every Broadway room on three floors. Rooms facing W 113 St get the most sun on every floor, and sun rises with height.*

### 4. Export for the web

[`export_room_models.py`](scripts/export_room_models.py) finds door openings, door swings and closets. It writes one `web/public/data/<hall>/rooms.json` per hall, and `web/public/data/halls.json`, the list of halls the app offers.

### The full pipeline

```mermaid
flowchart LR
    A[Columbia Housing<br>hall pages] -->|scrape_floorplans.py| B[Floor plan<br>images and PDFs]
    N[NYC Open Data<br>footprints, PLUTO, streets] -->|nyc_building_layer.py| G
    B -->|extract_rooms.py| C[Room outlines<br>and windows]
    C -->|georeference_rooms.py| G[Plans placed<br>on the map]
    G -->|sunlight.py| S[Sun hours<br>per window and room]
    S -->|export_room_models.py| W[rooms.json<br>for each hall]
    W --> R[Room Explorer]
```

## Halls covered

Room data has been built for 16 undergraduate halls, 3,797 rooms in all, and the web app shows every one of them: pick the hall from the **Choose a dorm** list. The data is in [`web/public/data/`](web/public/data).

Broadway's plans are vector PDFs. The other 15 halls have low-resolution line drawings, so their rooms are rougher:

- **Windows.** A window is read where the plan draws an opening in the outside wall, and is as wide as that opening. Where a plan shows no windows for a room (944 rooms, including all of Watt, 47 Claremont and Carman, whose plans draw the outside wall as one unbroken line), one window is assumed in the middle of the room's longest outside wall. The app draws it, tags it **Assumed**, and bases the sun estimate on it. 102 rooms have no window at all in the data. Fireplaces, radiators and other boxes drawn against a wall are not recorded.
- **Doors.** No entry door was found on the plan for about 1,100 rooms. The room details say so.
- **Outlines.** About 690 rooms are flagged because their traced area differs from the printed area by more than 10%, or because the outline ran into a neighbouring room. The app shows the flag above the room's facts.
- **Room types.** 80 numbered rooms have no type in the data. About 45 of them have none on the plan, or one that is not a kind of bedroom (storage, hotel rooms, a study room), or are greyed out. The reader could not make out the rest: labels printed sideways (McBain floor 1), type and area printed over each other, or the type printed beside the number (Wallach).

| Hall | Rooms | Hall | Rooms |
| --- | ---: | --- | ---: |
| Broadway Hall | 336 | McBain Hall | 224 |
| Carman Hall | 299 | River Hall | 127 |
| 47 Claremont | 96 | Ruggles Hall | 135 |
| East Campus | 659 | Schapiro Hall | 325 |
| Furnald Hall | 206 | Wallach Hall | 176 |
| Harmony Hall | 88 | Watt Hall | 122 |
| Hogan Hall | 116 | Wien Hall | 309 |
| John Jay Hall | 447 | Woodbridge Hall | 132 |

Per-hall settings, such as which way north points on each plan, are in [`scripts/halls.py`](scripts/halls.py).

## Run it

### Web app

Needs Node.js.

```bash
npm --prefix web install
```

```bash
npm --prefix web run dev
```

Then open http://localhost:5173. It starts on Broadway Hall room 1322. The address names the hall and the room, for example `#johnjay/503` or `#eastcampus/H206A`, so a link opens the same room again.

The prototype has three pages:

| Page | Address | What it is |
| :--- | :--- | :--- |
| Room | `/#broadway/1322` | The room explorer: the 3D viewer stays pinned while you scroll through Size, Sunlight, Reviews and Does this look right? |
| Hall | `/hall.html` | The 600 W 113th (Nuss) hall page from the Figma mockup. Nuss isn't modeled, so its 3D floor plan buttons open the room explorer. |
| Sunlight method | `/sunlight.html#broadway/1322` | How we estimate sunlight: what the score means and the four steps behind it. |

Star ratings, the shortlist and "Help us improve" reports are saved in your browser only. Nothing is sent to a server.

### Agent Shaft (optional)

The chat calls an open-weight model through [OpenRouter](https://openrouter.ai). Your key stays on the dev server and never reaches the browser.

1. Create a key at openrouter.ai and add some credit.
2. Copy `web/.env.example` to `web/.env.local`. This file is gitignored.
3. Paste your key after `OPENROUTER_API_KEY=` and reload the page.

The default model is `openai/gpt-oss-120b`. See [`web/README.md`](web/README.md) for other models and for deploying the chat.

### Rebuild the data

Needs Python 3 on macOS. The plan reader uses macOS Vision for OCR.

```bash
python3 -m venv .venv
```

```bash
.venv/bin/pip install requests Pillow numpy scipy pandas matplotlib shapely pyproj pvlib opencv-python pymupdf pyobjc-framework-Vision
```

Then run each step for a hall:

```bash
.venv/bin/python scripts/scrape_floorplans.py
```

```bash
.venv/bin/python scripts/nyc_building_layer.py --hall broadway --bin 1057018
```

```bash
.venv/bin/python -I scripts/extract_rooms.py --hall broadway
```

```bash
.venv/bin/python -I scripts/georeference_rooms.py --hall broadway
```

```bash
.venv/bin/python -I scripts/sunlight.py --hall broadway
```

```bash
.venv/bin/python -I scripts/export_room_models.py --hall broadway
```

Columbia's hall pages block scripts, so the plan links in [`data/floorplan_links.json`](data/floorplan_links.json) were collected in a normal browser. The downloaded plans go to `data/raw/`, which is gitignored because the files are Columbia's. [`data/floorplans_manifest.json`](data/floorplans_manifest.json) records where each file came from.

## Repository layout

```
data/
  floorplan_links.json        plan links from each hall page
  floorplans_manifest.json    source, date and checksum of every plan file
  geo/<hall>/                 per-hall pipeline output: footprints, placed floors,
                              room and window GeoJSON, sun results, check images
scripts/                      the data pipeline (Python)
web/
  index.html, hall.html,      the room, hall and sunlight method pages
  sunlight.html
  src/                        the three.js app: scene, layout checks, sun, chat,
                              dorm picker, survey, and each page's script and styles
  server/agent.js             the /api/agent route for Agent Shaft
  public/data/halls.json      the halls the app offers
  public/data/<hall>/         rooms.json for each hall
```

## Data sources

- **Floor plans:** [Columbia Housing](https://www.housing.columbia.edu) residence hall pages
- **Building footprints and roof heights:** [NYC Building Footprints](https://data.cityofnewyork.us/resource/5zhs-2jue.json)
- **Tax-lot facts such as floor counts:** [NYC PLUTO](https://data.cityofnewyork.us/resource/64uk-42ks.json)
- **Street names:** [NYC Street Centerlines](https://data.cityofnewyork.us/resource/inkn-q76z.json)
- **Sun position:** [pvlib](https://pvlib-python.readthedocs.io) for the data pipeline, NOAA equations in the browser

## Limits

- **Sun hours are clear-sky estimates.** Trees, weather, blinds and window reveals are not modelled.
- **Furniture sizes are typical, not Columbia's inventory.** Change them to match yours.
- **Ceiling, sill and window-top heights are assumptions.** You can change them under "Assumptions you can change".
- **Floor heights are estimated** from each building's roof height and number of storeys.
- **Agent Shaft can be wrong.** Check important details with Columbia Housing.
