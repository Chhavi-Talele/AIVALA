# Setup — and an honest statement of what runs

Read this before running anything. It tells you exactly which parts of AIVALA
work from this archive and which do not, so you don't spend an hour debugging
something that was never going to start.

## What runs from this checkout

| Tier | Component | Status |
|---|---|---|
| 1 | Four-layer forensic pipeline and regression suite | Runs with the listed Python dependencies. |
| 2 | Evidence gateway (FastAPI, `:8010`) | Starts and serves the forensic pipeline. |
| 3 | YOLO damage inference (`:8001`) and Qwen severity (`:7860`) | Requires the YOLO checkpoint, Qwen LoRA adapter, base model snapshot, and local environment settings. |

The YOLO checkpoint and Qwen adapter live in this checkout. The multi-GB Qwen
base model is loaded from the Hugging Face cache or a configured local path.
Run `python aivala_preflight.py` to see which local dependencies or settings
are still missing before launching the full stack.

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

The suite reports its current pass, skip, and failure counts when it finishes.
Most runtime comes from FFT and optical-flow work on synthetic video.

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
| `AI_INFERENCE_SERVER_URL` | `http://127.0.0.1:8001/analyze-video` | Tier 3 service. |
| `DEV_TESTING_MODE` | `false` | **Leave off.** Setting it disables three Layer 3 tamper checks. |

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
5. **TruFor / Noiseprint++ are handcrafted heuristics**, not the
   published models; no weights for them are loaded anywhere.
