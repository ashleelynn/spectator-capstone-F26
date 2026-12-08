#!/usr/bin/env python3
"""Place extracted floor plans on the map and work out what each window faces.

    .venv/bin/python -I scripts/georeference_rooms.py --hall broadway

The plan's north-arrow direction and, for campus halls, the number of storeys come from
scripts/halls.py (or --plan-north).

Reads data/geo/<hall>/building.json, neighbors.geojson and streets.geojson (from
nyc_building_layer.py) and plans/floor_NN.json (from extract_rooms.py). Writes to
data/geo/<hall>/:
  rooms.geojson    room and common-space outlines (lon/lat): label, area check, floor
                   height estimates, and each window's direction and outlook
  windows.geojson  one line per detected window
  floors.geojson   each floor's outline as placed on the map, with fit quality
  georef.json      the fitted transform for every floor
  check_floor_NN.png  map of footprint, neighbours, streets, rooms and window directions

Placing a plan: its outline (in feet, from the square-footage scale) is rotated so
the plan's NORTH arrow points to Manhattan grid north (--grid-bearing, about 29
degrees east of true north) and snapped to the footprint corner that fits best.
Rotation (within MAX_TURN_DEG), position and scale (within MAX_SCALE_CHANGE) are
then refined so the plan's outer walls lie on the NYC footprint edges (line drawings
get wider scale limits, LINES_SCALE, and a second pass that holds every floor near
the scale the best-fitting floors agree on, or near LINES_TYPICAL_SCALE if none fits
well). Plan edges
inside the footprint (where the hall joins another building) count only up to
TRUNCATE_FT, so they do not pull the fit. Line-drawing floors are then compared through
their room numbers: floors whose same-numbered rooms form the same pattern share a
layout, and one that sits more than STACK_OFF_FT from the others is lined up with them
(its georef.json entry then has "placed_by" instead of a fit cost).

Window outlook: from the middle of each window a line runs outward OUTLOOK_FT. Every
building it crosses is an obstacle: neighbours (NYC roof height + ground elevation)
and the hall itself, stacked from its own plan floors. Each plan floor's outline rises
to the top of that floor; the highest plan floor rises to the footprint roof. Beside a
courtyard, strips of a line-drawing floor thinner than twice COURT_SLIVER_FT are dropped:
a penthouse plan that shows the roof of the floors below would otherwise put a wall
around that roof. A floor
without a plan is assumed to match the plan floor above it. Per window this gives the highest
obstruction angle along that one line (horizon_angle_deg, degrees above level; negative
means everything that way is lower than the window; a narrow obstacle straight ahead,
such as a bay window, counts fully), the nearest building, and the
first street crossed before anything taller than the window. Parts of the NYC
footprint that no plan floor covers (Broadway's narrow wing to W 114 St) are not
obstacles: the plans show floor-3 windows facing them, so they must be lower.

Assumed windows: Columbia's line-drawing plans (halls.py style "lines") often do not
show windows in a way the extractor can read. A bedroom there with no detected window
gets one assumed window, ASSUMED_WINDOW_FT wide, in the middle of its longest outside
wall; a room with no outside wall (attic rooms behind a roof slope) gets it on the wall
nearest the outline, if that is within ASSUMED_REACH_FT. These windows carry
"assumed": true and the room's windows_source is "assumed"; direction and outlook are
computed the same way.

Heights are estimates: floor-to-floor height = footprint roof height / storeys (from
halls.py, else PLUTO), floor n starts (n - 1) floor-to-floor heights above the ground
(a mezzanine plan has a level such as 1.5), and a window's centre
is assumed WINDOW_CENTER_FT above its floor. Ceiling height is not in the data.
Bearings are true-north azimuths in degrees (0 = N, 90 = E).
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import shapely  # noqa: E402
from pyproj import Geod, Transformer  # noqa: E402
from scipy.optimize import minimize  # noqa: E402
from shapely.geometry import LineString, Point, Polygon, shape  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from halls import HALLS, adjust_neighbors, plan_sheets  # noqa: E402

TO_LONLAT = Transformer.from_crs("EPSG:2263", "EPSG:4326", always_xy=True)
TO_FT = Transformer.from_crs("EPSG:4326", "EPSG:2263", always_xy=True)
GEOD = Geod(ellps="WGS84")
TRUNCATE_FT = 5.0
SAMPLE_FT = 1.0
MAX_TURN_DEG = 20.0
LINES_TURN_DEG = 3.0        # line drawings sit square to the street grid; a larger turn is a bad fit
MAX_SCALE_CHANGE = 0.10
GOOD_FIT = 0.75             # a floor fits well if this share of its outline lies on footprint edges
HALL_SCALE_SPREAD = 0.04    # line drawings: floors are refitted within this of the hall's agreed scale
LINES_TYPICAL_SCALE = 0.90  # ... or of this, where no floor fits well (footprint shared with a neighbour):
                            # the halls with clean fits agree on 0.85-0.95
LINES_SCALE = (0.75, 1.10)  # scale limits for line drawings (halls.py style "lines"): their labelled
                            # areas include closets and wall thickness, so the square-footage scale
                            # draws the building up to a quarter too large
WINDOW_CENTER_FT = 5.0
OUTLOOK_FT = 600.0
OWN_WALL_FT = 3.0  # hall surfaces nearer than this are the window's own wall
CONSENSUS_COST = 1.15       # halls.py "fit_consensus": first fits within this of the best cost set the scale
CONSENSUS_SPREAD = 0.01     # ... and every floor is refitted within this of it,
CONSENSUS_TURN_DEG = 0.5    # ... turned no more than this from the NORTH arrow
LONG_WALL_FT = 40.0         # "place": "rows": the east wall is the easternmost run of outline this long
STACK_OFF_FT = 2.0          # line drawings: a floor whose rooms sit further than this (median) from the same
STACK_FIT_FT = 1.5          # ... rooms on the floors with its layout is lined up with them, if they then match
STACK_MIN_ROOMS = 6         # ... this closely over at least this many rooms,
STACK_SCALE_CHANGE = 2 * HALL_SCALE_SPREAD  # ... without changing its scale by more than two fits can differ
STACK_TURN_DEG = 1.0        # ... or turning it more than this
COURT_SLIVER_FT = 3.0   # line drawings: beside a courtyard, a strip of floor thinner than twice this is the
                        # court's drawn edge (a roof parapet on a penthouse plan), not building
ASSUMED_WINDOW_FT = 4.0  # width of a window assumed where the plan shows none
ASSUMED_REACH_FT = 14.0  # a room with no outside wall may have its window this far from the outline
PLAN_NORTH = {"left": (-1.0, 0.0), "right": (1.0, 0.0), "up": (0.0, 1.0), "down": (0.0, -1.0)}
COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def compass(bearing: float) -> str:
    return COMPASS[int(((bearing % 360) + 11.25) // 22.5) % 16]


def rot(theta: float) -> np.ndarray:
    c, s = np.cos(theta), np.sin(theta)
    return np.array([[c, -s], [s, c]])


def lonlat_to_ft(geom):
    return shapely.transform(geom, lambda xy: np.column_stack(TO_FT.transform(xy[:, 0], xy[:, 1])))


class Placement:
    """Plan feet (x right, y up) -> EPSG:2263 feet: p' = scale * R(theta) p + t."""

    def __init__(self, theta, scale, t):
        self.theta, self.scale, self.t = theta, scale, np.asarray(t, float)

    def apply(self, pts) -> np.ndarray:
        return self.scale * (np.asarray(pts, float) @ rot(self.theta).T) + self.t

    def direction(self, v) -> np.ndarray:
        return np.asarray(v, float) @ rot(self.theta).T


