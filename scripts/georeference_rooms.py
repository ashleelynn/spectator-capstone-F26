#!/usr/bin/env python3
"""Place extracted floor plans on the map and work out what each window faces.

    .venv/bin/python -I scripts/georeference_rooms.py --hall broadway --plan-north left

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
then refined so the plan's outer walls lie on the NYC footprint edges. Plan edges
inside the footprint (where the hall joins another building) count only up to
TRUNCATE_FT, so they do not pull the fit.

Window outlook: from the middle of each window a line runs outward OUTLOOK_FT. Every
building it crosses is an obstacle: neighbours (NYC roof height + ground elevation)
and the hall itself, stacked from its own plan floors. Each plan floor's outline rises
to the top of that floor; the highest plan floor rises to the footprint roof. A floor
without a plan is assumed to match the plan floor above it. Per window this gives the highest
obstruction angle along that one line (horizon_angle_deg, degrees above level; negative
means everything that way is lower than the window; a narrow obstacle straight ahead,
such as a bay window, counts fully), the nearest building, and the
first street crossed before anything taller than the window. Parts of the NYC
footprint that no plan floor covers (Broadway's narrow wing to W 114 St) are not
obstacles: the plans show floor-3 windows facing them, so they must be lower.

Heights are estimates: floor-to-floor height = footprint roof height / PLUTO floors,
floor n starts (n - 1) floor-to-floor heights above the ground, and a window's centre
is assumed WINDOW_CENTER_FT above its floor. Ceiling height is not in the data.
Bearings are true-north azimuths in degrees (0 = N, 90 = E).
"""
from __future__ import annotations

import argparse
import glob
import json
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
TO_LONLAT = Transformer.from_crs("EPSG:2263", "EPSG:4326", always_xy=True)
TO_FT = Transformer.from_crs("EPSG:4326", "EPSG:2263", always_xy=True)
GEOD = Geod(ellps="WGS84")
TRUNCATE_FT = 5.0
SAMPLE_FT = 1.0
MAX_TURN_DEG = 20.0
MAX_SCALE_CHANGE = 0.10
WINDOW_CENTER_FT = 5.0
OUTLOOK_FT = 600.0
OWN_WALL_FT = 3.0  # hall surfaces nearer than this are the window's own wall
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


