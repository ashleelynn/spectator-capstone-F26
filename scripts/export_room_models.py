#!/usr/bin/env python3
"""Export every room of a hall as a small 3D-ready model for the web viewer.

    .venv/bin/python -I scripts/export_room_models.py --hall broadway

Reads, from data/geo/<hall>/:
  plans/floor_NN.json   room outlines, wall edges and windows from the official plans
  rooms_sun.geojson     sun hours and score per room (scripts/sunlight.py)
  windows_sun.geojson   facing and horizon profile per window
  georef.json           how each plan is turned on the map (gives true north)
  building.json         location (for the sun position)
and re-reads each plan drawing to find door openings and closets, which the room
extractor closes over. Writes web/public/data/<hall>/rooms.json, and
web/public/data/halls.json, the list of halls the viewer offers.

Coordinates are feet in the plan's own frame: x to the right of the page, z down
the page, so a top view looks like the official plan. Each room's origin is the
top-left corner of its outline. Feet come from the plan scale, which is set so room
areas match Columbia's labelled square footage.

Doors and closets
  Along each interior wall edge, stretches with no wall within DOOR_PROBE_FT of the
  room are openings. The open area just past an opening is flood-filled (leaks
  through wall cavities under 6 in wide are cut): an area under CLOSET_MAX_SF is a
  closet, anything else is a doorway. The hinge side and swing direction are the quarter circle
  (of the four possible) that holds the most door-swing linework.

Assumed windows
  Where a plan shows no windows for a room, georeference_rooms.py assumes one and the sun
  estimate uses it. It is put on the room's wall here too, marked "assumed": true, so the
  3D room shows the window its sun figures are for.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extract_rooms import load_image, load_line_image, load_pdf, split_swings  # noqa: E402
from georeference_rooms import TO_FT, Placement, level_of, plan_to_ft  # noqa: E402
from halls import HALLS  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
DOOR_PROBE_FT = 1.2   # an edge point is open if no wall lies within this distance outside it
MIN_DOOR_FT = 1.5     # shorter openings are drawing noise
MAX_DOOR_FT = 6.0     # longer ones are open plan, not doors
CLOSET_MAX_SF = 30.0  # enclosed areas behind an opening smaller than this are closets
SEARCH_FT = 8.0       # half-size of the flood-fill window around an opening
SWING_MIN_PX = 12     # fewer swing pixels than this: swing direction unknown
ASSUMED_MATCH_FT = 1.0  # an assumed window belongs to the room edge within this of its middle (map feet)


def r2(v) -> float:
    return round(float(v), 2)


def openings_on_edge(a, b, nrm, thick, ppf):
    """[(t0, t1)] in px along a->b where no wall lies just outside the edge."""
    H, W = thick.shape
    v = b - a
    L = float(np.hypot(*v))
    u = v / L
    ts = np.arange(0.15 * ppf, L - 0.15 * ppf, max(1.0, 0.1 * ppf))
    if ts.size == 0:
        return []
    ds = np.arange(0, DOOR_PROBE_FT * ppf, 1.0)
    pts = a + u * ts[:, None, None] + nrm * ds[None, :, None]  # (T, D, 2)
    x = np.clip(np.round(pts[..., 0]).astype(int), 0, W - 1)
    y = np.clip(np.round(pts[..., 1]).astype(int), 0, H - 1)
    open_ = ~thick[y, x].astype(bool).any(axis=1)
    runs, start = [], None
    for t, o in zip(list(ts) + [None], list(open_) + [False]):
        if o and start is None:
            start = t
        if not o and start is not None:
            runs.append((start, prev))
            start = None
        prev = t
    step = ts[1] - ts[0] if ts.size > 1 else 1.0
    return [(s, e + step) for s, e in runs if MIN_DOOR_FT * ppf <= e + step - s <= MAX_DOOR_FT * ppf]


def behind(mid, nrm, room_poly_px, thick, thin, ppf):
    """Flood-fill the open area just past an opening. Returns (area_sf, polygon_px or None, closed)."""
    H, W = thick.shape
    half = int(SEARCH_FT * ppf)
    cx, cy = int(round(mid[0])), int(round(mid[1]))
    x0, y0, x1, y1 = max(0, cx - half), max(0, cy - half), min(W, cx + half), min(H, cy + half)
    wall = cv2.dilate((thick | thin)[y0:y1, x0:x1], np.ones((3, 3), np.uint8))
    block = np.zeros_like(wall)
    cv2.fillPoly(block, [np.round(room_poly_px - [x0, y0]).astype(np.int32)], 1)
    cv2.polylines(block, [np.round(room_poly_px - [x0, y0]).astype(np.int32)], True, 1, 3)
    free = ((wall == 0) & (block == 0)).astype(np.uint8)
    k = max(3, int(round(0.5 * ppf)))  # cut leaks through wall cavities narrower than 6 in
    free = cv2.morphologyEx(free, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    for d in np.arange(0.4, 2.0, 0.1):
        qx, qy = np.round(mid + nrm * d * ppf - [x0, y0]).astype(int)
        if 0 <= qx < free.shape[1] and 0 <= qy < free.shape[0] and free[qy, qx]:
            break
    else:
        return 0.0, None, False
    n, lab = cv2.connectedComponents(free, connectivity=4)
    comp = (lab == lab[qy, qx]).astype(np.uint8)
    touches = comp[0].any() or comp[-1].any() or comp[:, 0].any() or comp[:, -1].any()
    area = comp.sum() / ppf ** 2
    cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    poly = None
    if cnts:
        c = max(cnts, key=cv2.contourArea)
        poly = cv2.approxPolyDP(c, 0.2 * ppf, True)[:, 0, :].astype(float) + [x0, y0]
    return area, poly, not touches


def swing(p_s, p_e, nrm, thin, ppf):
    """Which end is the hinge and which side the door opens to, from the drawn swing."""
    H, W = thin.shape
    w = float(np.hypot(*(p_e - p_s)))
    best, best_n = None, 0
    for hinge, other in ((p_s, p_e), (p_e, p_s)):
        along = (other - hinge) / w
        for side_name, side in (("in", -nrm), ("out", nrm)):
            r = int(w * 1.1) + 2
            hx, hy = int(round(hinge[0])), int(round(hinge[1]))
            ys, xs = np.mgrid[max(0, hy - r):min(H, hy + r), max(0, hx - r):min(W, hx + r)]
            dx, dy = xs - hinge[0], ys - hinge[1]
            a = dx * along[0] + dy * along[1]
            s = dx * side[0] + dy * side[1]
            inside = (np.hypot(dx, dy) <= w * 1.08) & (a >= 0) & (s >= 0.15 * ppf)
            n = int(thin[ys[inside], xs[inside]].sum())
            if n > best_n:
                best, best_n = ("start" if hinge is p_s else "end", side_name), n
    return best if best_n >= SWING_MIN_PX else (None, None)


def window_record(w, t0, t1) -> dict:
    return {
        "from_ft": r2(t0), "to_ft": r2(t1),
        "bearing_deg": w and w["bearing_deg"], "facing": w and w["facing"],
        "faces_street": w and w.get("faces_street"),
        "horizon_profile_deg": w and w.get("horizon_profile_deg"),
        "horizon_obstacle": w and w.get("horizon_obstacle"),
        "sun_hours_march_equinox_est": w and w.get("sun_hours_march_equinox_est"),
    }


def edge_under(line_lonlat, room, plan, pl):
    """(edge index, start_ft, end_ft) of the room edge a window drawn on the map lies on, or None."""
    p, q = np.column_stack(TO_FT.transform(*np.array(line_lonlat, float).T))
    mid = (p + q) / 2
    best = None
    for i, e in enumerate(room["edges"]):
        a, b = pl.apply(plan_to_ft([e["a_pt"], e["b_pt"]], plan["pt_per_ft"]))
        length = float(np.hypot(*(b - a)))
        if length < 1e-6:
            continue
        u = (b - a) / length
        t = float(np.clip((mid - a) @ u, 0, length))
        d = float(np.hypot(*(mid - (a + u * t))))
        if best is None or d < best[0]:
            best = (d, i, t / pl.scale)
    if best is None or best[0] > ASSUMED_MATCH_FT:
        return None
    _, i, t = best
    half = float(np.hypot(*(q - p))) / pl.scale / 2
    return i, max(0.0, t - half), min(room["edges"][i]["length_ft"], t + half)


def room_model(room, plan, raster, north_page, sun, wins, pl):
    R = raster["raster"]
    ppu = plan["pt_per_ft"]          # plan units per foot
    ppf = ppu * R                     # raster px per foot
    thick, thin = raster["thick"], raster["thin"]
    poly_u = np.array(room["polygon_pt"], float)
    origin = poly_u.min(axis=0)
    to_ft = lambda p: [r2((p[0] - origin[0]) / ppu), r2((p[1] - origin[1]) / ppu)]
    poly_px = poly_u * R

    edges, closets, win_iter = [], [], iter(w for w in wins if not w.get("assumed"))
    for e in room["edges"]:
        a_u, b_u = np.array(e["a_pt"]), np.array(e["b_pt"])
        nrm = np.array(e["outward_normal_plan"], float)
        rec = {"a": to_ft(a_u), "b": to_ft(b_u), "length_ft": e["length_ft"], "exterior": e["exterior"],
               "windows": [], "doors": []}
        for t0, t1 in e["windows_ft"]:
            rec["windows"].append(window_record(next(win_iter, None), t0, min(t1, e["length_ft"])))
        if not e["exterior"] and e["length_ft"] >= MIN_DOOR_FT and np.hypot(*nrm) > 0.5:
            a, b = a_u * R, b_u * R
            u = (b - a) / np.hypot(*(b - a))
            for s, t in openings_on_edge(a, b, nrm, thick, ppf):
                p_s, p_e = a + u * s, a + u * t
                area, cpoly, closed = behind((p_s + p_e) / 2, nrm, poly_px, thick, thin, ppf)
                kind = "closet" if 2.0 <= area <= CLOSET_MAX_SF else "door"
                hinge, side = swing(p_s, p_e, nrm, thin, ppf)
                rec["doors"].append({"from_ft": r2(s / ppf), "to_ft": r2(t / ppf), "kind": kind,
                                     "hinge": hinge, "swing": side})
                if kind == "closet" and cpoly is not None:
                    closets.append({"polygon_ft": [to_ft(p / R) for p in cpoly], "area_sf": r2(area)})
        edges.append(rec)

    unplaced = 0
    for w in wins:
        if not w.get("assumed"):
            continue
        at = edge_under(w["line_lonlat"], room, plan, pl)
        if at is None:
            unplaced += 1
            continue
        edges[at[0]]["windows"].append({**window_record(w, at[1], at[2]), "assumed": True})

    return {
        "room": room["room"], "type": room["type"], "floor": level_of(plan), "floor_label": plan["floor"],
        "label_sf": room.get("label_sf"), "measured_sf": room.get("measured_sf"),
        "status": room.get("status"),
        "polygon_ft": [to_ft(p) for p in poly_u],
        "edges": edges,
        "closets": closets,
        "north_dir": [r2(north_page[0]), r2(north_page[1])],
        "floor_to_floor_ft_est": sun.get("floor_to_floor_ft_est"),
        "floor_above_ground_ft_est": sun.get("floor_above_ground_ft_est"),
        "sun": {k: sun.get(k) for k in (
            "sun_score_est", "sun_score_label", "sun_hours_march_equinox_est", "sun_hours_june_solstice_est",
            "sun_hours_december_solstice_est", "sun_hours_daily_avg_year_est",
            "sun_hours_daily_avg_by_month_est", "sun_times_march_equinox_est")},
        "source_file": plan["source_file"],
    }, unplaced


def write_index(data_dir: Path) -> list[dict]:
    """List every exported hall in data_dir/halls.json, for the viewer's hall picker."""
    halls = []
    for f in sorted(data_dir.glob("*/rooms.json")):
        d = json.loads(f.read_text())
        halls.append({"hall": d["hall"], "name": d.get("hall_name") or d["hall"], "rooms": len(d["rooms"]),
                      "floors": len({r.get("floor_label", r["floor"]) for r in d["rooms"].values()})})
    halls.sort(key=lambda h: h["name"].lstrip("0123456789 ").lower())
    (data_dir / "halls.json").write_text(json.dumps({"halls": halls}, indent=1) + "\n")
    return halls


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hall", required=True)
    ap.add_argument("--out", type=Path, help="output file (default web/public/data/<hall>/rooms.json)")
    args = ap.parse_args()

    cfg = HALLS.get(args.hall, {})
    base = REPO / "data" / "geo" / args.hall
    out = args.out or REPO / "web" / "public" / "data" / args.hall / "rooms.json"
    rooms_sun = json.loads((base / "rooms_sun.geojson").read_text())
    windows_sun = json.loads((base / "windows_sun.geojson").read_text())
    georef = json.loads((base / "georef.json").read_text())
    building = json.loads((base / "building.json").read_text())

    sun_by_room = {(f["properties"]["floor"], f["properties"]["room"]): f["properties"]
                   for f in rooms_sun["features"] if f["properties"]["kind"] == "room"}
    wins_by_room = {}
    for f in windows_sun["features"]:
        p = f["properties"]
        if p.get("room"):
            wins_by_room.setdefault((p["floor"], p["room"]), []).append(
                {**p, "line_lonlat": f["geometry"]["coordinates"]})

    models, n_doors, n_closets, mismatched, n_assumed, lost = {}, 0, 0, [], 0, []
    for path in sorted((base / "plans").glob("floor_*.json")):
        plan = json.loads(path.read_text())
        src = REPO / plan["source_file"]
        if src.suffix.lower() == ".pdf":
            raster = load_pdf(src)
        elif cfg.get("style") == "lines":  # walls and door swings are separated by shape, as in extract_rooms
            raster = load_line_image(src, cfg, plan["floor"], plan.get("sheet"))
            walls, swings = split_swings(raster["thick"], plan["pt_per_ft"] * raster["raster"])
            raster.update(thick=walls, thin=swings | raster["thin"])
        else:
            raster = load_image(src)
        fit = georef["floors"][plan["floor"]]
        theta = fit["theta_rad"]
        pl = Placement(theta, fit["scale"], fit["t_ft"])
        north_page = (np.sin(theta), -np.cos(theta))  # map north as a page direction (x right, y down)
        n = level_of(plan)
        for room in plan["rooms"]:
            if "polygon_pt" not in room:
                continue
            key = (n, room["room"])
            wins = wins_by_room.get(key, [])
            found = [w for w in wins if not w.get("assumed")]
            if len(found) != sum(len(e["windows_ft"]) for e in room["edges"] if e["exterior"]):
                mismatched.append(room["room"])
            m, unplaced = room_model(room, plan, raster, north_page, sun_by_room.get(key, {}), wins, pl)
            n_assumed += len(wins) - len(found) - unplaced
            if unplaced:
                lost.append(room["room"])
            n_doors += sum(d["kind"] == "door" for e in m["edges"] for d in e["doors"])
            n_closets += len(m["closets"])
            models[room["room"]] = m
        print(f"floor {plan['floor']}: {sum(1 for r in plan['rooms'] if 'polygon_pt' in r)} rooms")

    no_door = sorted(r for r, m in models.items() if not any(d["kind"] == "door" for e in m["edges"] for d in e["doors"]))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "hall": args.hall,
        "hall_name": cfg.get("name"),
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "lonlat": building["centroid_lonlat"],
        "time_zone": rooms_sun["time_zone"],
        "key_dates": rooms_sun["key_dates"],
        "horizon_offsets_deg": rooms_sun["horizon_offsets_deg"],
        "sun_view_half_deg": rooms_sun["params"]["view_half_deg"],
        "score_bands": rooms_sun["score_bands"],
        "units": "feet; x right on the plan page, z down the page; origin at each room's top-left corner",
        "provenance": {
            "outline": "traced from Columbia's official floor plan, scaled so areas match the labelled square footage",
            "windows": "detected from the plan drawing (position and width only); a window marked assumed "
                       "is not on the plan: it is put in the middle of the room's longest outside wall",
            "doors_closets": "detected from gaps in the plan's walls and the drawn door swings",
            "north": "from fitting the plan onto the NYC building footprint",
            "heights": "estimate: NYC roof height divided by the number of floors",
            "sun": "estimate: clear-sky direct sun from window geometry and NYC building heights",
        },
        "rooms": models,
    }, separators=(",", ":")) + "\n")
    print(f"\n{len(models)} rooms, {n_doors} doors, {n_closets} closets, {n_assumed} assumed windows "
          f"-> {out.relative_to(REPO)} ({out.stat().st_size / 1e3:.0f} kB)")
    if lost:
        print(f"assumed window not matched to a wall ({len(lost)}): {' '.join(lost)}")
    if not args.out:
        index = write_index(out.parent.parent)
        print(f"{len(index)} halls -> {(out.parent.parent / 'halls.json').relative_to(REPO)}")
    if no_door:
        print(f"no entry door found ({len(no_door)}): {' '.join(no_door)}")
    if mismatched:
        print(f"window count differs from windows_sun ({len(mismatched)}): {' '.join(mismatched)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
