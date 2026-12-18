from __future__ import annotations

import os
import base64
import io
import json
import logging
import math
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("aivala-inference")
analysis_trace: ContextVar[str] = ContextVar("analysis_trace", default="-")

try:
    from fastapi import FastAPI, File, Form, UploadFile, Request
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles
except Exception as exc:  # pragma: no cover
    raise RuntimeError(
        "FastAPI is required to run this server. Install fastapi and uvicorn."
    ) from exc


ROOT = Path(__file__).resolve().parent
_configured_model = os.getenv("YOLO_MODEL_PATH", "").strip()
_model_candidates = [
    Path(_configured_model).expanduser() if _configured_model else None,
    ROOT / "final_best.pt",
    ROOT.parent / "final_best.pt",
    ROOT / "best.pt",
    ROOT.parent / "best.pt",
]
MODEL_PATH = next((candidate.resolve() for candidate in _model_candidates if candidate and candidate.is_file()), ROOT.parent / "final_best.pt")
DETECTION_CONFIDENCE_THRESHOLD = float(os.getenv("DETECTION_CONFIDENCE_THRESHOLD", "0.45"))
YOLO_DEVICE = os.getenv("YOLO_DEVICE", "cpu")  # set YOLO_DEVICE=0 for NVIDIA GPU
ULTRALYTICS_DIR = ROOT / ".ultralytics"
ULTRALYTICS_DIR.mkdir(exist_ok=True)
os.environ.setdefault("YOLO_CONFIG_DIR", str(ULTRALYTICS_DIR))
os.environ.setdefault("ULTRALYTICS_SETTINGS_DIR", str(ULTRALYTICS_DIR))

# Patch Ultralytics modules globally for backwards compatibility with models trained on legacy/custom Ultralytics branches
try:
    import ultralytics.nn.modules.head as _head
    import ultralytics.nn.modules.block as _block
    import ultralytics.nn.modules.conv as _conv
    for mod in [_head, _block, _conv]:
        for attr in list(dir(mod)):
            if not attr.endswith("26") and not attr.startswith("__"):
                try:
                    val = getattr(mod, attr)
                    if isinstance(val, type) and not hasattr(mod, f"{attr}26"):
                        setattr(mod, f"{attr}26", val)
                except Exception:
                    pass
except Exception as patch_exc:
    logger.warning("Ultralytics patch notice: %s", patch_exc)

STATIC_DIR = ROOT / "static"
STATIC_DIR.mkdir(exist_ok=True)
VLM_SEVERITY_URL = os.getenv(
    "VLM_SEVERITY_URL",
    os.getenv("COLAB_SEVERITY_URL", "http://localhost:7860/severity"),
).strip()
VLM_COST_ESTIMATE_URL = os.getenv(
    "VLM_COST_ESTIMATE_URL",
    VLM_SEVERITY_URL.rsplit("/", 1)[0] + "/cost-estimate",
).strip()
print("VLM_SEVERITY_URL =", VLM_SEVERITY_URL)
print("VLM_COST_ESTIMATE_URL =", VLM_COST_ESTIMATE_URL)
SEVERITY_LEVELS = {
    "none",
    "minor",
    "semi_minor",
    "moderate",
    "semi_moderate",
    "semi_severe",
    "severe",
}

app = FastAPI(title="YOLO Frame Selection and Qwen Damage Analysis API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_credentials=False,
    allow_methods=["POST", "GET"],
    allow_headers=["Content-Type"],
)

# Mount the static directory to serve static assets
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

MODEL = None


class Detection(BaseModel):
    class_id: int
    label: str
    confidence: float
    bbox: list[float]
    severity: str | None = None
    severity_note: str | None = None
    severity_source: str | None = None
    detector: str | None = None


class FaceVerifyRequest(BaseModel):
    frame: str


def _normalize_severity(value: Any) -> str:
    severity = str(value or "").strip().lower()
    if severity in SEVERITY_LEVELS:
        return severity
    raise ValueError(f"VLM returned invalid severity: {value!r}")


def _normalize_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "yes", "1", "flagged"}


def _normalize_damage_label(text: str) -> str:
    """Normalize damage category string for robust matching between UI selection and YOLO labels."""
    s = str(text or "").strip().lower().replace("_", " ").replace("-", " ")
    s = " ".join(s.split())
    if "scratch" in s:
        return "scratch"
    if "dent" in s:
        return "dent"
    if "paint" in s:
        return "paint trace"
    if "head" in s or "headlight" in s:
        return "head light damage"
    if "tail" in s or "taillight" in s:
        return "taillight damage"
    if "mirror" in s or "sidemirror" in s:
        return "sidemirror damage"
    if "sign" in s or "signal" in s or "signlight" in s:
        return "signlight damage"
    if "windshield" in s:
        return "windshield damage"
    if "window" in s:
        return "window damage"
    return s


