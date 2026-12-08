#!/usr/bin/env python3
"""Estimate direct sunlight for every room of a hall from its windows and the buildings around it.

    .venv/bin/python -I scripts/sunlight.py --hall broadway [--year 2026] [--step-min 10]

Reads data/geo/<hall>/building.json, neighbors.geojson, floors.geojson, rooms.geojson and
windows.geojson (from nyc_building_layer.py and georeference_rooms.py). Writes to the same folder:
  rooms_sun.geojson    rooms.geojson plus the sunlight estimates below (rooms only, not
                       lounges or other spaces)
  windows_sun.geojson  each window plus its horizon profile and sun hours
  sun_check.png        lowest, middle and top floors shaded by score, and median equinox
                       sun hours per floor for each side of the building

Method. Every number is a clear-sky estimate.
1. Horizon. From the centre of each window, lines run out OUTLOOK_FT every HORIZON_STEP_DEG,
   from VIEW_HALF_DEG left to VIEW_HALF_DEG right of the way the window faces. In each
   direction the horizon is the steepest angle from the window up to the roof of any
   building the line crosses: NYC footprints with their roof heights, and the hall itself,
   stacked from its placed plan floors (each floor's outline rises to the top of that floor;
   the highest plan floor rises to the footprint roof). Hall surfaces within OWN_WALL_FT
   of the window are its own wall and are skipped.
2. Sun. pvlib solar positions every --step-min minutes through --year, at the hall.
3. A window gets direct sun when the sun is up, within VIEW_HALF_DEG of the way the window
   faces, and higher than the horizon in that direction. A room gets sun when any of its
   windows does.
4. Score. Hours of direct sun on the March equinox, banded by the sunlight-exposure levels
   of EN 17037, the European daylight standard (a clear day between 1 Feb and 21 Mar):
   1 = none, 2 = under 1.5 h, 3 = 1.5-3 h (minimum), 4 = 3-4 h (medium), 5 = 4 h or more (high).

Not modelled: trees, window reveals and frames, glass, clouds and weather, and the error in
the estimated window positions and heights that these numbers are built on.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
import pvlib  # noqa: E402
import shapely  # noqa: E402
from pyproj import Geod  # noqa: E402
from shapely.geometry import shape  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from georeference_rooms import TO_FT, lonlat_to_ft  # noqa: E402
from halls import HALLS, adjust_neighbors  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
GEOD = Geod(ellps="WGS84")
TZ = "America/New_York"
OUTLOOK_FT = 600.0
OWN_WALL_FT = 3.0
VIEW_HALF_DEG = 85.0
HORIZON_STEP_DEG = 2.5
MIN_DIST_FT = 0.5
SCORE_BANDS = [  # (lower bound of equinox sun hours, score, label)
    (4.0, 5, "high (EN 17037: 4 h or more)"),
    (3.0, 4, "medium (EN 17037: 3-4 h)"),
    (1.5, 3, "minimum (EN 17037: 1.5-3 h)"),
    (1e-9, 2, "below the EN 17037 minimum of 1.5 h"),
    (-1.0, 1, "no direct sun on the equinox"),
]


# Chart colours (dataviz reference palette): ordinal blue ramp for scores, categorical slots 1-4.
SCORE_COLORS = {1: "#84b9f3", 2: "#519ced", 3: "#257de0", 4: "#1b64be", 5: "#0e3d7e"}
SIDE_COLORS = ["#257de0", "#f47230", "#f2a600", "#8e5bd0"]  # streets, most rooms first
NO_STREET = ("No street (courtyard or neighbour)", "#00b894")
INK, INK2, RULE = "#191919", "#666666", "#bdbdbd"


def grid_offset_deg(lon: float, lat: float) -> float:
    """Angle to add to a true-north azimuth to get the State Plane grid azimuth."""
    lon2, lat2, _ = GEOD.fwd(lon, lat, 0.0, 100.0)
    (x0, x1), (y0, y1) = TO_FT.transform([lon, lon2], [lat, lat2])
    return float(np.degrees(np.arctan2(x1 - x0, y1 - y0)))


def obstacles(base: Path, building: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Footprints (State Plane ft), roof elevations (ft), and whether each is the hall itself."""
    ground = building["footprint"]["ground_elevation"]
    roof = building["footprint"]["height_roof"]
    georef = json.loads((base / "georef.json").read_text())
    ftf = roof / float(georef.get("storeys") or building["pluto"]["numfloors"])  # same storeys as the room heights
    geoms, tops, own = [], [], []
    also = set(HALLS.get(base.name, {}).get("also_bins", []))  # other footprint pieces of this hall
    for f in adjust_neighbors(base.name, json.loads((base / "neighbors.geojson").read_text())["features"]):
        p = f["properties"]
        if p.get("height_roof") and p.get("bin") not in also:
            geoms.append(lonlat_to_ft(shape(f["geometry"])))
            tops.append((p.get("ground_elevation") or ground) + p["height_roof"])
            own.append(False)
    floors = json.loads((base / "floors.geojson").read_text())["features"]
    top_floor = max(f["properties"]["floor"] for f in floors)
    for f in floors:
        n = f["properties"]["floor"]
        geoms.append(lonlat_to_ft(shape(f["geometry"])).buffer(0))
        tops.append(ground + (roof if n == top_floor else n * ftf))
        own.append(True)
    return np.array(geoms, dtype=object), np.array(tops), np.array(own)


