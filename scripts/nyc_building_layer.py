#!/usr/bin/env python3
"""Build the NYC Open Data layer for one residence hall.

    .venv/bin/python scripts/nyc_building_layer.py --hall broadway --bin 1057018

Writes data/geo/<hall>/:
  footprint.geojson  the hall's outline from NYC Building Footprints (dataset 5zhs-2jue),
                     with roof height and ground elevation in feet
  neighbors.geojson  every other footprint within --radius metres, with heights,
                     for checking what blocks sunlight later
  streets.geojson    street centerlines within --street-radius metres (dataset inkn-q76z)
  building.json      footprint facts + PLUTO tax-lot facts (dataset 64uk-42ks), the
                     outline in NY State Plane feet (EPSG:2263) and the data sources

GeoJSON coordinates are WGS84 longitude/latitude. Heights are feet. Footprint
height_roof is measured from the ground to the main roof (photogrammetric).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import requests
import shapely
from pyproj import Transformer
from requests.adapters import HTTPAdapter
from shapely.geometry import mapping, shape
from urllib3.util.retry import Retry

FOOTPRINTS = "https://data.cityofnewyork.us/resource/5zhs-2jue.json"
PLUTO = "https://data.cityofnewyork.us/resource/64uk-42ks.json"
CENTERLINES = "https://data.cityofnewyork.us/resource/inkn-q76z.json"
STREET_FIELDS = ("stname_label", "full_street_name", "streetwidth", "rw_type", "physicalid")
REPO = Path(__file__).resolve().parent.parent
TO_FT = Transformer.from_crs("EPSG:4326", "EPSG:2263", always_xy=True)  # lon/lat -> NY State Plane ft

PLUTO_FIELDS = ("address", "ownername", "numfloors", "numbldgs", "yearbuilt", "yearalter1",
                "yearalter2", "bldgclass", "landuse", "lotarea", "bldgarea", "resarea")


def session() -> requests.Session:
    s = requests.Session()
    retry = Retry(total=6, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET",))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def get(s: requests.Session, url: str, params: dict) -> list[dict]:
    r = s.get(url, params=params, timeout=60)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise RuntimeError(f"NYC Open Data error: {data}")
    return data


def feature(row: dict) -> dict:
    props = {k: v for k, v in row.items() if k != "the_geom"}
    for k in ("height_roof", "ground_elevation", "shape_area", "shape_length"):
        if props.get(k) is not None:
            props[k] = float(props[k])
    return {"type": "Feature", "geometry": row["the_geom"], "properties": props}


def write_geojson(path: Path, features: list[dict], source: str) -> None:
    path.write_text(json.dumps({"type": "FeatureCollection", "source": source,
                                "features": features}, indent=1) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hall", required=True, help="short name used for the output folder, e.g. broadway")
    ap.add_argument("--bin", required=True, help="NYC Building Identification Number of the hall")
    ap.add_argument("--radius", type=float, default=250, help="neighbor search radius in metres (default 250)")
    ap.add_argument("--street-radius", type=float, default=400,
                    help="street search radius in metres; a segment is returned only if it lies wholly "
                         "inside, so this is larger than --radius (default 400)")
    args = ap.parse_args()

    out = REPO / "data" / "geo" / args.hall
    out.mkdir(parents=True, exist_ok=True)
    s = session()

    rows = get(s, FOOTPRINTS, {"bin": args.bin})
    if len(rows) != 1:
        print(f"expected 1 footprint for BIN {args.bin}, got {len(rows)}", file=sys.stderr)
        return 1
    hall = feature(rows[0])
    geom = shape(hall["geometry"])
    c = geom.centroid
    print(f"footprint: BIN {args.bin}, roof {hall['properties'].get('height_roof')} ft, "
          f"ground {hall['properties'].get('ground_elevation')} ft, built {hall['properties'].get('construction_year')}")

    near = get(s, FOOTPRINTS, {"$where": f"within_circle(the_geom, {c.y}, {c.x}, {args.radius})",
                               "$limit": 5000})
    neighbors = [feature(r) for r in near if r.get("bin") != args.bin]
    print(f"neighbors within {args.radius:.0f} m: {len(neighbors)}")

    bbl = hall["properties"].get("mappluto_bbl") or hall["properties"].get("base_bbl")
    pluto = get(s, PLUTO, {"bbl": bbl}) if bbl else []
    lot = {k: pluto[0].get(k) for k in PLUTO_FIELDS} if pluto else None
    print(f"PLUTO lot {bbl}: {lot}")

    rows = get(s, CENTERLINES, {"$where": f"within_circle(the_geom, {c.y}, {c.x}, {args.street_radius})",
                                "$limit": 5000})
    streets = [{"type": "Feature", "geometry": r["the_geom"],
                "properties": {k: r.get(k) for k in STREET_FIELDS}} for r in rows]
    print(f"street segments within {args.street_radius:.0f} m: {len(streets)} "
          f"({', '.join(sorted({f['properties']['stname_label'] or '?' for f in streets}))})")

    geom_ft = shapely.transform(geom, lambda xy: np.column_stack(TO_FT.transform(xy[:, 0], xy[:, 1])))
    write_geojson(out / "footprint.geojson", [hall], FOOTPRINTS)
    write_geojson(out / "neighbors.geojson", neighbors, FOOTPRINTS)
    write_geojson(out / "streets.geojson", streets, CENTERLINES)
    (out / "building.json").write_text(json.dumps({
        "hall": args.hall,
        "bin": args.bin,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "footprint": hall["properties"],
        "centroid_lonlat": [c.x, c.y],
        "outline_ft_epsg2263": mapping(geom_ft),
        "pluto_bbl": bbl,
        "pluto": lot,
        "sources": {"footprints": FOOTPRINTS, "pluto": PLUTO, "centerlines": CENTERLINES},
    }, indent=1) + "\n")
    print(f"wrote {out.relative_to(REPO)}/footprint.geojson, neighbors.geojson, streets.geojson, building.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
