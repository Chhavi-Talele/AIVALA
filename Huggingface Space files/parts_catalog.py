"""Read a locally supplied, licensed vehicle-parts CSV for Qwen cost context."""

from __future__ import annotations

import csv
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any


DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / ".tools" / "india_parts_catalog.csv"
REQUIRED_COLUMNS = {
    "make", "model", "part_name", "price_type", "source",
}


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _path() -> Path:
    return Path(os.getenv("AIVALA_PARTS_CATALOG_PATH", str(DEFAULT_CATALOG_PATH))).expanduser()


@lru_cache(maxsize=4)
def _load_rows(path_string: str, mtime_ns: int) -> tuple[dict[str, str], ...]:
    del mtime_ns  # Included in the cache key to refresh automatically when replaced.
    path = Path(path_string)
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        headers = {str(name or "").strip().lower() for name in (reader.fieldnames or [])}
        missing = REQUIRED_COLUMNS - headers
        if missing:
            raise ValueError(f"Parts catalog is missing required columns: {', '.join(sorted(missing))}")
        if not {"price_inr", "price_min_inr", "price_max_inr"}.intersection(headers):
            raise ValueError("Parts catalog needs price_inr or a price_min_inr/price_max_inr range")
        return tuple({str(key).strip().lower(): str(value or "").strip() for key, value in row.items() if key}
                     for row in reader)


def _part_terms(label: str) -> set[str]:
    text = _norm(label)
    terms = {text} if text else set()
    groups = {
        "headlight": {"headlight", "head light", "head lamp", "headlamp", "front lamp", "front light"},
        "taillight": {"taillight", "tail lamp", "rear lamp", "tail light", "rear light"},
        "bumper": {"bumper", "bumper cover", "bumper assembly"},
        "windshield": {"windshield", "windscreen", "front glass"},
        "hood": {"hood", "bonnet"},
        "door": {"door", "door panel"},
        "fender": {"fender", "front fender", "wing panel"},
        "grille": {"grille", "front grille"},
        "mirror": {"mirror", "side mirror", "wing mirror"},
        "window": {"window", "side window", "door glass", "window glass", "quarter glass"},
    }
    for key, values in groups.items():
        if key in text or f"{key}s" in text or any(_norm(alias) in text for alias in values):
            terms.update(_norm(alias) for alias in values)
    return terms


def find_catalog_parts(vehicle_model: str, detections: list[Any], city: str = "Mumbai", limit: int = 12) -> list[dict[str, Any]]:
    """Return only exact make/model and detected-part matches; absent data yields []."""
    path = _path()
    if not path.is_file():
        return []
    rows = _load_rows(str(path.resolve()), path.stat().st_mtime_ns)
    vehicle = _norm(vehicle_model)
    city_key = _norm(city)
    labels = [str(getattr(item, "label", "") or "") for item in detections]
    terms = set().union(*(_part_terms(label) for label in labels)) if labels else set()
    matches: list[dict[str, Any]] = []
    for row in rows:
        make, model = _norm(row.get("make")), _norm(row.get("model"))
        vehicle_key = " ".join(part for part in (make, model) if part)
        # Match only full normalized make/model strings, allowing model labels that include the make.
        if not vehicle_key or not (vehicle == vehicle_key or vehicle.endswith(" " + vehicle_key)):
            continue
        variant = _norm(row.get("variant"))
        # This endpoint does not receive trim or model year, so never guess variant/year fitment.
        if variant and variant not in vehicle:
            continue
        if row.get("year_from") or row.get("year_to"):
            continue
        if city_key and row.get("city") and _norm(row["city"]) != city_key:
            continue
        part_name = _norm(row.get("part_name"))
        part_number = row.get("part_number", "")
        if not part_name or not any(term and (term in part_name or part_name in term) for term in terms):
            continue
        try:
            price_min = round(float(row.get("price_min_inr") or row.get("price_inr")))
            price_max = round(float(row.get("price_max_inr") or row.get("price_inr")))
        except (TypeError, ValueError):
            continue
        if price_min < 0 or price_max < price_min:
            continue
        matches.append({key: row[key] for key in (
            "make", "model", "variant", "year_from", "year_to", "part_name", "part_number",
            "brand", "price_inr", "price_min_inr", "price_max_inr", "price_type", "gst_rate",
            "city", "source", "source_url", "observed_at",
        ) if row.get(key)})
        matches[-1]["price_min_inr"] = price_min
        matches[-1]["price_max_inr"] = price_max
        matches[-1]["price_inr"] = round((price_min + price_max) / 2)
        if part_number:
            matches[-1]["part_number"] = part_number
    matches.sort(key=lambda row: row["price_inr"])
    return matches[:limit]


def catalog_record_count() -> int:
    path = _path()
    if not path.is_file():
        return 0
    return len(_load_rows(str(path.resolve()), path.stat().st_mtime_ns))
