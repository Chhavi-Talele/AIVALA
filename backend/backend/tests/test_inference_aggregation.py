import importlib.util
import json
from pathlib import Path

from fastapi.testclient import TestClient


MODULE_PATH = Path(__file__).resolve().parents[3] / "Huggingface Space files" / "ai_inference_server.py"
spec = importlib.util.spec_from_file_location("aivala_inference_for_test", MODULE_PATH)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def detection(label, confidence, bbox, frame_index, width=1000, height=1000):
    return {
        "label": label,
        "confidence": confidence,
        "bbox": bbox,
        "frame_index": frame_index,
        "frame_width": width,
        "frame_height": height,
    }


def test_keeps_two_separate_same_class_damages():
    candidates = [
        detection("dent", 0.95, [50, 100, 180, 240], 1),
        detection("dent", 0.91, [760, 700, 920, 860], 10),
    ]
    retained = module._deduplicate_detections(candidates)
    assert len(retained) == 2


def test_collapses_repeated_observation_of_same_area():
    candidates = [
        detection("scratch", 0.86, [200, 200, 400, 400], 1),
        detection("scratch", 0.97, [205, 204, 405, 404], 2),
    ]
    retained = module._deduplicate_detections(candidates)
    assert len(retained) == 1
    assert retained[0]["confidence"] == 0.97


def test_different_classes_are_not_deduplicated():
    candidates = [
        detection("dent", 0.8, [200, 200, 400, 400], 1),
        detection("scratch", 0.79, [205, 204, 405, 404], 1),
    ]
    assert len(module._deduplicate_detections(candidates)) == 2


def test_visual_findings_keep_each_damage_type_and_location_without_duplicating_part_costs():
    dent = {
        "label": "Door", "damage_type": "dent", "location": "front left",
        "severity": "moderate", "confidence": 0.9, "note": "Metal pushed inward above the lower edge.",
        "bbox": [0.1, 0.2, 0.5, 0.7],
    }
    scratch = {
        **dent, "damage_type": "scratch", "severity": "minor", "note": "Fine scrape below the handle.",
    }
    frames = [
        {"frame_id": "first", "frame_index": 2, "image": "first-still", "damages": [dent, scratch]},
        {
            "frame_id": "second", "frame_index": 5, "image": "second-still",
            "damages": [
                {**scratch, "damage_type": "Scratches", "location": "left-front"},
                {**scratch, "location": "rear right", "note": "Paint is scraped near the trailing edge."},
            ],
        },
    ]

    detections, _, _ = module._aggregate_qwen_frames(frames, 640, 480)
    assert [detection["label"] for detection in detections] == ["door"]
    findings = {(item["damage_type"], item["location"]): item for item in detections[0]["damage_findings"]}
    assert set(findings) == {("dent", "front left"), ("scratch", "front left"), ("scratch", "rear right")}
    assert findings["scratch", "front left"]["observations"] == ["Fine scrape below the handle."]
    assert findings["scratch", "rear right"]["evidence_frame_id"] == "second"
    assert findings["dent", "front left"]["bbox"] == dent["bbox"]


def test_legacy_qwen_results_without_a_damage_type_still_keep_the_part_and_note():
    frames = [{
        "frame_id": "first", "frame_index": 2, "image": "reference-still",
        "damages": [{"label": "Headlight", "severity": "minor", "confidence": 0.8, "note": "Clouded lens."}],
    }]
    detections, _, _ = module._aggregate_qwen_frames(frames, 640, 480)
    assert detections[0]["label"] == "headlight"
    assert "Clouded lens." in detections[0]["severity_note"]
    assert detections[0]["damage_findings"] == []


def test_analyze_video_keeps_rc_fields_separate_from_visual_context(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "ROOT", tmp_path)
    rc_context = {"maker": "Test Maker", "fuel_type": "DIESEL", "is_commercial": False}

    async def analyze(path, base_url, damage_context, rc_vehicle):
        assert rc_vehicle == rc_context
        assert "rc_vehicle" not in damage_context
        return {"detections": []}

    monkeypatch.setattr(module, "_annotate_and_predict", analyze)
    response = TestClient(module.app).post(
        "/analyze-video",
        files={"file": ("fixture.mp4", b"test", "video/mp4")},
        data={"rc_vehicle": json.dumps(rc_context)},
    )
    assert response.status_code == 200
    assert "rc_vehicle" not in response.json()["damage_context"]