def horizons(origins, bearings, elevs, geoms, tops, own, gamma) -> tuple[np.ndarray, np.ndarray]:
    """Horizon angle (deg above level) per window and direction; -90 where nothing is in the way."""
    offsets = np.arange(-VIEW_HALF_DEG, VIEW_HALF_DEG + 1e-9, HORIZON_STEP_DEG)
    N, K = len(origins), len(offsets)
    ga = np.radians(bearings[:, None] + offsets[None, :] + gamma)
    ends = origins[:, None, :] + OUTLOOK_FT * np.stack([np.sin(ga), np.cos(ga)], axis=-1)
    starts = np.broadcast_to(origins[:, None, :], ends.shape)
    rays = shapely.linestrings(np.stack([starts, ends], axis=2).reshape(-1, 2, 2))
    tree = shapely.STRtree(geoms)
    ri, gi = tree.query(rays, predicate="intersects")
    parts, pidx = shapely.get_parts(shapely.intersection(rays[ri], geoms[gi]), return_index=True)
    ri, gi = ri[pidx], gi[pidx]
    w = ri // K
    d = shapely.distance(shapely.points(origins[w]), parts)
    keep = ~own[gi] | (d > OWN_WALL_FT)
    ang = np.degrees(np.arctan2(tops[gi] - elevs[w], np.maximum(d, MIN_DIST_FT)))
    hz = np.full(N * K, -90.0)
    np.maximum.at(hz, ri[keep], ang[keep])
    return offsets, hz.reshape(N, K)


def sun_positions(lon, lat, elevation_ft, year, step_min) -> pd.DataFrame:
    t = pd.date_range(f"{year}-01-01", f"{year + 1}-01-01", freq=f"{step_min}min", tz=TZ, inclusive="left")
    sp = pvlib.solarposition.get_solarposition(t, lat, lon, altitude=elevation_ft * 0.3048)
    return sp[sp["apparent_elevation"] > 0]


def key_days(sun: pd.DataFrame, lat: float) -> dict:
    """Day of year of the March equinox and both solstices, from the sun's noon height."""
    noon = sun["apparent_elevation"].groupby(sun.index.day_of_year).max()
    march = noon[(noon.index >= 60) & (noon.index <= 100)]
    return {"march_equinox": int((march - (90 - lat)).abs().idxmin()),
            "june_solstice": int(noon.idxmax()), "december_solstice": int(noon.idxmin())}


