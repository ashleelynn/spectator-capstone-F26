#!/usr/bin/env python3
"""Extract room outlines, labels and windows from floor plans: vector (AutoCAD) PDFs
or images (PNG/JPG).

    .venv/bin/python -I scripts/extract_rooms.py --hall broadway \
        "data/raw/floorplans/Floor Plans/Broadway/"*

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
GLAZING_BAND_FT = 2.0 # thin lines this close to the outside count as window glazing
SIMPLIFY_FT = 0.3     # polygon simplification tolerance
MIN_WINDOW_FT = 1.0   # shorter glazing runs are ignored
MIN_OPEN_FT = 1.0     # open strips narrower than this (wall cavities) are not room space
COURT_MIN_SF = 600    # unlabelled open areas at least this big ...
COURT_MIN_COMPACT = 0.2  # ... and this compact (4*pi*A/P^2; corridors are ~0.1) are courtyards
IMG_RASTER = 2.0      # raster pixels per image pixel
IMG_LINE_MAX = 215    # image: neutral pixels at most this dark (0-255) are line work
IMG_WALL_MAX = 35     # image: line work at most this dark is wall (Broadway floor 6: wall cores 0-30, glazing 41-110)
IMG_NEUTRAL_MAX = 30  # image: a pixel is neutral if its channels differ by at most this
IMAGE_EXTS = (".png", ".jpg", ".jpeg")

ROOM_NO = re.compile(r"^\d{3,4}[A-Z]?$")
AREA = re.compile(r"^(\d{2,4})(sf)?$", re.I)
TYPES = {"SNGL", "DBL", "TRPL", "QUAD", "SGL", "SINGLE", "DOUBLE", "TRIPLE", "SUITE"}
NOT_SPACE_WORDS = TYPES | {"SF"}

REPO = Path(__file__).resolve().parent.parent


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


# ---------------------------------------------------------------- geometry helpers
def building_mask(thick, thin, label_px) -> np.ndarray:
    """Filled outer contour of the dark-stroke network that encloses the labels."""
    dark = cv2.dilate(thick | thin, np.ones((3, 3), np.uint8))
    n, lab = cv2.connectedComponents(dark, connectivity=8)
    best, best_area = None, None
    for i in range(1, n):
        comp = (lab == i).astype(np.uint8)
        if comp.sum() < 2000:
            continue
        cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        filled = np.zeros_like(comp)
        cv2.drawContours(filled, cnts, -1, 1, cv2.FILLED)
        inside = sum(filled[y, x] for x, y in label_px)
        if inside >= 0.8 * len(label_px):
            area = int(filled.sum())
            if best_area is None or area < best_area:  # the frame also encloses them; take the smallest
                best, best_area = filled, area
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
def edge_survey(poly, room_mask, interior, thick, thin, ppf):
    """Classify each edge of a room polygon as exterior or not, and find windows."""
    H, W = interior.shape
    ext_px, step = EXT_WALL_FT * ppf, max(1.0, 0.25 * ppf)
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
        ext_hits, win = [], []
        for t in ts:
            p = a + u * t
            reached, saw_thick, saw_thin = False, False, False
            for d in np.arange(1, ext_px, 1.0):
                x, y = np.round(p + nrm * d).astype(int)
                if not (0 <= x < W and 0 <= y < H) or not interior[y, x]:
                    reached = True
                    break
                saw_thick |= bool(thick[y, x])
                saw_thin |= bool(thin[y, x])
            ext_hits.append(reached)
            win.append(reached and saw_thin and not saw_thick)
        exterior = bool(ts.size and np.mean(ext_hits) >= 0.5)
        runs = []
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


# ---------------------------------------------------------------- main per plan
def extract(src: Path, out_dir: Path, floor: str) -> dict:
    plan = load_pdf(src) if src.suffix.lower() == ".pdf" else load_image(src)
    rooms, spaces, thick, thin, R = plan["rooms"], plan["spaces"], plan["thick"], plan["thin"], plan["raster"]
    to_px = lambda c: (int(round(c[0] * R)), int(round(c[1] * R)))
    label_px = [to_px(r["center"]) for r in rooms]
    interior = building_mask(thick, thin, label_px)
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

    # Pass 2: walls only, doorways closed, glazing near the outside kept as a barrier.
    ext_dist = cv2.distanceTransform(interior, cv2.DIST_L2, 3)
    glazing = thin & (ext_dist < GLAZING_BAND_FT * ppf).astype(np.uint8)
    barrier = close_gaps(thick, DOOR_GAP_FT * ppf) | glazing
    free = (interior & ~barrier).astype(np.uint8)
    k = max(3, int(round(MIN_OPEN_FT * ppf)))  # drop wall cavities and slivers, keep closets
    free = cv2.morphologyEx(free, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    lab, stats, ids = rooms_from(free, label_px + space_px)
    room_ids, space_ids = ids[:len(rooms)], ids[len(rooms):]

    ppf, n_scale = scale_from(stats, room_ids, rooms)
    ratios = [None] * n_scale
    pt_per_ft = ppf / R

    shared = {}
    for c in room_ids:
        shared[c] = shared.get(c, 0) + 1

    def describe(c, eps):
        mask = (lab == c).astype(np.uint8)
        poly = contour_polygon(mask, eps)
        edges = edge_survey(poly, mask, interior, thick, thin, ppf)
        return mask, poly, edges

    out_rooms, debug = [], []
    for r, c in zip(rooms, room_ids):
        rec = {"room": r["room"], "type": r["type"], "label_sf": r["label_sf"],
               "label_center_pt": [round(v, 2) for v in r["center"]]}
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
        rec["edges"] = [{
            "a_pt": [round(e["a"][0] / R, 2), round(e["a"][1] / R, 2)],
            "b_pt": [round(e["b"][0] / R, 2), round(e["b"][1] / R, 2)],
            "length_ft": round(e["length_px"] / ppf, 2),
            "exterior": e["exterior"],
            "outward_normal_plan": [round(float(v), 4) for v in e.get("normal", (0, 0))],
            "windows_ft": [[round(s / ppf, 2), round((t + max(1.0, 0.25 * ppf)) / ppf, 2)] for s, t in e["windows"]],
        } for e in edges]
        out_rooms.append(rec)
        debug.append((rec, poly, edges))

    out_spaces = []
    for s, c in zip(spaces, space_ids):
        rec = {"name": s["name"], "label_center_pt": [round(v, 2) for v in s["center"]]}
        if c and c not in shared:
            poly = contour_polygon((lab == c).astype(np.uint8), SIMPLIFY_FT * ppf)
            rec["measured_sf"] = round(stats[c, cv2.CC_STAT_AREA] / ppf ** 2, 1)
            rec["polygon_pt"] = [[round(x / R, 2), round(y / R, 2)] for x, y in poly]
        out_spaces.append(rec)

    outline = contour_polygon(interior | court_mask, SIMPLIFY_FT * ppf)
    court_polys = []
    for c in courts:
        p = contour_polygon((lab0 == c).astype(np.uint8), SIMPLIFY_FT * ppf)
        court_polys.append([[round(x / R, 2), round(y / R, 2)] for x, y in p])
    result = {
        "source_file": str(src.relative_to(REPO)) if src.is_relative_to(REPO) else str(src),
        "floor": floor,
        "plan_units": plan["units"],
        "page_size_pt": plan["size"],
        "pt_per_ft": round(pt_per_ft, 4),
        "scale_from": f"median of {len(ratios)} rooms' labelled square footage",
        "outline_pt": [[round(x / R, 2), round(y / R, 2)] for x, y in outline],
        "courtyards_pt": court_polys,
        "rooms": out_rooms,
        "spaces": out_spaces,
        "params": {"door_gap_ft": DOOR_GAP_FT, "ext_wall_ft": EXT_WALL_FT,
                   "glazing_band_ft": GLAZING_BAND_FT, "simplify_ft": SIMPLIFY_FT},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"floor_{floor}.json").write_text(json.dumps(result, indent=1) + "\n")
    draw_debug(interior, thick, debug, out_dir / f"floor_{floor}.png")
    return result


def draw_debug(interior, thick, debug, path):
    img = np.full(interior.shape + (3,), 255, np.uint8)
    img[interior > 0] = (238, 238, 238)
    rng = np.random.default_rng(7)
    for rec, poly, edges in debug:
        color = tuple(int(v) for v in rng.integers(120, 230, 3))
        if rec["status"] != "ok":
            color = (60, 60, 230)  # red-ish (BGR) for problems
        cv2.fillPoly(img, [poly.astype(np.int32)], color)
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


def floor_name(src: Path) -> str:
    m = re.search(r"(\d+)", src.stem)
    return f"{int(m.group(1)):02d}" if m else src.stem


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hall", required=True)
    ap.add_argument("plans", nargs="+", type=Path, help="plan files (.pdf, .png, .jpg)")
    args = ap.parse_args()
    out_dir = REPO / "data" / "geo" / args.hall / "plans"
    for src in sorted(args.plans, key=lambda p: floor_name(p)):
        if src.suffix.lower() not in (".pdf",) + IMAGE_EXTS:
            print(f"skip {src.name}: not a PDF or image")
            continue
        r = extract(src.resolve(), out_dir, floor_name(src))
        statuses = {}
        for room in r["rooms"]:
            statuses[room["status"]] = statuses.get(room["status"], 0) + 1
        errs = [abs(x["area_error_pct"]) for x in r["rooms"] if "area_error_pct" in x and x["status"] == "ok"]
        n_win = sum(1 for x in r["rooms"] for e in x.get("edges", []) if e["windows_ft"])
        print(f"floor {r['floor']}: {len(r['rooms'])} rooms {statuses}, "
              f"scale {r['pt_per_ft']} pt/ft, median |area error| {np.median(errs) if errs else float('nan'):.1f}%, "
              f"rooms with windows {sum(1 for x in r['rooms'] if any(e['windows_ft'] for e in x.get('edges', [])))}, "
              f"spaces {len(r['spaces'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
