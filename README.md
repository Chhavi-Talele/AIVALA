# AIVALA — Automobile Insurance Verification with AI

AIVALA verifies motor-insurance damage claims. A claimant records a short live
video of the vehicle in the mobile app. A backend runs the video through a
**5-layer forensic fraud check**, and only if it passes does an AI model detect
the damage and estimate its severity and repair cost.

> The mobile-app-only documentation (screenshots, APK/IPA build) lives in
> [`README_APP.md`](README_APP.md) and [`docs/`](docs/).

## How it works

```
Mobile app (React + Capacitor)
        │  video + claim details + plate + names
        ▼
Evidence gateway  (FastAPI, backend/backend/main.py, port 8010)
        │  5-layer forensic waterfall (fraud_pipeline.py)
        │  ── first failing layer rejects the claim ──
        ▼
YOLO damage detection (port 8001)  →  Qwen3-VL severity (port 7860)
        ▼
Result + cryptographic audit receipt back to the app
```

### The five layers

| Layer | Checks | Rejects when |
|---|---|---|
| 1 — Metadata | Container/EXIF integrity | Editing-app or video-site tags, post-production signals |
| 2 — Duplicates | Perceptual hashes against earlier approved claims | Same clip, time-reversed clip, or same car from another angle |
| 3 — Tampering | Screen re-recording, generative edits, ELA heuristics | Video of a screen, or locally edited footage |
| 4 — Face | Face detection, then a deepfake/liveness check on any face found | A face is present and judged synthetic. If no face is found, the layer abstains. |
| 5 — Registration | Plate → registered owner lookup | Plate unknown, or **none** of the supplied names matches the owner |

Notes:

- **Layer 4** behaviour when no face is found is set by `FACE_GATE_ENFORCED` in
  `backend/backend/fraud_pipeline.py`: `False` abstains and passes, `True`
  rejects with `REJECTED_NO_FACE_DETECTED`.
- **Layer 5** accepts the claim if *either* the "Policyholder Name" typed in the
  claim form *or* the logged-in account name matches the plate's owner. The plate
  comes from the "Vehicle Registration" box and is compared ignoring case,
  spaces and hyphens. It currently checks a small **synthetic** dataset
  (`backend/backend/data/synthetic_registration_dataset.py`), e.g.
  `MH12AB1234` → "Rahul Sharma". If the plate or every name is blank, Layer 5
  is skipped.
- A claim's fingerprint is stored (for Layer 2) **only after it passes all five
  layers and the damage analysis completes**. Rejected claims are not stored.
- The TruFor / Noiseprint++ / F3-Net names in the code refer to handcrafted
  heuristics inspired by those papers; no trained weights for them are loaded.

## Repository layout

```
AIVALA_V3/               React + Capacitor mobile app (Android project included)
backend/backend/         Evidence gateway, 5-layer pipeline, auth, tests
Huggingface Space files/ Dockerised YOLO + Qwen servers for Hugging Face Spaces
models/                  Qwen3-VL car-damage LoRA adapter (weights not in git)
docs/                    App, APK, iOS and troubleshooting guides
SETUP.md                 Backend setup details and known issues
REMEDIATION_REPORT.md    History of past pipeline fixes
```

## Quick start (backend + forensics, Windows)

Requires Python 3.10+.

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-forensics.txt
python verify_install.py
python -m pytest backend/backend/tests/ -v
```

Start the gateway:

```powershell
cd backend\backend
uvicorn main:app --host 127.0.0.1 --port 8010
```

Without the AI servers, a claim that passes all five layers returns
`503 INFERENCE_UNAVAILABLE` at the damage-analysis step.

### Full local stack (GPU)

`python setup_local_ai.py` creates `.venv`, installs the pinned dependencies and
downloads the Qwen base model; `python start_local_ai.py` (or
`start_local_ai.bat`) then launches the Qwen server (7860), the YOLO server
(8001) and the gateway (8010), with an optional ngrok tunnel. Copy
`.env.local.example` to `.env.local` first. `python aivala_preflight.py` lists
anything still missing.

### Frontend

```powershell
cd AIVALA_V3
npm install        # use npm ci if the lockfile matches your platform
npm run typecheck
npm run dev
```

Copy `AIVALA_V3/.env.example` to `AIVALA_V3/.env` and set `VITE_GATEWAY_URL` to
the gateway address. The gateway listens on port **8010** by default, and on a
physical phone it must be a reachable **HTTPS** URL (for example the ngrok
address) — `localhost` on a phone is the phone itself. Building the Android APK
is covered in [`docs/ANDROID_APK_GUIDE.md`](docs/ANDROID_APK_GUIDE.md).

## Files that are not in the repository

`.gitignore` excludes model weights (`*.pt`, `*.onnx`, `*.safetensors`), local
databases, videos, `.env` files, `node_modules/` and build output. After cloning
you must supply these separately:

- `final_best.pt` — YOLO damage weights (repository root)
- `models/qwen3-vl-4b-car-damage-lora/adapter_model.safetensors` — Qwen adapter
- `backend/backend/data/models/face_detection_yunet_2023mar.onnx` — face
  detector (download command in [`SETUP.md`](SETUP.md))

`model_checksums.json` lists the expected SHA-256 values for the weights.

## Configuration

| Variable | Purpose |
|---|---|
| `AIVALA_AUTH_REQUIRED` | `1` to require a Firebase login token (default off — set it in production) |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | Server-side Firebase credentials, for production |
| `AIVALA_ALLOWED_ORIGINS` | CORS origins allowed to call the gateway |
| `AIVALA_AUDIT_SECRET` | Signing secret for audit receipts |
| `AIVALA_DEV_POLICYHOLDER` | Account name to use for Layer 5 when auth is off (testing) |
| `AI_INFERENCE_SERVER_URL` / `VLM_SEVERITY_URL` | Where the YOLO and Qwen servers are |
| `DEV_TESTING_MODE` | Leave `false`; `true` disables three Layer 3 checks |

## Known issues

- `test_local_reverse_search_is_truthful_skip` in
  `backend/backend/tests/test_gateway_contract.py` is out of date (it tests the
  old reverse-search Layer 5) and fails.
- Layer 5 uses a small synthetic plate list and is skipped when the plate or
  name is blank.
- The Hugging Face Docker build needs checking (the weights file, OpenCV system
  libraries and the `curl` health check in `start.sh`).
- More in [`SETUP.md`](SETUP.md); its Layer 4 and Layer 5 sections predate the
  current behaviour described above.

## Privacy

Never commit private insurance evidence, tokens, test accounts, signing files or
`.env` files.
