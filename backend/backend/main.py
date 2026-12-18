"""AIVALA Standalone Fraud Detection API Server.

Exposes the 4-layer digital forensics fraud detection pipeline via:
- POST /verify-claim
- POST /verify-claim/
- POST /api/v1/fraud-check
- POST /api/v1/fraud-check/
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import time
import hashlib
import hmac
import json
import math
import re
import uuid
from pathlib import Path
from typing import Any, List

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

try:
    import av
except ImportError:
    av = None

try:
    import imageio_ffmpeg
except ImportError:
    imageio_ffmpeg = None

from fraud_pipeline import (
    AivalaFraudPipeline,
    _connect,
    fingerprint_video,
    get_all_historical_fingerprints,
    get_all_historical_phashes,
    store_fingerprint,
)
from legacy_evidence import generate_audit_receipt
from auth import require_operator, verify_bearer
from vaahan import lookup_vehicle, vehicle_cost_context

logger = logging.getLogger("AivalaFraudAPI")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def _env_enabled(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


# Explicit test switch for local development. Authentication is handled by the
# same switch in auth.py.
TESTING_SECURITY_DISABLED = _env_enabled("AIVALA_DISABLE_SECURITY_FOR_TESTING")
if TESTING_SECURITY_DISABLED:
    logger.warning("TEST MODE ACTIVE: gateway authentication and all four forensic layers are disabled")

app = FastAPI(title="AIVALA Standalone 4-Layer Fraud Detection Server")


@app.middleware("http")
async def log_http_exchange(request: Request, call_next):
    request.state.trace_id = str(uuid.uuid4())
    started = time.monotonic()
    logger.info("http.input trace=%s method=%s path=%r bytes=%r",
                request.state.trace_id, request.method, request.url.path, request.headers.get("content-length"))
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request.state.trace_id
        return response
    finally:
        logger.info("http.output trace=%s status=%d elapsed_ms=%.0f",
                    request.state.trace_id, status, (time.monotonic() - started) * 1000)


_default_origins = "capacitor://localhost,http://localhost,https://localhost,http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173"
_allowed_origins = [origin.strip() for origin in os.getenv("AIVALA_ALLOWED_ORIGINS", _default_origins).split(",") if origin.strip()]
if "*" in _allowed_origins:
    raise RuntimeError("AIVALA_ALLOWED_ORIGINS cannot contain '*' when credentialed browser access is enabled")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "ngrok-skip-browser-warning"],
)

# In-memory fallback for transaction tracking when the durable SQLite ledger is
# unavailable.  The durable store remains authoritative; this prevents the
# error path itself from raising NameError and masking the original failure.
CLAIM_HISTORY_LEDGER: dict[str, dict[str, Any]] = {}

# Initialize pipeline and load historical pHash DB from persistent SQLite database
fraud_pipeline = AivalaFraudPipeline()
try:
    historical_phash_db: List[str] = get_all_historical_phashes()
    logger.info(f"Loaded {len(historical_phash_db)} historical pHashes from SQLite database")
except Exception as db_init_err:
    logger.warning(f"Could not load historical pHashes from SQLite: {db_init_err}")
    historical_phash_db: List[str] = []

@app.on_event("startup")
def startup_event():
    global historical_phash_db
    try:
        historical_phash_db = get_all_historical_phashes()
        logger.info(f"Startup: Loaded {len(historical_phash_db)} pHash records from SQLite DB")
    except Exception as exc:
        logger.warning(f"Startup DB load error: {exc}")
    try:
        with _connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS verification_transactions (
                request_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                state TEXT NOT NULL, outcome_json TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
            )""")
            connection.execute("""CREATE TABLE IF NOT EXISTS verification_results (
                claim_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, response_json TEXT NOT NULL, created_at REAL NOT NULL
            )""")
            connection.commit()
    except Exception:
        logger.exception("Unable to initialize verification transaction storage")


