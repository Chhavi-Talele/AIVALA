# Setup — and an honest statement of what runs

Read this before running anything. It tells you exactly which parts of AIVALA
work from this archive and which do not, so you don't spend an hour debugging
something that was never going to start.

## What runs from this archive

| Tier | Component | Status |
|---|---|---|
| 1 | 5-layer forensic pipeline + 47-test suite | **Runs.** Everything needed is included. |
| 2 | Evidence gateway (FastAPI, `:8010`) | **Starts and serves.** Forensics run for real. |
| 3 | YOLO damage inference (`:8001`), Qwen severity (`:7860`) | **Does not run.** Model weights are not in this archive. |

Tier 3 needs `final_best.pt` (YOLO11 weights) and a multi-GB Qwen VLM plus its
LoRA adapter. Those were not present in the archive I was given and I have no
way to reconstruct them. A claim posted to `/verify-claim` will therefore run
the full forensic waterfall correctly and then return
**`503 INFERENCE_UNAVAILABLE`** at the damage-analysis step. That is the
gateway behaving correctly with a dependency absent, not a bug in the pipeline.

To get Tier 3 running, drop `final_best.pt` at the repository root and the Qwen
model directories under `models/`, then use `start_local_ai.py` as documented in
`README.md`.

## Install

Python **3.10 or newer** is required — the code uses `X | Y` type syntax.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -r requirements-forensics.txt   # Tier 1 + Tier 2
python verify_install.py
```

`verify_install.py` checks each tier separately and prints exactly what is
missing and what command fixes it. It exits 0 when Tiers 1 and 2 are ready and
does not fail on Tier 3 gaps.

## Run the tests

```bash
python -m pytest backend/backend/tests/ -v
```

Expected: **61 passed** (47 remediation tests + 14 pre-existing). The suite
takes roughly 2–3 minutes; most of that is real FFT and optical-flow work on
synthetic video, not overhead.

## Start the gateway

```bash
cd backend/backend
uvicorn main:app --host 127.0.0.1 --port 8010
```

Useful environment variables:

| Variable | Default | Notes |
|---|---|---|
| `AIVALA_AUTH_REQUIRED` | off | Set `1` in production. Requires `firebase-admin`. |
| `AIVALA_SECURITY_DB` | `backend/backend/data/aivala_security.sqlite3` | Fingerprint database; created on first use. |
| `AIVALA_MODELS_DIR` | `backend/backend/data/models` | Where the face detector weights live. |
| `AI_INFERENCE_SERVER_URL` | `http://127.0.0.1:8001/analyze-video` | Tier 3 service. |
| `DEV_TESTING_MODE` | `false` | **Leave off.** Setting it disables three Layer 3 tamper checks. |

## The face detector matters more than it looks

`backend/backend/data/models/face_detection_yunet_2023mar.onnx` is included
(232,589 bytes, SHA-256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`,
from the OpenCV Zoo). It was **not** in the archive I received, which matters
because Layer 4 is now a hard gate: without a DNN detector the code falls back
to Haar cascades, which routinely miss faces in profile or poor light.

Rejecting an honest claimant as fraudulent because a model file is missing is
worse than failing loudly, so the gate distinguishes the two cases:

- **A DNN detector is present and finds no face** → `REJECTED_NO_FACE_DETECTED`,
  a genuine fraud rejection.
- **No DNN detector is installed** → `FORENSIC_ENGINE_FACE_DETECTOR_UNAVAILABLE`,
  which `main.py` routes to a retryable **503**, and an error is logged.

If you ever see that second code in production, a model file is missing — the
claim is not the problem.

To re-download it:

```bash
curl -L -o backend/backend/data/models/face_detection_yunet_2023mar.onnx \
  https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
```

Optional: dropping `version-RFB-320.onnx` (UltraFace) into the same directory
adds a second DNN fallback. `pip install facenet-pytorch` or `retina-face` adds
more, at the cost of a large torch dependency.

## Known issues I did not fix

These are pre-existing and out of the scope I was given, but you should know:

1. **`_is_whatsapp_media` trusts attacker-controlled bytes.** It returns `True`
   if `whatsapp`, `wa_`, `vid-wa`, `img-wa` or `airdrop` appears anywhere in the
   first 200 KB of the uploaded file, and that relaxes Layer 1's editor-signal
   check and Layer 3's ELA threshold. Anyone can insert those bytes. The new
   generative-tampering checks are deliberately outside this gate; the older
   branches are not.
2. **`DEV_TESTING_MODE` classifies all media as WhatsApp**, disabling three
   Layer 3 checks globally, and is read from the environment. It should fail
   closed outside a developer workstation.
3. **Thresholds are calibrated against synthetic fixtures**, not your real
   corpus. Measurements are documented inline at each constant. Run the real
   Videos 1–43 and record per-layer scores before trusting any of them.
4. **Layer 5 is unimplemented** — it returns `SKIPPED` and cannot reject.
5. **TruFor / Noiseprint++ / F3-Net are handcrafted heuristics**, not the
   published models; no weights for them are loaded anywhere.
