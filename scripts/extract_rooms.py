#!/usr/bin/env python3
"""Extract room outlines, labels and windows from floor plans: vector (AutoCAD) PDFs
or images (PNG/JPG).

    .venv/bin/python -I scripts/extract_rooms.py --hall broadway
    .venv/bin/python -I scripts/extract_rooms.py --hall river --floors 03 04

The hall's plan files and settings come from scripts/halls.py; plan files can also be
listed after the options.

For each plan it writes data/geo/<hall>/plans/floor_NN.json and a debug image
floor_NN.png next to it. Plan coordinates (the *_pt fields) are x right, y down, in
plan units: PDF points for PDFs, image pixels for images (see "plan_units").

Method
1. Find walls and thin lines.
   PDF: rasterize the vector strokes (not the text). Dark strokes at least
   WALL_MIN_WIDTH wide are walls; thinner dark strokes are doors, closets and
   window glazing; gray strokes (fixtures, stairs) are ignored.
   Image: neutral (uncoloured) pixels up to IMG_LINE_MAX are line work; coloured
   fills are ignored. Line work at most IMG_WALL_MAX is wall (wall cores are
   near-black); lighter line work (glazing, door swings, closets) is thin.
   Text is found with macOS Vision OCR. Room numbers come from a pass over the whole
   page; each room's type and square footage are read from an enlarged crop just
   below its number, which is much more reliable for small gray text. Dark marks
   lying wholly inside a text box are removed so lettering does not split rooms.
2. The building outline is the outer contour of the network of dark strokes
   that encloses the room labels. Glazing lines keep it closed across windows.
3. Door openings are closed with a horizontal and a vertical morphological
   closing of the wall mask, DOOR_GAP_FT long. Closets and door swings use thin
   lines, so they stay inside the room they belong to.
4. Each room is the open area connected to its room-number label. The plan's
   square-footage labels give the scale (median over rooms), and each room's
   measured area is compared with its label.
5. A room edge is exterior if the outside of the building lies within
   EXT_WALL_FT of it. Along exterior edges, stretches where the wall outline is
   interrupted and thin glazing lines span the gap are recorded as windows.

Line-drawing images (style "lines" in halls.py: Columbia's 1042 x 1600 JPEG plans)
differ from hall to hall in line weight and colour, so darkness cannot tell a wall from
a door swing. For these plans:
1. Text is read by Vision OCR on enlarged, overlapping tiles (small labels are missed
   on the whole page). A room label must start with the floor number. Under the number
   the plans print the room's type and its area in small grey letters, two lines set so
   close that they touch; Vision then returns one garbled line ("15St" for SNGL over
   153 sf) or only one of the two. Where a type or an area is missing or was read with
   little confidence, the label is read again at several enlargements: first whole, with
   its number, and if that does not settle it, the lines under the number are cut apart
   at their emptiest row and read one at a time. The reading most of them agree on is
   taken (read_below). Labels printed sideways are not read.
2. Every pixel whose brightest channel is at most IMG_LINE_MAX is line work, so
   saturated suite-border bands are see-through and dark lines under them still count.
   Flat fills (highlighted rooms) are removed, keeping lines darker than the fill.
   Fainter marks up to IMG_FAINT_MAX (some halls draw glazing this light) only help
   close the building outline and act as glazing near the outside. If the outline is
   still open, the outside is whatever a disc of OUTLINE_GAP_PX can reach from the
   page edge. An open area that reaches the outside only through a gap up to NECK_PX
   wide (a corridor whose end window is not drawn) is indoors.
3. After a first scale estimate, door swings, fixtures and dashed lines are separated
   from walls by shape: line work that is not part of a straight horizontal or
   vertical run of SWING_SEED_FT, not a short straight stub and not a solid blob.
   Each door swing also closes its doorway: the side of its convex hull that is not
   drawn (the opening itself, or the chord of the arc) becomes a barrier.
   Rooms still joined to a neighbour or a corridor through an open doorway are cut free:
   the shared area is eroded by a door's width until the room under the label stands
   alone, then grown back. These rooms carry "cut": "at a doorway".
4. Windows: along each exterior edge two things are measured on the way out through
   the wall: the ink crossed, and the solid thickness, which is everything on the way
   that is not the room's own open space (line work and wall cavities, however wide
   the hall draws its hollow walls). Piers carry more ink and are thicker than glazing,
   so each measure splits the samples into two groups (Otsu). Where the light group
   comes out as most of the outside wall, plain wall has landed in it with the glazing
   and it is split once more (window_split). The measure whose groups separate better
   is used; stretches in its light or thin group are windows, so a window is as long
   as the opening drawn in the wall. A fireplace, a radiator or any other box drawn
   inside the room against the wall only adds ink and thickness and is never a window;
   the plans draw all of them as the same thin box, so they are not recorded as
   fixtures either. Plans where neither measure separates, or where the light group
   stays most of the wall, get no windows.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import cv2
import numpy as np
import pymupdf

RASTER = 4.0          # raster pixels per PDF point
WALL_MIN_WIDTH = 0.6  # PDF points; dark strokes at least this wide are walls
DARK_MAX = 0.15       # an RGB stroke/fill is "dark" if every channel is at most this
DOOR_GAP_FT = 4.0     # wall gaps up to this long are closed (doorways)
EXT_WALL_FT = 3.0     # max distance from a room edge to the building outside
EXT_WALL_LINES_FT = 4.5  # the same for line drawings: old masonry halls have piers 3-4 ft deep
GLAZING_BAND_FT = 2.0 # thin lines this close to the outside count as window glazing
SIMPLIFY_FT = 0.3     # polygon simplification tolerance
MIN_WINDOW_FT = 1.0   # shorter glazing runs are ignored
MIN_OPEN_FT = 1.0     # open strips narrower than this (wall cavities) are not room space
FURNITURE_LINE_FT = 0.35  # halls.py "furniture" floors: strokes thinner than this are beds and desks, not walls
                          # (Wallach floor 9: 0.25 leaves some beds standing, 0.45 breaks walls)
COURT_MIN_SF = 600    # unlabelled open areas at least this big ...
COURT_MIN_COMPACT = 0.2  # ... and this compact (4*pi*A/P^2; corridors are ~0.1) are courtyards
IMG_RASTER = 2.0      # raster pixels per image pixel
IMG_LINE_MAX = 215    # image: neutral pixels at most this dark (0-255) are line work
IMG_WALL_MAX = 35     # image: line work at most this dark is wall (Broadway floor 6: wall cores 0-30, glazing 41-110)
IMG_NEUTRAL_MAX = 30  # image: a pixel is neutral if its channels differ by at most this
IMAGE_EXTS = (".png", ".jpg", ".jpeg")
# style "lines" (low-resolution JPEG line drawings)
OCR_TILE, OCR_OVERLAP, OCR_ZOOM = 400, 140, 3  # OCR tile size and overlap (image px), enlargement
IMG_FAINT_MAX = 246   # brighter line work up to this is faint (window glazing, furniture): it only
                      # closes the building outline and blocks rooms near the outside
OUTLINE_GAP_PX = 50   # fallback outline: a disc of this radius (raster px) cannot enter the building
NECK_PX = 40          # line drawings: an opening in the outline at most this wide (raster px, about 4 ft) ...
POCKET_MIN_PX = 10000  # ... with at least this much open area behind it (about 100 sf) is a gap in the
                       # drawn wall, not a way outside; the area behind it is indoors
BAND_SPREAD = 60      # a pixel is coloured if its channels differ by at least this
BAND_CLEAR_PX = 3     # coloured border pixels this far from any dark line hide the wall (halls.py "opaque_bands")
FILL_PX = 13          # line-work blobs at least this wide (image px) are flat fills, not walls
FILL_MIN_V = 90       # ... unless they are this dark (solid black walls)
FILL_LINE_DELTA = 40  # inside a fill, pixels this much darker than the fill are lines
SWING_SEED_FT = 2.2   # straight horizontal/vertical runs at least this long are walls
DASH_MAX_FT = 1.5     # isolated marks smaller than this are dashes or specks, not walls
STUB_WIDTH_FT = 0.35  # leftover pieces no wider than this are straight wall stubs
SOLID_MIN = 0.45      # leftover pieces filling this share of their bounding box are solid (piers)
INK_SPLIT_MAX = 0.5   # windows need the light/thin group's mean at most this share of the other's
SEAL_MIN_FT, SEAL_MAX_FT = 1.2, 5.0  # door openings closed from a drawn swing are this wide
DOOR_CUT_FT = (2.0, 3.0, 4.0, 5.0)   # openings up to these widths are tried, narrowest first, to cut a room free
CUT_AREA = (0.6, 1.5)                # a room cut free must measure within this range of its labelled area
CUT_MAX_SF = 450                     # ... or, without a labelled area, at most this
HALL_SPLIT_MAX = 0.7                 # window split limit when the hall names its measure (halls.py "windows")
MAX_WINDOW_FT = 16.0  # longer light stretches are a wall drawn thin, not a window
LIGHT_SHARE_MAX = 0.6     # a light/thin group larger than this share of the outside wall is split again ...
RESPLIT_MIN_SHARE = 0.1   # ... if both parts hold at least this share of the outside wall
LIGHT_SHARE_MIN = 0.1     # a light/thin group smaller than this is odd spots rather than the windows
OWN_SHARE = 0.1       # an open area holding at least this share of a room is part of it; less is a wall cavity

REREAD_CONF = 0.5         # a type or area Vision read with less confidence than this is read again ...
REREAD_ZOOMS = (4, 3, 6, 5, 8)  # ... from crops of the label, enlarged this much
REREAD_TYPE_MIN = 0.6     # summed confidence a type needs from those readings to be taken
REREAD_AREA_MIN = 0.9     # ... and an area, which must also outweigh every other area read REREAD_AREA_LEAD times
REREAD_AREA_LEAD = 2.0
REREAD_ENOUGH = 2.0       # no more crops are read once the type and the area both have this much
REREAD_INK = 40           # under a number, a pixel this far (0-255) from the background colour is lettering
REREAD_VERSION = 5        # raise to throw away cached re-readings (data/cache/ocr) when read_below() changes

ROOM_NO = re.compile(r"^\d{3,4}[A-Z]?$")
AREA = re.compile(r"^(\d{2,4})(sf)?$", re.I)
TYPES = {"SNGL", "DBL", "TRPL", "QUAD", "SGL", "SINGLE", "DOUBLE", "TRIPLE", "SUITE"}
NOT_SPACE_WORDS = TYPES | {"SF"}
LINE_TYPES = TYPES | {"SNG", "WTD", "BR", "STUDIO", "STUDIO DBL", "STUDIO SNGL", "1BR", "1BR DBL", "2BR", "2BR DBL"}
COMMON_TYPES = {"LVNG", "LIVING"}  # numbered living rooms (East Campus): kept as spaces, not rooms
TYPE_FIXES = {"SNGI": "SNGL", "5NGL": "SNGL", "NGL": "SNGL", "NGI": "SNGL", "SNGT": "SNGL", "SNCL": "SNGL",
              "SNGL.": "SNGL", "SNG1": "SNGL", "DB": "DBL", "DBI": "DBL", "D8L": "DBL", "OBL": "DBL", "DBL.": "DBL",
              "DRI": "DBL", "QBL": "DBL"}
LINE_SF = re.compile(r"^(\d{2,4})\s*[sS5][fFtT1lI|]{1,2}[.|]?$")
OTHER_NUMBER = re.compile(r"^[A-Z]?\d{2,4}[A-Z]?(/[A-Z])?$")  # a room number of any hall, as one OCR line
SLASHED_SF = re.compile(r"^[\d/]{2,4}\s*[sS5][fFtT1lI|]{1,2}[.|]?$")  # a thin 7 read as a slash: "1// sf"
TEXT_JUNK = " |.,:;'\"-_*?\u2022"
DIGIT_LETTERS = str.maketrans("10l", "IOI")
CYRILLIC = str.maketrans("\u0410\u0412\u0421\u0415\u041d\u041a\u041c\u041e\u0420\u0422\u0425\u0417",
                         "ABCEHKMOPTX3")  # Vision sometimes answers in Cyrillic look-alikes

REPO = Path(__file__).resolve().parent.parent
OCR_CACHE = REPO / "data" / "cache" / "ocr"  # text read from each plan image, reused while the image is unchanged
sys.path.insert(0, str(Path(__file__).resolve().parent))
from halls import HALLS, plan_sheets  # noqa: E402


# ---------------------------------------------------------------- rasterizing
def bezier(p0, c1, c2, p3, n=16):
    t = np.linspace(0, 1, n)[:, None]
    P = [np.array([p.x, p.y]) for p in (p0, c1, c2, p3)]
    return ((1 - t) ** 3) * P[0] + 3 * ((1 - t) ** 2) * t * P[1] + 3 * (1 - t) * t * t * P[2] + (t ** 3) * P[3]


def item_points(item) -> list[np.ndarray]:
    """Each drawing item as one or more point runs (PDF points)."""
    k = item[0]
    if k == "l":
        return [np.array([[item[1].x, item[1].y], [item[2].x, item[2].y]])]
    if k == "c":
        return [bezier(*item[1:5])]
    if k == "re":
        r = item[1]
        return [np.array([[r.x0, r.y0], [r.x1, r.y0], [r.x1, r.y1], [r.x0, r.y1], [r.x0, r.y0]])]
    if k == "qu":
        q = item[1]
        return [np.array([[p.x, p.y] for p in (q.ul, q.ur, q.lr, q.ll, q.ul)])]
    return []


def is_dark(rgb) -> bool:
    return rgb is not None and len(rgb) == 3 and max(rgb) <= DARK_MAX


def rasterize(page) -> tuple[np.ndarray, np.ndarray]:
    """Return (thick, thin) uint8 masks of dark walls and dark thin lines."""
    W, H = int(page.rect.width * RASTER) + 1, int(page.rect.height * RASTER) + 1
    thick = np.zeros((H, W), np.uint8)
    thin = np.zeros((H, W), np.uint8)
    for d in page.get_drawings():
        runs = [r for it in d["items"] for r in item_points(it)]
        if not runs:
            continue
        if "f" in d["type"] and is_dark(d.get("fill")):
            if all(it[0] in ("l", "c") for it in d["items"]):
                polys = [np.concatenate(runs)]  # one closed path made of segments
            else:
                polys = runs
            cv2.fillPoly(thick, [np.round(p * RASTER).astype(np.int32) for p in polys], 1)
        if "s" in d["type"] and is_dark(d.get("color")):
            w = d.get("width") or 0
            target = thick if w >= WALL_MIN_WIDTH else thin
            px = max(1, int(round(w * RASTER)))
            for r in runs:
                cv2.polylines(target, [np.round(r * RASTER).astype(np.int32)], False, 1, px)
    return thick, thin


# ---------------------------------------------------------------- labels
def read_labels(page) -> tuple[list[dict], list[dict]]:
    words = page.get_text("words")  # x0, y0, x1, y1, text, block, line, word
    nxt = {(w[5], w[6], w[7]): w[4] for w in words}
    numbers, types, areas, names = [], [], [], []
    for w in words:
        x0, y0, x1, y1, text, b, ln, wn = w
        c = ((x0 + x1) / 2, (y0 + y1) / 2)
        item = {"text": text, "center": c, "bbox": (x0, y0, x1, y1)}
        followed_by_sf = nxt.get((b, ln, wn + 1), "").lower() == "sf"
        m = AREA.match(text)
        if m and (followed_by_sf or m.group(2)):
            areas.append({**item, "sf": int(m.group(1))})
        elif ROOM_NO.match(text):
            numbers.append(item)
        elif text.upper() in TYPES:
            types.append(item)
        elif text.isalpha() and text.isupper() and len(text) >= 3 and text not in NOT_SPACE_WORDS:
            names.append(item)
    rooms = []
    for n in numbers:
        h = n["bbox"][3] - n["bbox"][1]
        def below(cands):
            best = None
            for c in cands:
                dx, dy = c["center"][0] - n["center"][0], c["center"][1] - n["center"][1]
                if 0 < dy <= 4.5 * h and abs(dx) <= 3 * h:
                    if best is None or dy < best[0]:
                        best = (dy, c)
            return best[1] if best else None
        t, a = below(types), below(areas)
        rooms.append({"room": n["text"], "type": t["text"] if t else None,
                      "label_sf": a["sf"] if a else None, "center": n["center"]})
    spaces = [{"name": n["text"], "center": n["center"]} for n in names]
    return rooms, spaces


def load_pdf(path: Path) -> dict:
    page = pymupdf.open(path)[0]
    rooms, spaces = read_labels(page)
    thick, thin = rasterize(page)
    return {"rooms": rooms, "spaces": spaces, "thick": thick, "thin": thin, "raster": RASTER,
            "size": [page.rect.width, page.rect.height], "units": "PDF points"}


# ---------------------------------------------------------------- image plans
def vision_ocr(gray: np.ndarray) -> list[tuple[str, float, tuple]]:
    """Text lines found by macOS Vision: (text, confidence, (x0, y0, x1, y1) in pixels)."""
    import Vision  # pyobjc-framework-Vision; macOS only
    from Foundation import NSData
    ok, buf = cv2.imencode(".png", gray)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setUsesLanguageCorrection_(False)
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(
        NSData.dataWithBytes_length_(buf.tobytes(), len(buf)), None)
    handler.performRequests_error_([req], None)
    H, W = gray.shape
    out = []
    for o in req.results() or []:
        c, b = o.topCandidates_(1)[0], o.boundingBox()  # box: normalized, origin bottom-left
        out.append((str(c.string()).strip(), float(c.confidence()),
                    (b.origin.x * W, (1 - b.origin.y - b.size.height) * H,
                     (b.origin.x + b.size.width) * W, (1 - b.origin.y) * H)))
    return out


def read_image_labels(gray) -> tuple[list[dict], list[dict], list[tuple]]:
    """Rooms, named spaces and every text box (image pixels)."""
    lines = vision_ocr(gray)
    boxes = [box for _, conf, box in lines if conf >= 0.5]
    rooms, spaces, label_areas = [], [], []
    for text, conf, (x0, y0, x1, y1) in lines:
        center = ((x0 + x1) / 2, (y0 + y1) / 2)
        if ROOM_NO.match(text):
            h, zoom, pad = y1 - y0, 4, 40
            cx0, cy0 = max(0, int(x0 - h)), int(y1)
            crop = gray[cy0:int(y1 + 2.2 * h), cx0:int(x1 + h)]
            label_areas.append((cx0, cy0, int(x1 + h), int(y1 + 2.2 * h)))
            crop = cv2.copyMakeBorder(cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC),
                                      pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)
            found = vision_ocr(crop)
            boxes += [((a0 - pad) / zoom + cx0, (b0 - pad) / zoom + cy0, (a1 - pad) / zoom + cx0,
                       (b1 - pad) / zoom + cy0) for _, _, (a0, b0, a1, b1) in found]
            below = " ".join(t for t, _, _ in found)
            sf = re.search(r"\b(\d{2,4})\s*sf\b", below, re.I)
            typ = next((w.upper() for w in below.split() if w.upper() in TYPES), None)
            rooms.append({"room": text, "type": typ, "label_sf": int(sf.group(1)) if sf else None,
                          "center": center})
    for text, conf, (x0, y0, x1, y1) in lines:  # named spaces, skipping type/area lines read badly
        center = ((x0 + x1) / 2, (y0 + y1) / 2)
        in_label = any(a0 <= center[0] <= a1 and b0 <= center[1] <= b1 for a0, b0, a1, b1 in label_areas)
        if (not in_label and conf >= 0.5 and text.isalpha() and text.isupper() and len(text) >= 3
                and text not in NOT_SPACE_WORDS):
            spaces.append({"name": text, "center": center})
    return rooms, spaces, boxes


def drop_text(mask, boxes, pad=2) -> np.ndarray:
    """Remove dark marks that lie wholly inside a text box."""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    keep = np.ones(n, bool)
    x, y, w, h = stats[:, 0], stats[:, 1], stats[:, 2], stats[:, 3]
    for x0, y0, x1, y1 in boxes:
        keep &= ~((x >= x0 - pad) & (y >= y0 - pad) & (x + w <= x1 + pad) & (y + h <= y1 + pad))
    return (keep[lab] & (mask > 0)).astype(np.uint8)


def load_image(path: Path) -> dict:
    bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if bgr is None:
        raise RuntimeError(f"cannot read image {path}")
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    rooms, spaces, boxes = read_image_labels(gray)
    neutral = (bgr.max(axis=2).astype(int) - bgr.min(axis=2)) <= IMG_NEUTRAL_MAX
    marks = drop_text((neutral & (gray <= IMG_LINE_MAX)).astype(np.uint8), boxes)
    up = lambda m: cv2.resize(m, None, fx=IMG_RASTER, fy=IMG_RASTER, interpolation=cv2.INTER_NEAREST)
    wall = marks & (gray <= IMG_WALL_MAX).astype(np.uint8)
    thick = up(wall)
    thin = up(marks & (1 - wall))
    return {"rooms": rooms, "spaces": spaces, "thick": thick, "thin": thin, "raster": IMG_RASTER,
            "size": [bgr.shape[1], bgr.shape[0]], "units": "image pixels"}


# ---------------------------------------------------------------- line-drawing image plans
def ocr_tiles(gray: np.ndarray) -> list[tuple[str, float, tuple]]:
    """Vision OCR on enlarged overlapping tiles: (text, confidence, box in image pixels)."""
    H, W = gray.shape
    step, found = OCR_TILE - OCR_OVERLAP, []
    starts = lambda size, off: sorted({max(0, v) for v in range(-off, max(1, size - OCR_OVERLAP), step)})
    tiles = [(x0, y0) for off in (0, step // 2) for y0 in starts(H, off) for x0 in starts(W, off)]
    for x0, y0 in tiles:  # two tilings, half a step apart: what Vision reads depends on the crop
        if True:
            crop = gray[y0:y0 + OCR_TILE, x0:x0 + OCR_TILE]
            if (crop < 200).sum() < 30:
                continue
            big = cv2.resize(crop, None, fx=OCR_ZOOM, fy=OCR_ZOOM, interpolation=cv2.INTER_CUBIC)
            for text, conf, (a0, b0, a1, b1) in vision_ocr(big):
                box = (a0 / OCR_ZOOM + x0, b0 / OCR_ZOOM + y0, a1 / OCR_ZOOM + x0, b1 / OCR_ZOOM + y0)
                cut = ((box[0] - x0 < 3 and x0 > 0) or (box[1] - y0 < 3 and y0 > 0)
                       or (x0 + crop.shape[1] - box[2] < 3 and x0 + OCR_TILE < W)
                       or (y0 + crop.shape[0] - box[3] < 3 and y0 + OCR_TILE < H))
                if not cut:  # text touching a tile edge is probably cut off; a neighbouring tile has it whole
                    found.append((text, conf, box))
    found.sort(key=lambda r: (-r[1], -(r[2][2] - r[2][0]) * (r[2][3] - r[2][1])))
    keep = []
    for text, conf, b in found:  # the same label from two tiles: keep the more confident reading
        area = (b[2] - b[0]) * (b[3] - b[1])
        for _, _, k in keep:
            ix, iy = min(b[2], k[2]) - max(b[0], k[0]), min(b[3], k[3]) - max(b[1], k[1])
            if ix > 0 and iy > 0 and ix * iy > 0.3 * min(area, (k[2] - k[0]) * (k[3] - k[1])):
                break
        else:
            keep.append((text, conf, b))
    return keep


def cached_ocr(path: Path, gray: np.ndarray) -> list[tuple[str, float, tuple]]:
    """ocr_tiles(), remembered per plan image: reading a page takes a few seconds."""
    stat = path.stat()
    key = [stat.st_size, int(stat.st_mtime), OCR_TILE, OCR_OVERLAP, OCR_ZOOM]
    cache = OCR_CACHE / path.parent.name / (path.stem + ".json")
    if cache.exists():
        saved = json.loads(cache.read_text())
        if saved["key"] == key:
            return [(t, c, tuple(b)) for t, c, b in saved["lines"]]
    lines = ocr_tiles(gray)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"key": key, "lines": [[t, c, [round(float(v), 2) for v in b]] for t, c, b in lines]}))
    return lines


def label_vote(text: str) -> tuple[str, object] | None:
    """("type", "DBL") or ("area", 183) if the text is a room type or an area, else None."""
    t = text.translate(CYRILLIC).strip(TEXT_JUNK)
    t = TYPE_FIXES.get(t.upper(), t)
    if SLASHED_SF.match(t):
        t = t.replace("/", "7")
    m = LINE_SF.match(t)
    if m:
        return "area", int(m.group(1))
    if t.upper() in LINE_TYPES or t.upper() in COMMON_TYPES:
        return "type", t.upper()
    return None


def read_below(bgr: np.ndarray, box, number: str | None = None, also=None) -> dict | None:
    """Read the type and area printed with a room number once more.

    The two lines often touch ("DBL" right on top of "183 sf", each about 12 px tall). Vision
    then reads them as one garbled line or drops one, and which it does changes with the crop.
    Every reading here that is a known room type or an area is a vote, weighted by Vision's
    confidence, and the readings are made two ways:

    1. The whole label, number included, at several enlargements. A type line that sits close
       under its number is read well in this company and badly alone. Of the lines read, the
       type and the area nearest the number count, and nothing below another room's number.
       `also` is the box of a line already paired with the number (its area, which Wallach
       prints to the right of the number, with the type above it): the crop takes it in.
    2. If that does not settle both, the block of text under the number is found from its
       rows of ink and read whole and as two halves, cut at the emptiest row near its middle.
       Ink is whatever differs in colour from the crop's background, redrawn black on white,
       so grey text on an orange fill and white text on a blue one read like text on paper.

    Returns {"types": {text: weight}, "areas": {sf: weight}, "box": the block under the number
    (image px) or None}, or None if nothing was read and nothing is printed under the number.
    """
    x0, y0, x1, y1 = box
    h, w = y1 - y0, x1 - x0
    H, W = bgr.shape[:2]
    cx0, cx1 = max(0, int(x0 - 0.45 * w)), min(W, int(x1 + 0.45 * w) + 1)
    cy0, cy1 = max(0, int(y1) - 1), min(H, int(y1 + 2.4 * h))
    if cx1 - cx0 < 8 or cy1 - cy0 < 8:
        return None
    votes = {"type": {}, "area": {}}
    best = lambda kind: max(votes[kind].values(), default=0.0)
    settled = lambda: all(best(k) >= REREAD_ENOUGH and len(votes[k]) == 1 for k in votes)

    def ocr(img, zoom):
        big = cv2.copyMakeBorder(cv2.resize(img, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC),
                                 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=255)
        return vision_ocr(big)

    if number:
        ax0, ay0, ax1, ay1 = cx0, max(0, int(y0) - 4), cx1, cy1
        if also is not None:
            ah = also[3] - also[1]
            ax0, ay0 = max(0, min(ax0, int(also[0]) - 4)), max(0, min(ay0, int(also[1] - 1.4 * ah)))
            ax1, ay1 = min(W, max(ax1, int(also[2]) + 6)), min(H, max(ay1, int(also[3] + 1.4 * ah)))
        label = cv2.cvtColor(bgr[ay0:ay1, ax0:ax1], cv2.COLOR_BGR2GRAY)
        mid = lambda ln: np.array([(ln[2][0] + ln[2][2]) / 2, (ln[2][1] + ln[2][3]) / 2])
        for zoom in REREAD_ZOOMS:
            lines = ocr(label, zoom)
            own = next((ln for ln in lines if ln[0].replace(" ", "").upper() == number.upper()), None)
            if own is None:
                continue
            others = [ln for ln in lines if ln is not own and ln[2][1] > own[2][3] - 2 * zoom
                      and OTHER_NUMBER.match(ln[0].replace(" ", "")) and not label_vote(ln[0])]
            end_y = min((ln[2][1] for ln in others), default=float("inf"))  # the next room's label starts here
            near = {}
            for ln in lines:
                vote = label_vote(ln[0]) if ln is not own and mid(ln)[1] < end_y else None
                if vote:
                    d = float(np.hypot(*(mid(ln) - mid(own))))
                    if vote[0] not in near or d < near[vote[0]][0]:
                        near[vote[0]] = (d, vote[1], ln[1])
            for kind, (_, value, conf) in near.items():
                votes[kind][value] = votes[kind].get(value, 0.0) + conf
            if settled():
                break

    crop = bgr[cy0:cy1, cx0:cx1].astype(int)
    paper = np.median(crop.reshape(-1, 3), axis=0)
    dist = np.abs(crop - paper).max(axis=2)  # how far each pixel is from the background colour
    ink = dist > REREAD_INK
    through = ink.mean(axis=0) > 0.9  # a wall line running down through the crop
    ink[:, through] = False
    dist[:, through] = 0
    full = float(np.percentile(dist[ink], 75)) if ink.any() else 1.0
    drawn = (255 - np.clip(dist * 255.0 / max(full, 1.0), 0, 255)).astype(np.uint8)
    plain = cv2.cvtColor(bgr[cy0:cy1, cx0:cx1], cv2.COLOR_BGR2GRAY)  # Vision reads some labels only as they are
    rows = ink.sum(axis=1)
    rows[rows > 0.9 * ink.shape[1]] = 0  # a wall line running across
    text = np.nonzero(rows)[0]

    def block(top):
        end = top
        while end + 1 < len(rows) and end - top < 1.7 * h and (rows[end + 1] or (end + 2 < len(rows) and rows[end + 2])):
            end += 1
        while not rows[end]:
            end -= 1
        return top, end

    def next_block(after, reach):
        later = np.nonzero(rows[after:after + int(reach) + 1])[0]
        return block(after + int(later[0])) if later.size else None

    got = block(int(text[0])) if text.size and text[0] <= 0.5 * h else None
    if got and got[1] - got[0] + 1 < 0.3 * h:  # the foot of the number itself, where its box was drawn short
        got = next_block(got[1] + 1, 0.5 * h)
        if got and got[1] - got[0] + 1 < 0.3 * h:
            got = None
    if got is None:  # nothing is printed right under the number
        return {"types": votes["type"], "areas": {str(k): v for k, v in votes["area"].items()}, "box": None} \
            if votes["type"] or votes["area"] else None
    top, end = got
    spans = [(max(0, top - 2), end + 3)]  # row ranges to read
    if end - top + 1 >= 0.85 * h:  # two lines that touch: cut between them, a row either way as well
        lo, hi = top + (end - top + 1) // 3, top + 2 * (end - top + 1) // 3
        mid_row = lo + int(np.argmin(rows[lo:hi + 1]))
        spans = [sp for m in (mid_row, mid_row - 1, mid_row + 1) for sp in ((max(0, top - 2), m + 1), (m, end + 3))] + spans
    else:  # one line; the second may follow after a gap
        second = next_block(end + 1, 0.4 * h)
        if second and second[1] - second[0] + 1 >= 0.3 * h:
            spans += [(max(0, second[0] - 2), second[1] + 3)]
            end = second[1]
    for zoom in () if settled() else REREAD_ZOOMS:
        for strip in [img[a:b] for img in (drawn, plain) for a, b in spans]:
            if min(strip.shape) < 4:
                continue
            for read, conf, _ in ocr(strip, zoom):
                vote = label_vote(read)
                if vote:
                    votes[vote[0]][vote[1]] = votes[vote[0]].get(vote[1], 0.0) + conf
        if best("type") >= REREAD_ENOUGH and best("area") >= REREAD_ENOUGH:
            break
    return {"types": {k: round(v, 2) for k, v in votes["type"].items()},
            "areas": {str(k): round(v, 2) for k, v in votes["area"].items()},
            "box": [cx0, cy0 + max(0, top - 2), cx1, cy0 + end + 3]}


def settle_below(read: dict | None) -> tuple[str | None, int | None]:
    """The type and area that the readings of read_below() agree on, or None for either."""
    if not read:
        return None, None
    typ = max(read["types"], key=read["types"].get, default=None)
    if typ and read["types"][typ] < REREAD_TYPE_MIN:
        typ = None
    ranked = sorted(read["areas"].items(), key=lambda kv: -kv[1])
    sf = None
    if ranked and ranked[0][1] >= REREAD_AREA_MIN and (len(ranked) == 1 or ranked[0][1] >= REREAD_AREA_LEAD * ranked[1][1]):
        sf = int(ranked[0][0])
    return typ, sf


def lettering_box(bgr: np.ndarray, block, number) -> tuple:
    """The part of a read_below() block that holds the letters.

    The block is as wide as the strip that was read, and a wall beside the label can lie in it;
    as a text box it would have that piece of wall erased with the lettering (Carman 403B lost
    its outside wall, and with it the room). The letters are the columns of ink reached from
    under the number without crossing a gap wider than the space between two words.
    """
    bx0, by0, bx1, by1 = (int(v) for v in block)
    crop = bgr[by0:by1, bx0:bx1].astype(int)
    if crop.size == 0:
        return tuple(block)
    ink = np.abs(crop - np.median(crop.reshape(-1, 3), axis=0)).max(axis=2) > REREAD_INK
    cols = ink.any(axis=0) & (ink.mean(axis=0) <= 0.9)  # not a wall line running down through the block
    gap = max(3, int(round(0.35 * (number[3] - number[1]))))
    lo = int(np.clip(number[0] - bx0, 0, len(cols) - 1))
    hi = int(np.clip(number[2] - bx0, lo, len(cols) - 1))
    while (left := np.nonzero(cols[max(0, lo - gap):lo])[0]).size:
        lo = max(0, lo - gap) + int(left[0])
    while (right := np.nonzero(cols[hi + 1:hi + 1 + gap])[0]).size:
        hi += 1 + int(right[-1])
    return (bx0 + lo, by0, bx0 + hi + 1, by1)


def below_reader(path: Path, bgr: np.ndarray):
    """(read, save): read(box) is read_below() remembered per plan image in the OCR cache file,
    with its box narrowed to the letters; save() writes what was newly read."""
    cache = OCR_CACHE / path.parent.name / (path.stem + ".json")
    saved = json.loads(cache.read_text()) if cache.exists() else {}
    known = saved.get("below", {}) if saved.get("below_version") == REREAD_VERSION else {}
    fresh = []

    def read(box, number=None, also=None):
        key = ",".join(str(int(round(v))) for v in box)
        if key not in known:
            known[key] = read_below(bgr, box, number, also)
            fresh.append(key)
        got = known[key]
        return got and {**got, "box": got["box"] and lettering_box(bgr, got["box"], box)}

    def save():
        if fresh and cache.exists():
            cache.write_text(json.dumps({**json.loads(cache.read_text()), "below": known, "below_version": REREAD_VERSION}))

    return read, save


def parse_line_labels(lines, cfg: dict, floor: str, starts: str | None = None,
                      reread=None) -> tuple[list[dict], list[dict], list[tuple], list[tuple]]:
    """Rooms, named spaces, the boxes of the OCR lines and the boxes of the lettering read again.

    starts: how room labels on this drawing start, where that is not the floor number.
    reread: function(number box, number, box of a line paired with it) -> read_below() result,
    used where a room's type or area is missing or was read with little confidence.
    """
    pattern = cfg.get("room_no_on", {}).get(floor) or cfg.get("room_no", r"[0-9]{3,4}[A-Z]?")
    room_re = re.compile(rf"^(?:{pattern})$")
    glued = re.compile(rf"^(?P<no>{pattern})\s*(?P<sf>[1-9][0-9]{{1,2}})\s*[sS5][fFtT1lI|]")
    typed = re.compile(rf"^(?P<no>{pattern})\s+(?P<type>[A-Za-z0-9]{{2,6}})$")
    prefix = str(int(floor)) if floor.isdigit() else floor
    any_prefix = floor in cfg.get("room_no_on", {})  # this floor's labels do not start with its number

    def on_floor(t: str) -> bool:
        if starts is not None:
            return t.startswith(starts)
        if any_prefix:
            return True
        return t.startswith(prefix) if floor.isdigit() else prefix in t[:len(prefix) + 1]

    items, boxes = [], []
    for text, conf, (x0, y0, x1, y1) in lines:
        t = text.translate(CYRILLIC).strip(TEXT_JUNK)
        t = TYPE_FIXES.get(t.upper(), t)
        joined = t.replace(" ", "")
        if not room_re.match(joined):  # a letter read as a digit: "51" for apartment 5I
            as_letters = joined[:1] + joined[1:].translate(DIGIT_LETTERS)
            if room_re.match(as_letters):
                joined = as_letters
            elif len(joined) >= 4 and room_re.match(joined[:-1]) and cfg.get("room_no"):
                joined = joined[:-1]  # a door swing or symbol beside the number read as one more character
        it = {"text": t, "cx": (x0 + x1) / 2, "cy": (y0 + y1) / 2, "w": x1 - x0, "h": y1 - y0, "kind": None,
              "conf": conf, "box": (x0, y0, x1, y1)}
        m = glued.match(t)
        if m and on_floor(m.group("no")):  # "529200 sf": the number and its area on one line
            xm = x0 + (x1 - x0) * len(m.group("no")) / len(t)
            items.append({**it, "text": m.group("no"), "kind": "room", "cx": (x0 + xm) / 2, "w": xm - x0, "joined": True})
            items.append({**it, "kind": "sf", "sf": int(m.group("sf")), "cx": (xm + x1) / 2, "w": x1 - xm})
            boxes.append((x0, y0, x1, y1))
            continue
        m = typed.match(t)
        kind = TYPE_FIXES.get(m.group("type").upper(), m.group("type").upper()) if m else None
        if m and on_floor(m.group("no")) and (kind in LINE_TYPES or kind in COMMON_TYPES):
            xm = x0 + (x1 - x0) * len(m.group("no")) / len(t)  # "930 DBL": the number and its type on one line
            items.append({**it, "text": m.group("no").replace(" ", ""), "kind": "room", "cx": (x0 + xm) / 2, "w": xm - x0,
                          "joined": True})
            items.append({**it, "text": kind, "kind": "type", "cx": (xm + x1) / 2, "w": x1 - xm})
            boxes.append((x0, y0, x1, y1))
            continue
        m = LINE_SF.match(t)
        if m:
            it.update(kind="sf", sf=int(m.group(1)))
        elif t.upper() in LINE_TYPES or t.upper() in COMMON_TYPES:
            it.update(kind="type", text=t.upper())
        elif room_re.match(joined) and on_floor(joined):
            it.update(kind="room", text=joined)
        elif re.match(r"^[A-Z][A-Z +&/]{2,}$", t) and t not in NOT_SPACE_WORDS:
            it.update(kind="name")
        if it["kind"] or (conf >= 0.5 and len(t) >= 2):
            boxes.append((x0, y0, x1, y1))
        if it["kind"]:
            items.append(it)

    def pair(anchors, cands):
        """Nearest candidate just below or just right of each anchor, one each."""
        pairs = []
        for i, a in enumerate(anchors):
            for j, c in enumerate(cands):
                dx, dy, h = c["cx"] - a["cx"], c["cy"] - a["cy"], a["h"]
                below = 0 < dy <= 4.5 * h and abs(dx) <= max(3 * h, 0.75 * a["w"])
                right = abs(dy) <= 0.9 * h and 0 < dx - a["w"] / 2 <= 5 * h
                if below or right:
                    pairs.append((float(np.hypot(dx, dy)), i, j))
        got, used = {}, set()
        for _, i, j in sorted(pairs):
            if i not in got and j not in used:
                got[i] = cands[j]
                used.add(j)
        return got

    numbers = [it for it in items if it["kind"] == "room"]
    types = [it for it in items if it["kind"] == "type"]
    areas = [it for it in items if it["kind"] == "sf"]
    t_of, a_of = pair(numbers, types), pair(numbers, areas)
    weak = lambda it: it is None or it["conf"] < REREAD_CONF
    set_aside, reread_boxes = set(), []
    for i, n in enumerate(numbers if reread else []):
        if n.get("joined") or not (weak(t_of.get(i)) or weak(a_of.get(i))):
            continue  # the number shares its line with the type or area, or both were read well
        paired = a_of.get(i) or t_of.get(i)
        read = reread(n["box"], n["text"], paired and paired["box"])
        typ, sf = settle_below(read)
        under = {"cx": n["cx"], "cy": n["cy"] + n["h"], "w": n["w"], "h": n["h"], "conf": 1.0,
                 "box": tuple(read["box"]) if read and read["box"] else n["box"]}
        used = False
        if typ and weak(t_of.get(i)):
            set_aside.add(id(t_of.get(i)))
            t_of[i], used = {**under, "text": typ, "kind": "type"}, True
        if sf and weak(a_of.get(i)):
            set_aside.add(id(a_of.get(i)))
            a_of[i], used = {**under, "text": f"{sf} sf", "kind": "sf", "sf": sf}, True
        if used and read["box"]:  # only then is the block known to be lettering (Schapiro 407A/B: walls under the number)
            reread_boxes.append(tuple(read["box"]))
    in_reread = lambda it: any(b[0] <= it["cx"] <= b[2] and b[1] <= it["cy"] <= b[3] for b in reread_boxes)
    rooms, spaces = [], []
    for i, n in enumerate(numbers):
        typ, sf = t_of.get(i), a_of.get(i)
        parts = [it for it in (n, typ, sf) if it]  # a number drawn across a wall line still has the
        center = (float(np.mean([it["cx"] for it in parts])),  # rest of its label inside the room
                  float(np.mean([it["cy"] for it in parts])))
        if typ and typ["text"] in COMMON_TYPES:
            spaces.append({"name": f"{n['text']} {typ['text']}", "center": center})
        else:
            box = np.array([it["box"] for it in parts])
            rooms.append({"room": n["text"], "type": typ["text"] if typ else None,
                          "label_sf": sf["sf"] if sf else None, "center": center,
                          "block": (*box[:, :2].min(axis=0), *box[:, 2:].max(axis=0))})  # the whole label
    taken_t = {id(v) for v in t_of.values()} | set_aside
    taken_a = {id(v) for v in a_of.values()} | set_aside
    loose = [t for t in types if id(t) not in taken_t and t["text"] in cfg.get("unnumbered", [])]
    a_loose = pair(loose, [a for a in areas if id(a) not in taken_a])
    for i, t in enumerate(loose):  # a bedroom labelled only "BR 123 sf": name it after the nearest label
        if i in a_loose and numbers:
            near = min(numbers, key=lambda n: np.hypot(n["cx"] - t["cx"], n["cy"] - t["cy"]))
            rooms.append({"room": f"{near['text']}-{t['text']}", "type": t["text"], "label_sf": a_loose[i]["sf"],
                          "center": (t["cx"], t["cy"])})
    seen = {}
    for r in rooms:
        seen.setdefault(r["room"], []).append(r)
    for name, same in seen.items():  # one label used for two rooms of an apartment
        if len(same) > 1:
            for k, r in enumerate(same):
                r["room"] = f"{name}-{r['type'] or k + 1}"
    again = {}
    for r in rooms:
        again[r["room"]] = again.get(r["room"], 0) + 1
        if again[r["room"]] > 1:
            r["room"] = f"{r['room']}{again[r['room']]}"
    spaces += [{"name": it["text"], "center": (it["cx"], it["cy"])} for it in items
               if it["kind"] == "name" and not in_reread(it)]  # not a garbled reading of a label's own lines
    return rooms, spaces, boxes, reread_boxes


def drop_text_mostly(mask, boxes, pad=3, share=0.7, tallest=None) -> np.ndarray:
    """Remove marks that lie mostly inside text boxes (glyphs often poke out of a tight box).

    tallest: marks taller than this (px) stay; they are not letters.
    """
    inside = np.zeros_like(mask)
    for x0, y0, x1, y1 in boxes:
        cv2.rectangle(inside, (int(x0) - pad, int(y0) - pad), (int(x1) + pad, int(y1) + pad), 1, cv2.FILLED)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    total = np.bincount(lab.ravel(), minlength=n)
    within = np.bincount(lab.ravel(), weights=inside.ravel(), minlength=n)
    keep = within < share * np.maximum(total, 1)
    if tallest is not None:
        keep |= stats[:, cv2.CC_STAT_HEIGHT] > tallest
    keep[0] = False
    return keep[lab].astype(np.uint8)


def drop_text_on_lines(mask, boxes, pad=2) -> np.ndarray:
    """Remove lettering that touches a wall line: in each text box only straight runs
    that span most of the box (a wall passing through) are kept."""
    out = mask.copy()
    H, W = mask.shape
    for x0, y0, x1, y1 in boxes:
        x0, y0, x1, y1 = int(x0) - pad, int(y0) - pad, int(x1) + pad + 1, int(y1) + pad + 1
        w, h = x1 - x0, y1 - y0
        X0, Y0, X1, Y1 = max(0, x0 - w), max(0, y0 - h), min(W, x1 + w), min(H, y1 + h)
        crop = mask[Y0:Y1, X0:X1]
        across = cv2.morphologyEx(crop, cv2.MORPH_OPEN, np.ones((1, max(8, int(0.8 * w))), np.uint8))
        down = cv2.morphologyEx(crop, cv2.MORPH_OPEN, np.ones((max(8, int(0.8 * h)), 1), np.uint8))
        keep = (across | down)[max(0, y0) - Y0:y1 - Y0, max(0, x0) - X0:x1 - X0]
        out[max(0, y0):y1, max(0, x0):x1] &= keep
    return out


def load_line_image(path: Path, cfg: dict, floor: str, sheet: dict | None = None) -> dict:
    """sheet: {"crop": (x0, x1), "prefix": ...} for a page that holds more than one drawing:
    only the part of the page between the two shares of its width is read."""
    sheet = sheet or {}
    bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if bgr is None:
        raise RuntimeError(f"cannot read image {path}")
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    lines = cached_ocr(path, gray)
    reread, save_reread = below_reader(path, bgr.copy())
    if sheet.get("crop"):
        x0, x1 = (int(round(v * bgr.shape[1])) for v in sheet["crop"])
        bgr[:, :x0] = 255
        bgr[:, x1:] = 255
        lines = [ln for ln in lines if x0 <= (ln[2][0] + ln[2][2]) / 2 < x1]
    value = bgr.max(axis=2)  # brightest channel: bright colours read as paper, dark lines stay dark
    rooms, spaces, boxes, reread_boxes = parse_line_labels(lines, cfg, floor, sheet.get("prefix"), reread)
    save_reread()
    marks = (value <= IMG_LINE_MAX).astype(np.uint8)
    if cfg.get("opaque_bands"):  # coloured suite borders painted over the wall lines stand in for them
        spread = bgr.max(axis=2).astype(int) - bgr.min(axis=2)
        band = ((spread >= BAND_SPREAD) & (marks == 0)).astype(np.uint8)
        far = cv2.distanceTransform(1 - marks, cv2.DIST_L2, 3) > BAND_CLEAR_PX
        marks |= band & far.astype(np.uint8)
    k = np.ones((FILL_PX, FILL_PX), np.uint8)
    blob = cv2.dilate(cv2.morphologyEx(marks, cv2.MORPH_OPEN, k), k) & marks
    n, lab, stats, _ = cv2.connectedComponentsWithStats(blob, connectivity=8)
    fills = np.zeros_like(marks)
    for i in range(1, n):
        x, y, w, h = stats[i, :4]
        region = lab[y:y + h, x:x + w] == i
        v = value[y:y + h, x:x + w]
        level = float(np.median(v[region]))
        if level >= FILL_MIN_V:
            marks[y:y + h, x:x + w][region & (v > level - cfg.get("fill_line_delta", FILL_LINE_DELTA))] = 0
            fills[y:y + h, x:x + w][region] = 1
    # where a fill is painted over the walls around it (greyed-out rooms), its edge stands in for them
    fill_edge = fills & (1 - cv2.erode(fills, np.ones((3, 3), np.uint8)))
    # A box of lettering read again is found from its ink, not by Vision, and can take in a piece
    # of wall under or beside the label (East Campus H1005D, on a blue fill): there only whole
    # marks are removed, never what is inside the box of a longer line.
    # (Schapiro 407A/B: a wall corner under the number; the small letters are half a number tall.)
    small = 0.8 * float(np.median([r["block"][3] - r["block"][1] for r in rooms if "block" in r] or [0])) / 2
    marks = drop_text_mostly(drop_text_mostly(marks, boxes), reread_boxes, tallest=small or None)
    marks = drop_text_on_lines(marks, boxes)
    faint = ((value > IMG_LINE_MAX) & (value <= IMG_FAINT_MAX)).astype(np.uint8)
    for x0, y0, x1, y1 in boxes:  # the soft edges of lettering
        faint[max(0, int(y0) - 3):int(y1) + 4, max(0, int(x0) - 3):int(x1) + 4] = 0
    up = lambda m: cv2.resize(m, None, fx=IMG_RASTER, fy=IMG_RASTER, interpolation=cv2.INTER_NEAREST)
    thick = up(marks)
    return {"rooms": rooms, "spaces": spaces, "thick": thick, "thin": up(faint), "raster": IMG_RASTER,
            "size": [bgr.shape[1], bgr.shape[0]], "units": "image pixels", "style": "lines", "value": up(value),
            "page": up(gray), "fill_edge": up(fill_edge)}


def split_swings(marks: np.ndarray, ppf: float) -> tuple[np.ndarray, np.ndarray]:
    """Split line work into (walls, the rest): door swings, fixtures, dashes and specks."""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(marks, connectivity=8)
    small = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) < DASH_MAX_FT * ppf
    small[0] = False
    dashes = small[lab].astype(np.uint8)
    body = marks & (1 - dashes)
    L = max(9, int(round(SWING_SEED_FT * ppf)))
    seeds = (cv2.morphologyEx(body, cv2.MORPH_OPEN, np.ones((1, L), np.uint8))
             | cv2.morphologyEx(body, cv2.MORPH_OPEN, np.ones((L, 1), np.uint8)))
    rest = body & (1 - seeds)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(rest, connectivity=8)
    drop = np.zeros(n, bool)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if max(w, h) < 0.6 * ppf:
            continue  # corner pieces and short jambs
        pts = cv2.findNonZero((lab[y:y + h, x:x + w] == i).astype(np.uint8))
        (_, _), (rw, rh), _ = cv2.minAreaRect(pts)
        short, long_ = min(rw, rh) + 1, max(rw, rh) + 1
        if short <= max(6.0, STUB_WIDTH_FT * ppf) or area / (short * long_) >= SOLID_MIN:
            continue  # a straight stub (any angle) or a solid pier
        drop[i] = True
    swings = drop[lab].astype(np.uint8)
    return body & (1 - swings), swings | dashes


def door_seals(swings: np.ndarray, ppf: float) -> np.ndarray:
    """Lines that close the doorway of each drawn door swing.

    The convex hull of a swing (leaf and arc) has one long side with nothing drawn on it:
    the door opening. Where the leaf was kept as a wall, the hull of the arc alone has its
    chord there instead, which also shuts the doorway.
    """
    seals = np.zeros_like(swings)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(swings, connectivity=8)
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        if not SEAL_MIN_FT * ppf <= max(w, h) <= 6.0 * ppf:
            continue
        comp = (lab[y:y + h, x:x + w] == i).astype(np.uint8)
        hull = cv2.convexHull(cv2.findNonZero(comp))[:, 0, :].astype(float)
        near = cv2.dilate(comp, np.ones((5, 5), np.uint8))
        for a, b in zip(hull, np.roll(hull, -1, axis=0)):
            length = float(np.hypot(*(b - a)))
            if not SEAL_MIN_FT * ppf <= length <= SEAL_MAX_FT * ppf:
                continue
            pts = np.round(a + (b - a) * np.linspace(0.1, 0.9, max(4, int(length / 2)))[:, None]).astype(int)
            if near[pts[:, 1], pts[:, 0]].mean() < 0.5:
                cv2.line(seals, (int(a[0]) + x, int(a[1]) + y), (int(b[0]) + x, int(b[1]) + y), 1, 3)
    return seals


# ---------------------------------------------------------------- geometry helpers
def building_mask(thick, thin, label_px, blocks=False, fill_edge=None, lettering=()) -> np.ndarray:
    """Filled outer contour of the dark-stroke network that encloses the labels.

    blocks: if no single network encloses the labels (a plan drawn as separate blocks),
    take the smallest networks that together do.
    lettering: boxes (x0, y0, x1, y1 in raster px) of the room labels, which are indoors.
    fill_edge: edges of flat fills, tried as extra line work if nothing else gives an outline:
    greyed-out rooms hide the outer wall they touch (East Campus high-rise floor 6).
    """
    tries = [(thin, blocks)]
    if fill_edge is not None and fill_edge.any():
        tries.append((thin | fill_edge, blocks))
    for lines, as_blocks in tries:
        try:
            best = outline_of(thick, lines, label_px, as_blocks, lettering)
        except RuntimeError:
            continue
        return seal_necks(best) if blocks else best
    raise RuntimeError("could not find the building outline")


def seal_necks(filled: np.ndarray) -> np.ndarray:
    """Add open areas that reach the outside only through a narrow gap in the outer wall.

    A corridor whose end window is not drawn is otherwise traced as outdoors, and every room
    along it then seems to have an outside wall (East Campus high-rise floor 10).
    """
    outside = 1 - filled
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (NECK_PX + 1, NECK_PX + 1))
    wide = cv2.morphologyEx(outside, cv2.MORPH_OPEN, k)  # the outside without anything narrower than a neck
    n, lab = cv2.connectedComponents(wide, connectivity=8)
    edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    true_out = np.isin(lab, edge[edge > 0]).astype(np.uint8)
    cut_off = outside & (1 - cv2.dilate(true_out, k))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(cut_off, connectivity=8)
    width = 2 * cv2.distanceTransform(cut_off, cv2.DIST_L2, 5)
    # A room or corridor is wider than the gap that leads to it; the strip between two site
    # lines drawn next to the building is not (Carman floor 6).
    big = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= POCKET_MIN_PX and width[lab == i].max() > NECK_PX]
    if not big:
        return filled
    pockets = np.isin(lab, big).astype(np.uint8)
    out = filled | pockets
    closed = cv2.morphologyEx(out, cv2.MORPH_CLOSE, k)  # the neck itself and the bite the dilation took
    return out | (closed & cv2.dilate(pockets, k))


def outline_of(thick, thin, label_px, blocks, lettering=()) -> np.ndarray:
    dark = cv2.dilate(thick | thin, np.ones((3, 3), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    best, best_area, parts = None, None, []
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] < 2000:
            continue
        comp = (lab == i).astype(np.uint8)
        cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        filled = np.zeros_like(comp)
        cv2.drawContours(filled, cnts, -1, 1, cv2.FILLED)
        inside = {k for k, (x, y) in enumerate(label_px) if filled[y, x]}
        area = int(filled.sum())
        if len(inside) >= 0.8 * len(label_px):
            if best_area is None or area < best_area:  # the frame also encloses them; take the smallest
                best, best_area = filled, area
        elif inside:
            parts.append((area, inside, filled))
    if best is None and blocks:
        covered, union = set(), np.zeros_like(dark)
        for area, inside, filled in sorted(parts, key=lambda p: p[0]):
            if inside - covered:
                covered |= inside
                union |= filled
        if len(covered) >= 0.8 * len(label_px):
            best = union
    if best is None and blocks:
        # Open outline (windows drawn without glazing): the outside is what a disc too big for
        # a window can reach from the page edge. Notches narrower than the disc count as inside.
        # A room's label stops the disc like a wall, so a room whose outside wall is hidden (under
        # a suite band: Ruggles 116) is entered only as far as its label and keeps the label indoors.
        shut = dark.copy()
        for x0, y0, x1, y1 in lettering:
            shut[max(0, int(y0)):int(y1) + 1, max(0, int(x0)):int(x1) + 1] = 1
        reach = (cv2.distanceTransform(1 - shut, cv2.DIST_L2, 5) >= OUTLINE_GAP_PX).astype(np.uint8)
        n, lab = cv2.connectedComponents(reach, connectivity=8)
        edge = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
        core = np.isin(lab, edge[edge > 0]).astype(np.uint8)
        inside = (cv2.distanceTransform(1 - core, cv2.DIST_L2, 5) > OUTLINE_GAP_PX).astype(np.uint8)
        n, lab = cv2.connectedComponents(inside, connectivity=8)
        ids = {int(lab[y, x]) for x, y in label_px} - {0}
        if sum(1 for x, y in label_px if lab[y, x]) >= 0.8 * len(label_px):
            best = np.isin(lab, list(ids)).astype(np.uint8)
    if best is None:
        raise RuntimeError("could not find the building outline")
    return best


def close_gaps(mask, length_px) -> np.ndarray:
    L = max(3, int(round(length_px)))
    h = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (L, 1)))
    v = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, L)))
    return h | v


def seed_component(lab, free, x, y, r=12) -> int:
    """Component id at (x, y), or at the nearest free pixel within r pixels."""
    H, W = lab.shape
    if 0 <= y < H and 0 <= x < W and free[y, x]:
        return int(lab[y, x])
    ys, xs = np.nonzero(free[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1])
    if len(xs) == 0:
        return 0
    k = np.argmin((xs - r) ** 2 + (ys - r) ** 2)
    return int(lab[max(0, y - r) + ys[k], max(0, x - r) + xs[k]])


def rooms_from(free, seeds_px):
    n, lab, stats, _ = cv2.connectedComponentsWithStats(free, connectivity=4)
    comp_ids = [seed_component(lab, free, x, y) for x, y in seeds_px]
    return lab, stats, comp_ids


def cut_at_doorways(lab, stats, ids, seeds_px, rooms, ppf):
    """Cut rooms out of open areas they share with another room or leak into.

    Returns (stats, ids, cut): lab is relabelled in place, each room cut free gets a new
    component id and its index goes in cut.
    """
    count = {}
    for c in ids[:len(rooms)]:
        count[c] = count.get(c, 0) + 1
    todo = {}
    for i, (r, c) in enumerate(zip(rooms, ids)):
        leaked = r["label_sf"] and stats[c, cv2.CC_STAT_AREA] / ppf ** 2 > 2.0 * r["label_sf"]
        if c and (count[c] > 1 or leaked):
            todo.setdefault(c, []).append(i)
    ids, rows, cut = list(ids), [], set()
    for c, members in todo.items():
        x, y, w, h = stats[c, :4]
        comp = (lab[y:y + h, x:x + w] == c).astype(np.uint8)
        comp = cv2.copyMakeBorder(comp, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
        local = {i: (seeds_px[i][0] - x + 1, seeds_px[i][1] - y + 1) for i in members}
        for width in DOOR_CUT_FT:
            k = max(3, int(round(width * ppf))) | 1
            kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
            core = cv2.erode(comp, kernel)
            _, clab = cv2.connectedComponents(core, connectivity=4)
            at = {i: seed_component(clab, core, *local[i], r=int(2 * ppf)) for i in members}
            for i in [i for i in members if i not in cut]:
                if not at[i] or sum(1 for j in members if at[j] == at[i]) > 1:
                    continue
                region = cv2.dilate((clab == at[i]).astype(np.uint8), kernel) & comp
                area, want = int(region.sum()) / ppf ** 2, rooms[i]["label_sf"]
                if (want and not CUT_AREA[0] * want <= area <= CUT_AREA[1] * want) or (not want and area > CUT_MAX_SF):
                    continue
                new = len(stats) + len(rows)
                ys, xs = np.nonzero(region)
                lab[y - 1 + ys, x - 1 + xs] = new
                comp[region > 0] = 0
                rows.append([x - 1 + xs.min(), y - 1 + ys.min(), np.ptp(xs) + 1, np.ptp(ys) + 1, len(xs)])
                ids[i] = new
                cut.add(i)
    if rows:
        stats = np.vstack([stats, np.array(rows, dtype=stats.dtype)])
    return stats, ids, cut


def scale_from(stats, ids, rooms) -> tuple[float, int]:
    """Raster px per foot: median over rooms that have their own area and a label."""
    count = {}
    for c in ids:
        count[c] = count.get(c, 0) + 1
    ratios = [stats[c, cv2.CC_STAT_AREA] / r["label_sf"]
              for r, c in zip(rooms, ids) if c and count[c] == 1 and r["label_sf"]]
    if not ratios:
        raise RuntimeError("no separable labelled rooms to set the scale")
    return float(np.sqrt(np.median(ratios))), len(ratios)


def find_courtyards(lab, stats, labelled, ppf) -> list[int]:
    """Unlabelled open areas that are large and compact: outdoor courts, not corridors."""
    courts = []
    for c in range(1, stats.shape[0]):
        if c in labelled or stats[c, cv2.CC_STAT_AREA] / ppf ** 2 < COURT_MIN_SF:
            continue
        x, y, w, h = stats[c, :4]
        cnts, _ = cv2.findContours((lab[y:y + h, x:x + w] == c).astype(np.uint8),
                                   cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        perim = sum(cv2.arcLength(k, True) for k in cnts)
        if perim and 4 * np.pi * stats[c, cv2.CC_STAT_AREA] / perim ** 2 >= COURT_MIN_COMPACT:
            courts.append(c)
    return courts


def contour_polygon(mask, eps_px) -> np.ndarray | None:
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    return cv2.approxPolyDP(c, eps_px, True)[:, 0, :].astype(float)


# ---------------------------------------------------------------- windows
def edge_survey(poly, room_mask, interior, thick, thin, ppf, value=None, open_lab=None, own=()):
    """Classify each edge of a room polygon as exterior or not, and find windows.

    value, open_lab, own: brightness image of a line drawing, its open areas (labelled,
    0 = line work) and the labels of the open area this room is part of. If given, windows
    are left for find_line_windows() and each edge records, at every sample, the ink
    crossed and the wall thickness passed on the way out. Wall is everything that is not
    the room's own open space: line work, and any cavity closed off from the room, however
    wide (a wall drawn hollow as two lines, a pier drawn as a box, a flue).
    """
    H, W = interior.shape
    ext_px, step = (EXT_WALL_FT if value is None else EXT_WALL_LINES_FT) * ppf, max(1.0, 0.25 * ppf)
    edges = []
    for i in range(len(poly)):
        a, b = poly[i], poly[(i + 1) % len(poly)]
        v = b - a
        length = float(np.hypot(*v))
        if length < 1.0 * ppf:
            edges.append({"a": a, "b": b, "length_px": length, "exterior": False, "windows": []})
            continue
        u = v / length
        nrm = np.array([u[1], -u[0]])
        mid = (a + b) / 2
        probe = np.round(mid + nrm * 0.5 * ppf).astype(int)
        if 0 <= probe[1] < H and 0 <= probe[0] < W and room_mask[probe[1], probe[0]]:
            nrm = -nrm  # point the normal away from the room
        ts = np.arange(0.3 * ppf, length - 0.3 * ppf, step)
        ext_hits, win, inks, solids = [], [], [], []
        for t in ts:
            p = a + u * t
            reached, saw_thick, saw_thin, ink, deep = False, False, False, 0.0, 0
            for d in np.arange(1, ext_px, 1.0):
                x, y = np.round(p + nrm * d).astype(int)
                if not (0 <= x < W and 0 <= y < H) or not interior[y, x]:
                    reached = True
                    break
                saw_thick |= bool(thick[y, x])
                saw_thin |= bool(thin[y, x])
                if value is not None:
                    ink += 255.0 - value[y, x]
                    deep += int(open_lab[y, x] not in own)
            ext_hits.append(reached)
            win.append(reached and saw_thin and not saw_thick)
            inks.append(ink / 255.0 / ppf)  # feet of solid black
            solids.append(deep / ppf)       # feet of wall
        exterior = bool(ts.size and np.mean(ext_hits) >= 0.5)
        runs = []
        if value is not None:
            edges.append({"a": a, "b": b, "length_px": length, "exterior": exterior, "normal": nrm, "windows": [],
                          "ts": ts, "reached": np.array(ext_hits, bool), "ink": np.array(inks),
                          "solid": np.array(solids)})
            continue
        if exterior:
            start = None
            for t, w in zip(list(ts) + [None], win + [False]):
                if w and start is None:
                    start = t
                if not w and start is not None:
                    end = prev
                    if runs and start - runs[-1][1] <= 0.5 * ppf:
                        runs[-1][1] = end
                    else:
                        runs.append([start, end])
                    start = None
                prev = t
            runs = [r for r in runs if r[1] - r[0] + step >= MIN_WINDOW_FT * ppf]
        edges.append({"a": a, "b": b, "length_px": length, "exterior": exterior,
                      "normal": nrm, "windows": runs})
    return edges


def own_open_areas(open_lab, room) -> set[int]:
    """Labels of the open areas a room is made of: the largest under it, and any other that
    holds at least OWN_SHARE of it (a room drawn with a line across it). Smaller ones are the
    space behind a door swing, a closet, or a wall cavity the room's area strays into."""
    ids, counts = np.unique(open_lab[room], return_counts=True)
    counts = counts[ids > 0]
    ids = ids[ids > 0]
    if not ids.size:
        return set()
    return {int(i) for i, n in zip(ids, counts) if n == counts.max() or n >= OWN_SHARE * counts.sum()}


