"""Per-hall settings shared by the room data scripts.

plans       glob under data/raw/floorplans/Floor Plans/ (scripts/scrape_floorplans.py)
bin         NYC Building Identification Number (scripts/nyc_building_layer.py)
plan_north  which way the NORTH arrow points on the plan page (scripts/georeference_rooms.py)
also_bins   BINs of other footprint pieces that are part of the same hall (Schapiro's low
            wing); they are joined to the footprint and are not neighbours
floors      number of storeys, for floor heights, where the tax lot's PLUTO count is not
            the hall's own (campus halls share one lot with many buildings)
style       "lines": Columbia's low-resolution JPEG line drawings (see extract_rooms.py)
room_no     regular expression for a room label, where it is not 3-4 digits and a letter
room_no_on  floor label -> room label pattern for floors whose labels differ and do not
            start with the floor number (47 Claremont floor 1: "3B", not "1 3B")
opaque_bands  True where coloured suite borders are painted over the wall lines, hiding
            them (Carman floors 12-13); the borders then count as walls
windows     how the plans show windows, where the extractor's own choice is wrong:
            "ink" (glazing drawn lighter than wall), "solid" (wall drawn thinner at
            windows) or "none" (not readable; windows are then assumed, see
            georeference_rooms.py)
levels      plan-file floor code -> (floor label, level number) for plans whose floor is
            not a whole number in the file name (mezzanines)
sheets      name of a function below that lists the drawings on each plan page, for halls
            whose pages hold more than one floor (East Campus); see plan_sheets()
fill_line_delta  how much darker than a flat fill a pixel must be to count as a line inside
            it, where walls under a dark fill are faint (East Campus's blue suites)
furniture   floor labels whose rooms are drawn with beds and desks in them (Wallach floor 9);
            strokes thinner than a wall are then not counted as walls
fit_side    "east": only try placements that start from the footprint's (grid) east corners,
            for a hall that fills one side of its city footprint (East Campus)
fit_consensus  True where every fitted drawing shows the same block: all are refitted at the
            median scale of the first fits, square to the grid (see georeference_rooms.py)
neighbor_parts  BIN -> the real buildings on a city footprint that covers a whole superblock
            with one roof height: [{"name", "ring" (lon/lat), "height_roof" (ft)}]. The
            parts replace that footprint as obstacles; the rest of it counts as open
            ground. See adjust_neighbors().
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLAN_ROOT = REPO / "data" / "raw" / "floorplans" / "Floor Plans"

HALLS = {
    "broadway": {"name": "Broadway Hall", "plans": "Broadway/*", "bin": "1057018", "plan_north": "left"},
    "johnjay": {"name": "John Jay Hall", "bin": "1083301", "floors": 15, "plans": "John Jay/JJH_FL_*.jpg", "style": "lines", "plan_north": "left"},
    # Carman's plans draw no window openings: the outside wall is one thin double line from pier to
    # pier, under the suite's coloured border. Read as glazing it made every wall one long window
    # on some floors and scraps of window on others, depending on the border's colour.
    "carman": {"name": "Carman Hall", "bin": "1082692", "floors": 13, "plans": "Carman/CAR_FL_*.jpg", "style": "lines", "plan_north": "left",
               "windows": "none",
               "room_no": r"M?\d{2,4}[A-Z]?", "levels": {"Mz": ("M", 1)}, "opaque_bands": True},
    # Furnald's NORTH arrow points left, but the page has Broadway on the left and the building runs
    # along Broadway, so north is up.
    # A Furnald window is a band of lines about 1 ft deep in a 2 ft wall drawn hollow: half as thick,
    # which is right at the limit the extractor allows itself, so the measure is named here.
    "furnald": {"name": "Furnald Hall", "bin": "1082163", "floors": 10, "plans": "Furnald Hall/FUR_FL_*.jpg", "style": "lines", "plan_north": "up",
                "windows": "solid"},
    "wallach": {"name": "Wallach Hall", "bin": "1082160", "floors": 10, "plans": "Wallach Hall/WAL_FL_*.jpg", "style": "lines", "plan_north": "up",
                "furniture": ["09"]},
    # Wien draws a window as light lines in a gap of the wall. Its piers are hollow boxes, and on
    # floor 4 their thickness happened to split more cleanly than the ink, which is the wrong measure.
    "wien": {"name": "Wien Hall", "bin": "1083610", "floors": 12, "room_no": r"\d{3}[AB]?", "plans": "Wien/WIN_FL_*.jpg", "style": "lines", "plan_north": "up",
             "windows": "ink"},
    "mcbain": {"name": "McBain Hall", "bin": "1057014", "windows": "solid", "plans": "McBain/McB_FL_*.jpg", "style": "lines", "plan_north": "up"},
    "schapiro": {"name": "Schapiro Hall", "bin": "1084328", "also_bins": ["1084327"], "plans": "Schapiro Hall/SHP_FL_*.jpg", "style": "lines", "plan_north": "right",
                 "room_no": r"\d{3,4}[A-Z]?(/[A-Z])?"},
    "river": {"name": "River Hall", "bin": "1057357", "plans": "River Hall/RIV_FL_*.jpg", "style": "lines", "plan_north": "up"},
    "harmony": {"name": "Harmony Hall", "bin": "1056718", "plans": "Harmony/HMY_FL_*.jpg", "style": "lines", "plan_north": "up",
                "room_no": r"\d{3,4}[A-Z]?|1M\d{2}(-\d)?", "levels": {"Mz": ("M", 1.5)}},
    "hogan": {"name": "Hogan Hall", "bin": "1057049", "floors": 7, "plans": "Hogan/HOG_FL_*.jpg", "style": "lines", "plan_north": "up",
              "room_no": r"\d[A-Z]\d"},
    # Ruggles draws its piers as hollow boxes and its windows as light grey lines across the full depth
    # of the wall: only the ink tells them apart.
    "ruggles": {"name": "Ruggles Hall", "bin": "1057033", "plans": "Ruggles Hall/RUG_FL_*.jpg", "style": "lines", "plan_north": "up",
                "windows": "ink"},
    "claremont": {"name": "47 Claremont", "bin": "1059824", "plans": "47 Claremont/47C_FL_*.jpg", "style": "lines", "plan_north": "right",
                  "room_no": r"\d ?\d[A-Z]", "room_no_on": {"01": r"\d[A-Z]"}, "windows": "none"},
    "watt": {"name": "Watt Hall", "bin": "1057021", "plans": "Watt/WTT_FL_*.jpg", "style": "lines", "plan_north": "up",
             "room_no": r"\d[A-Z]\d?", "unnumbered": ["BR"]},
    "woodbridge": {"name": "Woodbridge Hall", "bin": "1057373", "plans": "Woodbridge/WBH_FL_*.jpg", "style": "lines", "plan_north": "up",
                   "room_no": r"\d[A-Z]"},
    # East Campus: see east_campus_sheets() for its pages and storeys.
    # The city footprint (BIN 1059498) is the east townhouse block, with the high-rise on top of it,
    # plus the courtyard; the west townhouse block falls inside the neighbouring footprint. That
    # footprint (BIN 1059497, "Int'l Affairs") covers the whole plaza deck west of East Campus at the
    # International Affairs Building's roof height, so only the tower itself is kept as an obstacle;
    # its outline is OpenStreetMap way 1526555707 (c) OpenStreetMap contributors, ODbL.
    "eastcampus": {"name": "East Campus", "bin": "1059498", "floors": 23, "plans": "East Campus/EC*.jpg",
                   "style": "lines", "plan_north": "up", "room_no": r"H?\d{3,4}[A-F]?", "sheets": "east_campus_sheets",
                   "windows": "ink", "fill_line_delta": 15, "fit_side": "east", "fit_consensus": True,
                   "neighbor_parts": {"1059497": [{
                       "name": "International Affairs Building", "height_roof": 179.32,
                       "ring": [[-73.959911, 40.807882], [-73.959316, 40.807633], [-73.959422, 40.807488],
                                [-73.959585, 40.807556], [-73.959618, 40.80751], [-73.959657, 40.807527],
                                [-73.95965, 40.807536], [-73.959829, 40.807611], [-73.959835, 40.807603],
                                [-73.959878, 40.80762], [-73.959844, 40.807666], [-73.960016, 40.807738],
                                [-73.959911, 40.807882]]}]}},
}


def plan_files(hall: str) -> list[Path]:
    return sorted(PLAN_ROOT.glob(HALLS[hall]["plans"]))


def east_campus_sheets(files: list[Path]) -> list[dict]:
    """East Campus pages hold several drawings, and its storeys are not all numbered.

    High-rise page NN (even, 8-20) draws one duplex pair: floor NN on the left (corridor,
    living rooms, two-person flats) and floor NN-1 on the right (the suites' bedrooms);
    rooms on both carry numbers starting NN. Page 6 draws floor 6 only.
    Townhouse pages: LT has the lower townhouses' floors 3, 2, 1 left to right (east block
    only); MT1-MT4 and UT1-UT4 each show one level of the middle and upper townhouses in
    both blocks.

    Placement: the high-rise drawings are fitted to the city footprint, whose east strip is
    the block they show. The townhouse drawings cannot be (the footprint leaves the west
    block out, and their outlines differ level to level), so they are lined up with the
    high-rise instead ("place": "rows"): same scale and rotation, the east block's long
    Morningside Drive wall on the high-rise's, and the row of east-block rooms ("rows":
    houses 2-10, which the high-rise stands on) centred on the high-rise's row of flats
    ("rows_ref" drawings). "fit_x" is the share of the page width the east block lies in.

    Levels count storeys up from the Morningside Drive side, which is how PLUTO gets 23:
    the lower townhouses are 1-3, the townhouse lobby (plaza level, MT1) is 4, and
    high-rise floor n is n + 3. The middle and upper townhouses are split-level: every
    drawing has rooms on one side of the block only (bedrooms A-D on the outer side,
    living rooms and bedrooms E-F on the courtyard side), so their eight drawings are
    taken as half-storey steps filling the four storeys under high-rise floor 5:
    outer side 4, 5, 6, 7 (MT1, MT3, UT2, UT3), courtyard side 4.5, 5.5, 6.5, 7.5 (MT2,
    MT4, UT1, UT4). The plans give no heights; this stacking is an estimate.
    """
    by_name = {f.stem: f for f in files}
    town = {"prefix": "H", "place": "rows", "rows": r"H(2|4|6|8|10)\d\d"}
    out = []
    for i, x0, x1 in ((3, 0.0, 0.365), (2, 0.365, 0.655), (1, 0.655, 1.0)):
        out.append({"src": by_name.get("ECH_LT_01"), "floor": f"LT{i}", "level": i, "crop": (x0, x1), "fit_x": (x0, x1), **town})
    for code, level in (("MT_01", 4), ("MT_02", 4.5), ("MT_03", 5), ("MT_04", 5.5),
                        ("UT_02", 6), ("UT_01", 6.5), ("UT_03", 7), ("UT_04", 7.5)):
        out.append({"src": by_name.get(f"ECH_{code}"), "floor": code[:2] + code[-1], "level": level,
                    "fit_x": (0.62, 1.0), **town})
    out.append({"src": by_name.get("ECR_FL_06"), "floor": "06", "level": 9, "prefix": "6"})
    for n in range(8, 21, 2):
        src = by_name.get(f"ECR_FL_{n:02d}")
        out.append({"src": src, "floor": f"{n - 1:02d}", "level": n + 2, "crop": (0.48, 1.0), "prefix": str(n)})
        out.append({"src": src, "floor": f"{n:02d}", "level": n + 3, "crop": (0.0, 0.48), "prefix": str(n), "rows_ref": True})
    return [s for s in out if s["src"] is not None]


def plan_sheets(hall: str, files: list[Path] | None = None) -> list[dict]:
    """Every drawing to extract: {"src", "floor" (label), "level"} and, where a page holds more
    than one drawing, "crop" (the drawing's share of the page width) and "prefix" (how its
    room labels start, when that is not the floor number). East Campus adds placement keys,
    see east_campus_sheets()."""
    cfg = HALLS[hall]
    files = files or plan_files(hall)
    if cfg.get("sheets"):
        return globals()[cfg["sheets"]](files)
    out = []
    for src in files:
        floor, level = floor_of(src, cfg)
        out.append({"src": src, "floor": floor, "level": level})
    return out


def floor_of(src: Path, cfg: dict) -> tuple[str, float]:
    """(floor label used in file names and room data, level number used for heights)."""
    m = re.search(r"_FL_([A-Za-z]+)", src.stem)
    if m and m.group(1) in cfg.get("levels", {}):
        label, level = cfg["levels"][m.group(1)]
        return label, level
    m = re.search(r"_FL_(\d+)", src.stem) or re.search(r"(\d+)", src.stem)
    if not m:
        return src.stem, 0
    return f"{int(m.group(1)):02d}", int(m.group(1))


def adjust_neighbors(hall: str, features: list[dict]) -> list[dict]:
    """Neighbour footprints with the hall's "neighbor_parts" applied (see the top of this file)."""
    parts = HALLS.get(hall, {}).get("neighbor_parts", {})
    out = []
    for f in features:
        fixes = parts.get(f["properties"].get("bin"))
        if fixes is None:
            out.append(f)
            continue
        for fix in fixes:
            out.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [fix["ring"]]},
                        "properties": {**f["properties"], "name": fix["name"], "height_roof": fix["height_roof"],
                                       "part_of_footprint": True}})
    return out