def _track(request_id: str, claim_id: str, owner_id: str, state: str, outcome: dict[str, Any] | None = None) -> None:
    logger.info("claim.stage trace=%s state=%s", request_id, state)
    """Keep a redacted local ledger and durable terminal transaction record."""
    now = time.time()
    CLAIM_HISTORY_LEDGER[request_id] = {"request_id": request_id, "claim_id": claim_id, "owner_id": owner_id, "state": state, "updated_at": now}
    try:
        with _connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS verification_transactions (
                request_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                state TEXT NOT NULL, outcome_json TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
            )""")
            existing = connection.execute("SELECT claim_id, owner_id FROM verification_transactions WHERE request_id=?", (request_id,)).fetchone()
            if existing and existing != (claim_id, owner_id):
                raise ValueError("request identifier collision")
            connection.execute("""INSERT INTO verification_transactions (request_id, claim_id, owner_id, state, outcome_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET state=excluded.state, outcome_json=excluded.outcome_json, updated_at=excluded.updated_at""",
                (request_id, claim_id, owner_id, state, json.dumps(outcome, sort_keys=True) if outcome else None, now, now))
            connection.commit()
    except Exception:
        logger.exception("Unable to persist transaction tracking request=%s", request_id)


def _stored_result(claim_id: str, owner_id: str) -> dict[str, Any] | None:
    try:
        with _connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS verification_results (
                claim_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, response_json TEXT NOT NULL, created_at REAL NOT NULL
            )""")
            row = connection.execute("SELECT owner_id, response_json FROM verification_results WHERE claim_id=?", (claim_id,)).fetchone()
        if not row:
            return None
        if row[0] != owner_id:
            raise HTTPException(status_code=403, detail="This claim belongs to another account.")
        return json.loads(row[1])
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unable to load existing claim result")
        return None


def _safe_inference_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("detections"), list):
        raise ValueError("missing detections")
    for detection in payload["detections"]:
        if not isinstance(detection, dict) or not isinstance(detection.get("bbox"), list) or len(detection["bbox"]) != 4:
            raise ValueError("malformed detection")
    return payload


async def _forward_to_inference(path: str, filename: str, content_type: str | None, context: dict[str, Any]) -> dict[str, Any]:
    """Call the private YOLO/Qwen service and reject malformed upstream data."""
    # Qwen evaluates multiple frames in batches; allow the requested 3 FPS
    # no-YOLO fallback to finish on longer evidence videos.
    timeout = httpx.Timeout(connect=15.0, read=1800.0, write=120.0, pool=15.0)
    url = os.getenv("AI_INFERENCE_SERVER_URL", "http://127.0.0.1:8001/analyze-video").strip()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            with open(path, "rb") as evidence:
                response = await client.post(url, files={"file": (filename, evidence, content_type or "video/mp4")}, data=context)
        if response.status_code >= 500:
            raise RuntimeError("upstream unavailable")
        if response.status_code >= 400:
            raise ValueError("upstream rejected evidence")
        return _safe_inference_payload(response.json())
    except httpx.TimeoutException as exc:
        raise TimeoutError("inference timeout") from exc
    except httpx.RequestError as exc:
        raise RuntimeError("inference connection failed") from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError("invalid inference response") from exc