def _get_allowed_damage_classes(reported_damage_type: str | None) -> set[str] | None:
    """
    Parse reported_damage_type from incident details into a set of normalized allowed damage classes.
    Returns None if unspecified (meaning all detected classes are allowed).
    """
    if not reported_damage_type:
        return None
    raw = str(reported_damage_type).strip()
    if not raw or raw.lower() in {"unspecified", "all", "none", ""}:
        return None

    parts = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    allowed = {_normalize_damage_label(p) for p in parts if p}
    return allowed if allowed else None


def _box_iou(a: list[float], b: list[float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    intersection = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


def _deduplicate_detections(candidates: list[dict[str, Any]], max_items: int = 12) -> list[dict[str, Any]]:
    """Keep distinct damage areas while collapsing repeated frame observations."""
    retained: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda item: item["confidence"], reverse=True):
        same_area = False
        for existing in retained:
            if _normalize_damage_label(existing["label"]) != _normalize_damage_label(candidate["label"]):
                continue
            iou = _box_iou(existing["bbox"], candidate["bbox"])
            if existing.get("frame_index") == candidate.get("frame_index"):
                same_area = iou >= 0.35
            else:
                # Across frames, tolerate camera motion but keep separated panels.
                ex = ((existing["bbox"][0] + existing["bbox"][2]) / 2) / max(1, existing.get("frame_width", 1))
                ey = ((existing["bbox"][1] + existing["bbox"][3]) / 2) / max(1, existing.get("frame_height", 1))
                cx = ((candidate["bbox"][0] + candidate["bbox"][2]) / 2) / max(1, candidate.get("frame_width", 1))
                cy = ((candidate["bbox"][1] + candidate["bbox"][3]) / 2) / max(1, candidate.get("frame_height", 1))
                same_area = iou >= 0.25 or ((ex - cx) ** 2 + (ey - cy) ** 2) ** 0.5 <= 0.12
            if same_area:
                break
        if not same_area:
            retained.append(candidate)
        if len(retained) >= max_items:
            break
    return retained


async def _request_vlm_severity(
    items: list[dict[str, Any]],
    damage_context: dict[str, Any],
) -> list[dict[str, Any]] | None:
    if not VLM_SEVERITY_URL:
        logger.warning("VLM severity skipped: VLM_SEVERITY_URL is not configured.")
        return None

    if len(items) < 5:
        logger.warning("Qwen visual assessment requires at least five separated frames; received %d.", len(items))
        return None
    try:
        import httpx
    except Exception as exc:
        logger.warning("VLM severity skipped: httpx import failed: %s", exc)
        return None
    payload = {
        "model": "Qwen3-VL-4B car-damage QLoRA",
        "damage_context": damage_context,
        "frames": [{"frame_id": item["frame_id"], "image": item["image"]} for item in items],
    }
    try:
        # Qwen evaluates images in bounded batches; allow time for every batch,
        # especially when YOLO found no candidate frames and the 3 FPS fallback is used.
        timeout_seconds = max(300.0, math.ceil(len(items) / 5) * 180.0)
        started = time.monotonic()
        logger.info("qwen.vision.input trace=%s frames=%d", analysis_trace.get(), len(items))
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=15.0, read=timeout_seconds, write=120.0, pool=15.0),
            ) as client:
            health_url = VLM_SEVERITY_URL.replace("/severity", "/health")
            health = await client.get(health_url)
            logger.info("HEALTH STATUS: %s", health.status_code)
            response = await client.post(VLM_SEVERITY_URL, json=payload)
            logger.info("qwen.vision.output trace=%s status=%d elapsed_ms=%.0f",
                        analysis_trace.get(), response.status_code, (time.monotonic() - started) * 1000)
            response.raise_for_status()
            data = response.json()
    except Exception as exc:
        import traceback

        logger.error("qwen.vision.error trace=%s type=%s", analysis_trace.get(), type(exc).__name__)
        logger.error("VLM REQUEST EXCEPTION REPR: %r", exc)
        logger.exception("VLM request traceback")

        return None
    raw_frames = data.get("frames") if isinstance(data, dict) else None
    if not isinstance(raw_frames, list):
        logger.warning(
            "Qwen frame assessment returned an unexpected response shape. Response type: %s",
            type(data).__name__,
        )
        return None
    results_by_id = {
        str(result.get("frame_id")): result
        for result in raw_frames
        if isinstance(result, dict) and result.get("frame_id") is not None
    }
    results: list[dict[str, Any]] = []
    for item in items:
        result = results_by_id.get(item["frame_id"])
        if result is None or not isinstance(result.get("damages", []), list):
            logger.warning("Qwen omitted or malformed assessment for frame %s.", item["frame_id"])
            return None
        results.append({**result, "image": item["image"], "frame_index": item["frame_index"]})
    if len(results) < 5:
        logger.warning("Qwen returned fewer than five frame assessments.")
        return None

    logger.info("qwen.vision.parsed trace=%s assessments=%d", analysis_trace.get(), len(results))
    return results


