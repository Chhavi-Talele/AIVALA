"""Read a locally supplied, licensed vehicle-parts CSV for Qwen cost context."""

from __future__ import annotations

import csv
import os
import re
from functools import lru_cache
from pathlib import Path
from statistics import median
from typing import Any


DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / ".tools" / "india_parts_research_dataset.csv"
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


def _usable_price_observation(row: dict[str, str]) -> bool:
    quality = _norm(row.get("source_quality"))
    price_type = _norm(row.get("price_type"))
    basis = _norm(row.get("price_basis"))
    if quality.startswith("low") or "historical" in quality or "labor only" in price_type:
        return False
    # The estimator adds GST after Qwen returns pre-tax parts/labour amounts. Keep
    # only records whose source tax treatment can be normalized deterministically.
    if "not specified" in basis or "tax inclusions unclear" in basis:
        return False
    if "inclusive of gst" in basis or "gst included" in basis:
        try:
            return 0 <= float(row.get("gst_rate") or "") < 100
        except ValueError:
            return False
    return True


def find_catalog_parts(
    vehicle_model: str,
    detections: list[Any],
    city: str = "Mumbai",
    limit: int = 12,
    vehicle_year: int | None = None,
    vehicle_variant: str = "",
) -> list[dict[str, Any]]:
    """Return exact make/model/part matches with any recorded year/trim fitment applied."""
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
        # Avoid weak, stale, labour-only, or tax-ambiguous evidence in Qwen's prompt.
        if not _usable_price_observation(row):
            continue
        make, model = _norm(row.get("make")), _norm(row.get("model"))
        vehicle_key = " ".join(part for part in (make, model) if part)
        # Match only full normalized make/model strings, allowing model labels that include the make.
        if not vehicle_key or not (vehicle == vehicle_key or vehicle.endswith(" " + vehicle_key)):
            continue
        try:
            year_from = int(row["year_from"]) if row.get("year_from") else None
            year_to = int(row["year_to"]) if row.get("year_to") else None
        except ValueError:
            continue
        # Year-scoped observations require a year input and never cross generations.
        if (year_from is not None or year_to is not None) and vehicle_year is None:
            continue
        if vehicle_year is not None and (
            (year_from is not None and vehicle_year < year_from)
            or (year_to is not None and vehicle_year > year_to)
        ):
            continue
        row_variant = _norm(row.get("variant"))
        selected_variant = _norm(vehicle_variant)
        # Trim-specific entries are usable when the claim year overlaps the row,
        # even if trim is omitted; Qwen receives the applicability labels and may
        # use the listed alternatives as a price range. Unbounded generation tags
        # require a directly supplied matching variant/generation.
        if row_variant and year_from is None and year_to is None:
            if not selected_variant or not (
                selected_variant in row_variant or row_variant in selected_variant
            ):
                continue
        # When the source has a variant label and the user supplied a trim,
        # don't feed a known conflicting variant to the estimator.
        if row_variant and selected_variant and not (
            selected_variant in row_variant or row_variant in selected_variant
        ):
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
        source_price_min, source_price_max = price_min, price_max
        tax_adjustment = ""
        basis = _norm(row.get("price_basis"))
        if "inclusive of gst" in basis or "gst included" in basis:
            try:
                source_gst_rate = float(row.get("gst_rate") or "")
            except ValueError:
                continue
            price_min = round(price_min / (1 + source_gst_rate / 100))
            price_max = round(price_max / (1 + source_gst_rate / 100))
            tax_adjustment = f"Source MRP includes {source_gst_rate:g}% GST; price normalized to pre-GST."
        matches.append({key: row[key] for key in (
            "make", "model", "variant", "year_from", "year_to", "part_name", "part_number",
            "brand", "price_inr", "price_min_inr", "price_max_inr", "price_type", "price_basis",
            "gst_rate", "city", "source", "source_url", "source_date", "source_quality", "notes",
            "observed_at", "variant", "year_from", "year_to",
        ) if row.get(key)})
        matches[-1]["price_min_inr"] = price_min
        matches[-1]["price_max_inr"] = price_max
        matches[-1]["price_inr"] = round((price_min + price_max) / 2)
        matches[-1]["source_price_min_inr"] = source_price_min
        matches[-1]["source_price_max_inr"] = source_price_max
        if tax_adjustment:
            matches[-1]["tax_adjustment"] = tax_adjustment
        if part_number:
            matches[-1]["part_number"] = part_number
    matches.sort(key=lambda row: row["price_inr"])
    return matches[:limit]


def catalog_record_count() -> int:
    path = _path()
    if not path.is_file():
        return 0
    rows = _load_rows(str(path.resolve()), path.stat().st_mtime_ns)
    return sum(1 for row in rows if _usable_price_observation(row))


def catalog_calibration_summary() -> list[dict[str, Any]]:
    """Summarize all local rows into small quality/type-aware price bands for Qwen."""
    path = _path()
    if not path.is_file():
        return []
    rows = _load_rows(str(path.resolve()), path.stat().st_mtime_ns)
    groups: dict[tuple[str, str, str, str], list[tuple[float, float]]] = {}
    for row in rows:
        price_type = _norm(row.get("price_type"))
        kind = "whole_repair" if "guide range" in price_type else "labour_only" if "labor only" in price_type else "parts_only"
        basis = _norm(row.get("price_basis"))
        tax = "GST18_inclusive" if "gst" in basis and "unclear" not in basis and row.get("gst_rate") == "18" else "unclear" if any(term in basis for term in ("unclear", "not specified", "not stated")) else "included_rate_unknown" if "tax included" in basis or "gst included" in basis else "net_or_unverified"
        quality_text = _norm(row.get("source_quality"))
        quality = "historical" if "historical" in quality_text else "low" if quality_text.startswith("low") else "high_listed" if quality_text.startswith("high") else "medium"
        part = _norm(row.get("part_name"))
        aliases = {
            "headlight": ("headlight", "head lamp", "headlamp", "head light"),
            "taillight": ("taillight", "tail lamp", "tail light"),
            "bumper": ("bumper",),
            "windshield": ("windshield", "windscreen", "front glass"),
            "hood": ("hood", "bonnet"),
            "door": ("door",),
            "fender": ("fender", "wing panel"),
            "grille": ("grille", "grill"),
            "mirror": ("mirror",),
        }
        family = next((name for name, terms in aliases.items() if any(term in part for term in terms)), "other")
        try:
            low = float(row.get("price_min_inr") or row.get("price_inr"))
            high = float(row.get("price_max_inr") or row.get("price_inr"))
        except (TypeError, ValueError):
            continue
        groups.setdefault((family, kind, quality, tax), []).append((low, high))

    summary = []
    for (family, kind, quality, tax), values in sorted(groups.items()):
        summary.append({
            "part_family": family,
            "price_kind": kind,
            "source_quality": quality,
            "tax_basis": tax,
            "n": len(values),
            "observed_low_inr": round(min(low for low, _ in values) / 100) * 100,
            "observed_mid_inr": round(median((low + high) / 2 for low, high in values) / 100) * 100,
            "observed_high_inr": round(max(high for _, high in values) / 100) * 100,
        })
    return summary
