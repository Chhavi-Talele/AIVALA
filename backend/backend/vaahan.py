"""VAHAN vehicle lookup for repair estimates."""

import hashlib
import logging
import os
import re
from datetime import date
from typing import Any

import httpx


logger = logging.getLogger(__name__)
RC_URL = "https://apisathi.in/gw/v1/vehicle-rc-v1/"
RC_FIELDS = (
    "maker", "model", "maker_model", "fuel_type", "body_type", "vehicle_class",
    "vehicle_category", "cubic_capacity", "manufacturing_month_year", "is_commercial",
)


def _normalize_plate(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\s-]+", "", value).upper()


def _text(value: object, limit: int = 100) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    if not value or value.lower() in {"na", "n/a", "null", "none", "-", "unknown"}:
        return None
    return value[:limit]


def _build_date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    for pattern in (
        r"(?P<year>\d{4})[-/ ](?P<month>\d{1,2})",
        r"(?P<month>\d{1,2})[-/ ](?P<year>\d{4})",
        r"(?P<year>\d{4})",
    ):
        match = re.fullmatch(pattern, value)
        if match:
            year = int(match["year"])
            month = int(match.groupdict().get("month", "1"))
            if 1900 <= year <= date.today().year and 1 <= month <= 12:
                return f"{year:04d}-{month:02d}" if "month" in match.groupdict() else f"{year:04d}"
    return None


def _identity(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def vehicle_cost_context(
    details: dict[str, Any], claim_model: str, claim_year: int | None, claim_variant: str,
) -> dict[str, Any]:
    """Build the model inputs and mark vehicle details that need a fitment review."""
    if details["lookup_status"] != "found":
        return {}

    fields = {field: details[field] for field in RC_FIELDS if field in details}
    maker = fields.get("maker", "")
    model = fields.get("model", "")
    # Manufacturer names often include corporate suffixes on the RC.
    brand = re.sub(
        r"(?:[\s,.]+(?:india|motor|motors|company|private|pvt|limited|ltd|llp)\.?)+$",
        "", maker, flags=re.IGNORECASE,
    )
    rc_model = fields.get("maker_model", "")
    if model and brand:
        rc_model = model if _identity(model).startswith(_identity(brand)) else f"{brand} {model}"

    build_date = fields.get("manufacturing_month_year")
    year_disagrees = build_date and claim_year and abs(int(build_date[:4]) - claim_year) > 1
    accepted_labels = {_identity(claim_model), _identity(f"{claim_model} {claim_variant}")}
    model_disagrees = rc_model and claim_model and _identity(rc_model) not in accepted_labels
    if year_disagrees or model_disagrees:
        details["needs_review"] = True
        return {"needs_review": True}

    if not claim_model and rc_model:
        fields["maker_model"] = rc_model
    return fields


async def lookup_vehicle(vehicle_number: str | None, owner_id: str, claim_id: str) -> dict[str, Any]:
    """Return a claim display summary. The source record stays in this request."""
    registration = _normalize_plate(vehicle_number)
    if not registration:
        return {"lookup_status": "not_provided"}
    if not re.fullmatch(r"[A-Z]{2}[0-9]{1,2}[A-Z]{0,3}[0-9]{1,4}", registration):
        return {"lookup_status": "unsupported", "registration": registration[:20]}

    summary: dict[str, Any] = {"registration": registration, "lookup_status": "unavailable"}
    api_key = os.getenv("AIVALA_VAHAAN_API_KEY", "").strip()
    if not api_key:
        return summary

    idempotency_key = hashlib.sha256(f"{owner_id}\0{claim_id}\0{registration}".encode()).hexdigest()
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.post(
                RC_URL, json={"rc_number": registration},
                headers={"X-API-Key": api_key, "Idempotency-Key": idempotency_key},
            )
        if response.status_code == 422:
            return {**summary, "lookup_status": "unsupported"}
        response.raise_for_status()
        body = response.json()
    except httpx.HTTPStatusError as error:
        logger.warning("VAHAN lookup unavailable (HTTP %s)", error.response.status_code)
        return summary
    except (httpx.RequestError, ValueError):
        logger.warning("VAHAN lookup unavailable")
        return summary

    if not isinstance(body, dict):
        return summary
    result_code = body.get("result_code")
    if body.get("verified") is False:
        if result_code == 102:
            return {**summary, "lookup_status": "unsupported"}
        if result_code == 106:
            return {**summary, "lookup_status": "ambiguous"}
        if result_code in (None, 103):
            return {**summary, "lookup_status": "not_found"}
        return summary
    # API Sathi documents 101. Some responses omit the code, and the supplied
    # sample uses 0. All three require an explicit match and the requested plate.
    if body.get("verified") is not True or result_code not in (None, 0, 101):
        return summary
    returned_plates = [_normalize_plate(body[key]) for key in ("rc_number", "reg_no") if body.get(key)]
    if not returned_plates or any(plate != registration for plate in returned_plates):
        return {**summary, "lookup_status": "ambiguous"}

    summary["lookup_status"] = "found"
    for name in ("maker", "model", "maker_model", "fuel_type", "body_type", "vehicle_class", "vehicle_category"):
        if value := _text(body.get(name)):
            summary[name] = value
    if value := _build_date(body.get("manufacturing_month_year")):
        summary["manufacturing_month_year"] = value
    if value := _text(body.get("status"), 50):
        summary["rc_status"] = value
    if type(body.get("is_commercial")) is bool:
        summary["is_commercial"] = body["is_commercial"]
    capacity = body.get("cubic_capacity")
    if type(capacity) in (str, int, float) and re.fullmatch(r"\d{1,5}(?:\.\d{1,3})?", str(capacity).strip()):
        if float(capacity) > 0:
            summary["cubic_capacity"] = float(capacity)
    return summary