async def _request_qwen_cost_estimate(
    detections: list[dict[str, Any]],
    damage_context: dict[str, Any],
    rc_vehicle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ask the local Qwen model to independently apply AIVALA's repair formula."""
    import httpx

    payload = {
        "vehicle_model": str(damage_context.get("vehicle_model") or "Unknown model"),
        "vehicle_model_id": str(damage_context.get("vehicle_model_id") or ""),
        "vehicle_model_year": damage_context.get("vehicle_model_year"),
        "vehicle_variant": str(damage_context.get("vehicle_variant") or ""),
        "vehicle_on_road_price": float(damage_context.get("vehicle_on_road_price") or 0),
        "vehicle_price_city": str(damage_context.get("vehicle_price_city") or "Mumbai"),
        "vehicle_price_as_of": str(damage_context.get("vehicle_price_as_of") or ""),
        "damage_context": {
            "location": str(damage_context.get("location") or "unspecified"),
            "parts_count": int(damage_context.get("parts_count") or 1),
            "extent": str(damage_context.get("extent") or "localized"),
        },
        "detections": [
            {
                "label": str(item.get("label") or "unknown"),
                "severity": str(item.get("severity") or "moderate"),
            }
            for item in detections
        ],
    }
    if rc_vehicle:
        payload["rc_vehicle"] = rc_vehicle
    started = time.monotonic()
    logger.info("qwen.cost.input trace=%s model=%r model_year=%s vehicle_price_inr=%s damages=%r rc_fields=%s",
                analysis_trace.get(), payload["vehicle_model"], payload["vehicle_model_year"],
                payload["vehicle_on_road_price"], payload["detections"][:20], sorted(rc_vehicle or {}))
    try:
        async with httpx.AsyncClient(timeout=180.0) as client:
            response = await client.post(VLM_COST_ESTIMATE_URL, json=payload)
            response.raise_for_status()
            result = response.json()
    except Exception as exc:
        logger.error("qwen.cost.error trace=%s type=%s", analysis_trace.get(), type(exc).__name__)
        raise RuntimeError("Local Qwen cost calculation failed") from exc

    required = ("total_cost", "parts_cost", "labor_cost", "gst")
    try:
        values = {key: int(result[key]) for key in required}
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Local Qwen cost response was incomplete") from exc
    if any(value < 0 for value in values.values()):
        raise RuntimeError("Local Qwen cost response contained a negative amount")
    if values["total_cost"] != values["parts_cost"] + values["labor_cost"] + values["gst"]:
        raise RuntimeError("Local Qwen cost response failed total validation")
    logger.info("qwen.cost.output trace=%s status=%d amounts_inr=%s elapsed_ms=%.0f",
                analysis_trace.get(), response.status_code, values, (time.monotonic() - started) * 1000)

    return {
        **values,
        "model": str(result.get("model") or "Local Qwen"),
        "catalog_matches": result.get("catalog_matches") if isinstance(result.get("catalog_matches"), list) else [],
    }


def _encode_full_frame(frame: Any) -> str | None:
    import cv2

    height, width = frame.shape[:2]
    max_dimension = 640
    scale = min(max_dimension / max(height, width), 1.0)
    if scale < 1.0:
        frame = cv2.resize(
            frame,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    ok, buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
    if not ok:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(buffer.tobytes()).decode("utf-8")


def _severity_score(value: str) -> float:
    return {"none": 0.0, "minor": 1.0, "semi_minor": 2.0, "moderate": 3.0,
            "semi_moderate": 4.0, "semi_severe": 5.0, "severe": 6.0}.get(str(value).lower(), 0.0)


def _severity_from_score(value: float) -> str:
    levels = ["none", "minor", "semi_minor", "moderate", "semi_moderate", "semi_severe", "severe"]
    return levels[max(0, min(6, int(value + 0.5)))]


def _canonical_qwen_label(value: str) -> str:
    label = " ".join(str(value or "other exterior part").strip().lower().replace("_", " ").split())
    if "rear" in label and "bumper" in label:
        return "rear bumper"
    if "front" in label and "bumper" in label:
        return "front bumper"
    if "bumper" in label:
        return "bumper"
    if "tail" in label and ("light" in label or "lamp" in label):
        return "taillight"
    if ("head" in label and ("light" in label or "lamp" in label)) or "headlamp" in label:
        return "headlight"
    if "windshield" in label or "windscreen" in label:
        return "windshield"
    if "window" in label or "glass" in label:
        return "window"
    if "mirror" in label:
        return "mirror"
    if "grille" in label or "grill" in label:
        return "grille"
    if "bonnet" in label or "hood" in label:
        return "bonnet"
    if "fender" in label or "quarter panel" in label:
        return "fender"
    if "door" in label:
        return "door"
    if "trunk" in label or "boot" in label or "tailgate" in label:
        return "trunk"
    if "wheel" in label or "tire" in label or "tyre" in label:
        return "wheel"
    if "scratch" in label or "paint" in label:
        return "paint damage"
    if "dent" in label:
        return "dent"
    return label[:60]


def _select_spaced_frames(candidates: list[dict[str, Any]], max_frames: int = 8, min_frames: int = 5) -> list[dict[str, Any]]:
    """Rank by YOLO frame score, then fill with temporally spread frames if needed."""
    selected: list[dict[str, Any]] = []
    ranked = sorted(candidates, key=lambda item: (item["score"], item["frame_index"]), reverse=True)
    for candidate in ranked:
        if candidate["score"] <= 0 or len(selected) >= max_frames:
            continue
        if all(abs(candidate["frame_index"] - item["frame_index"]) >= 2 for item in selected):
            selected.append(candidate)
    while len(selected) < min_frames:
        selected_indices = {item["frame_index"] for item in selected}
        remaining = [item for item in candidates if item["frame_index"] not in selected_indices and all(abs(item["frame_index"] - chosen["frame_index"]) >= 2 for chosen in selected)]
        if not remaining:
            break
        if not selected:
            chosen = remaining[len(remaining) // 2]
        else:
            chosen = max(remaining, key=lambda item: min(abs(item["frame_index"] - kept["frame_index"]) for kept in selected))
        selected.append(chosen)
    return sorted(selected, key=lambda item: item["frame_index"])


def _aggregate_qwen_frames(frame_results: list[dict[str, Any]], width: int, height: int) -> tuple[list[dict[str, Any]], float, str]:
    levels: dict[str, list[dict[str, Any]]] = {}
    visible_findings: dict[str, dict[tuple[str, str], list[dict[str, Any]]]] = {}
    per_frame_scores: list[float] = []
    for frame in frame_results:
        frame_damage_rows = frame.get("damages", [])
        frame_best: dict[str, dict[str, Any]] = {}
        for damage in frame_damage_rows if isinstance(frame_damage_rows, list) else []:
            label = _canonical_qwen_label(damage.get("label", ""))
            row = {**damage, "label": label, "frame_id": frame["frame_id"], "frame_index": frame["frame_index"], "image": frame["image"]}
            damage_type = _normalized_damage_type(damage.get("damage_type", ""))
            if damage_type:
                location = _finding_location(damage.get("location", ""))
                visible_findings.setdefault(label, {}).setdefault((damage_type, location), []).append(row)
            current = frame_best.get(label)
            if current is None or _severity_score(row["severity"]) > _severity_score(current["severity"]):
                frame_best[label] = row
        per_frame_scores.append(max((_severity_score(row["severity"]) for row in frame_best.values()), default=0.0))
        for label, row in frame_best.items():
            levels.setdefault(label, []).append(row)

    average_frame_score = sum(per_frame_scores) / max(1, len(per_frame_scores))
    aggregated: list[dict[str, Any]] = []
    for label, observations in sorted(levels.items(), key=lambda pair: sum(_severity_score(row["severity"]) for row in pair[1]) / max(1, len(frame_results)), reverse=True):
        # A missing finding in a frame contributes zero; the final part severity
        # is the mean across every Qwen-evaluated frame, as requested.
        mean_score = sum(_severity_score(row["severity"]) for row in observations) / max(1, len(frame_results))
        best = max(observations, key=lambda row: float(row.get("confidence", 0.0)))
        normalized_box = best.get("bbox", [0.0, 0.0, 1.0, 1.0])
        bbox = [
            float(normalized_box[0]) * width,
            float(normalized_box[1]) * height,
            float(normalized_box[2]) * width,
            float(normalized_box[3]) * height,
        ]
        notes = list(dict.fromkeys(str(row.get("note", "")).strip() for row in observations if row.get("note")))
        note = f"Average severity {_severity_from_score(mean_score)} across all {len(frame_results)} evaluated frames; visible in {len(observations)}. " + "; ".join(notes[:2])
        aggregated.append({
            "class_id": len(aggregated),
            "label": label,
            "confidence": sum(float(row.get("confidence", 0.5)) for row in observations) / len(observations),
            "bbox": bbox,
            "severity": _severity_from_score(mean_score),
            "severity_average_score": round(mean_score, 2),
            "severity_note": note[:480],
            "severity_source": "Qwen3-VL frame average",
            "frames_observed": len(observations),
            "frames_evaluated": len(frame_results),
            "evidence_frame_id": best["frame_id"],
            "evidence_image": best["image"],
            "damage_findings": [
                _summarize_finding(damage_type, location, rows)
                for (damage_type, location), rows in visible_findings.get(label, {}).items()
            ],
        })
    return aggregated, average_frame_score, _severity_from_score(average_frame_score)


def _normalized_damage_type(value: str) -> str:
    name = " ".join(str(value or "").lower().replace("_", " ").strip(" .").split())
    return {
        "none": "", "unknown": "", "unspecified": "", "n/a": "",
        "dents": "dent", "scratches": "scratch", "scuffs": "scuff",
        "cracks": "crack", "paint chips": "paint chip", "chipped paint": "paint chip",
    }.get(name, name)


def _finding_location(value: str) -> str:
    words = str(value or "").lower().replace("-", " ").replace("_", " ").split()
    return " ".join(word for word in ("front", "rear", "left", "right") if word in words)


def _summarize_finding(damage_type: str, location: str, observations: list[dict[str, Any]]) -> dict[str, Any]:
    ranked = sorted(observations, key=lambda row: (_severity_score(row["severity"]), row["confidence"]), reverse=True)
    best = ranked[0]
    notes: dict[str, str] = {}
    for row in ranked:
        note = str(row.get("note") or "").strip()
        if note:
            notes.setdefault(note.rstrip(".").casefold(), note)
    return {
        "damage_type": damage_type,
        "location": location,
        "severity": best["severity"],
        "observations": list(notes.values())[:3],
        "evidence_frame_id": best["frame_id"],
        "bbox": best.get("bbox", [0.0, 0.0, 1.0, 1.0]),
    }


async def _annotate_and_predict(
    video_path: Path,
    base_url: str,
    damage_context: dict[str, Any],
    rc_vehicle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    import time
    start_time = time.time()
    import cv2

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise RuntimeError("Could not open uploaded video.")
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    if width <= 0 or height <= 0:
        capture.release()
        raise RuntimeError(f"Invalid video dimensions: {width}x{height}")
    if fps <= 0 or fps > 240:
        logger.warning("Invalid FPS reported (%s). Falling back to 30 FPS.", fps)
        fps = 30.0

    # YOLO is only a frame-quality ranker. Its classes and boxes never become
    # damage names, damage regions, or Qwen prompt content.
    candidates: list[dict[str, Any]] = []
    sample_interval = max(1, int(round(fps / 5.0)))
    try:
        from ultralytics import YOLO
        if not MODEL_PATH.exists():
            raise FileNotFoundError(f"Missing model file: {MODEL_PATH}")
        global MODEL
        model = MODEL or YOLO(str(MODEL_PATH))
    except Exception as exc:
        logger.warning("YOLO frame ranking unavailable; using Qwen 3 FPS fallback: %s", exc)
        model = None

    frame_index = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        frame_index += 1
        if frame_index % sample_interval != 0:
            continue
        score = 0.0
        if model is not None:
            try:
                fh, fw = frame.shape[:2]
                scale = min(1280 / max(fh, fw), 1.0)
                candidate_frame = frame if scale >= 1.0 else cv2.resize(frame, (int(fw * scale), int(fh * scale)), interpolation=cv2.INTER_AREA)
                results = model.predict(candidate_frame, conf=DETECTION_CONFIDENCE_THRESHOLD, verbose=False, imgsz=768, device=YOLO_DEVICE)
                if results and len(results[0].boxes) > 0:
                    # A confidence sum ranks frame salience only; class names and boxes are discarded.
                    score = sum(float(value) for value in results[0].boxes.conf.tolist())
            except Exception:
                logger.exception("YOLO frame scoring failed at frame %d; frame will remain available for fallback selection.", frame_index)
        encoded = _encode_full_frame(frame)
        if encoded:
            candidates.append({"frame_index": frame_index, "score": score, "image": encoded})
    capture.release()
    if not candidates:
        raise RuntimeError("No readable video frames were found.")

    selected = _select_spaced_frames(candidates)
    selection_mode = "yolo_ranked"
    if not any(item["score"] > 0 for item in candidates):
        # When YOLO sees nothing, send every frame sampled at 3 FPS to Qwen.
        logger.info("YOLO found no candidate frames; extracting the video at 3 FPS for Qwen.")
        fallback_capture = cv2.VideoCapture(str(video_path))
        fallback_candidates: list[dict[str, Any]] = []
        fallback_interval = max(1, int(round(fps / 3.0)))
        fallback_index = 0
        while True:
            ok, frame = fallback_capture.read()
            if not ok:
                break
            fallback_index += 1
            if fallback_index % fallback_interval == 0:
                encoded = _encode_full_frame(frame)
                if encoded:
                    fallback_candidates.append({"frame_index": fallback_index, "score": 0.0, "image": encoded})
        fallback_capture.release()
        selected = fallback_candidates
        selection_mode = "qwen_fallback_3fps"

    # Keep at least five unique, nonconsecutive source frames.
    selected = sorted(selected, key=lambda item: item["frame_index"])
    nonconsecutive: list[dict[str, Any]] = []
    for item in selected:
        if not nonconsecutive or item["frame_index"] - nonconsecutive[-1]["frame_index"] >= 2:
            nonconsecutive.append(item)
    selected = nonconsecutive
    if len(selected) < 5:
        raise RuntimeError("This video is too short to provide five separate, nonconsecutive frames for Qwen evaluation.")

    frame_items: list[dict[str, Any]] = []
    for item in selected:
        frame_items.append({
            "frame_id": f"frame-{item['frame_index']}",
            "frame_index": item["frame_index"],
            "image": item["image"],
            "yolo_frame_score": round(float(item["score"]), 4),
        })
    if len(frame_items) < 5:
        raise RuntimeError("Fewer than five distinct video frames could be prepared for Qwen evaluation.")

    # Qwen receives image-only frame records, never YOLO class names or boxes.
    frame_results = await _request_vlm_severity(frame_items, damage_context)
    if not frame_results or len(frame_results) < 5:
        raise RuntimeError("Qwen frame evaluation failed or returned fewer than five frames.")
    detections, average_frame_score, average_frame_severity = _aggregate_qwen_frames(frame_results, width, height)

    evidence_frames = []
    for result in frame_results:
        frame_damage = result.get("damages", [])
        evidence_frames.append({
            "frame_id": result["frame_id"],
            "frame_index": result["frame_index"],
            "damage_count": len(frame_damage),
            "damage_labels": [_canonical_qwen_label(item.get("label", "")) for item in frame_damage],
            "frame_severity": _severity_from_score(max((_severity_score(item.get("severity", "none")) for item in frame_damage), default=0.0)),
            "selection_score": next((item["yolo_frame_score"] for item in frame_items if item["frame_id"] == result["frame_id"]), 0.0),
        })

    # Keep the highest-ranked selected frame as the overview; damage cards get
    # their own best Qwen evidence frame below.
    best_frame_item = max(frame_items, key=lambda item: item["yolo_frame_score"])
    annotated_image = best_frame_item["image"].split(",", 1)[-1]
    best_frame_index = best_frame_item["frame_index"]
    detection_frames = []
    for detection in detections:
        detection_frames.append({
            "detection_id": f"{detection['label']}-{detection['class_id']}",
            "frame_id": detection["evidence_frame_id"],
            "label": detection["label"],
            "confidence": detection["confidence"],
            "bbox": detection["bbox"],
            "image": detection.pop("evidence_image"),
        })
    sent_frame_ids = {frame["frame_id"] for frame in detection_frames}
    finding_frame_ids = {
        finding["evidence_frame_id"]
        for detection in detections
        for finding in detection["damage_findings"]
    }
    for frame in frame_results:
        frame_id = frame["frame_id"]
        if frame_id in finding_frame_ids and frame_id not in sent_frame_ids:
            detection_frames.append({
                "detection_id": f"evidence-{frame_id}",
                "frame_id": frame_id,
                "label": "",
                "confidence": 0,
                "bbox": [],
                "image": frame["image"],
            })

    if detections:
        labels = ", ".join(item["label"] for item in detections)
        summary = f"Qwen identified {len(detections)} visible damage area(s): {labels}."
    else:
        summary = f"Qwen found no visible damage across {len(frame_results)} evaluated frames."

    screen_flags = [item for item in frame_results if item.get("screen_recording_suspected")]
    screen_recording_check = {
        "flagged": bool(screen_flags),
        "confidence": max((float(item.get("screen_recording_confidence", 0.0)) for item in frame_results), default=0.0),
        "evidence": list(dict.fromkeys(evidence for item in screen_flags for evidence in item.get("screen_recording_evidence", [])))[:4],
        "source": "Qwen3-VL-4B car-damage QLoRA",
    }
    qwen_cost_estimate = await _request_qwen_cost_estimate(detections, damage_context, rc_vehicle)
    model_reasoning = [
        f"Qwen visually assessed {len(frame_results)} distinct frames; frame selection mode: {selection_mode}.",
        f"Mean per-frame severity was {average_frame_severity} ({average_frame_score:.2f}/6), averaged over all evaluated frames.",
        f"Qwen cost estimate: ₹{qwen_cost_estimate['total_cost']:,} from the Qwen-identified visible parts and averaged severities.",
    ]

    logger.info("[AI INFERENCE SUMMARY] Qwen frames=%d | YOLO mode=%s | detections=%d | elapsed=%.2fs | %s",
                len(frame_results), selection_mode, len(detections), time.time() - start_time, summary)
    return {
        "annotated_image": f"data:image/jpeg;base64,{annotated_image}",
        "detection_frames": detection_frames,
        "evaluated_frames": evidence_frames,
        "frames_evaluated": len(frame_results),
        "frame_selection_mode": selection_mode,
        "average_frame_severity": average_frame_severity,
        "average_frame_severity_score": round(average_frame_score, 2),
        "detections": detections,
        "source_frame": best_frame_index,
        "bbox_coordinate_space": "source_pixels_xyxy",
        "source_dimensions": {"width": width, "height": height},
        "summary": summary,
        "model_reasoning": model_reasoning,
        "qwen_cost_estimate": qwen_cost_estimate,
        "screen_recording_check": screen_recording_check,
    }


@app.post("/analyze-video")
async def analyze_video(
    request: Request,
    file: UploadFile = File(...),
    damage_location: str = Form("unspecified"),
    damaged_parts_count: int = Form(1),
    damage_extent: str = Form("localized"),
    reported_damage_type: str = Form("unspecified"),
    incident_description: str = Form(""),
    vehicle_model: str = Form(""),
    vehicle_model_id: str = Form(""),
    vehicle_model_year: str = Form(""),
    vehicle_variant: str = Form(""),
    vehicle_on_road_price: str = Form("0"),
    vehicle_price_city: str = Form("Mumbai"),
    vehicle_price_as_of: str = Form(""),
    rc_vehicle: str = Form(""),
    trace_id: str = Form(""),
):
    suffix = Path(file.filename).suffix.lower() or ".mp4"
    temp_path = ROOT / f"upload_{uuid.uuid4().hex}{suffix}"
    content = await file.read()
    temp_path.write_bytes(content)
    try:
        trace_id = str(uuid.UUID(trace_id))
    except ValueError:
        trace_id = str(uuid.uuid4())
    trace_token = analysis_trace.set(trace_id)
    started = time.monotonic()
    logger.info("inference.input trace=%s video_bytes=%d model=%r has_rc_context=%s",
                trace_id, len(content), vehicle_model[:100], bool(rc_vehicle))
    try:
        base_url = str(request.base_url).rstrip('/')
        try:
            parsed_vehicle_price = max(0.0, float(vehicle_on_road_price or 0))
        except (TypeError, ValueError):
            parsed_vehicle_price = 0.0
        if not math.isfinite(parsed_vehicle_price):
            parsed_vehicle_price = 0.0
        try:
            parsed_vehicle_year = int(vehicle_model_year) if vehicle_model_year else None
            if parsed_vehicle_year is not None and not 1900 <= parsed_vehicle_year <= 2100:
                parsed_vehicle_year = None
        except (TypeError, ValueError):
            parsed_vehicle_year = None
        damage_context = {
            "location": damage_location,
            "parts_count": max(1, min(12, damaged_parts_count)),
            "extent": damage_extent,
            "reported_damage_type": reported_damage_type,
            "incident_description": incident_description,
            "vehicle_model": vehicle_model[:100],
            "vehicle_model_id": vehicle_model_id[:100],
            "vehicle_model_year": parsed_vehicle_year,
            "vehicle_variant": vehicle_variant[:80],
            "vehicle_on_road_price": parsed_vehicle_price,
            "vehicle_price_city": vehicle_price_city[:60] or "Mumbai",
            "vehicle_price_as_of": vehicle_price_as_of[:20],
        }
        try:
            rc_cost_context = json.loads(rc_vehicle) if 0 < len(rc_vehicle) <= 4096 else None
        except ValueError:
            rc_cost_context = None
        result = await _annotate_and_predict(
            temp_path, base_url, damage_context,
            rc_cost_context if isinstance(rc_cost_context, dict) else None,
        )
        result["damage_context"] = damage_context
        logger.info("inference.output trace=%s detections=%d elapsed_ms=%.0f",
                    trace_id, len(result["detections"]), (time.monotonic() - started) * 1000)
        return JSONResponse(result)
    except Exception as error:
        logger.error("inference.error trace=%s type=%s elapsed_ms=%.0f",
                     trace_id, type(error).__name__, (time.monotonic() - started) * 1000)
        raise
    finally:
        analysis_trace.reset(trace_token)
        if temp_path.exists():
            temp_path.unlink()


@app.post("/verify-face")
async def verify_face(payload: FaceVerifyRequest):
    import cv2
    import numpy as np
    
    try:
        raw = payload.frame.split(",")[-1]
        img_bytes = base64.b64decode(raw)
        nparr = np.frombuffer(img_bytes, np.uint8)
        frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if frame is None:
            return JSONResponse({"verified": False, "face_count": 0, "confidence": 0.0, "face_crop": None})

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        
        frontal_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        profile_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")

        faces = frontal_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(60, 60))
        if len(faces) == 0:
            faces = profile_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(60, 60))

        verified = len(faces) > 0
        face_count = len(faces)
        confidence = 0.0
        face_crop_b64 = None

        if verified:
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
            pad = int(min(w, h) * 0.20)
            x1 = max(0, x - pad)
            y1 = max(0, y - pad)
            x2 = min(frame.shape[1], x + w + pad)
            y2 = min(frame.shape[0], y + h + pad)
            face_crop = frame[y1:y2, x1:x2]

            ok, buf = cv2.imencode(".jpg", face_crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ok:
                face_crop_b64 = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()

            confidence = round((w * h) / (frame.shape[0] * frame.shape[1]) * 10, 2)
            confidence = min(confidence, 0.99)

        return JSONResponse({
            "verified": verified,
            "face_count": face_count,
            "confidence": confidence,
            "face_crop": face_crop_b64
        })
    except Exception as e:
        return JSONResponse({"verified": False, "face_count": 0, "confidence": 0.0, "face_crop": None, "error": str(e)}, status_code=500)


@app.on_event("startup")
async def startup_load_model():
    global MODEL
    try:
        import ultralytics.nn.modules.head as _head
        import ultralytics.nn.modules.block as _block
        for mod in [_head, _block]:
            for attr in ["Segment", "Detect", "Pose", "Classify", "OBB", "WorldDetect", "Proto", "C2f"]:
                if hasattr(mod, attr) and not hasattr(mod, f"{attr}26"):
                    setattr(mod, f"{attr}26", getattr(mod, attr))
        
        from ultralytics import YOLO
        if MODEL is None and MODEL_PATH.exists():
            MODEL = YOLO(str(MODEL_PATH))
            logger.info(
                "Final YOLO model loaded once at startup; classes: %s",
                MODEL.names,
            )
    except Exception:
        logger.exception("Failed loading YOLO model at startup")


@app.get("/health")
def health():
    return {
        "status": "ok" if MODEL is not None else ("degraded" if MODEL_PATH.exists() else "unavailable"),
        "model": str(MODEL_PATH),
        "model_exists": MODEL_PATH.exists(),
        "model_ready": MODEL is not None,
    }


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    port = int(os.getenv("AI_SERVER_PORT", "8001"))
    uvicorn.run(app, host=os.getenv("AIVALA_INTERNAL_HOST", "127.0.0.1"), port=port)