def intervals(times: pd.DatetimeIndex, step_min: int) -> list[str]:
    out, start, prev = [], None, None
    for t in times:
        if start is None:
            start = t
        elif (t - prev).total_seconds() > step_min * 60 * 1.5:
            out.append(f"{start:%H:%M}-{prev + pd.Timedelta(minutes=step_min):%H:%M}")
            start = t
        prev = t
    if start is not None:
        out.append(f"{start:%H:%M}-{prev + pd.Timedelta(minutes=step_min):%H:%M}")
    return out


def score(hours: float) -> tuple[int, str]:
    for lower, s, label in SCORE_BANDS:
        if hours >= lower:
            return s, label
    return 1, SCORE_BANDS[-1][2]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hall", required=True)
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--step-min", type=int, default=10)
    args = ap.parse_args()

    base = REPO / "data" / "geo" / args.hall
    building = json.loads((base / "building.json").read_text())
    lon, lat = building["centroid_lonlat"]
    ground = building["footprint"]["ground_elevation"]
    gamma = grid_offset_deg(lon, lat)

    wfeats = [f for f in json.loads((base / "windows.geojson").read_text())["features"] if f["properties"]["room"]]
    lines = np.array([lonlat_to_ft(shape(f["geometry"])) for f in wfeats], dtype=object)
    origins = shapely.get_coordinates(shapely.line_interpolate_point(lines, 0.5, normalized=True))
    bearings = np.array([f["properties"]["bearing_deg"] for f in wfeats])
    elevs = ground + np.array([f["properties"]["center_above_ground_ft_est"] for f in wfeats])

    geoms, tops, own = obstacles(base, building)
    offsets, hz = horizons(origins, bearings, elevs, geoms, tops, own, gamma)
    print(f"horizons: {len(wfeats)} windows x {len(offsets)} directions against {len(geoms)} buildings/floors")

    sun = sun_positions(lon, lat, ground, args.year, args.step_min)
    el, az = sun["apparent_elevation"].to_numpy(), sun["azimuth"].to_numpy()
    doy = sun.index.day_of_year.to_numpy() - 1
    n_days = 366 if pd.Timestamp(f"{args.year}-12-31").day_of_year == 366 else 365
    days = key_days(sun, lat)
    lit = np.zeros((len(wfeats), len(sun)), bool)
    for i in range(len(wfeats)):
        rel = (az - bearings[i] + 180) % 360 - 180
        lit[i] = (np.abs(rel) <= VIEW_HALF_DEG) & (el > np.interp(rel, offsets, hz[i]))
    hours_h = args.step_min / 60
    month_of_day = pd.date_range(f"{args.year}-01-01", periods=n_days, freq="D").month.to_numpy()

    def summary(mask: np.ndarray) -> dict:
        per_day = np.bincount(doy[mask], minlength=n_days) * hours_h
        eq = per_day[days["march_equinox"] - 1]
        s, label = score(eq)
        return {
            "sun_hours_march_equinox_est": round(float(eq), 2),
            "sun_hours_june_solstice_est": round(float(per_day[days["june_solstice"] - 1]), 2),
            "sun_hours_december_solstice_est": round(float(per_day[days["december_solstice"] - 1]), 2),
            "sun_hours_daily_avg_year_est": round(float(per_day.mean()), 2),
            "sun_hours_daily_avg_by_month_est": [round(float(per_day[month_of_day == m].mean()), 2)
                                                 for m in range(1, 13)],
            "sun_times_march_equinox_est": intervals(sun.index[mask & (doy == days["march_equinox"] - 1)],
                                                     args.step_min),
            "sun_score_est": s, "sun_score_label": label,
        }

    for i, f in enumerate(wfeats):
        f["properties"]["horizon_profile_deg"] = [None if h <= -90 else round(float(h), 1) for h in hz[i]]
        f["properties"].update({k: v for k, v in summary(lit[i]).items() if k.startswith("sun_hours")})

    by_room = {}
    for i, f in enumerate(wfeats):
        by_room.setdefault((f["properties"]["floor"], f["properties"]["room"]), []).append(i)
    rooms = [f for f in json.loads((base / "rooms.geojson").read_text())["features"]
             if f["properties"]["kind"] == "room"]
    for f in rooms:
        idx = by_room.get((f["properties"]["floor"], f["properties"]["room"]), [])
        mask = lit[idx].any(axis=0) if idx else np.zeros(len(sun), bool)
        f["properties"].update(summary(mask))

    day_name = lambda n: pd.Timestamp(f"{args.year}-01-01") + pd.Timedelta(days=n - 1)
    meta = {
        "year": args.year, "step_min": args.step_min, "time_zone": TZ,
        "key_dates": {k: f"{day_name(v):%Y-%m-%d}" for k, v in days.items()},
        "horizon_offsets_deg": [round(float(o), 1) for o in offsets],
        "params": {"outlook_ft": OUTLOOK_FT, "view_half_deg": VIEW_HALF_DEG, "own_wall_ft": OWN_WALL_FT},
        "score_bands": [{"min_equinox_hours": max(lo, 0.0), "score": s, "label": lab} for lo, s, lab in SCORE_BANDS],
        "estimated": "clear-sky direct sun from window geometry; trees, reveals, glass and weather not modelled",
    }
    (base / "rooms_sun.geojson").write_text(json.dumps({"type": "FeatureCollection", **meta, "features": rooms}) + "\n")
    (base / "windows_sun.geojson").write_text(json.dumps({"type": "FeatureCollection", **meta, "features": wfeats}) + "\n")
    draw_check(base / "sun_check.png", rooms, base, building, meta["key_dates"]["march_equinox"])
    scores = np.bincount([f["properties"]["sun_score_est"] for f in rooms], minlength=6)[1:]
    print(f"key dates: {meta['key_dates']}")
    print(f"{len(rooms)} rooms; rooms per score 1-5: {scores.tolist()} -> {base.relative_to(REPO)}/rooms_sun.geojson")
    return 0