def _convert_webm_to_mp4(src: str, dst: str) -> bool:
    """Converts a .webm video to .mp4 using PyAV or imageio-ffmpeg.

    Guarantees OpenCV cv2.VideoCapture extracts frames cleanly without
    system binary dependencies on macOS.
    """
    # Strategy 1: PyAV direct stream decoding and H.264 muxing
    if av is not None:
        try:
            container_in = av.open(src)
            video_stream_in = next((s for s in container_in.streams if s.type == 'video'), None)
            if video_stream_in:
                container_out = av.open(dst, mode='w', format='mp4')
                fps = video_stream_in.average_rate or 30
                video_stream_out = container_out.add_stream('h264', rate=fps)
                video_stream_out.width = video_stream_in.codec_context.width or 1280
                video_stream_out.height = video_stream_in.codec_context.height or 720
                video_stream_out.pix_fmt = 'yuv420p'

                for packet in container_in.demux(video_stream_in):
                    for frame in packet.decode():
                        for out_packet in video_stream_out.encode(frame):
                            container_out.mux(out_packet)

                for out_packet in video_stream_out.encode():
                    container_out.mux(out_packet)

                container_out.close()
                container_in.close()

                if os.path.exists(dst) and os.path.getsize(dst) > 0:
                    logger.info(f"PyAV successfully converted {src} to {dst}")
                    return True
        except Exception as pyav_err:
            logger.warning(f"PyAV conversion attempt notice: {pyav_err}")

    # Strategy 2: Standalone imageio-ffmpeg executable
    if imageio_ffmpeg is not None:
        try:
            ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
            cmd = [ffmpeg_exe, "-y", "-i", src, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", dst]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if res.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
                logger.info(f"imageio-ffmpeg successfully converted {src} to {dst}")
                return True
        except Exception as img_err:
            logger.warning(f"imageio-ffmpeg conversion attempt notice: {img_err}")

    # Strategy 3: System ffmpeg CLI
    try:
        ffmpeg_exe = os.getenv("AIVALA_FFMPEG_BIN", "").strip() or "ffmpeg"
        cmd_sys = [ffmpeg_exe, "-y", "-i", src, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", dst]
        res_sys = subprocess.run(cmd_sys, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if res_sys.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
            return True
    except Exception:
        pass

    return False


@app.get("/")
def read_root():
    return {
        "status": "AIVALA 4-Layer Fraud Detection Server Operational",
        "historical_records": len(historical_phash_db),
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "AIVALA Standalone Fraud Detection Backend",
    }


@app.get("/readiness")
def readiness():
    """Report gateway plus private model-service readiness separately."""
    def probe(url: str) -> dict[str, Any]:
        try:
            response = httpx.get(url, timeout=2.0, follow_redirects=False)
            return {"status": "ok" if response.status_code < 500 else "error", "http": response.status_code}
        except Exception as exc:
            return {"status": "unavailable", "detail": type(exc).__name__}

    inference_url = os.getenv("AI_INFERENCE_SERVER_URL", "http://127.0.0.1:8001/analyze-video")
    qwen_url = os.getenv("VLM_SEVERITY_URL", "http://127.0.0.1:7860/severity")
    yolo_health = inference_url.rsplit("/", 1)[0].rstrip("/") + "/health"
    qwen_health = qwen_url.rsplit("/", 1)[0].rstrip("/") + "/health"
    services = {"gateway": {"status": "ok"}, "yolo": probe(yolo_health), "qwen": probe(qwen_health)}
    ready = all(item.get("status") == "ok" for item in services.values())
    return JSONResponse(status_code=200 if ready else 503, content={"status": "ready" if ready else "degraded", "services": services})


@app.get("/tracking-logs/")
def get_all_logs(authorization: str | None = Header(None), limit: int = 50, offset: int = 0):
    """Operator-only, redacted and paginated transaction history."""
    require_operator(authorization)
    bounded_limit = min(max(limit, 1), 100)
    try:
        with _connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM verification_transactions").fetchone()[0]
            rows = connection.execute("SELECT request_id, claim_id, owner_id, state, created_at, updated_at FROM verification_transactions ORDER BY updated_at DESC LIMIT ? OFFSET ?", (bounded_limit, max(offset, 0))).fetchall()
        records = [{"request_id": row[0], "claim_id": row[1], "owner_id": row[2], "state": row[3], "created_at": row[4], "updated_at": row[5]} for row in rows]
    except Exception:
        records = list(CLAIM_HISTORY_LEDGER.values())[max(offset, 0):max(offset, 0) + bounded_limit]
        total = len(CLAIM_HISTORY_LEDGER)
    return {"total_records": total, "records": records, "offset": max(offset, 0), "limit": bounded_limit}


def _require_development_code(code: str) -> None:
    configured = os.getenv("AIVALA_DEV_FORENSICS_CODE", "").strip()
    if len(configured) < 16 or not hmac.compare_digest(configured.encode(), code.encode()):
        raise HTTPException(status_code=403, detail="Development access code is invalid or unavailable.")


@app.post("/development/forensics")
def authorize_development_forensics(code: str = Form(...), authorization: str | None = Header(None)):
    verify_bearer(authorization)
    _require_development_code(code)
    return {"allowed": True}


@app.post("/verify-claim")
@app.post("/verify-claim/")
@app.post("/api/v1/fraud-check")
@app.post("/api/v1/fraud-check/")
async def verify_claim(
    request: Request,
    file: UploadFile = File(None),
    video: UploadFile = File(None),
    claim_id: str = Form(None),
    incident_datetime: str = Form(None),
    damage_location: str = Form(None),
    damaged_parts_count: str = Form(None),
    damage_extent: str = Form(None),
    reported_damage_type: str = Form(None),
    incident_description: str = Form(None),
    latitude: str = Form(None),
    longitude: str = Form(None),
    vehicle_number: str = Form(None),
    vehicle_model: str = Form(""),
    vehicle_model_id: str = Form(""),
    vehicle_model_year: str = Form(""),
    vehicle_variant: str = Form(""),
    vehicle_on_road_price: str = Form("0"),
    vehicle_price_city: str = Form("Mumbai"),
    vehicle_price_as_of: str = Form(""),
    policyholder_name: str = Form(None),
    account_name: str = Form(None),
    development_forensics_code: str = Form(""),
    authorization: str | None = Header(None),
):
    """4-Layer Digital Forensics Fraud Detection & Verification Endpoint."""
    upload_file = file or video
    temp_path: str | None = None
    converted_mp4_path: str | None = None
    current_claim_id = "UNKNOWN"
    request_id = request.state.trace_id
    identity = verify_bearer(authorization)
    owner_id = identity["uid"]
    if development_forensics_code:
        _require_development_code(development_forensics_code)
    test_mode = TESTING_SECURITY_DISABLED or bool(development_forensics_code)
    # Layer 4 passes if ANY of these names matches the plate's registered owner.
    name_candidates = [
        (policyholder_name or "").strip(),
        (account_name or "").strip(),
        (identity.get("name", "") or "").strip(),
    ]
    name_candidates = [name for name in name_candidates if name]
    policyholder_name = name_candidates[0] if name_candidates else ""
    alternate_names = name_candidates[1:]

    try:
        if not upload_file or (file is not None and video is not None):
            logger.error("Neither 'file' nor 'video' field was sent in multipart form data")
            return JSONResponse(
                status_code=400,
                content={
                    "status": "INVALID_MEDIA",
                    "request_id": request_id,
                    "error_code": "EXACTLY_ONE_FILE_REQUIRED",
                    "reason": "Send exactly one evidence video using the 'file' or 'video' form field.",
                },
            )

        cid_clean = re.sub(r"[^A-Za-z0-9_-]", "", str(claim_id or ""))[:80]
        current_claim_id = cid_clean if cid_clean else f"CLM-LOCAL-{int(time.time() * 1000)}"
        # Do not reuse a stored production decision while testing the bypass.
        prior_result = None if test_mode else _stored_result(current_claim_id, owner_id)
        if prior_result is not None and (prior_result.get("ai_result") or {}).get("qwen_cost_estimate"):
            logger.info("claim.replay trace=%s outcome=%s", request_id, prior_result.get("status"))
            return prior_result
        _track(request_id, current_claim_id, owner_id, "UPLOADING")
        filename = upload_file.filename or "evidence.mp4"
        suffix = Path(filename).suffix.lower() or ".mp4"

        with tempfile.NamedTemporaryFile(prefix="aivala_fraud_", suffix=suffix, delete=False) as target:
            temp_path = target.name
            while chunk := await upload_file.read(1024 * 1024):
                target.write(chunk)

        if not temp_path or os.path.getsize(temp_path) == 0:
            _track(request_id, current_claim_id, owner_id, "INVALID_EVIDENCE")
            return JSONResponse(
                status_code=400,
                content={
                    "status": "INVALID_MEDIA",
                    "failed_layer": 1,
                    "reason": "Uploaded video file is empty (0 bytes)",
                },
            )

        logger.info(
            "claim.input trace=%s video_bytes=%d model=%r model_year=%r variant_supplied=%s "
            "registration_supplied=%s damage_location=%r damage_extent=%r part_count=%r description_supplied=%s",
            request_id, os.path.getsize(temp_path), (vehicle_model or "")[:100],
            (vehicle_model_year or "")[:16], bool(vehicle_variant), bool(vehicle_number),
            (damage_location or "")[:50], (damage_extent or "")[:30], (damaged_parts_count or "")[:10],
            bool(incident_description),
        )
        # Convert .webm to .mp4 using PyAV / imageio-ffmpeg in threadpool to prevent blocking OpenCV
        original_sha256 = hashlib.sha256(Path(temp_path).read_bytes()).hexdigest()
        audit_target_path = temp_path
        analysis_filename = filename
        analysis_content_type = upload_file.content_type or "video/mp4"
        if temp_path.lower().endswith(".webm") or suffix == ".webm":
            mp4_target = temp_path.rsplit(".", 1)[0] + "_converted.mp4"
            ok = await run_in_threadpool(_convert_webm_to_mp4, temp_path, mp4_target)
            if ok:
                converted_mp4_path = mp4_target
                audit_target_path = converted_mp4_path
                analysis_filename = f"{Path(filename).stem}.mp4"
                analysis_content_type = "video/mp4"
                logger.info(f"Successfully converted WebM to MP4: {audit_target_path}")
            else:
                _track(request_id, current_claim_id, owner_id, "CONVERSION_FAILURE")
                return JSONResponse(status_code=503, content={"status": "INFRA_FAILURE", "claim_id": current_claim_id, "request_id": request_id, "error_code": "WEBM_CONVERSION_FAILED", "reason": "The evidence video could not be converted for analysis. Your evidence can be retried."})

        logger.info(f"Executing 4-layer audit on target file {audit_target_path} for claim {current_claim_id}")

        if test_mode:
            stage_names = {
                "stage1_exif": "Metadata and container integrity",
                "stage2_phash": "Duplicate and motion fingerprint",
                "stage3_ela": "Visual tampering and screen replay",
                "stage4_registration": "Vehicle registration & policyholder validation",
            }
            test_pipeline = {
                "schema_version": 3,
                "overallStatus": "BYPASSED",
                "timestamp": time.time(),
                **{
                    key: {
                        "stage": index,
                        "name": name,
                        "shortName": name,
                        "status": "SKIPPED",
                        "details": "Fully disabled for local testing. Evidence authenticity was not checked.",
                    }
                    for index, (key, name) in enumerate(stage_names.items(), start=1)
                },
            }
            audit_result = {
                "passed": True,
                "status": "TEST_MODE",
                "reason": "Test mode: all forensic checks were skipped.",
                "security_pipeline": test_pipeline,
            }
            logger.warning("TEST MODE: all four forensic checks skipped for claim=%s", current_claim_id)
        else:
            # Run CPU-heavy 4-layer audit in worker threadpool
            historical_fingerprints = await run_in_threadpool(get_all_historical_fingerprints)
            # A lost-response retry must not flag the claim's own persisted evidence.
            historical_fingerprints = [item for item in historical_fingerprints if item.get("claim_id") != current_claim_id]
            try:
                audit_result = await run_in_threadpool(
                    fraud_pipeline.run_4_layer_audit,
                    audit_target_path,
                    historical_fingerprints,
                    damage_location or None,
                    vehicle_number or None,
                    policyholder_name or None,
                    alternate_names,
                )
            except Exception:
                logger.exception("Forensic engine raised for claim=%s", current_claim_id)
                _track(request_id, current_claim_id, owner_id, "FORENSIC_ENGINE_FAILURE")
                return JSONResponse(
                    status_code=503,
                    content={
                        "status": "INFRA_FAILURE",
                        "claim_id": current_claim_id,
                        "request_id": request_id,
                        "error_code": "FORENSIC_ENGINE_FAILURE",
                        "reason": "Verification service unavailable. Your recording can be retried.",
                    },
                )
        _track(
            request_id,
            current_claim_id,
            owner_id,
            "TEST_MODE_FORENSICS_SKIPPED" if test_mode else "FORENSICS_COMPLETE",
        )

        if not audit_result.get("passed"):
            failed_layer = audit_result.get("failed_layer", 1)
            internal_reason = audit_result.get("reason", "Failed forensic verification")
            # Log exact internal layer failure for server debugging
            logger.warning(f"INTERNAL AUDIT REJECTION: Claim {current_claim_id} rejected at layer {failed_layer}: {internal_reason}")
            
            if str(audit_result.get("error_code", "")).startswith("FORENSIC_ENGINE"):
                _track(request_id, current_claim_id, owner_id, "FORENSIC_ENGINE_FAILURE")
                return JSONResponse(
                    status_code=503,
                    content={
                        "status": "INFRA_FAILURE",
                        "claim_id": current_claim_id,
                        "request_id": request_id,
                        "error_code": audit_result.get("error_code"),
                        "reason": "Verification service unavailable. Your recording can be retried.",
                        "security_pipeline": audit_result.get("security_pipeline", {}),
                    },
                )

            # User-facing security reason
            generic_user_reason = "Verification Failed: Evidence video did not pass security verification guidelines. Please record a new video."
            rejection_reason = "Policy failed" if failed_layer == 4 else generic_user_reason
            if failed_layer == 4 and "security_pipeline" in audit_result and "stage4_registration" in audit_result["security_pipeline"]:
                audit_result["security_pipeline"]["stage4_registration"]["details"] = "Policy failed"
            _track(request_id, current_claim_id, owner_id, "REJECTED_FORENSICS")
            
            return JSONResponse(
                status_code=400,
                content={
                    "status": "REJECTED_FRAUD",
                    "request_id": request_id,
                    "failed_layer": failed_layer,
                    "error_code": audit_result.get("error_code", "FORENSIC_REJECTED"),
                    "reason": rejection_reason,
                    "security_pipeline": audit_result.get("security_pipeline", {}),
                },
            )

        new_phash = audit_result.get("phash", "")

        try:
            parsed_vehicle_price = float(vehicle_on_road_price or 0)
        except (TypeError, ValueError):
            parsed_vehicle_price = 0.0
        if not math.isfinite(parsed_vehicle_price) or parsed_vehicle_price < 0:
            parsed_vehicle_price = 0.0
        try:
            parsed_vehicle_year = int(vehicle_model_year) if vehicle_model_year else None
            if parsed_vehicle_year is not None and not 1900 <= parsed_vehicle_year <= 2100:
                parsed_vehicle_year = None
        except (TypeError, ValueError):
            parsed_vehicle_year = None
        context = {
            "claim_id": current_claim_id,
            "incident_datetime": incident_datetime or "",
            "damage_location": damage_location or "unspecified",
            "damaged_parts_count": damaged_parts_count or "1",
            "damage_extent": damage_extent or "localized",
            "reported_damage_type": reported_damage_type or "unspecified",
            "incident_description": incident_description or "",
            "vehicle_model": (vehicle_model or "")[:100],
            "vehicle_model_id": (vehicle_model_id or "")[:100],
            "vehicle_model_year": parsed_vehicle_year,
            "vehicle_variant": (vehicle_variant or "")[:80],
            "vehicle_on_road_price": str(round(parsed_vehicle_price)),
            "vehicle_price_city": (vehicle_price_city or "Mumbai")[:60],
            "vehicle_price_as_of": (vehicle_price_as_of or "")[:20],
        }
        lookup_started = time.monotonic()
        logger.info("vaahan.input trace=%s registration_supplied=%s configured=%s",
                    request_id, bool(vehicle_number), bool(os.getenv("AIVALA_VAHAAN_API_KEY", "").strip()))
        vehicle_details = await lookup_vehicle(vehicle_number, owner_id, current_claim_id)
        rc_vehicle = vehicle_cost_context(
            vehicle_details, context["vehicle_model"], parsed_vehicle_year, context["vehicle_variant"],
        )
        if context["vehicle_model"]:
            vehicle_details["claim_model"] = context["vehicle_model"]
        logger.info("vaahan.output trace=%s status=%s rc_status=%r cost_fields=%s elapsed_ms=%.0f",
                    request_id, vehicle_details["lookup_status"], vehicle_details.get("rc_status"),
                    sorted(rc_vehicle), (time.monotonic() - lookup_started) * 1000)
        inference_context = {**context, "trace_id": request_id}
        if rc_vehicle:
            inference_context["rc_vehicle"] = json.dumps(rc_vehicle, ensure_ascii=False)
        try:
            ai_result = await _forward_to_inference(audit_target_path, analysis_filename, analysis_content_type, inference_context)
        except TimeoutError:
            _track(request_id, current_claim_id, owner_id, "INFERENCE_TIMEOUT")
            return JSONResponse(status_code=504, content={"status": "INFRA_FAILURE", "claim_id": current_claim_id, "request_id": request_id, "error_code": "INFERENCE_TIMEOUT", "reason": "Damage analysis timed out. Your evidence can be retried.", "security_pipeline": audit_result.get("security_pipeline", {})})
        except (ValueError, RuntimeError):
            _track(request_id, current_claim_id, owner_id, "INFERENCE_UNAVAILABLE")
            return JSONResponse(status_code=503, content={"status": "INFRA_FAILURE", "claim_id": current_claim_id, "request_id": request_id, "error_code": "INFERENCE_UNAVAILABLE", "reason": "Damage analysis is temporarily unavailable. Your evidence can be retried.", "security_pipeline": audit_result.get("security_pipeline", {})})
        if test_mode:
            # The AI service also reports a screen-replay gate; suppress that
            # decision in the same explicit test mode as the four-stage audit.
            ai_result["screen_recording_check"] = {
                "flagged": False,
                "confidence": 0.0,
                "evidence": [],
                "source": "disabled_test_mode",
            }
        _track(request_id, current_claim_id, owner_id, "INFERENCE_COMPLETE")
        qwen_cost = ai_result.get("qwen_cost_estimate") or {}
        logger.info("claim.inference trace=%s detections=%d qwen_total_inr=%s",
                    request_id, len(ai_result["detections"]), qwen_cost.get("total_cost"))

        # Do not persist test fingerprints or issue authentic audit receipts.
        receipt: dict[str, Any] | None = None
        if not test_mode:
            try:
                fp_dict = fingerprint_video(audit_target_path)
                receipt_payload = {
                    "schema_version": 2,
                    "claim_id": current_claim_id,
                    "original_sha256": original_sha256,
                    "analysis_sha256": hashlib.sha256(Path(audit_target_path).read_bytes()).hexdigest(),
                    "damage_context": context,
                    "forensic_outcomes": audit_result.get("security_pipeline", {}),
                    "inference_sha256": hashlib.sha256(json.dumps(ai_result, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
                    "decision": "NO_DAMAGE" if not ai_result.get("detections") else "APPROVED_AUTHENTIC",
                }
                with _connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    store_fingerprint(current_claim_id, fp_dict, connection=connection)
                    receipt = generate_audit_receipt(current_claim_id, receipt_payload, connection=connection)
                    connection.commit()
                logger.info(f"Successfully stored fingerprint for claim {current_claim_id} in SQLite database")
            except Exception as fp_err:
                logger.exception("Could not save fingerprint for claim %s", current_claim_id)
                _track(request_id, current_claim_id, owner_id, "PERSISTENCE_FAILURE")
                return JSONResponse(status_code=503, content={"status": "INFRA_FAILURE", "claim_id": current_claim_id, "request_id": request_id, "error_code": "PERSISTENCE_FAILURE", "reason": "Verification could not be finalized. Your evidence can be retried.", "security_pipeline": audit_result.get("security_pipeline", {})})

        outcome = "NO_DAMAGE" if not ai_result.get("detections") else "APPROVED_AUTHENTIC"
        _track(
            request_id,
            current_claim_id,
            owner_id,
            "TEST_MODE_COMPLETE" if test_mode else outcome,
            {"status": outcome, "test_mode": test_mode, "receipt": receipt.get("receipt", "") if receipt else ""},
        )
        logger.info("Claim %s completed with %s", current_claim_id, outcome)
        response_payload = {
            "status": "TEST_MODE" if test_mode else outcome,
            "claim_id": current_claim_id,
            "request_id": request_id,
            "phash": new_phash,
            "message": "TEST MODE: forensic checks were skipped; AI damage analysis completed." if test_mode else "Forensic verification and damage analysis completed",
            "test_mode": test_mode,
            "ai_result": ai_result,
            "vehicle_details": vehicle_details,
            "security_pipeline": audit_result.get("security_pipeline", {}),
            "original_evidence": {"sha256": original_sha256, "filename": filename},
            "analysis_evidence": {"sha256": hashlib.sha256(Path(audit_target_path).read_bytes()).hexdigest(), "filename": analysis_filename, "content_type": analysis_content_type, "converted": bool(converted_mp4_path)},
            "cryptographic_audit": receipt,
        }
        if not test_mode:
            try:
                with _connect() as connection:
                    connection.execute("""CREATE TABLE IF NOT EXISTS verification_results (
                        claim_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, response_json TEXT NOT NULL, created_at REAL NOT NULL
                    )""")
                    connection.execute("INSERT OR REPLACE INTO verification_results (claim_id, owner_id, response_json, created_at) VALUES (?, ?, ?, ?)", (current_claim_id, owner_id, json.dumps(response_payload, sort_keys=True), time.time()))
                    connection.commit()
            except Exception:
                logger.exception("Could not persist terminal claim result for %s", current_claim_id)
                _track(request_id, current_claim_id, owner_id, "PERSISTENCE_FAILURE")
                return JSONResponse(status_code=503, content={"status": "INFRA_FAILURE", "claim_id": current_claim_id, "request_id": request_id, "error_code": "PERSISTENCE_FAILURE", "reason": "Verification could not be finalized. Your evidence can be retried.", "security_pipeline": audit_result.get("security_pipeline", {})})
        return response_payload

    except Exception:
        logger.exception("Unhandled verification error for claim=%s request=%s", current_claim_id, request_id)
        _track(request_id, current_claim_id, owner_id, "INFRA_FAILURE")
        return JSONResponse(
            status_code=500,
            content={
                "status": "INFRA_FAILURE",
                "claim_id": current_claim_id,
                "request_id": request_id,
                "error_code": "PROCESSING_FAILURE",
                "reason": "Verification could not be completed. Your evidence can be retried.",
            },
        )
    finally:
        if upload_file:
            try:
                await upload_file.close()
            except Exception:
                pass
        for p in (temp_path, converted_mp4_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