def plan_to_ft(pts_pt, pt_per_ft) -> np.ndarray:
    a = np.asarray(pts_pt, float) / pt_per_ft
    return np.column_stack([a[:, 0], -a[:, 1]])  # page y points down; map y points up


def sample_ring(ring: np.ndarray, step: float) -> np.ndarray:
    line = LineString(np.vstack([ring, ring[:1]]))
    n = max(4, int(line.length / step))
    return np.array([line.interpolate(i * line.length / n).coords[0] for i in range(n)])


def north_arrow_theta(plan_north, grid_bearing) -> float:
    """Rotation that turns the plan's NORTH arrow to street-grid north."""
    g = np.radians(grid_bearing)
    return float(np.arctan2(np.cos(g), np.sin(g)) - np.arctan2(plan_north[1], plan_north[0]))


def fit_quality(pl, samples, footprint, theta0, cost=None) -> dict:
    d = shapely.distance(footprint.boundary, shapely.points(pl.apply(samples)))
    on_edge = d[d < TRUNCATE_FT]
    return {
        **({"cost": round(float(cost), 3)} if cost is not None else {}),
        "rotation_vs_north_arrow_deg": round(float((np.degrees(pl.theta - theta0) + 180) % 360 - 180), 2),
        "scale_vs_square_footage": round(pl.scale, 4),
        "share_of_outline_on_footprint_edges": round(float(len(on_edge) / len(d)), 3),
        "median_distance_to_footprint_edge_ft": round(float(np.median(on_edge)), 2) if len(on_edge) else None,
    }


