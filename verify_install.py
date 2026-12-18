#!/usr/bin/env python3
"""Check what this AIVALA checkout can actually run, and say so plainly.

Run this first:  python verify_install.py

It reports three tiers separately, because they have very different
requirements:

  Tier 1  Forensic pipeline + test suite   — runs from this archive
  Tier 2  Evidence gateway (HTTP, :8010)   — runs, but see Tier 3
  Tier 3  Damage inference + valuation     — needs the Qwen base-model cache
                                             and configured local settings

Exit code 0 means Tier 1 and Tier 2 are ready. Tier 3 gaps are reported but
do not fail the check, because those model assets can be installed or cached separately.
"""
from __future__ import annotations

import importlib.util
import os
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend" / "backend"

GREEN, RED, YELLOW, DIM, RESET = "\033[32m", "\033[31m", "\033[33m", "\033[2m", "\033[0m"
if os.name == "nt" and not os.getenv("WT_SESSION"):
    GREEN = RED = YELLOW = DIM = RESET = ""

problems: list[str] = []
warnings: list[str] = []


def line(ok: bool | None, label: str, detail: str = "") -> None:
    mark = f"{GREEN}  OK {RESET}" if ok else (f"{RED}FAIL{RESET}" if ok is False else f"{YELLOW}WARN{RESET}")
    print(f"  [{mark}] {label}" + (f"  {DIM}{detail}{RESET}" if detail else ""))


def section(title: str) -> None:
    print(f"\n{title}\n" + "-" * len(title))


print("AIVALA installation check")
print("=" * 60)
print(f"  python   {platform.python_version()}  ({sys.executable})")
print(f"  platform {platform.system()} {platform.machine()}")

# ── Tier 1 ───────────────────────────────────────────────────────────────
section("Tier 1 — Forensic pipeline and test suite")

if sys.version_info < (3, 10):
    problems.append("Python 3.10+ is required (the code uses PEP 604 `X | Y` annotations).")
    line(False, f"Python 3.10+", f"found {platform.python_version()}")
else:
    line(True, "Python 3.10+")

CORE = [
    ("cv2", "opencv-python-headless", True),
    ("numpy", "numpy", True),
    ("PIL", "pillow", True),
    ("imagehash", "imagehash", True),
    ("exifread", "exifread", True),
    ("scipy", "scipy", True),
    ("requests", "requests", True),
    ("pytest", "pytest", False),
]
for module, package, required in CORE:
    found = importlib.util.find_spec(module) is not None
    version = ""
    if found:
        try:
            version = getattr(__import__(module), "__version__", "")
        except Exception:
            pass
    line(found or not required, f"{package}", version if found else "not installed")
    if not found:
        (problems if required else warnings).append(f"pip install {package}")

# Does the pipeline import and preserve the frame-count invariant?
sys.path.insert(0, str(BACKEND))
try:
    import fraud_pipeline  # noqa: E402

    line(True, "fraud_pipeline imports")

    if fraud_pipeline.EVIDENCE_FRAME_COUNT != fraud_pipeline.FINGERPRINT_FRAME_COUNT:
        line(False, "Frame-count invariant", "audit and fingerprint disagree")
        problems.append("EVIDENCE_FRAME_COUNT must equal FINGERPRINT_FRAME_COUNT.")
    else:
        line(True, "Frame-count invariant", f"{fraud_pipeline.EVIDENCE_FRAME_COUNT} frames both sides")

    if fraud_pipeline.DEV_TESTING_MODE:
        line(None, "DEV_TESTING_MODE", "ACTIVE — three Layer 3 tamper checks disabled")
        warnings.append("DEV_TESTING_MODE is on. Unset it before any real evaluation.")
    else:
        line(True, "DEV_TESTING_MODE", "off")

except Exception as exc:  # pragma: no cover - diagnostic path
    line(False, "fraud_pipeline imports", f"{type(exc).__name__}: {exc}")
    problems.append(f"fraud_pipeline failed to import: {exc}")

