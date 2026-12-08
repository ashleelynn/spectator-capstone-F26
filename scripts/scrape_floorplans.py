#!/usr/bin/env python3
"""Download the floor plans that Columbia Housing links from its undergraduate
residence hall pages, and write a manifest of where each file came from.

    python3 scripts/scrape_floorplans.py --dry-run   # list what would be downloaded
    python3 scripts/scrape_floorplans.py             # download

Input: data/floorplan_links.json, the floor plan links on each hall page.
The hall pages answer scripts with a Cloudflare bot challenge, so those links
are collected in a normal browser. This script does not try to get past that
check. It only downloads the plan files themselves, which the site serves to
scripts and which robots.txt allows.

Output: data/raw/floorplans/<path under /Buildings/>, which is gitignored
because the files are Columbia's. The manifest, data/floorplans_manifest.json,
records each file's source URL, the hall page(s) that link it, its link text,
the server's Last-Modified date, size, pixel dimensions and SHA-256, so the
data can be traced and re-checked later. Files already on disk are not
downloaded again, so the script is safe to re-run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from urllib import robotparser
from urllib.parse import quote, unquote, urlsplit, urlunsplit

warnings.filterwarnings("ignore", message=".*OpenSSL.*")  # macOS system Python LibreSSL notice

import requests  # noqa: E402
from requests.adapters import HTTPAdapter  # noqa: E402
from urllib3.util.retry import Retry  # noqa: E402

try:
    from PIL import Image
except ImportError:  # pixel dimensions are optional
    Image = None

SITE = "https://www.housing.columbia.edu"
HOST = "www.housing.columbia.edu"
USER_AGENT = "floorplan-research-scraper/0.1 (non-commercial student research)"
DELAY_S = 1.5  # pause after every download

REPO = Path(__file__).resolve().parent.parent
LINKS = REPO / "data" / "floorplan_links.json"
OUT_DIR = REPO / "data" / "raw" / "floorplans"
MANIFEST = REPO / "data" / "floorplans_manifest.json"
FILE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".pdf")


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    retry = Retry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def load_robots(session: requests.Session) -> robotparser.RobotFileParser:
    r = session.get(SITE + "/robots.txt", timeout=30)
    r.raise_for_status()
    rp = robotparser.RobotFileParser()
    rp.parse(r.text.splitlines())
    return rp


def to_url(target: str, plan_prefix: str) -> str:
    """A links-file target (a path under plan_prefix, or a full URL) as one canonical URL."""
    if not target.startswith("https://"):
        target = SITE + quote(plan_prefix + target)
    p = urlsplit(target)
    if p.netloc not in ("housing.columbia.edu", HOST):
        raise ValueError(f"not a Columbia Housing URL: {target}")
    return urlunsplit(("https", HOST, p.path, "", ""))


def safe_part(part: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", part).strip()
    if cleaned in ("", ".", ".."):
        raise ValueError(f"unsafe path part: {part!r}")
    return cleaned


def local_path_for(url: str) -> Path:
    """data/raw/floorplans/<path after /Buildings/>, e.g. Floor Plans/McBain/McB_FL_01.jpg."""
    parts = [p for p in unquote(urlsplit(url).path).split("/") if p]
    rest = parts[parts.index("Buildings") + 1:] if "Buildings" in parts else ["_other", parts[-1]]
    return OUT_DIR.joinpath(*(safe_part(p) for p in rest))


def collect(links_file: Path) -> tuple[list[dict], dict[str, dict]]:
    data = json.loads(links_file.read_text())
    halls, by_url = [], {}
    for page in data["pages"]:
        page_url = SITE + page["path"]
        urls = []
        for target, text in page["links"]:
            url = to_url(target, data["plan_prefix"])
            if not unquote(url).lower().endswith(FILE_EXTS):
                raise ValueError(f"not a plan file: {url}")
            entry = by_url.setdefault(url, {"url": url, "linked_from": []})
            entry["linked_from"].append({"hall": page["hall"], "page_url": page_url, "link_text": text})
            urls.append(url)
        halls.append({"hall": page["hall"], "page_url": page_url, "status": page["status"],
                      "plans": len(set(urls))})
    return halls, by_url


def image_size(path: Path) -> tuple[int, int] | None:
    if Image is None or path.suffix.lower() == ".pdf":
        return None
    try:
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def download(session: requests.Session, url: str, dest: Path) -> dict:
    r = session.get(url, timeout=60, stream=True)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "")
    if not (ctype.startswith("image/") or ctype.startswith("application/pdf")):
        raise ValueError(f"unexpected content type {ctype!r}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with tmp.open("wb") as f:
        for chunk in r.iter_content(1 << 16):
            f.write(chunk)
    tmp.replace(dest)
    return {"final_url": r.url, "content_type": ctype,
            "last_modified": r.headers.get("Last-Modified"),
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="list plans without downloading")
    ap.add_argument("--links", type=Path, default=LINKS, help="links file (default: %(default)s)")
    args = ap.parse_args()

    halls, by_url = collect(args.links)
    for h in halls:
        note = "" if h["status"] == "ok" else f"  ({h['status']})"
        print(f"{h['hall']:<22} {h['plans']:>3} plans{note}")
    print(f"\n{len(by_url)} unique files across {len(halls)} hall pages")
    if args.dry_run:
        return 0

    session = make_session()
    robots = load_robots(session)
    old = {}
    if MANIFEST.exists():
        old = {img["url"]: img for img in json.loads(MANIFEST.read_text())["images"]}

    images, failures = [], []
    for i, (url, entry) in enumerate(sorted(by_url.items()), 1):
        dest = local_path_for(url)
        prev = old.get(url, {})
        tag = f"[{i}/{len(by_url)}]"
        if dest.exists() and prev:
            meta = {k: prev.get(k) for k in ("final_url", "content_type", "last_modified", "fetched_at")}
            note = "kept"
        elif not robots.can_fetch(USER_AGENT, url):
            failures.append({"url": url, "error": "disallowed by robots.txt"})
            print(f"{tag} SKIPPED (robots.txt) {url}")
            continue
        else:
            try:
                meta = download(session, url, dest)
                note = "downloaded"
            except Exception as e:
                failures.append({"url": url, "error": str(e)})
                print(f"{tag} FAILED {url}: {e}")
                time.sleep(DELAY_S)
                continue
            time.sleep(DELAY_S)
        size = image_size(dest)
        images.append({
            **entry, **meta,
            "local_path": str(dest.relative_to(REPO)),
            "bytes": dest.stat().st_size,
            "width": size[0] if size else None,
            "height": size[1] if size else None,
            "sha256": sha256(dest),
        })
        print(f"{tag} {note:<10} {dest.relative_to(OUT_DIR)}", flush=True)

    MANIFEST.write_text(json.dumps({
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": SITE,
        "note": "Official Columbia Housing floor plans. The plans state that square footage is approximate.",
        "halls": halls,
        "images": images,
        "failures": failures,
    }, indent=2) + "\n")
    print(f"\n{len(images)} files saved, {len(failures)} failed. Manifest: {MANIFEST.relative_to(REPO)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
