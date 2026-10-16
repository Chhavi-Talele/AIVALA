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

### System components

| Component | Location | What it does | Tech / port |
|---|---|---|---|
| Mobile app | `AIVALA_V3/src` | Login, live video recording, incident and vehicle form (including Policyholder Name and Vehicle Registration), claim progress, results, settlement preference | React, TypeScript, Vite, Capacitor |
| Android project | `AIVALA_V3/android` | Native wrapper that builds the APK | Capacitor 8, Gradle |
| Authentication | `AIVALA_V3/src/app/utils/firebase.ts`, `backend/backend/auth.py` | Signs users in and verifies their token on the gateway | Firebase Authentication |
| Offline queue | `AIVALA_V3/src/app/utils` | Saves claims and uploads them when the network returns | localStorage, IndexedDB |
| Evidence gateway | `backend/backend/main.py` | Receives the video and claim details, runs the forensic layers, calls the AI servers, stores results and receipts | FastAPI, port 8010 |
| Forensic pipeline | `backend/backend/fraud_pipeline.py` | The five-layer check described below | OpenCV, NumPy, SciPy |
| Registration data | `backend/backend/data/synthetic_registration_dataset.py` | Plate → registered owner records used by Layer 5 | Python |
| Claim database | `backend/backend/data` | Video fingerprints for Layer 2, transaction records and audit receipts | SQLite |
| Damage detection | `Huggingface Space files/ai_inference_server.py` | Finds and annotates damage in the video | YOLO, port 8001 |
| Severity analysis | `Huggingface Space files/severity_api.py` | Describes severity of the detected damage | Qwen3-VL with LoRA adapter, port 7860 |
| Cost and fraud scoring | `AIVALA_V3/src/app/utils` | Estimates repair cost and computes the fraud score shown in the app | TypeScript |
| Local launcher | `setup_local_ai.py`, `start_local_ai.py`, `aivala_preflight.py` | Installs dependencies, checks the setup, starts all servers and an optional tunnel | Python, ngrok |
| Hosting image | `Huggingface Space files/Dockerfile` | Packages the AI servers for Hugging Face Spaces | Docker |
| Insurer dashboard | `AIVALA_V3/src/app/pages/web` | Demo screens for claims, analytics and settings | React |

### Models

| Model | Used for | Location | Details |
|---|---|---|---|
| YOLO11 damage detector | Finds and labels vehicle damage in the video (runs after the five layers pass) | `final_best.pt`, served by `Huggingface Space files/ai_inference_server.py` | Ultralytics YOLO, 768 px inference, results filtered by the damage type the claimant reports |
| Qwen3-VL-4B-Instruct + car-damage LoRA | Describes the severity of the detected damage | `models/qwen3-vl-4b-car-damage-lora`, served by `severity_api.py` | Base model `Qwen/Qwen3-VL-4B-Instruct`; LoRA rank 8, alpha 16 on the q/k/v/o projections; trained 3 epochs on 503 examples, 40 for validation; 4-bit loading supported |
| YuNet face detector | Finds faces for Layer 4 | `backend/backend/data/models/face_detection_yunet_2023mar.onnx` | ONNX model from the OpenCV Zoo; UltraFace, MTCNN, RetinaFace or Haar cascades act as fallbacks |
| Forensic heuristics | Layers 1–3 and the Layer 4 deepfake check | `backend/backend/fraud_pipeline.py` | Handcrafted methods, not trained networks: perceptual hashing, ELA, optical flow, noise residuals, and frequency analysis inspired by F3-Net |

### The five layers

| Layer | Checks | Rejects when |
|---|---|---|
| 1 — Metadata | Container/EXIF integrity | Editing-app or video-site tags, post-production signals |
| 2 — Duplicates | Perceptual hashes against earlier approved claims | Same clip, time-reversed clip, or same car from another angle |
| 3 — Tampering | Screen re-recording, generative edits, ELA heuristics | Video of a screen, or locally edited footage |
| 4 — Face | If a face is spotted, a deepfake/liveness check runs on it | The face is judged to be a deepfake |
| 5 — Registration | Plate → registered owner lookup; the typed Policyholder Name or the account name may match | Plate unknown, or none of the names matches the owner |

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
- The Hugging Face Docker build needs checking (the weights file, OpenCV system
  libraries and the `curl` health check in `start.sh`).
- More in [`SETUP.md`](SETUP.md); its Layer 4 and Layer 5 sections are out of date.

## Privacy

Never commit private insurance evidence, tokens, test accounts, signing files or
`.env` files.