def fit(outline_ft, footprint, plan_north, grid_bearing, scale_range=None, max_turn_deg=MAX_TURN_DEG,
        east_only=False, start_scale=1.0) -> tuple[Placement, dict]:
    """east_only: start from the footprint's street-grid north-east and south-east corners only.
    start_scale: scale the search starts from (give one inside a narrow scale_range)."""
    rings = outline_ft if isinstance(outline_ft, list) else [outline_ft]  # a plan drawn as separate blocks
    samples = np.vstack([sample_ring(r, SAMPLE_FT) for r in rings])
    boundary = footprint.boundary
    theta0 = north_arrow_theta(plan_north, grid_bearing)
    max_turn = np.radians(max_turn_deg)
    lo, hi = np.log(scale_range or (1 / (1 + MAX_SCALE_CHANGE), 1 + MAX_SCALE_CHANGE))

    def cost(params):
        th, log_s, tx, ty = params
        penalty = 1e3 * (max(0.0, abs(th - theta0) - max_turn) + max(0.0, lo - log_s) + max(0.0, log_s - hi))
        P = Placement(th, np.exp(log_s), (tx, ty)).apply(samples)
        d = shapely.distance(boundary, shapely.points(P))
        outside = ~shapely.contains_xy(footprint, P[:, 0], P[:, 1])
        return float(np.mean(np.minimum(d, TRUNCATE_FT)) + np.mean(np.where(outside, d, 0.0)) + penalty)

    fp_xy = np.array(footprint.exterior.coords)[:-1]
    rotated = start_scale * (samples @ rot(theta0).T)
    best = None
    corners = ((1, 1), (1, -1), (-1, 1), (-1, -1))  # snap one plan corner to a footprint corner
    if east_only:
        east, north = grid_axes(grid_bearing)
        corners = (east + north, east - north)
    for corner in corners:
        k = np.array(corner, float)
        shift = fp_xy[np.argmax(fp_xy @ k)] - rotated[np.argmax(rotated @ k)]
        x0 = np.array([theta0, np.log(start_scale), *shift])
        simplex = np.vstack([x0, x0 + np.diag([np.radians(2), 0.02, 3.0, 3.0])])
        res = minimize(cost, x0, method="Nelder-Mead",
                       options={"xatol": 1e-4, "fatol": 1e-5, "maxiter": 4000, "initial_simplex": simplex})
        if best is None or res.fun < best.fun:
            best = res
    th, log_s, tx, ty = best.x
    pl = Placement(th, float(np.exp(log_s)), (tx, ty))
    return pl, fit_quality(pl, samples, footprint, theta0, best.fun)


def grid_axes(grid_bearing) -> tuple[np.ndarray, np.ndarray]:
    """Unit vectors of street-grid east and north in State Plane axes."""
    g = np.radians(grid_bearing)
    return np.array([np.cos(g), -np.sin(g)]), np.array([np.sin(g), np.cos(g)])


def east_wall(points, east) -> float | None:
    """Grid-east position of the easternmost long straight run of outline (LONG_WALL_FT of it
    within 1.5 ft), which skips stairs and bays that stand out from the wall."""
    u = points @ east
    for x in np.sort(u)[::-1]:
        near = u[np.abs(u - x) <= 1.5]
        if len(near) * SAMPLE_FT >= LONG_WALL_FT:
            return float(np.median(near))
    return None


def row_middle(plan, pl, north, pattern=None) -> float | None:
    """Grid-north position of the middle of a plan's row of room labels (those matching pattern,
    or every bedroom with a printed size)."""
    pts = [r["label_center_pt"] for r in plan["rooms"] if r.get("label_center_pt") and
           (re.match(pattern, r.get("room") or "") if pattern
            else r.get("label_sf") and (r.get("type") or "").upper() not in ("LVNG", "LIVING"))]
    if len(pts) < 4:
        return None
    v = pl.apply(plan_to_ft(pts, plan["pt_per_ft"])) @ north
    return float((v.min() + v.max()) / 2)


def similarity(a: np.ndarray, b: np.ndarray) -> Placement:
    """Least-squares turn, scale and shift (no mirroring) that takes points a onto points b."""
    ma, mb = a.mean(0), b.mean(0)
    u, sv, vt = np.linalg.svd((b - mb).T @ (a - ma))
    d = float(np.sign(np.linalg.det(u @ vt)))
    r = u @ np.diag([1.0, d]) @ vt
    scale = float((sv * [1.0, d]).sum() / ((a - ma) ** 2).sum())
    return Placement(float(np.arctan2(r[1, 0], r[0, 0])), scale, mb - scale * r @ ma)


def room_centres(plan: dict, prefix: str) -> dict[str, np.ndarray]:
    """Plan-feet centre of each room, by its number without the floor's prefix ("1322" on floor 13: "22")."""
    out = {}
    for room in plan["rooms"]:
        no = str(room.get("room") or "")
        if "polygon_pt" in room and prefix and no.startswith(prefix) and len(no) > len(prefix):
            c = Polygon(plan_to_ft(room["polygon_pt"], plan["pt_per_ft"])).buffer(0).centroid
            if not c.is_empty:
                out[no[len(prefix):]] = np.array([c.x, c.y])
    return out


