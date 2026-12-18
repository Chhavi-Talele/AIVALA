from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("AIVALA_SECURITY_DB", str(Path(__file__).parent / "test-security.sqlite3"))

from fraud_pipeline import AivalaFraudPipeline
from legacy_evidence import canonical_json, generate_audit_receipt
from main import CLAIM_HISTORY_LEDGER, _safe_inference_payload, _track, readiness
from main import app
import main
from auth import verify_bearer


def test_serpapi_key_is_not_hard_coded() -> None:
    """Reverse-search credentials must come from the environment, never source."""
    source = (HERE / "fraud_pipeline.py").read_text(encoding="utf-8")
    assert 'serpapi_key: str = "' not in source
    assert 'os.getenv("SERPAPI_KEY", "' not in source


def test_inference_payload_requires_a_detection_list() -> None:
    with pytest.raises(ValueError):
        _safe_inference_payload({"summary": "missing"})
    with pytest.raises(ValueError):
        _safe_inference_payload({"detections": [{"bbox": [1, 2]}]})
    assert _safe_inference_payload({"detections": []}) == {"detections": []}


def test_development_code_skips_only_the_requested_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    code = "test-only-forensics-token-12345"
    monkeypatch.setenv("AIVALA_DEV_FORENSICS_CODE", code)
    monkeypatch.setattr(main, "TESTING_SECURITY_DISABLED", False)
    monkeypatch.setattr(main, "verify_bearer", lambda _: {"uid": "developer"})
    monkeypatch.setattr(main, "_stored_result", lambda *_: None)
    monkeypatch.setattr(main, "_track", lambda *args: None)
    monkeypatch.setattr(main, "get_all_historical_fingerprints", lambda: [])
    audit_calls = []

    def reject_audit(*args):
        audit_calls.append(1)
        return {"passed": False, "failed_layer": 1}

    async def infer(*args):
        return {"detections": [{"bbox": [0, 0, 1, 1]}], "screen_recording_check": {"flagged": True}}

    monkeypatch.setattr(main.fraud_pipeline, "run_4_layer_audit", reject_audit)
    monkeypatch.setattr(main, "_forward_to_inference", infer)
    client = TestClient(app)
    assert client.post("/development/forensics", data={"code": code}).status_code == 200
    files = {"file": ("fixture.mp4", b"test evidence", "video/mp4")}
    assert client.post("/verify-claim", files=files, data={"development_forensics_code": "wrong"}).status_code == 403
    assert audit_calls == []

    result = client.post("/verify-claim", files=files, data={"development_forensics_code": code}).json()
    assert result["status"] == "TEST_MODE"
    assert result["test_mode"] is True
    assert result["cryptographic_audit"] is None
    assert result["ai_result"]["screen_recording_check"]["flagged"] is False
    assert audit_calls == []
    assert client.post("/verify-claim", files=files).status_code == 400
    assert audit_calls == [1]

    monkeypatch.delenv("AIVALA_DEV_FORENSICS_CODE")
    assert client.post("/development/forensics", data={"code": code}).status_code == 403


def test_transaction_tracking_has_a_safe_in_memory_fallback() -> None:
    request_id = f"request-{uuid.uuid4()}"
    _track(request_id, "claim-test", "owner-test", "UPLOADING")
    assert CLAIM_HISTORY_LEDGER[request_id]["state"] == "UPLOADING"


def test_local_reverse_search_is_truthful_skip() -> None:
    passed, detail = AivalaFraudPipeline().layer_4_registration_validation_hook("does-not-exist.mp4")
    assert passed is True
    assert detail["status"] == "SKIPPED"
    assert detail["evidence"]["vehicle_number"] is None


def test_receipt_canonicalization_and_idempotency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIVALA_AUDIT_SECRET", "test-secret")
    payload = {"b": 2, "a": [1, 2]}
    assert canonical_json(payload) == canonical_json({"a": [1, 2], "b": 2})
    claim_id = f"receipt-{uuid.uuid4()}"
    first = generate_audit_receipt(claim_id, payload)
    second = generate_audit_receipt(claim_id, {"a": [1, 2], "b": 2})
    assert first == second
    with pytest.raises(ValueError):
        generate_audit_receipt(claim_id, {"a": "tampered"})


def test_authentication_is_enforced_when_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIVALA_AUTH_REQUIRED", "true")
    with pytest.raises(HTTPException) as error:
        verify_bearer(None)
    assert error.value.status_code == 401


def test_cors_allows_configured_local_origin() -> None:
    response = TestClient(app).options(
        "/verify-claim/",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_cors_allows_loopback_origin() -> None:
    response = TestClient(app).options(
        "/verify-claim/",
        headers={"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "POST"},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"


def test_readiness_reports_private_model_services() -> None:
    response = TestClient(app).get("/readiness")
    payload = response.json()
    assert set(payload["services"]) == {"gateway", "yolo", "qwen"}
    assert payload["status"] in {"ready", "degraded"}


def test_forensic_engine_exception_is_retryable_infrastructure_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "main.fraud_pipeline.run_4_layer_audit",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("forced detector crash")),
    )
    claim_id = f"forced-exception-{uuid.uuid4()}"
    response = TestClient(app).post(
        "/verify-claim/",
        data={"claim_id": claim_id},
        files={"file": ("evidence.mp4", b"not-a-real-video", "video/mp4")},
    )
    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "INFRA_FAILURE"
    assert payload["error_code"] == "FORENSIC_ENGINE_FAILURE"
    assert "retr" in payload["reason"].lower()


def test_screen_rerecording_failure_preserves_pipeline_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    pipeline = AivalaFraudPipeline()
    monkeypatch.setattr(
        "fraud_pipeline.detect_screen_rerecording",
        lambda frames: (False, {"reason": "Screen moire detected", "error_code": "SCREEN_RECORDING_REJECTED"}),
    )
    monkeypatch.setattr(pipeline, "_extract_frames_from_video", lambda p, n_frames=12: [None] * 12)
    monkeypatch.setattr(pipeline, "layer_1_exif_metadata_check", lambda p: (True, "OK"))
    monkeypatch.setattr("fraud_pipeline.check_static_video_feed", lambda frames, motion_threshold=1.0: (True, "OK"))
    monkeypatch.setattr(pipeline, "layer_2_perceptual_hashing", lambda p, db, sampled_frames=None: (True, "hash123"))

    result = pipeline.run_4_layer_audit("dummy.mp4", [])
    assert result["passed"] is False
    assert "security_pipeline" in result
    assert result["security_pipeline"]["stage3_ela"]["status"] == "FAILED"
    assert "Screen moire detected" in result["security_pipeline"]["stage3_ela"]["details"]
