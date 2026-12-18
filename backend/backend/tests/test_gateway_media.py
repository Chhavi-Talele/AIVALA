import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main


def test_gateway_health_and_readiness_without_models(monkeypatch):
    def unavailable(*args, **kwargs):
        raise main.httpx.ConnectError("model service unavailable")

    monkeypatch.setattr(main.httpx, "get", unavailable)
    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200
        response = client.get("/readiness")
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"


def test_system_ffmpeg_converts_webm_and_honors_configured_path(tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed")
    source = tmp_path / "input.webm"
    output = tmp_path / "output.mp4"
    subprocess.run(
        [ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=red:s=64x64:r=10:d=1", "-c:v", "libvpx", str(source)],
        check=True, capture_output=True,
    )
    monkeypatch.setattr(main, "av", None)
    monkeypatch.setattr(main, "imageio_ffmpeg", None)
    monkeypatch.setenv("AIVALA_FFMPEG_BIN", ffmpeg)
    monkeypatch.setenv("PATH", "")
    assert main._convert_webm_to_mp4(str(source), str(output))
    capture = cv2.VideoCapture(str(output))
    try:
        assert capture.read()[0]
    finally:
        capture.release()


def test_system_ffmpeg_reports_invalid_input(tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is not installed")
    source = tmp_path / "invalid.webm"
    source.write_bytes(b"invalid video")
    monkeypatch.setattr(main, "av", None)
    monkeypatch.setattr(main, "imageio_ffmpeg", None)
    monkeypatch.setenv("AIVALA_FFMPEG_BIN", ffmpeg)
    assert not main._convert_webm_to_mp4(str(source), str(tmp_path / "output.mp4"))