def line_up_stack(centres: dict, fits: dict) -> dict:
    """Floors that sit apart from the floors with their layout, and where to put them instead.

    The footprint cannot tell where a floor narrower than it belongs, so each floor is fitted a little
    differently. Room 22 is above room 22, though: floors whose same-numbered rooms match after a turn,
    scale and shift share a layout, and a floor that sits apart from the others is put on their rooms.
    centres: floor -> {room number ending: plan-feet centre}; fits: floor -> (Placement, quality).
    Returns floor -> (Placement, feet its rooms were off, feet they are off now, the floors it was lined up with).
    """
    def median_gap(pl, pts, target) -> float:
        return float(np.median(np.linalg.norm(pl.apply(pts) - target, axis=1)))

    def same_layout(a, b) -> bool:
        keys = sorted(centres[a].keys() & centres[b].keys())
        if len(keys) < STACK_MIN_ROOMS:
            return False
        pa, pb = (np.array([centres[f][k] for k in keys]) for f in (a, b))
        pl = similarity(pa, pb)
        return abs(pl.scale - 1) <= STACK_SCALE_CHANGE and median_gap(pl, pa, pb) <= STACK_FIT_FT

    floors = [f for f in fits if len(centres.get(f, {})) >= STACK_MIN_ROOMS]
    placed = {f: dict(zip(centres[f], fits[f][0].apply(np.array(list(centres[f].values()))))) for f in floors}
    moved = {}
    for f in floors:
        peers = [g for g in floors if g != f and same_layout(f, g)]
        if len(peers) < 2:
            continue
        keys, target = [], []
        for k in centres[f]:
            at = [placed[g][k] for g in [f] + peers if k in placed[g]]
            if len(at) >= 3:
                keys.append(k)
                target.append(np.median(at, axis=0))
        if len(keys) < STACK_MIN_ROOMS:
            continue
        pts, target = np.array([centres[f][k] for k in keys]), np.array(target)
        old = fits[f][0]
        off = median_gap(old, pts, target)
        if off <= STACK_OFF_FT:
            continue
        new = similarity(pts, target)
        turn = (np.degrees(new.theta - old.theta) + 180) % 360 - 180
        left = median_gap(new, pts, target)
        if left <= STACK_FIT_FT and abs(new.scale / old.scale - 1) <= STACK_SCALE_CHANGE and abs(turn) <= STACK_TURN_DEG:
            moved[f] = (new, off, left, peers)
    return moved


def assumed_window(edges: list[dict], outside) -> tuple[dict, float, float] | None:
    """(edge, start_ft, end_ft) of a window assumed for a room that shows none.

    edges: the room's edges, each with map points "a" and "b" and outward normal "n".
    outside: boundary of the floor (outer walls and courtyards) in map feet.
    """
    usable = [e for e in edges if e["length_ft"] >= 3.0 and np.any(e["n"])]
    ext = [e for e in usable if e["exterior"]]
    if ext:
        e = max(ext, key=lambda e: e["length_ft"])
    else:
        best = None
        for e in usable:
            mid = (e["a"] + e["b"]) / 2
            ray = LineString([mid, mid + e["n"] * ASSUMED_REACH_FT])
            if ray.intersects(outside):
                d = Point(mid).distance(ray.intersection(outside))
                if best is None or d < best[0]:
                    best = (d, e)
        if best is None:
            return None
        e = best[1]
    w = min(ASSUMED_WINDOW_FT, 0.6 * e["length_ft"])
    return e, (e["length_ft"] - w) / 2, (e["length_ft"] + w) / 2


def level_of(plan: dict) -> float:
    """Storey number of a plan for heights: its floor number, or its level if it has one (mezzanines)."""
    return plan.get("level", int(plan["floor"]) if str(plan["floor"]).isdigit() else 0)


def to_lonlat(xy: np.ndarray) -> list[list[float]]:
    lon, lat = TO_LONLAT.transform(xy[:, 0], xy[:, 1])
    return [[round(a, 7), round(b, 7)] for a, b in zip(lon, lat)]


def bearing_of(origin_ft, direction_ft) -> float:
    """True-north azimuth of a direction given in State Plane feet."""
    end = origin_ft + 10.0 * direction_ft / np.linalg.norm(direction_ft)
    (lo0, lo1), (la0, la1) = TO_LONLAT.transform([origin_ft[0], end[0]], [origin_ft[1], end[1]])
    az, _, _ = GEOD.inv(lo0, la0, lo1, la1)
    return round(az % 360, 1)


