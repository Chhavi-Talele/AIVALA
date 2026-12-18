"""Refresh the local vehicle/part price-guide CSV from AutoSpyders public pages.

This only requests sitemap-listed /brand/.../parts/... pages allowed by robots.txt.
It uses a descriptive user agent and pauses between requests; it does not log in,
call private APIs, or evade access controls.
"""

from __future__ import annotations

import argparse
import csv
import re
import time
import urllib.robotparser
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
MODEL_FILE = ROOT / "AIVALA_V3" / "src" / "app" / "data" / "carModels.ts"
OUTPUT = ROOT / ".tools" / "india_parts_catalog.csv"
BASE = "https://autospyders.com"
SITEMAP = f"{BASE}/sitemap.xml"
USER_AGENT = "AIVALA-StudentProject/1.0 (public price guide collection)"
PART_SLUGS = re.compile(
    r"(?:headlights?|headlamps?|front-bumper|rear-bumper|bumper|bonnet(?:-hood)?|hood|hood-panel|"
    r"fender|front-fender-panel|side-mirror|rear-view-mirror|mirror-glass|windshield|rear-windshield|"
    r"windscreen|windshield-glass|rear-glass|front-door-glass|rear-door-glass|side-window-glass|"
    r"quarter-glass|front-grille|main-grille|grille|tail-light|fog-lamp|door|door-panel|outer-door-panel|"
    r"quarter-panel|rear-quarter-panel|side-body-panel|roof-panel|roof|tailgate|trunk-boot-lid|boot-lid)$",
    re.IGNORECASE,
)
BRAND_NAMES = {
    "maruti-suzuki": "Maruti Suzuki", "tata": "Tata", "tata-motors": "Tata",
    "mg-motor": "MG", "mg": "MG", "mercedes-benz": "Mercedes-Benz",
    "land-rover": "Land Rover", "volkswagen": "Volkswagen", "force-motors": "Force Motors",
    "ford-motors": "Ford", "ford": "Ford", "vinfast": "VinFast",
}


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def display_slug(value: str) -> str:
    return " ".join(word.upper() if word in {"bmw", "mg", "ev"} else word.capitalize()
                    for word in value.split("-"))


def selected_vehicle_keys() -> set[tuple[str, str]]:
    text = MODEL_FILE.read_text(encoding="utf-8")
    pairs = re.findall(r'brand:\s*"([^"]+)"\s*,\s*model:\s*"([^"]+)"', text)
    return {(norm(brand), norm(model)) for brand, model in pairs}


def fetch(url: str, timeout: int = 25) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status} for {url}")
        return response.read().decode("utf-8", errors="replace")


def get_urls() -> tuple[urllib.robotparser.RobotFileParser, list[str]]:
    robots_text = fetch(f"{BASE}/robots.txt")
    robots = urllib.robotparser.RobotFileParser()
    robots.set_url(f"{BASE}/robots.txt")
    robots.parse(robots_text.splitlines())
    root = ET.fromstring(fetch(SITEMAP))
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    all_urls = [entry.text.strip() for entry in root.findall("sm:url/sm:loc", ns) if entry.text]
    selected = selected_vehicle_keys()
    part_urls = []
    for url in all_urls:
        path = urlparse(url).path.strip("/").split("/")
        if len(path) != 5 or path[0] != "brand" or path[3] != "parts" or not PART_SLUGS.fullmatch(path[4]):
            continue
        brand_slug, model_slug = path[1], path[2]
        brand = BRAND_NAMES.get(brand_slug, display_slug(brand_slug))
        model = display_slug(model_slug)
        if (norm(brand), norm(model)) not in selected:
            continue
        if robots.can_fetch(USER_AGENT, url):
            part_urls.append(url)
    return robots, sorted(set(part_urls))


def extract_record(url: str, html: str, observed_at: str) -> dict[str, str] | None:
    path = urlparse(url).path.strip("/").split("/")
    brand = BRAND_NAMES.get(path[1], display_slug(path[1]))
    model = display_slug(path[2])
    part = display_slug(path[4])
    meta = re.search(r'<meta\s+name="description"\s+content="([^"]+)"', html, re.IGNORECASE)
    description = unescape(meta.group(1)) if meta else ""
    ranges = re.findall(r"₹\s*([0-9][0-9,]*)\s*[–—-]\s*₹?\s*([0-9][0-9,]*)", description)
    if not ranges:
        visible = re.sub(r"<[^>]+>", " ", html)
        ranges = re.findall(r"₹\s*([0-9][0-9,]*)\s*[–—-]\s*₹?\s*([0-9][0-9,]*)", unescape(visible))
    if not ranges:
        return None
    low, high = (int(value.replace(",", "")) for value in ranges[0])
    if low <= 0 or high < low or high > 50_000_000:
        return None
    text = unescape(re.sub(r"<[^>]+>", " ", html)).lower()
    if "parts plus labour" in text or "parts + labour" in text or "parts and labour" in text:
        basis = "guide range: parts plus labour; tax basis unspecified"
    else:
        basis = "guide replacement range; inclusions/tax basis unspecified"
    return {
        "make": brand,
        "model": model,
        "part_name": part.replace("-", " "),
        "price_inr": str(round((low + high) / 2)),
        "price_min_inr": str(low),
        "price_max_inr": str(high),
        "price_type": basis,
        "source": "AutoSpyders public repair guide",
        "source_url": url,
        "observed_at": observed_at,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="Optional small first-run cap")
    parser.add_argument("--delay", type=float, default=0.5, help="Seconds between page requests")
    parser.add_argument("--dry-run", action="store_true", help="List eligible URLs without fetching pages")
    args = parser.parse_args()

    _, urls = get_urls()
    if args.limit > 0:
        urls = urls[:args.limit]
    print(f"Eligible selected-model part guide pages: {len(urls)}")
    if args.dry_run:
        for url in urls:
            print(url)
        return

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows: list[dict[str, str]] = []
    failed = 0
    for index, url in enumerate(urls, start=1):
        try:
            record = extract_record(url, fetch(url), now)
            if record:
                rows.append(record)
        except Exception as exc:  # Keep the rest of the public, allowed crawl useful.
            failed += 1
            print(f"Skipping {url}: {exc}")
        if index % 10 == 0 or index == len(urls):
            print(f"Fetched {index}/{len(urls)} pages; usable ranges={len(rows)}; failed={failed}", flush=True)
        if index < len(urls):
            time.sleep(max(args.delay, 0.3))

    columns = ["make", "model", "part_name", "price_inr", "price_min_inr", "price_max_inr",
               "price_type", "source", "source_url", "observed_at"]
    with OUTPUT.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} guide ranges to {OUTPUT}")


if __name__ == "__main__":
    main()