def fit(outline_ft, footprint, plan_north, grid_bearing) -> tuple[Placement, dict]:
    samples = sample_ring(outline_ft, SAMPLE_FT)
    boundary = footprint.boundary
    g = np.radians(grid_bearing)
    theta0 = np.arctan2(np.cos(g), np.sin(g)) - np.arctan2(plan_north[1], plan_north[0])
    max_turn, max_log_s = np.radians(MAX_TURN_DEG), np.log(1 + MAX_SCALE_CHANGE)

    def cost(params):
        th, log_s, tx, ty = params
        penalty = 1e3 * (max(0.0, abs(th - theta0) - max_turn) + max(0.0, abs(log_s) - max_log_s))
        P = Placement(th, np.exp(log_s), (tx, ty)).apply(samples)
        d = shapely.distance(boundary, shapely.points(P))
        outside = ~shapely.contains_xy(footprint, P[:, 0], P[:, 1])
        return float(np.mean(np.minimum(d, TRUNCATE_FT)) + np.mean(np.where(outside, d, 0.0)) + penalty)

    fp_xy = np.array(footprint.exterior.coords)[:-1]
    rotated = samples @ rot(theta0).T
    best = None
    for corner in ((1, 1), (1, -1), (-1, 1), (-1, -1)):  # snap one plan corner to a footprint corner
        k = np.array(corner, float)
        shift = fp_xy[np.argmax(fp_xy @ k)] - rotated[np.argmax(rotated @ k)]
        x0 = np.array([theta0, 0.0, *shift])
        simplex = np.vstack([x0, x0 + np.diag([np.radians(2), 0.02, 3.0, 3.0])])
        res = minimize(cost, x0, method="Nelder-Mead",
                       options={"xatol": 1e-4, "fatol": 1e-5, "maxiter": 4000, "initial_simplex": simplex})
        if best is None or res.fun < best.fun:
            best = res
    th, log_s, tx, ty = best.x
    pl = Placement(th, float(np.exp(log_s)), (tx, ty))
    d = shapely.distance(boundary, shapely.points(pl.apply(samples)))
    on_edge = d[d < TRUNCATE_FT]
    return pl, {
        "cost": round(float(best.fun), 3),
        "rotation_vs_north_arrow_deg": round(float((np.degrees(th - theta0) + 180) % 360 - 180), 2),
        "scale_vs_square_footage": round(pl.scale, 4),
        "share_of_outline_on_footprint_edges": round(float(len(on_edge) / len(d)), 3),
        "median_distance_to_footprint_edge_ft": round(float(np.median(on_edge)), 2) if len(on_edge) else None,
    }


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
    ap.add_argument("--plan-north", choices=PLAN_NORTH, required=True,
                    help="which way the NORTH arrow points on the plan page")
    ap.add_argument("--grid-bearing", type=float, default=29.0,
                    help="true bearing of Manhattan street-grid north (default 29)")
    args = ap.parse_args()

    base = REPO / "data" / "geo" / args.hall
    building = json.loads((base / "building.json").read_text())
    footprint = shape(building["outline_ft_epsg2263"])
    if footprint.geom_type == "MultiPolygon":
        footprint = max(footprint.geoms, key=lambda g: g.area)
    roof = building["footprint"]["height_roof"]
    ground = building["footprint"]["ground_elevation"]
    floors_total = float((building.get("pluto") or {}).get("numfloors") or 0)
    if not floors_total:
        print("PLUTO has no floor count for this lot; cannot estimate heights", file=sys.stderr)
        return 1
    ftf = roof / floors_total
    neighbors = json.loads((base / "neighbors.geojson").read_text())["features"]
    streets = json.loads((base / "streets.geojson").read_text())["features"]
    around = Surroundings(neighbors, streets, ground)

    placed = []
    for path in sorted(glob.glob(str(base / "plans" / "floor_*.json"))):
        plan = json.loads(Path(path).read_text())
        s = plan["pt_per_ft"]
        pl, quality = fit(plan_to_ft(plan["outline_pt"], s), footprint,
                          PLAN_NORTH[args.plan_north], args.grid_bearing)
        print(f"floor {plan['floor']}: {quality}")
        outline = pl.apply(plan_to_ft(plan["outline_pt"], s))
        courts = [pl.apply(plan_to_ft(c, s)) for c in plan.get("courtyards_pt", [])]
        placed.append((plan, pl, quality, outline, courts))
    top_plan = max(int(p["floor"]) for p, *_ in placed)
    own_pieces = [(Polygon(outline, courts).buffer(0),
                   ground + (roof if int(plan["floor"]) == top_plan else int(plan["floor"]) * ftf))
                  for plan, _, _, outline, courts in placed]

    room_feats, window_feats, floor_feats, georef = [], [], [], {}
    for plan, pl, quality, outline, courts in placed:
        s, floor = plan["pt_per_ft"], plan["floor"]
        n = int(floor)
        georef[floor] = {"theta_rad": pl.theta, "scale": pl.scale, "t_ft": pl.t.tolist(), **quality}
        floor_elev = (n - 1) * ftf
        window_elev = ground + floor_elev + WINDOW_CENTER_FT
        heights = {
            "floor_to_floor_ft_est": round(ftf, 2),
            "floor_above_ground_ft_est": round(floor_elev, 1),
            "window_center_above_ground_ft_est": round(floor_elev + WINDOW_CENTER_FT, 1),
        }
        floor_feats.append({"type": "Feature",
                            "geometry": {"type": "Polygon",
                                         "coordinates": [to_lonlat(outline)] + [to_lonlat(c) for c in courts]},
                            "properties": {"hall": args.hall, "floor": n, **quality}})

        for room in plan["rooms"] + [{**sp, "kind": "space"} for sp in plan["spaces"]]:
            if "polygon_pt" not in room:
                continue
            poly = pl.apply(plan_to_ft(room["polygon_pt"], s))
            windows = []
            for e in room.get("edges", []):
                if not e["exterior"] or not e["windows_ft"]:
                    continue
                a = pl.apply(plan_to_ft([e["a_pt"]], s))[0]
                b = pl.apply(plan_to_ft([e["b_pt"]], s))[0]
                nrm = pl.direction(np.array([e["outward_normal_plan"][0], -e["outward_normal_plan"][1]]))
                u = (b - a) / np.linalg.norm(b - a)
                brg = bearing_of((a + b) / 2, nrm)
                for t0, t1 in e["windows_ft"]:
                    p, q = a + u * t0 * pl.scale, a + u * min(t1, e["length_ft"]) * pl.scale
                    w = {"bearing_deg": brg, "facing": compass(brg), "width_ft": round(float(np.linalg.norm(q - p)), 1),
                         **around.outlook((p + q) / 2, nrm, own_pieces, window_elev)}
                    windows.append(w)
                    window_feats.append({"type": "Feature",
                                         "geometry": {"type": "LineString", "coordinates": to_lonlat(np.array([p, q]))},
                                         "properties": {"hall": args.hall, "floor": n, "room": room.get("room"), **w,
                                                        "center_above_ground_ft_est": heights["window_center_above_ground_ft_est"]}})
            main_w = max(windows, key=lambda w: w["width_ft"]) if windows else None
            props = {
                "hall": args.hall, "floor": n, "kind": room.get("kind", "room"),
                "room": room.get("room") or room.get("name"), "type": room.get("type"),
                "label_sf": room.get("label_sf"), "measured_sf": room.get("measured_sf"),
                "map_area_sf": round(Polygon(poly).area, 1),
                "area_error_pct": room.get("area_error_pct"), "status": room.get("status", "ok"),
                "window_count": len(windows),
                "window_facings": sorted({w["facing"] for w in windows}),
                "main_window_bearing_deg": main_w["bearing_deg"] if main_w else None,
                "main_window_facing": main_w["facing"] if main_w else None,
                "main_window_faces_street": main_w["faces_street"] if main_w else None,
                "main_window_horizon_angle_deg": main_w["horizon_angle_deg"] if main_w else None,
                "windows": windows, **heights,
                "source_file": plan["source_file"],
                "estimated": "outline from the official plan placed on the NYC footprint; "
                             "heights from roof height / floors; windows detected from plan drawing",
            }
            room_feats.append({"type": "Feature", "properties": props,
                               "geometry": {"type": "Polygon", "coordinates": [to_lonlat(poly)]}})

        draw_check(base / f"check_floor_{floor}.png", footprint, around, outline, courts, n, room_feats)

    fc = lambda feats: {"type": "FeatureCollection", "features": feats}
    (base / "rooms.geojson").write_text(json.dumps(fc(room_feats)) + "\n")
    (base / "windows.geojson").write_text(json.dumps(fc(window_feats)) + "\n")
    (base / "floors.geojson").write_text(json.dumps(fc(floor_feats)) + "\n")
    (base / "georef.json").write_text(json.dumps({"plan_north": args.plan_north, "grid_bearing": args.grid_bearing,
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
    ax.set_title(f"Floor {n}: plan on NYC footprint. Arrows = window directions "
                 f"(red: a building rises >20 deg above the window). Grey numbers = roof elevation, ft", fontsize=8)
    ax.legend(loc="lower left", fontsize=7)
    fig.savefig(path, dpi=130, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())