class Surroundings:
    """Neighbour buildings (with absolute roof elevations) and street centerlines, in feet."""

    def __init__(self, neighbors, streets, own_ground):
        self.geoms, self.tops, self.bins = [], [], []
        for f in neighbors:
            p = f["properties"]
            if not p.get("height_roof"):
                continue
            self.geoms.append(lonlat_to_ft(shape(f["geometry"])))
            self.tops.append((p.get("ground_elevation") or own_ground) + p["height_roof"])
            self.bins.append(p.get("bin"))
        self.tree = shapely.STRtree(self.geoms)
        self.streets = [(lonlat_to_ft(shape(f["geometry"])), f["properties"].get("stname_label"))
                        for f in streets if f["properties"].get("rw_type") in ("1", None)]

    def outlook(self, origin, direction, own_pieces, window_elev) -> dict:
        """own_pieces: [(polygon, roof elevation)] for the hall's stacked plan floors."""
        d = direction / np.linalg.norm(direction)
        ray = LineString([origin, origin + d * OUTLOOK_FT])
        o = Point(origin)
        obstacles = []  # (distance ft, roof elevation, bin, same building)
        for i in self.tree.query(ray, predicate="intersects"):
            obstacles.append((o.distance(ray.intersection(self.geoms[i])), self.tops[i], self.bins[i], False))
        for poly, top in own_pieces:
            inter = ray.intersection(poly)
            for g in getattr(inter, "geoms", [inter]):
                if not g.is_empty and o.distance(g) > OWN_WALL_FT:
                    obstacles.append((o.distance(g), top, None, True))

        def describe(ob):
            rise = ob[1] - window_elev
            return {"same_building": ob[3], "bin": ob[2], "distance_ft": round(ob[0], 1),
                    "roof_above_window_ft": round(rise, 1),
                    "angle_deg": round(float(np.degrees(np.arctan2(rise, ob[0]))), 1)}

        nearest = min(obstacles, default=None)
        highest = max(obstacles, key=lambda ob: np.arctan2(ob[1] - window_elev, ob[0]), default=None)
        blocked_at = min((ob[0] for ob in obstacles if ob[1] > window_elev), default=OUTLOOK_FT)
        street = None
        for geom, name in self.streets:
            if ray.intersects(geom):
                dist = o.distance(ray.intersection(geom))
                if dist < blocked_at and (street is None or dist < street[0]):
                    street = (dist, name)
        return {
            "faces_street": street[1] if street else None,
            "street_centerline_distance_ft": round(street[0], 1) if street else None,
            "horizon_angle_deg": describe(highest)["angle_deg"] if highest else None,
            "horizon_obstacle": describe(highest) if highest else None,
            "nearest_building": describe(nearest) if nearest else None,
        }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hall", required=True)
    ap.add_argument("--plan-north", choices=PLAN_NORTH,
                    help="which way the NORTH arrow points on the plan page (default: from halls.py)")
    ap.add_argument("--grid-bearing", type=float, default=29.0,
                    help="true bearing of Manhattan street-grid north (default 29)")
    args = ap.parse_args()
    cfg = HALLS.get(args.hall, {})
    lines_style = cfg.get("style") == "lines"
    plan_north = args.plan_north or cfg.get("plan_north")
    if not plan_north:
        print("no --plan-north given and none in halls.py", file=sys.stderr)
        return 1

    base = REPO / "data" / "geo" / args.hall
    building = json.loads((base / "building.json").read_text())
    footprint = shape(building["outline_ft_epsg2263"])
    if footprint.geom_type == "MultiPolygon":
        footprint = max(footprint.geoms, key=lambda g: g.area)
    roof = building["footprint"]["height_roof"]
    ground = building["footprint"]["ground_elevation"]
    floors_total = float(cfg.get("floors") or (building.get("pluto") or {}).get("numfloors") or 0)
    if not floors_total:
        print("no storey count in halls.py or PLUTO; cannot estimate heights", file=sys.stderr)
        return 1
    ftf = roof / floors_total
    neighbors = json.loads((base / "neighbors.geojson").read_text())["features"]
    also = set(cfg.get("also_bins", []))  # other footprint pieces of this hall
    for f in [f for f in neighbors if f["properties"].get("bin") in also]:
        footprint = footprint.union(lonlat_to_ft(shape(f["geometry"])).buffer(0.5)).buffer(-0.5)
        if footprint.geom_type == "MultiPolygon":
            footprint = max(footprint.geoms, key=lambda g: g.area)
    neighbors = adjust_neighbors(args.hall, [f for f in neighbors if f["properties"].get("bin") not in also])
    streets = json.loads((base / "streets.geojson").read_text())["features"]
    around = Surroundings(neighbors, streets, ground)

    plans = [json.loads(Path(path).read_text()) for path in sorted(glob.glob(str(base / "plans" / "floor_*.json")))]
    sheets = {sh["floor"]: sh for sh in (plan_sheets(args.hall) if args.hall in HALLS else [])}
    by_rows = lambda plan: sheets.get(plan["floor"], {}).get("place") == "rows"  # lined up with the fitted floors
    rings_of = lambda plan: [plan_to_ft(r, plan["pt_per_ft"]) for r in plan.get("outline_blocks_pt", [plan["outline_pt"]])]

    def fit_floor(plan, limits, turn=None, start_scale=1.0):
        return fit(rings_of(plan), footprint, PLAN_NORTH[plan_north], args.grid_bearing, limits,
                   turn or (LINES_TURN_DEG if lines_style else MAX_TURN_DEG), east_only=cfg.get("fit_side") == "east",
                   start_scale=start_scale)

    fitted = [plan for plan in plans if not by_rows(plan)]
    fits = {plan["floor"]: fit_floor(plan, LINES_SCALE if lines_style else None) for plan in fitted}
    agreed = None
    if lines_style and cfg.get("fit_consensus"):  # every drawing shows the same block: one scale, square to the grid
        best = min(q["cost"] for _, q in fits.values())
        agreed = float(np.median([q["scale_vs_square_footage"] for _, q in fits.values() if q["cost"] <= CONSENSUS_COST * best]))
        limits = (agreed * (1 - CONSENSUS_SPREAD), agreed * (1 + CONSENSUS_SPREAD))
        print(f"hall scale vs square footage: {agreed:.3f}, the median of the best first fits")
        fits = {plan["floor"]: fit_floor(plan, limits, CONSENSUS_TURN_DEG, agreed) for plan in fitted}
    elif lines_style:  # one drafting convention per hall: refit every floor near the scale the good fits agree on
        free = [q for _, q in fits.values()  # fits that did not stop at a scale limit
                if LINES_SCALE[0] * 1.01 < q["scale_vs_square_footage"] < LINES_SCALE[1] * 0.99]
        best = max((q["share_of_outline_on_footprint_edges"] for q in free), default=0.0)
        good = [q["scale_vs_square_footage"] for q in free
                if q["share_of_outline_on_footprint_edges"] >= max(GOOD_FIT, best - 0.05)]
        agreed = float(np.median(good)) if good else LINES_TYPICAL_SCALE
        limits = (agreed * (1 - HALL_SCALE_SPREAD), agreed * (1 + HALL_SCALE_SPREAD))
        print(f"hall scale vs square footage: {agreed:.3f} from {len(good)} well-fitting floors"
              + ("" if good else " (none: typical value used)"))
        fits = {plan["floor"]: fit_floor(plan, limits) for plan in fitted}
    samples_of = lambda plan: np.vstack([sample_ring(r, SAMPLE_FT) for r in rings_of(plan)])
    theta0 = north_arrow_theta(PLAN_NORTH[plan_north], args.grid_bearing)
    if lines_style:  # floors with the same layout stand on each other
        prefix_of = lambda plan: (sheets.get(plan["floor"], {}).get("prefix")
                                  or (str(int(plan["floor"])) if str(plan["floor"]).isdigit() else str(plan["floor"])))
        moved = line_up_stack({plan["floor"]: room_centres(plan, prefix_of(plan)) for plan in fitted}, fits)
        for plan in fitted:
            if plan["floor"] in moved:
                pl, off, left, peers = moved[plan["floor"]]
                print(f"floor {plan['floor']}: rooms sat {off:.1f} ft from the same rooms on floors {' '.join(peers)}; "
                      f"lined up with them (now {left:.1f} ft)")
                fits[plan["floor"]] = (pl, {**fit_quality(pl, samples_of(plan), footprint, theta0),
                                            "placed_by": "lined up with the same rooms on the floors with this layout"})
    if any(by_rows(plan) for plan in plans):
        # Drawings the footprint cannot place (East Campus townhouses): same scale and rotation as the
        # fitted floors, their east block's long east wall on the fitted floors', and their row of
        # east-block rooms centred on the fitted floors' row.
        east, north = grid_axes(args.grid_bearing)
        theta = float(np.median([pl.theta for pl, _ in fits.values()]))
        scale = agreed or float(np.median([pl.scale for pl, _ in fits.values()]))
        walls = [east_wall(fits[plan["floor"]][0].apply(samples_of(plan)), east) for plan in fitted]
        rows = [row_middle(plan, fits[plan["floor"]][0], north) for plan in fitted if sheets.get(plan["floor"], {}).get("rows_ref")]
        wall_ref = float(np.median([w for w in walls if w is not None]))
        row_ref = float(np.median([r for r in rows if r is not None]))
        for plan in plans:
            if not by_rows(plan):
                continue
            sh = sheets[plan["floor"]]
            samples = samples_of(plan)
            if sh.get("fit_x"):  # the part of the page width the east block lies in
                x0, x1 = (v * plan["page_size_pt"][0] / plan["pt_per_ft"] for v in sh["fit_x"])
                samples = samples[(samples[:, 0] >= x0) & (samples[:, 0] <= x1)]
            pl = Placement(theta, scale, (0.0, 0.0))
            wall, row = east_wall(pl.apply(samples), east), row_middle(plan, pl, north, sh.get("rows"))
            if wall is None or row is None:
                print(f"floor {plan['floor']}: cannot be lined up (no long east wall or too few room labels)", file=sys.stderr)
                return 1
            pl = Placement(theta, scale, (wall_ref - wall) * east + (row_ref - row) * north)
            fits[plan["floor"]] = (pl, {**fit_quality(pl, samples, footprint, theta0),
                                        "placed_by": "east wall and room row lined up with the fitted floors"})
    fits = [fits[plan["floor"]] for plan in plans]
    placed = []
    for plan, (pl, quality) in zip(plans, fits):
        s = plan["pt_per_ft"]
        print(f"floor {plan['floor']}: {quality}")
        outline = pl.apply(plan_to_ft(plan["outline_pt"], s))
        courts = [pl.apply(plan_to_ft(c, s)) for c in plan.get("courtyards_pt", [])]
        more = [pl.apply(plan_to_ft(r, s)) for r in plan.get("outline_blocks_pt", [])[1:]]
        placed.append((plan, pl, quality, outline, courts, more))
    top_plan = max(level_of(p) for p, *_ in placed)
    whole = lambda outline, courts, more: shapely.unary_union(
        [Polygon(outline, courts).buffer(0)] + [Polygon(r).buffer(0) for r in more])

    def solid(outline, courts, more):
        """The floor as an obstacle. A plan that shows the roof of the floors below (Hogan floor 7) leaves
        a thin strip between that roof, read as a courtyard, and the outline; the strip is not a wall."""
        g = whole(outline, courts, more)
        if not (lines_style and courts):
            return g
        w = COURT_SLIVER_FT
        return g.buffer(-w, join_style="mitre").buffer(w, join_style="mitre").intersection(g).buffer(0)

    def rings_lonlat(g) -> list:
        return [to_lonlat(np.array(r.coords)[:-1]) for r in [g.exterior, *g.interiors]]

    own_pieces = [(solid(outline, courts, more),
                   ground + (roof if level_of(plan) == top_plan else level_of(plan) * ftf))
                  for plan, _, _, outline, courts, more in placed]

    room_feats, window_feats, floor_feats, georef = [], [], [], {}
    for plan, pl, quality, outline, courts, more in placed:
        s, floor = plan["pt_per_ft"], plan["floor"]
        n = level_of(plan)
        georef[floor] = {"theta_rad": pl.theta, "scale": pl.scale, "t_ft": pl.t.tolist(), **quality}
        floor_elev = (n - 1) * ftf
        window_elev = ground + floor_elev + WINDOW_CENTER_FT
        heights = {
            "floor_to_floor_ft_est": round(ftf, 2),
            "floor_above_ground_ft_est": round(floor_elev, 1),
            "window_center_above_ground_ft_est": round(floor_elev + WINDOW_CENTER_FT, 1),
        }
        floor_edge = whole(outline, courts, more).boundary
        first = [to_lonlat(outline)] + [to_lonlat(c) for c in courts]
        geometry = ({"type": "MultiPolygon", "coordinates": [first] + [[to_lonlat(r)] for r in more]}
                    if more else {"type": "Polygon", "coordinates": first})
        if lines_style and courts:  # as an obstacle (sunlight.py reads this file), without court-edge strips
            parts = [g for g in getattr(solid(outline, courts, more), "geoms", [solid(outline, courts, more)])
                     if g.geom_type == "Polygon" and not g.is_empty]
            geometry = {"type": "MultiPolygon", "coordinates": [rings_lonlat(g) for g in parts]}
        floor_feats.append({"type": "Feature",
                            "geometry": geometry,
                            "properties": {"hall": args.hall, "floor": n, "floor_label": floor, **quality}})

        for room in plan["rooms"] + [{**sp, "kind": "space"} for sp in plan["spaces"]]:
            if "polygon_pt" not in room:
                continue
            poly = pl.apply(plan_to_ft(room["polygon_pt"], s))
            windows, placed_edges = [], []
            for e in room.get("edges", []):
                a = pl.apply(plan_to_ft([e["a_pt"]], s))[0]
                b = pl.apply(plan_to_ft([e["b_pt"]], s))[0]
                nrm = pl.direction(np.array([e["outward_normal_plan"][0], -e["outward_normal_plan"][1]]))
                placed_edges.append({**e, "a": a, "b": b, "n": nrm, "found": e["windows_ft"] if e["exterior"] else []})
            source = "plan drawing" if any(e["found"] for e in placed_edges) else None
            if source is None and lines_style and room.get("kind") != "space":
                guess = assumed_window(placed_edges, floor_edge)
                if guess:
                    guess[0]["found"] = [[guess[1], guess[2]]]
                    source = "assumed"
            for e in placed_edges:
                if not e["found"]:
                    continue
                a, b, nrm = e["a"], e["b"], e["n"]
                u = (b - a) / np.linalg.norm(b - a)
                brg = bearing_of((a + b) / 2, nrm)
                for t0, t1 in e["found"]:
                    p, q = a + u * t0 * pl.scale, a + u * min(t1, e["length_ft"]) * pl.scale
                    w = {"bearing_deg": brg, "facing": compass(brg), "width_ft": round(float(np.linalg.norm(q - p)), 1),
                         **around.outlook((p + q) / 2, nrm, own_pieces, window_elev)}
                    if source == "assumed":
                        w["assumed"] = True
                    windows.append(w)
                    window_feats.append({"type": "Feature",
                                         "geometry": {"type": "LineString", "coordinates": to_lonlat(np.array([p, q]))},
                                         "properties": {"hall": args.hall, "floor": n, "floor_label": floor,
                                                        "room": room.get("room"), **w,
                                                        "center_above_ground_ft_est": heights["window_center_above_ground_ft_est"]}})
            main_w = max(windows, key=lambda w: w["width_ft"]) if windows else None
            props = {
                "hall": args.hall, "floor": n, "floor_label": floor, "kind": room.get("kind", "room"),
                "room": room.get("room") or room.get("name"), "type": room.get("type"),
                "label_sf": room.get("label_sf"), "measured_sf": room.get("measured_sf"),
                "map_area_sf": round(Polygon(poly).area, 1),
                "area_error_pct": room.get("area_error_pct"), "status": room.get("status", "ok"),
                "window_count": len(windows),
                "windows_source": source,
                "window_facings": sorted({w["facing"] for w in windows}),
                "main_window_bearing_deg": main_w["bearing_deg"] if main_w else None,
                "main_window_facing": main_w["facing"] if main_w else None,
                "main_window_faces_street": main_w["faces_street"] if main_w else None,
                "main_window_horizon_angle_deg": main_w["horizon_angle_deg"] if main_w else None,
                "windows": windows, **heights,
                "source_file": plan["source_file"],
                "estimated": "outline from the official plan placed on the NYC footprint; "
                             "heights from roof height / floors; "
                             + ("window assumed in the middle of the longest outside wall" if source == "assumed"
                                else "windows detected from plan drawing"),
            }
            room_feats.append({"type": "Feature", "properties": props,
                               "geometry": {"type": "Polygon", "coordinates": [to_lonlat(poly)]}})

        draw_check(base / f"check_floor_{floor}.png", footprint, around, outline, courts, n, room_feats)

    fc = lambda feats: {"type": "FeatureCollection", "features": feats}
    (base / "rooms.geojson").write_text(json.dumps(fc(room_feats)) + "\n")
    (base / "windows.geojson").write_text(json.dumps(fc(window_feats)) + "\n")
    (base / "floors.geojson").write_text(json.dumps(fc(floor_feats)) + "\n")
    (base / "georef.json").write_text(json.dumps({"plan_north": plan_north, "grid_bearing": args.grid_bearing,
                                                  "storeys": floors_total, "floor_to_floor_ft_est": round(ftf, 3),
                                                  "floors": georef}, indent=1) + "\n")
    rooms_only = [f for f in room_feats if f["properties"]["kind"] == "room"]
    print(f"\n{len(rooms_only)} rooms, {len(window_feats)} windows -> {base.relative_to(REPO)}/rooms.geojson, windows.geojson")
    return 0