def window_runs(ts, win, ppf, step) -> list[list[float]]:
    runs, start, prev = [], None, None
    for t, w in zip(list(ts) + [None], list(win) + [False]):
        if w and start is None:
            start = t
        if not w and start is not None:
            if runs and start - runs[-1][1] <= 0.5 * ppf:
                runs[-1][1] = prev
            else:
                runs.append([start, prev])
            start = None
        prev = t
    return [r for r in runs if r[1] - r[0] + step >= MIN_WINDOW_FT * ppf]


def split_two(vals: np.ndarray) -> dict:
    """Otsu split of wall measurements into a light/thin group and the rest."""
    top = float(np.percentile(vals, 95)) or 1.0
    clipped = np.minimum(vals, top)
    t, _ = cv2.threshold((255 * clipped / top).astype(np.uint8).reshape(-1, 1), 0, 255,
                         cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    thr = t * top / 255
    low, high = clipped[clipped <= thr], clipped[clipped > thr]
    ok = min(low.size, high.size) >= 0.03 * vals.size
    ratio = float(low.mean() / high.mean()) if ok and high.mean() > 0 else 1.0
    return {"threshold_ft": round(float(thr), 3), "low_ft": round(float(low.mean()), 3) if low.size else None,
            "high_ft": round(float(high.mean()), 3) if high.size else None,
            "low_share": round(float(low.size / vals.size), 3), "ratio": round(ratio, 3)}


def window_split(vals: np.ndarray) -> dict:
    """split_two(), with the light/thin group split once more where it is too large.

    Otsu's split follows the heaviest readings. Where window jambs, corners and chimney
    breasts make up one group, plain wall and glazing land together in the other, and whole
    walls read as windows (Ruggles: glazing 0.1 ft of ink, wall 0.35, jambs over 1). A light
    group above LIGHT_SHARE_MAX of the outside wall is therefore split again, and if it falls
    into two clear groups itself, the lighter one is the windows.
    """
    info = split_two(vals)
    if info["ratio"] >= 1 or info["low_share"] <= LIGHT_SHARE_MAX:
        return info
    light = vals[vals <= info["threshold_ft"]]
    again = split_two(light)
    shares = again["low_share"] * info["low_share"], (1 - again["low_share"]) * info["low_share"]
    if again["ratio"] > INK_SPLIT_MAX or min(shares) < RESPLIT_MIN_SHARE:
        return info
    return {**again, "low_share": round(shares[0], 3), "split_again_below_ft": info["threshold_ft"]}


def find_line_windows(edges: list[dict], ppf: float, prefer: str | None = None) -> dict:
    """Mark windows on the exterior edges of a line drawing from the wall's ink and thickness.

    prefer: the hall's "windows" setting: "ink" or "solid" to use that measure only (with a
    looser limit, since someone has checked it against the drawings), "none" for no windows.
    """
    ext = [e for e in edges if e["exterior"] and e["ts"].size]
    n = int(sum(e["reached"].sum() for e in ext))
    info = {"method": None, "samples": n, "windows_found": False}
    if n < 40 or prefer == "none":  # "none": this hall's plans do not draw windows in a way either measure reads
        return info
    for key in ("ink", "solid"):
        info[key] = window_split(np.concatenate([e[key][e["reached"]] for e in ext]))
    # Windows are part of a hall's outside wall, not most of it and not a sliver. A light group
    # still above LIGHT_SHARE_MAX has plain wall in it (John Jay's attic floor, all thin lines):
    # that measure is not used. One below LIGHT_SHARE_MIN is odd spots: the other measure goes first.
    fits = lambda k, limit: info[k]["ratio"] <= limit and info[k]["low_share"] <= LIGHT_SHARE_MAX
    if prefer in ("ink", "solid"):
        usable = [prefer] if fits(prefer, HALL_SPLIT_MAX) else []
    else:
        usable = [k for k in ("ink", "solid") if fits(k, INK_SPLIT_MAX)]
    if not usable:
        return info
    key = min(usable, key=lambda k: (info[k]["low_share"] < LIGHT_SHARE_MIN, info[k]["ratio"]))
    info.update(method=key, windows_found=True)
    step = max(1.0, 0.25 * ppf)
    for e in ext:
        runs = window_runs(e["ts"], e["reached"] & (e[key] <= info[key]["threshold_ft"]), ppf, step)
        e["windows"] = [r for r in runs if r[1] - r[0] <= MAX_WINDOW_FT * ppf]
    return info


# ---------------------------------------------------------------- main per plan
def extract(src: Path, out_dir: Path, floor: str, cfg: dict | None = None, level: float | None = None,
            sheet: dict | None = None) -> dict:
    cfg = cfg or {}
    if src.suffix.lower() == ".pdf":
        plan = load_pdf(src)
    elif cfg.get("style") == "lines":
        plan = load_line_image(src, cfg, floor, sheet)
    else:
        plan = load_image(src)
    lines = plan.get("style") == "lines"
    rooms, spaces, thick, thin, R = plan["rooms"], plan["spaces"], plan["thick"], plan["thin"], plan["raster"]
    if not rooms:
        raise RuntimeError("no room labels found")
    H, W = thick.shape
    to_px = lambda c: (min(W - 1, max(0, int(round(c[0] * R)))), min(H - 1, max(0, int(round(c[1] * R)))))
    label_px = [to_px(r["center"]) for r in rooms]
    lettering = [[v * R for v in r["block"]] for r in rooms if "block" in r]
    interior = building_mask(thick, thin, label_px, blocks=lines, fill_edge=plan.get("fill_edge"), lettering=lettering)
    rooms = [r for r, p in zip(rooms, label_px) if interior[p[1], p[0]]]
    spaces = [s for s in spaces if interior[to_px(s["center"])[1], to_px(s["center"])[0]]]
    label_px = [to_px(r["center"]) for r in rooms]

    space_px = [to_px(s["center"]) for s in spaces]

    # Pass 1: rough scale from rooms bounded by every dark line (slightly undersized),
    # and enclosed courtyards, which are outside even though the outline surrounds them.
    free0 = (interior & ~cv2.dilate(thick | thin, np.ones((3, 3), np.uint8))).astype(np.uint8)
    lab0, stats0, ids0 = rooms_from(free0, label_px + space_px)
    ppf, _ = scale_from(stats0, ids0[:len(rooms)], rooms)  # raster px per foot
    courts = find_courtyards(lab0, stats0, set(ids0), ppf)
    court_mask = np.isin(lab0, courts).astype(np.uint8) if courts else np.zeros_like(interior)
    if courts:  # grow into the court's own edge lines so they read as outside walls
        court_mask = cv2.dilate(court_mask, np.ones((3, 3), np.uint8)) & interior
        interior = interior & ~court_mask
    swings, seals = None, np.zeros_like(thick)
    if lines:  # walls and door swings can only be told apart once the scale is known
        thick, swings = split_swings(thick, ppf)
        seals = door_seals(swings, ppf)

    walls = thick
    if lines and floor in cfg.get("furniture", ()):  # beds and desks drawn in the rooms would cut them up
        k = max(3, int(round(FURNITURE_LINE_FT * ppf)))
        walls = cv2.morphologyEx(thick, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))

    # Pass 2: walls only, doorways closed, glazing near the outside kept as a barrier.
    ext_dist = cv2.distanceTransform(interior, cv2.DIST_L2, 3)
    glazing = thin & (ext_dist < GLAZING_BAND_FT * ppf).astype(np.uint8)
    barrier = close_gaps(walls, DOOR_GAP_FT * ppf) | glazing | seals
    free = (interior & ~barrier).astype(np.uint8)
    k = max(3, int(round(MIN_OPEN_FT * ppf)))  # drop wall cavities and slivers, keep closets
    free = cv2.morphologyEx(free, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    open_lab = None
    if lines:  # open areas between the drawn lines: rooms and corridors, and the cavities inside walls.
        # Every line counts here, also those set aside as door swings: the stepped corners of a
        # hollow pier are among them, and without them its cavity would open into the room.
        drawn = (walls | swings | glazing) & interior
        _, open_lab = cv2.connectedComponents((interior & ~drawn).astype(np.uint8), connectivity=4)
    lab, stats, ids = rooms_from(free, label_px + space_px)
    cut = set()
    if lines:
        stats, ids, cut = cut_at_doorways(lab, stats, ids, label_px, rooms, ppf)
    room_ids, space_ids = ids[:len(rooms)], ids[len(rooms):]

    ppf, n_scale = scale_from(stats, room_ids, rooms)
    ratios = [None] * n_scale
    pt_per_ft = ppf / R

    shared = {}
    for c in room_ids:
        shared[c] = shared.get(c, 0) + 1

    def describe(c, eps):
        mask = (lab == c).astype(np.uint8)
        if lines:  # a door leaf left standing in the room would cut a slit into the outline
            kc = max(3, int(round(0.6 * ppf))) | 1
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((kc, kc), np.uint8)) & interior
        poly = contour_polygon(mask, eps)
        own = own_open_areas(open_lab, lab == c) if lines else ()
        edges = edge_survey(poly, mask, interior, thick, thin, ppf, plan.get("value"), open_lab, own)
        return mask, poly, edges

    out_rooms, debug = [], []
    for i, (r, c) in enumerate(zip(rooms, room_ids)):
        rec = {"room": r["room"], "type": r["type"], "label_sf": r["label_sf"],
               "label_center_pt": [round(v, 2) for v in r["center"]]}
        if i in cut:
            rec["cut"] = "at a doorway"
        if not c:
            rec["status"] = "no open area at label"
            out_rooms.append(rec)
            continue
        area_sf = stats[c, cv2.CC_STAT_AREA] / ppf ** 2
        rec["measured_sf"] = round(area_sf, 1)
        if r["label_sf"]:
            rec["area_error_pct"] = round(100 * (area_sf - r["label_sf"]) / r["label_sf"], 1)
        if shared[c] > 1:
            rec["status"] = "merged with another room"
        elif r["label_sf"] and area_sf > 2.0 * r["label_sf"]:
            rec["status"] = "leaked into a larger space"
        elif r["label_sf"] and abs(area_sf - r["label_sf"]) > 0.10 * r["label_sf"]:
            rec["status"] = "needs review: area differs from label by >10%"
        else:
            rec["status"] = "ok"
        mask, poly, edges = describe(c, SIMPLIFY_FT * ppf)
        rec["polygon_pt"] = [[round(x / R, 2), round(y / R, 2)] for x, y in poly]
        out_rooms.append(rec)
        debug.append((rec, poly, edges))
    window_info = (find_line_windows([e for _, _, edges in debug for e in edges], ppf, cfg.get("windows"))
                   if lines else {"method": "glazing lines"})
    for rec, poly, edges in debug:
        rec["edges"] = [{
            "a_pt": [round(e["a"][0] / R, 2), round(e["a"][1] / R, 2)],
            "b_pt": [round(e["b"][0] / R, 2), round(e["b"][1] / R, 2)],
            "length_ft": round(e["length_px"] / ppf, 2),
            "exterior": e["exterior"],
            "outward_normal_plan": [round(float(v), 4) for v in e.get("normal", (0, 0))],
            "windows_ft": [[round(s / ppf, 2), round((t + max(1.0, 0.25 * ppf)) / ppf, 2)] for s, t in e["windows"]],
        } for e in edges]

    out_spaces = []
    for s, c in zip(spaces, space_ids):
        rec = {"name": s["name"], "label_center_pt": [round(v, 2) for v in s["center"]]}
        if c and c not in shared:
            poly = contour_polygon((lab == c).astype(np.uint8), SIMPLIFY_FT * ppf)
            rec["measured_sf"] = round(stats[c, cv2.CC_STAT_AREA] / ppf ** 2, 1)
            rec["polygon_pt"] = [[round(x / R, 2), round(y / R, 2)] for x, y in poly]
        out_spaces.append(rec)

    outline = contour_polygon(interior | court_mask, SIMPLIFY_FT * ppf)
    blocks = []  # a plan drawn as separate blocks: every block's outline, largest first
    cnts, _ = cv2.findContours(interior | court_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    cnts = sorted(cnts, key=cv2.contourArea, reverse=True)
    for c in cnts[:1] + [c for c in cnts[1:] if cv2.contourArea(c) >= 0.05 * cv2.contourArea(cnts[0])]:
        blocks.append([[round(x / R, 2), round(y / R, 2)]
                       for x, y in cv2.approxPolyDP(c, SIMPLIFY_FT * ppf, True)[:, 0, :].astype(float)])
    court_polys = []
    for c in courts:
        p = contour_polygon((lab0 == c).astype(np.uint8), SIMPLIFY_FT * ppf)
        court_polys.append([[round(x / R, 2), round(y / R, 2)] for x, y in p])
    result = {
        "source_file": str(src.relative_to(REPO)) if src.is_relative_to(REPO) else str(src),
        "floor": floor,
        "level": level if level is not None else int(floor),
        "plan_units": plan["units"],
        "page_size_pt": plan["size"],
        "pt_per_ft": round(pt_per_ft, 4),
        "scale_from": f"median of {len(ratios)} rooms' labelled square footage",
        "outline_pt": [[round(x / R, 2), round(y / R, 2)] for x, y in outline],
        "courtyards_pt": court_polys,
        **({"outline_blocks_pt": blocks} if len(blocks) > 1 else {}),
        **({"sheet": {k: sheet[k] for k in ("crop", "prefix") if sheet.get(k) is not None}} if sheet else {}),
        "rooms": out_rooms,
        "spaces": out_spaces,
        "windows_from": window_info,
        "params": {"door_gap_ft": DOOR_GAP_FT, "ext_wall_ft": EXT_WALL_LINES_FT if lines else EXT_WALL_FT,
                   "glazing_band_ft": GLAZING_BAND_FT, "simplify_ft": SIMPLIFY_FT},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"floor_{floor}.json").write_text(json.dumps(result, indent=1) + "\n")
    draw_debug(interior, thick, debug, out_dir / f"floor_{floor}.png", plan.get("page"), swings, seals)
    return result


def draw_debug(interior, thick, debug, path, page=None, dropped=None, seals=None):
    """Rooms (red = needs a look), walls, exterior edges (blue) and windows (yellow).

    page: the plan itself, drawn faintly underneath. dropped: line work not used as walls
    (pink). seals: doorways closed from door swings (green).
    """
    img = np.full(interior.shape + (3,), 255, np.uint8)
    img[interior > 0] = (238, 238, 238)
    rng = np.random.default_rng(7)
    fills = img.copy()
    for rec, poly, edges in debug:
        color = tuple(int(v) for v in rng.integers(120, 230, 3))
        if rec["status"] != "ok":
            color = (60, 60, 230)  # red-ish (BGR) for problems
        cv2.fillPoly(fills, [poly.astype(np.int32)], color)
    if page is None:
        img = fills
    else:
        faint = cv2.cvtColor(255 - (255 - page) // 2, cv2.COLOR_GRAY2BGR)
        img = cv2.addWeighted(fills, 0.55, faint, 0.45, 0)
    if dropped is not None:
        img[dropped > 0] = (200, 130, 255)
    if seals is not None:
        img[seals > 0] = (60, 170, 60)
    img[thick > 0] = (40, 40, 40)
    for rec, poly, edges in debug:
        for e in edges:
            if e["exterior"]:
                cv2.line(img, tuple(np.int32(e["a"])), tuple(np.int32(e["b"])), (200, 120, 0), 5)
                u = (e["b"] - e["a"]) / max(e["length_px"], 1)
                for s, t in e["windows"]:
                    p, q = e["a"] + u * s, e["a"] + u * t
                    cv2.line(img, tuple(np.int32(p)), tuple(np.int32(q)), (0, 200, 255), 11)
        cx, cy = np.int32(poly.mean(axis=0))
        cv2.putText(img, rec["room"], (int(cx) - 30, int(cy)), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 3)
    ys, xs = np.nonzero(interior)
    pad = 40
    crop = img[max(0, ys.min() - pad):ys.max() + pad, max(0, xs.min() - pad):xs.max() + pad]
    cv2.imwrite(str(path), crop)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hall", required=True)
    ap.add_argument("--floors", nargs="*", help="only these floor labels, e.g. 03 04 M")
    ap.add_argument("plans", nargs="*", type=Path, help="plan files (.pdf, .png, .jpg); default: from halls.py")
    args = ap.parse_args()
    cfg = HALLS.get(args.hall, {})
    out_dir = REPO / "data" / "geo" / args.hall / "plans"
    failed = []
    for sheet in sorted(plan_sheets(args.hall, args.plans or None), key=lambda s: s["level"]):
        src, floor, level = sheet["src"], sheet["floor"], sheet["level"]
        if src.suffix.lower() not in (".pdf",) + IMAGE_EXTS:
            print(f"skip {src.name}: not a PDF or image")
            continue
        if args.floors and floor not in args.floors:
            continue
        try:
            r = extract(src.resolve(), out_dir, floor, cfg, level, sheet if len(sheet) > 3 else None)
        except RuntimeError as err:
            failed.append(floor)
            print(f"floor {floor}: FAILED, {err}")
            continue
        statuses = {}
        for room in r["rooms"]:
            statuses[room["status"]] = statuses.get(room["status"], 0) + 1
        errs = [abs(x["area_error_pct"]) for x in r["rooms"] if "area_error_pct" in x and x["status"] == "ok"]
        n_win = sum(1 for x in r["rooms"] for e in x.get("edges", []) if e["windows_ft"])
        print(f"floor {r['floor']}: {len(r['rooms'])} rooms {statuses}, "
              f"scale {r['pt_per_ft']} pt/ft, median |area error| {np.median(errs) if errs else float('nan'):.1f}%, "
              f"rooms with windows {sum(1 for x in r['rooms'] if any(e['windows_ft'] for e in x.get('edges', [])))}, "
              f"spaces {len(r['spaces'])}")
    if failed:
        print(f"failed floors: {' '.join(failed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