def draw_check(path, rooms, base, building, equinox):
    floor_feats = json.loads((base / "floors.geojson").read_text())["features"]
    floors = {f["properties"]["floor"]: lonlat_to_ft(shape(f["geometry"])) for f in floor_feats}
    names = {}  # the plans' own floor names, where they are not the storey number (East Campus)
    for f in floor_feats:
        n, label = f["properties"]["floor"], str(f["properties"].get("floor_label", ""))
        if label and not (label.isdigit() and int(label) == n):
            names[n] = f"{label} (storey {n:g})"
    footprint = shape(building["outline_ft_epsg2263"])
    footprint = max(getattr(footprint, "geoms", [footprint]), key=lambda g: g.area)
    ns = sorted(floors)
    show = [ns[0], ns[len(ns) // 2], ns[-1]]
    fig = plt.figure(figsize=(11, 7.6))
    gs = fig.add_gridspec(2, 3, height_ratios=[1.0, 0.9], hspace=0.08, wspace=0.02)
    minx, miny, maxx, maxy = floors[ns[0]].bounds
    for k, n in enumerate(show):
        ax = fig.add_subplot(gs[0, k])
        for g in getattr(floors[n], "geoms", [floors[n]]):
            ax.fill(*g.exterior.xy, color="#efefef", lw=0)
        ax.plot(*footprint.exterior.xy, color=INK2, lw=0.6)
        for f in rooms:
            p = f["properties"]
            if p["floor"] != n:
                continue
            poly = lonlat_to_ft(shape(f["geometry"]))
            sc = p["sun_score_est"]
            ax.fill(*poly.exterior.xy, color=SCORE_COLORS[sc], ec="white", lw=1.0)
            c = poly.representative_point()
            ax.text(c.x, c.y, p["room"], fontsize=4.5, ha="center", va="center",
                    color="white" if sc >= 3 else INK)
        ax.set_xlim(minx - 8, maxx + 8)
        ax.set_ylim(miny - 8, maxy + 8)
        ax.set_aspect("equal")
        ax.axis("off")
        ax.set_title(f"Floor {names.get(n, n)}", fontsize=10, color=INK, loc="left")
        ax.annotate("N", xy=(maxx + 2, maxy + 4), xytext=(maxx + 2, maxy - 10), fontsize=7, color=INK2,
                    ha="center", arrowprops=dict(arrowstyle="->", color=INK2, lw=0.8))
    fig.legend(handles=[Patch(color=SCORE_COLORS[s], label=lab) for s, lab in
                        [(5, "5  4 h or more"), (4, "4  3-4 h"), (3, "3  1.5-3 h"), (2, "2  under 1.5 h"), (1, "1  none")]],
               title="Score: direct sun on the equinox", title_fontsize=8, fontsize=8, frameon=False,
               loc="upper left", bbox_to_anchor=(0.02, 0.965), ncol=5, handlelength=1.2)

    ax = fig.add_subplot(gs[1, :])
    right = ns[-1] + 4.6
    for lo, lab in ((1.5, "EN 17037 min 1.5 h"), (3.0, "medium 3 h"), (4.0, "high 4 h")):
        ax.axhline(lo, color=RULE, lw=0.8, ls=(0, (4, 3)), zorder=1)
        ax.text(right - 0.05, lo + 0.06, lab, fontsize=7, color=INK2, va="bottom", ha="right")
    faces = [f["properties"]["main_window_faces_street"] for f in rooms if f["properties"]["window_count"]]
    streets = sorted({s for s in faces if s}, key=lambda s: -faces.count(s))[:len(SIDE_COLORS)]
    sides = [(s, s.title(), c) for s, c in zip(streets, SIDE_COLORS)] + [(None, *NO_STREET)]
    for key, label, color in sides:
        xs, ys = [], []
        for n in ns:
            v = [f["properties"]["sun_hours_march_equinox_est"] for f in rooms
                 if f["properties"]["floor"] == n and f["properties"]["window_count"]
                 and f["properties"]["main_window_faces_street"] == key]
            if v:
                xs.append(n)
                ys.append(float(np.median(v)))
        if xs:
            ax.plot(xs, ys, color=color, lw=2, marker="o", ms=5, label=label, zorder=3,
                    markeredgecolor="white", markeredgewidth=1)
            ax.text(xs[-1] + 0.25, ys[-1], label, fontsize=8, color=INK, va="center")
    ax.set_xlim(ns[0] - 0.5, right)
    ax.set_xticks([n for n in ns if float(n).is_integer()])
    ax.set_xlabel("Storey" if names else "Floor", fontsize=9, color=INK2)
    ax.set_ylabel(f"Median hours of direct sun\non {equinox} (clear sky)", fontsize=9, color=INK2)
    ax.tick_params(colors=INK2, labelsize=8)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(RULE)
    ax.grid(axis="y", color="#eeeeee", lw=0.6)
    ax.legend(fontsize=8, frameon=False, loc="upper left", title="Main window faces", title_fontsize=8)
    ax.set_title("Sun by floor, grouped by what the room's main window faces", fontsize=10, color=INK, loc="left")
    name = HALLS.get(building["hall"], {}).get("name") or f"{building['hall'].title()} Hall"
    fig.suptitle(f"{name}: estimated direct sun per room", x=0.02, ha="left",
                 fontsize=13, color=INK, y=1.0)
    fig.text(0.02, 0.01, "Estimate from Columbia floor plans placed on NYC building footprints and heights. "
             "Clear sky; trees, window reveals and weather not modelled.", fontsize=7, color=INK2)
    fig.savefig(path, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())