def draw_check(path, footprint, around, outline, courts, n, room_feats):
    fig, ax = plt.subplots(figsize=(9, 9))
    minx, miny, maxx, maxy = footprint.bounds
    pad = 140
    ax.set_xlim(minx - pad, maxx + pad)
    ax.set_ylim(miny - pad, maxy + pad)
    for g, top in zip(around.geoms, around.tops):
        for p in (g.geoms if g.geom_type == "MultiPolygon" else [g]):
            ax.fill(*p.exterior.xy, color="#dddddd", lw=0)
            c = p.representative_point()
            ax.text(c.x, c.y, f"{top:.0f}", fontsize=6, ha="center", color="#666", clip_on=True)
    for geom, name in around.streets:
        for ln in (geom.geoms if geom.geom_type == "MultiLineString" else [geom]):
            ax.plot(*ln.xy, color="#9ecae1", lw=0.8)
            m = ln.interpolate(0.5, normalized=True)
            ax.text(m.x, m.y, name or "", fontsize=6, color="#3182bd", clip_on=True)
    ax.plot(*footprint.exterior.xy, color="black", lw=1.5, label="NYC footprint")
    ax.plot(*np.vstack([outline, outline[:1]]).T, color="#1f77b4", lw=1.0, label=f"floor {n} plan outline")
    for c in courts:
        ax.plot(*np.vstack([c, c[:1]]).T, color="#1f77b4", lw=0.8, ls="--")
    for f in room_feats:
        p = f["properties"]
        if p["floor"] != n or p["kind"] != "room":
            continue
        xy = np.column_stack(TO_FT.transform(*np.array(f["geometry"]["coordinates"][0]).T))
        ax.fill(*xy.T, color="#c6dbef" if p["status"] == "ok" else "#fcbba1", lw=0.4, ec="#6baed6")
        for w in p["windows"]:
            c = Polygon(xy).centroid
            blocked = (w["horizon_angle_deg"] or -90) > 20
            ax.annotate("", xy=(c.x + 10 * np.sin(np.radians(w["bearing_deg"])),
                                c.y + 10 * np.cos(np.radians(w["bearing_deg"]))), xytext=(c.x, c.y),
                        arrowprops=dict(arrowstyle="->", color="#de2d26" if blocked else "#31a354", lw=0.9))
    ax.set_aspect("equal")
    label = path.stem.replace("check_floor_", "")  # the plan's own floor name where it is not the storey number
    name = n if label.isdigit() and int(label) == n else f"{label} (storey {n:g})"
    ax.set_title(f"Floor {name}: plan on NYC footprint. Arrows = window directions "
                 f"(red: a building rises >20 deg above the window). Grey numbers = roof elevation, ft", fontsize=8)
    ax.legend(loc="lower left", fontsize=7)
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())