# Can OpenCV write the mp4 files the test suite needs?
try:
    import cv2 as _cv2
    import tempfile

    target = Path(tempfile.mkdtemp()) / "probe.mp4"
    writer = _cv2.VideoWriter(str(target), _cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 64))
    ok = writer.isOpened()
    if ok:
        import numpy as _np

        for _ in range(4):
            writer.write(_np.zeros((64, 64, 3), _np.uint8))
    writer.release()
    ok = ok and target.exists() and target.stat().st_size > 0
    line(ok, "OpenCV mp4v video writer", "needed by the test suite")
    if not ok:
        problems.append("OpenCV cannot write mp4v files; the end-to-end tests will fail.")
except Exception as exc:
    line(False, "OpenCV mp4v video writer", str(exc))
    problems.append(f"OpenCV video writer probe failed: {exc}")

# ── Tier 2 ───────────────────────────────────────────────────────────────
section("Tier 2 — Evidence gateway (FastAPI, port 8010)")

for module, package in [("fastapi", "fastapi"), ("uvicorn", "uvicorn"),
                        ("multipart", "python-multipart"), ("httpx", "httpx")]:
    found = importlib.util.find_spec(module) is not None
    line(found, package, "" if found else "not installed")
    if not found:
        problems.append(f"pip install {package}")

for module, package, note in [
    ("firebase_admin", "firebase-admin", "only needed when AIVALA_AUTH_REQUIRED=1"),
    ("av", "av", "WebM->MP4 conversion fallback"),
    ("imageio_ffmpeg", "imageio-ffmpeg", "second conversion fallback"),
]:
    found = importlib.util.find_spec(module) is not None
    line(True if found else None, package, "" if found else f"absent — {note}")
    if not found:
        warnings.append(f"{package} not installed ({note}).")

# ── Tier 3 ───────────────────────────────────────────────────────────────
section("Tier 3 — Damage inference and valuation (YOLO/Qwen assets and cache)")

yolo_weights = ROOT / "final_best.pt"
yolo_ready = yolo_weights.is_file() and yolo_weights.stat().st_size > 1_000_000
line(True if yolo_ready else None, "YOLO26 damage detection weights", f"{yolo_weights.stat().st_size:,} bytes" if yolo_ready else f"absent or too small: {yolo_weights.name}")
if not yolo_ready:
    warnings.append("YOLO checkpoint absent — /verify-claim cannot run damage inference.")

adapter = ROOT / "models" / "qwen3-vl-4b-car-damage-lora"
required_adapter_files = ("adapter_config.json", "adapter_model.safetensors", "tokenizer.json")
missing_adapter_files = [name for name in required_adapter_files if not (adapter / name).is_file()]
adapter_ready = not missing_adapter_files
line(True if adapter_ready else None, "Qwen car-damage LoRA adapter", "complete" if adapter_ready else f"missing {', '.join(missing_adapter_files)}")
if not adapter_ready:
    warnings.append("Qwen LoRA adapter incomplete — severity inference cannot start.")

try:
    sys.path.insert(0, str(ROOT))
    from aivala_preflight import find_local_hf_model
    qwen_base = find_local_hf_model("Qwen/Qwen3-VL-4B-Instruct", os.environ.get("QWEN_BASE_MODEL_PATH"))
except Exception:
    qwen_base = None
line(True if qwen_base else None, "Qwen VLM base-model cache", str(qwen_base) if qwen_base else "no complete local snapshot")
if not qwen_base:
    warnings.append("Qwen base model absent from local cache — run setup_local_ai.py.")

# ── Verdict ──────────────────────────────────────────────────────────────
section("Verdict")

if problems:
    print(f"{RED}  Tier 1/2 NOT ready — {len(problems)} blocking issue(s):{RESET}")
    for item in dict.fromkeys(problems):
        print(f"    - {item}")
else:
    print(f"{GREEN}  Tier 1 and Tier 2 are ready.{RESET}")
    print("    Run the suite:   python -m pytest backend/backend/tests/ -v")
    print("    Start gateway:   cd backend/backend && uvicorn main:app --port 8010")

if warnings:
    print(f"\n{YELLOW}  {len(set(warnings))} note(s):{RESET}")
    for item in dict.fromkeys(warnings):
        print(f"    - {item}")

print()
sys.exit(1 if problems else 0)
