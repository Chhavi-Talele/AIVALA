import asyncio
import json
import sys
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import fraud_pipeline
import legacy_evidence
import main
import severity_api
import vaahan


VEHICLE_RECORD = {
    "verified": True,
    "result_code": 101,
    "rc_number": "RJ14CV0002",
    "reg_no": "RJ14CV0002",
    "status": "Active",
    "maker": "MARUTI SUZUKI INDIA LIMITED",
    "model": "SWIFT",
    "fuel_type": "PETROL",
    "body_type": "HATCHBACK",
    "vehicle_class": "LMV",
    "cubic_capacity": "1197",
    "manufacturing_month_year": "02/2021",
    "is_commercial": False,
    "owner_name": "PRIVATE OWNER",
    "chassis": "PRIVATE CHASSIS",
    "insurance_policy_number": "PRIVATE POLICY",
    "raw": {"present_address": "PRIVATE ADDRESS"},
}


def mock_provider(monkeypatch, handler):
    monkeypatch.setenv("AIVALA_VAHAAN_API_KEY", "test-fixture")
    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        vaahan.httpx, "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )


@pytest.mark.parametrize("code", [0, 101, None])
def test_lookup_normalizes_and_sends_only_pricing_fields_to_qwen(monkeypatch, code):
    calls = []

    def handler(request):
        assert request.url == vaahan.RC_URL
        assert request.headers["X-API-Key"] == "test-fixture"
        assert json.loads(request.content) == {"rc_number": "RJ14CV0002"}
        calls.append(request.headers["Idempotency-Key"])
        return httpx.Response(200, json={**VEHICLE_RECORD, "result_code": code})

    mock_provider(monkeypatch, handler)
    details = asyncio.run(vaahan.lookup_vehicle("rj 14-cv 0002", "user", "claim"))
    assert asyncio.run(vaahan.lookup_vehicle("RJ14CV0002", "user", "claim")) == details
    assert calls[0] == calls[1]
    assert details["lookup_status"] == "found"
    assert details["rc_status"] == "Active"
    assert details["manufacturing_month_year"] == "2021-02"
    assert "PRIVATE" not in json.dumps(details)

    rc_vehicle = vaahan.vehicle_cost_context(details, "Maruti Suzuki Swift", 2021, "")
    payload = severity_api.CostEstimateRequest(vehicle_model="Maruti Suzuki Swift", rc_vehicle=rc_vehicle)
    prompt_data = json.loads(severity_api._build_cost_prompt(payload).splitlines()[-1])
    assert prompt_data["rc_vehicle"]["fuel_type"] == "PETROL"
    assert prompt_data["rc_vehicle"]["cubic_capacity"] == 1197
    assert prompt_data["rc_vehicle"]["is_commercial"] is False
    assert "registration" not in prompt_data["rc_vehicle"]
    assert "rc_status" not in prompt_data["rc_vehicle"]


@pytest.mark.parametrize(("body", "status"), [
    ({"verified": False, "result_code": 103}, "not_found"),
    ({"verified": False, "result_code": 106}, "ambiguous"),
    ({**VEHICLE_RECORD, "rc_number": "RJ14CV0003"}, "ambiguous"),
    (None, "unavailable"),
])
def test_failed_lookup_uses_the_claim_vehicle(monkeypatch, body, status):
    def handler(request):
        if body is None:
            raise httpx.ReadTimeout("fixture timeout", request=request)
        return httpx.Response(200, json=body)

    mock_provider(monkeypatch, handler)
    details = asyncio.run(vaahan.lookup_vehicle("RJ14CV0002", "user", "claim"))
    assert details["lookup_status"] == status
    assert vaahan.vehicle_cost_context(details, "Maruti Suzuki Swift", 2021, "") == {}


@pytest.mark.parametrize(("model", "year"), [("Maruti Suzuki Dzire", 2021), ("Maruti Suzuki Swift", 2018)])
def test_vehicle_conflict_uses_generic_pricing(monkeypatch, model, year):
    mock_provider(monkeypatch, lambda request: httpx.Response(200, json=VEHICLE_RECORD))
    details = asyncio.run(vaahan.lookup_vehicle("RJ14CV0002", "user", "claim"))
    rc_vehicle = vaahan.vehicle_cost_context(details, model, year, "")
    assert details["needs_review"] is True
    assert rc_vehicle == {"needs_review": True}
    payload = severity_api.CostEstimateRequest(
        vehicle_model=model, vehicle_model_year=year, vehicle_on_road_price=700000, rc_vehicle=rc_vehicle,
    )
    prompt_data = json.loads(severity_api._build_cost_prompt(payload).splitlines()[-1])
    assert prompt_data["vehicle_model"] == "Unknown model"
    assert prompt_data["vehicle_on_road_price_inr"] == 0
    assert prompt_data["parts_catalog_matches"] == []


def test_gateway_reuses_vehicle_summary_and_keeps_lookups_after_the_audit(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO", logger="AivalaFraudAPI")
    monkeypatch.setattr(fraud_pipeline, "DB_PATH", tmp_path / "claims.sqlite3")
    with closing(legacy_evidence._connect()) as connection:
        connection.commit()
    monkeypatch.setattr(main, "TESTING_SECURITY_DISABLED", False)
    monkeypatch.setattr(main, "verify_bearer", lambda _: {"uid": "test-user"})
    monkeypatch.setattr(main, "fingerprint_video", lambda _: {"phash_seq": ["hash"], "file_sha256": "test"})
    audit_passed = False
    calls = []
    audit = {"passed": True, "security_pipeline": {}}

    def run_audit(*args):
        return audit if audit_passed else {"passed": False, "failed_layer": 4, "security_pipeline": {}}

    def provider(request):
        calls.append(request)
        return httpx.Response(200, json=VEHICLE_RECORD)

    async def forward_inference(path, filename, content_type, context):
        rc_vehicle = json.loads(context["rc_vehicle"])
        assert rc_vehicle["fuel_type"] == "PETROL"
        assert "registration" not in rc_vehicle
        assert "PRIVATE" not in json.dumps(context)
        return {"detections": [], "qwen_cost_estimate": {"total_cost": 0}}

    mock_provider(monkeypatch, provider)
    monkeypatch.setattr(main.fraud_pipeline, "run_4_layer_audit", run_audit)
    monkeypatch.setattr(main, "_forward_to_inference", forward_inference)
    client = TestClient(main.app)
    data = {
        "claim_id": "vaahan-claim", "vehicle_number": "RJ14CV0002",
        "vehicle_model": "Maruti Suzuki Swift", "vehicle_model_year": "2021",
    }
    files = {"file": ("evidence.mp4", b"fixture", "video/mp4")}
    assert client.post("/verify-claim", data=data, files=files).status_code == 400
    assert calls == []
    audit_passed = True
    response = client.post("/verify-claim", data=data, files=files)
    assert response.status_code == 200
    assert response.json()["vehicle_details"]["model"] == "SWIFT"
    assert "PRIVATE" not in response.text
    trace_id = response.headers["X-Request-ID"]
    assert trace_id == response.json()["request_id"]
    assert f"vaahan.output trace={trace_id} status=found" in caplog.text
    assert f"http.output trace={trace_id} status=200" in caplog.text
    assert "PRIVATE OWNER" not in caplog.text and "test-fixture" not in caplog.text
    replay = client.post("/verify-claim", data=data, files=files)
    assert replay.json() == response.json()
    assert len(calls) == 1
