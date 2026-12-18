# Setup and runtime expectations

This guide describes what a fresh Git checkout can run and what must be
provided separately. Start at the [main README](README.md) for the project
overview.

## What works from a fresh clone

| Tier | Component | Fresh-clone status |
|---|---|---|
| 1 | Forensic checks | Runs after installing `requirements-forensics.txt`. The registration fixture data is synthetic. |
| 2 | Evidence gateway (`:8010`) | Starts without AI model files. Claims that reach inference return `503 INFERENCE_UNAVAILABLE` until the AI services are available. |
| 3 | YOLO inference (`:8001`) and Qwen severity (`:7860`) | Needs model files that are intentionally not stored in Git. A fresh clone is not a complete live-AI setup. |

## Model files missing from Git

The ignore rules exclude model weights and tokenizer files. Request the YOLO
checkpoint and trained adapter/tokenizer from the project owner; this
repository does not provide their download URL. Place them in the local
checkout:

- YOLO checkpoint: `final_best.pt` at the repository root.
- Trained Qwen adapter: `models/qwen3-vl-4b-car-damage-lora/adapter_model.safetensors`.
- Adapter tokenizer: `models/qwen3-vl-4b-car-damage-lora/tokenizer.json`.
- Adapter metadata: `models/qwen3-vl-4b-car-damage-lora/adapter_config.json` is tracked, but confirm it matches the supplied adapter.
- Qwen base model: `Qwen/Qwen3-VL-4B-Instruct`, downloaded by `setup_local_ai.py` or supplied through `QWEN_BASE_MODEL_PATH`.

`setup_local_ai.py` installs dependencies and can download the Qwen base model,
but it does not obtain the YOLO checkpoint or trained adapter. Run
`python aivala_preflight.py` to see exactly which model files and settings are
missing. Do not expect `python start_local_ai.py` to pass preflight until all
required files are present.

## Install the backend and forensic dependencies

Python **3.10 or newer** is required. In Windows PowerShell, from the
repository root:

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-forensics.txt
python verify_install.py
```

On macOS/Linux, use:

```shell
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-forensics.txt
python verify_install.py
```

`verify_install.py` reports missing dependencies by tier; it exits
successfully when the gateway and forensic tiers are ready, even if the
optional model tier is incomplete.

The regression suite can be run with:

```shell
python -m pytest backend/backend/tests/ -v
```

## Start the gateway without AI

In the activated environment:

```powershell
cd backend\backend
python -m uvicorn main:app --host 127.0.0.1 --port 8010
```

Check `http://127.0.0.1:8010/health`; API documentation is at
`http://127.0.0.1:8010/docs`. Without the YOLO and Qwen services, a claim that
passes the forensic layers cannot complete model analysis.

### Linux gateway-only installation

For a headless Ubuntu host, install Python with venv support, FFmpeg, and
FFprobe. From the repository root:

```sh
sudo apt-get update
sudo apt-get install -y python3 python3-venv ffmpeg
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements_gateway_linux.txt
python -m pip check
mkdir -p "$HOME/.local/share/aivala"
export AIVALA_SECURITY_DB="$HOME/.local/share/aivala/security.sqlite3"
python -m uvicorn --app-dir backend/backend main:app --host 127.0.0.1 --port 8010
```

In another terminal, check `curl -i http://127.0.0.1:8010/health` and
`curl -i http://127.0.0.1:8010/readiness`. Health returns HTTP 200. Readiness
returns HTTP 503 while the model services are unavailable. Claims that reach
inference return `INFERENCE_UNAVAILABLE` until those services are running.
Set `AIVALA_FFMPEG_BIN` to an absolute FFmpeg executable path if it is not on
`PATH`. The selected FFmpeg build must support the `libx264` encoder.
For authenticated deployments, install `firebase-admin==6.9.0` and configure
the credentials described below. Gateway-only operation does not need model
weights or the GPU dependency set.

## Authentication and local settings

The gateway defaults to local development without required authentication.
For a minimal backend environment, install the optional verifier with
`python -m pip install firebase-admin==6.9.0`. Then set
`AIVALA_AUTH_REQUIRED=1` and provide `FIREBASE_SERVICE_ACCOUNT_JSON` as a JSON
string in the server environment. Never put service-account JSON or other
server secrets in the frontend's `AIVALA_V3/.env`.

For local launch settings, copy `.env.local.example` to `.env.local`. This file
is ignored by Git. `AIVALA_ALLOWED_ORIGINS` should list only the intended app
origins. If you enable the optional ngrok tunnel for phone access, use an
HTTPS URL and explicitly require authentication before exposing the gateway.
Keep `DEV_TESTING_MODE=false`; enabling it turns off three tampering checks.

## Prototype limitations

These limitations affect the confidence and safe use of the results:

1. **The registration records are synthetic.** Layer 4 does not check a live
   insurer or government registration database.
2. **A WhatsApp marker can be spoofed.** `_is_whatsapp_media` treats certain
   strings in the first 200 KB as trusted-media signals. This can relax some
   metadata and ELA checks; attacker-controlled video bytes can contain those
   strings.
3. **`DEV_TESTING_MODE` weakens tampering checks.** It classifies media as
   trusted for development and disables three Layer 3 checks. Do not use it on
   a publicly reachable service.
4. **Thresholds are not calibrated on a representative real-claim corpus.**
   Synthetic fixtures help regression testing but do not establish real-world
   false-positive or false-negative rates.
5. **Some named forensic methods are approximations.** TruFor/Noiseprint++
   paths use handcrafted heuristics; pretrained TruFor or Noiseprint++ model
   weights are not loaded.

Treat results as research/demo output. Do not use this prototype to make
production claim, fraud, or payment decisions without independent security,
privacy, model, and operational validation.

## Related guides

- [Frontend setup](docs/LOCAL_SETUP.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Architecture and data flow](docs/ARCHITECTURE.md)
- [Android APK guide](docs/ANDROID_APK_GUIDE.md)
- [iOS/IPA guide](docs/IOS_IPA_GUIDE.md)
