# AIVALA — Automobile Insurance Verification with AI

AIVALA is a prototype for recording vehicle damage evidence, checking claims,
and estimating damage severity and repair cost. This repository contains a
React + Capacitor app, a FastAPI verification gateway, and AI inference
services.

> **Before you start:** the app preview and the forensic gateway can run from a
> fresh clone. The complete AI stack cannot: Git intentionally excludes model
> weights and some model tokenizer files. The YOLO checkpoint and trained Qwen
> adapter must be supplied separately. See [Model files](#model-files-required-for-live-ai).

## Choose what you want to run

| Goal | Requirements | Start here | What to expect |
|---|---|---|---|
| Preview the app | Node.js 22+ and npm | [Frontend](#frontend) | The screens load with demo/local UI state. Live sign-in and claim analysis need configured services. |
| Run the gateway and forensic checks | Python 3.10+ | [Backend and forensic checks](#backend-and-forensic-checks) | The API starts without AI weights. A claim that reaches inference returns `503 INFERENCE_UNAVAILABLE` until both AI services are available. |
| Run live local AI analysis | Supported GPU/PyTorch setup, model files, and several GB of model downloads | [Full local AI stack](#full-local-ai-stack) | Requires the YOLO checkpoint, trained Qwen adapter, tokenizer, and Qwen base model. These are not all in Git. |
| Build a native app | Android Studio/JDK or macOS/Xcode | [App build guides](#app-build-guides) | Android sources are included. The iOS files are partial references; generate the Capacitor iOS project on a Mac. |

## How a claim flows

```text
React + Capacitor app
        │ video and claim details
        ▼
FastAPI gateway :8010
        │ four forensic layers
        ▼
YOLO damage service :8001 → Qwen severity service :7860
        │
        └── result and audit receipt → app
```

The gateway runs four checks in order. It stops at the first failed check.

| Layer | Checks | Example rejection |
|---|---|---|
| 1 — Metadata | Container and metadata signals | Editing or post-production signals |
| 2 — Duplicates | Perceptual fingerprints against earlier claims | A repeated or reversed clip |
| 3 — Tampering | Screen re-recording and image/video heuristics | A screen recording or suspicious edit |
| 4 — Registration | Plate and claimant-name lookup | Unknown plate or no matching owner name |

These are prototype checks, not a validated production fraud decision system.
The included registration records are synthetic, and image/video checks need
validation against representative real-world data. Do not use this prototype
to approve or reject real insurance claims.

## Model files required for live AI

Large weights, private data, and local runtime files are excluded by
`.gitignore`. A fresh clone therefore does **not** contain everything needed by
the live inference services.

| Asset | Fresh clone | Where the local launcher expects it |
|---|---|---|
| YOLO damage checkpoint | Not included | `final_best.pt` in the repository root |
| Trained Qwen LoRA adapter weights and tokenizer | Not included; adapter metadata is present | `models/qwen3-vl-4b-car-damage-lora/` with `adapter_config.json`, `adapter_model.safetensors`, and `tokenizer.json` |
| Qwen base model | Base weights are not included; small model metadata may be present | `models/qwen3-vl-4b-instruct/` or a path set with `QWEN_BASE_MODEL_PATH` |

Request the YOLO checkpoint and trained adapter/tokenizer from the project
owner; this repository does not provide their download URL. Place them at the
paths above. The setup script can download the `Qwen/Qwen3-VL-4B-Instruct`
base snapshot, but it
does **not** download the project’s YOLO checkpoint or trained adapter. Run
`python aivala_preflight.py` to see which local prerequisites are missing.
Keep model files out of Git; the model weight patterns are intentionally
ignored.

## Backend and forensic checks

From the repository root in Windows PowerShell:

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-forensics.txt
python verify_install.py
```

Start the gateway in the same terminal:

```powershell
cd backend\backend
python -m uvicorn main:app --host 127.0.0.1 --port 8010
```

The local health endpoint is `http://127.0.0.1:8010/health`; interactive API
docs are at `http://127.0.0.1:8010/docs`. The forensic pipeline can run without
the AI services, but a claim that passes its checks cannot complete analysis
until the YOLO and Qwen services are running.

More detail, including limitations and optional authentication setup, is in
[`SETUP.md`](SETUP.md).

## Full local AI stack

First obtain the YOLO checkpoint and Qwen adapter/tokenizer listed above. Then
from the repository root:

```powershell
Copy-Item .env.local.example .env.local
# Edit .env.local for your local model paths and optional services.
python setup_local_ai.py
python aivala_preflight.py
python start_local_ai.py
```

`setup_local_ai.py` installs the pinned Python dependencies, prepares FFmpeg
and ngrok, and downloads the Qwen base model when it is missing. The download
is large. The launcher starts the Qwen service on port **7860**, YOLO on
**8001**, and the gateway on **8010**. It prints service output in the terminal
and writes logs under `.tools/logs/`; use Ctrl+C to stop the stack.

The ngrok tunnel is optional. To use a phone outside the computer, configure a
reachable HTTPS gateway URL. A phone’s `localhost` points to the phone itself.
Before exposing any gateway beyond your own machine, require Firebase
authentication, configure allowed origins and server credentials, and keep
`DEV_TESTING_MODE=false`. Never put service-account credentials in the app’s
Vite environment.

## Frontend

```powershell
cd AIVALA_V3
npm ci
npm run typecheck
npm run dev
```

Open the address printed by Vite, usually `http://localhost:5173`. To connect
to a gateway, copy `.env.example` to `.env` inside `AIVALA_V3` and set
`VITE_GATEWAY_URL`. Restart Vite after changing it. Authenticated claims also
need an authorized Firebase project/account and a gateway configured to accept
its tokens. If PowerShell blocks `npm.ps1`, use `npm.cmd ci` and
`npm.cmd run dev`.

## What is included

| Part | Location | Notes |
|---|---|---|
| Customer app | `AIVALA_V3/src` | React, TypeScript, Vite, Capacitor |
| Android project | `AIVALA_V3/android` | Native source is included; generated APKs are not |
| iOS references | `ios-source-reference/` | Partial sources only; see the iOS guide before creating a project |
| Evidence gateway | `backend/backend/main.py` | FastAPI endpoints, local SQLite audit data, Firebase token verification |
| Forensic pipeline | `backend/backend/fraud_pipeline.py` | Four prototype checks described above |
| YOLO service | `Huggingface Space files/ai_inference_server.py` | Source included; checkpoint is not |
| Qwen service | `Huggingface Space files/severity_api.py` | Source included; base and trained adapter weights are not |
| Setup helpers | `setup_local_ai.py`, `start_local_ai.py`, `aivala_preflight.py` | Install, preflight, and start local services |
| Parts research | `parts_catalog.py`, `docs/parts-catalog.md` | Reference data and estimates, not live quotes |

## Limitations and safe use

- The insurer dashboards use demo data. They do not perform real claim approval,
  garage booking, or payment.
- Registration data is synthetic. Cost estimates are research references, not
  quotes; confirm current parts, fitment, tax, and labor with a supplier.
- Fraud checks are experimental heuristics. Keep `DEV_TESTING_MODE=false`; that
  mode disables tampering checks and is only for controlled development.
- Authentication is off by default for local development. Do not expose the
  gateway publicly with authentication disabled.
- Do not commit `.env` files, private videos, databases, access tokens, or
  signing files. Local data and generated model/runtime artifacts are ignored.

## App build guides

- [Mobile app walkthrough and screenshots](README_APP.md)
- [Local setup and known limitations](SETUP.md)
- [Frontend setup](docs/LOCAL_SETUP.md)
- [Android APK guide](docs/ANDROID_APK_GUIDE.md)
- [iOS and IPA guide](docs/IOS_IPA_GUIDE.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Parts catalog notes](docs/parts-catalog.md)
