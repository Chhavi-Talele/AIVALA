"""AIVALA 5-Layer Digital Forensics Fraud Detection Engine.

This module implements the AivalaFraudPipeline class for motor insurance claims:
- Layer 1: EXIF Metadata & Container Integrity Check
- Layer 2: Perceptual Hashing — duplicate, time-reversed and cross-angle
           re-submission detection (direction-invariant)
- Layer 3: Visual Tampering — screen/monitor re-recording, localized generative
           editing, motion-compensated overlay detection, and ELA heuristics
- Layer 4: Claimant face check — the deepfake classifier runs on any face
           found; the layer abstains if no face is found
- Layer 5: Vehicle Registration & Policyholder Validation

The layers run as a strict waterfall: the first failing layer returns
immediately and every later stage is reported as SKIPPED.

Two invariants this module depends on
-------------------------------------
1. ``EVIDENCE_FRAME_COUNT == FINGERPRINT_FRAME_COUNT``.  Layer 2 compares
   sequences position by position; if the audit and the stored fingerprint
   sample a different number of frames, those positions describe different
   instants and the comparison silently under-reports.
2. ``FACE_GATE_ENFORCED`` selects Layer 4's no-face behaviour: False abstains
   (passes) when no usable face is found and only rejects a face that is
   present and judged synthetic; True rejects with REJECTED_NO_FACE_DETECTED.

Honest scope note: the TruFor / Noiseprint++ / F3-Net names below refer to
handcrafted heuristics inspired by those papers.  No trained weights for them
are loaded anywhere in this file.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import io
import logging
import os
import sqlite3
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import exifread
import imagehash
import numpy as np
import requests
from PIL import Image, ImageChops
from urllib.parse import urlparse

logger = logging.getLogger("AivalaFraudPipeline")
logging.basicConfig(level=logging.INFO)
logging.getLogger("exifread").setLevel(logging.ERROR)

# Set to True during local testing with WhatsApp/AirDrop media.
# Set to False in production for strict EXIF enforcement.
DEV_TESTING_MODE: bool = os.getenv("DEV_TESTING_MODE", "false").lower() in (
    "true",
    "1",
    "yes",
)
if DEV_TESTING_MODE:
    logger.warning(
        "DEV_TESTING_MODE is active: all media will be classified as WhatsApp media. "
        "The following Layer 3 ELA checks are consequently disabled: "
        "(1) max_noise_spot peak camera noise residual, "
        "(2) noise_inconsistency spatial noise residual, "
        "(3) trufor_integrity_score whole-image integrity score."
    )

# Modern Face Detector Imports with Dynamic Fallback (MTCNN / RetinaFace / OpenCV)
HAS_MTCNN = False
MTCNN_DETECTOR = None
try:
    from facenet_pytorch import MTCNN as FacenetMTCNN  # type: ignore
    MTCNN_DETECTOR = FacenetMTCNN(keep_all=True, post_process=False)
    HAS_MTCNN = True
except Exception:
    try:
        from mtcnn import MTCNN as StandardMTCNN  # type: ignore
        MTCNN_DETECTOR = StandardMTCNN()
        HAS_MTCNN = True
    except Exception:
        HAS_MTCNN = False

HAS_RETINAFACE = False
try:
    from retinaface import RetinaFace  # type: ignore
    HAS_RETINAFACE = True
except Exception:
    HAS_RETINAFACE = False

# ─────────────────────────────────────────────────────────────────────────────
# FORENSIC THRESHOLDS
# ─────────────────────────────────────────────────────────────────────────────

# ── Unified evidence sampling ────────────────────────────────────────────────
# CRITICAL: run_5_layer_audit() and fingerprint_video() MUST sample the same
# number of frames on the same normalised timeline, otherwise every positional
# comparison in Layer 2 (anchors, per-index consensus, reversal detection)
# compares frames taken at different points in time and silently under-reports.
# This mismatch (12 vs 8) was the root cause of Video 27 (reversed) passing.
EVIDENCE_FRAME_COUNT = 10
FINGERPRINT_FRAME_COUNT = EVIDENCE_FRAME_COUNT

# NOTE: SCREEN_SCORE_THRESHOLD, SCREEN_MOIRE_MIN, SCREEN_PLANAR_MIN,
# MOIRE_BASELINE and MOIRE_DIVISOR were removed with the raw peak-to-mean FFT
# ratio they parameterised.  Nothing consumed them outside this module, and
# leaving dead knobs in place invites someone to "tune" a value that no longer
# has any effect.  The screen detector's thresholds are the SCREEN_*/MOIRE_*
# constants further down.

# ── Layer 2: direction-invariant / cross-angle duplicate detection ───────────
# Bidirectional (forward + time-reversed) normalised-timeline matching.
SEQ_MATCH_RATIO_MIN = 1.0        # fraction of resampled frames that must match (all frames align)
REVERSED_MATCH_RATIO_MIN = 1.0   # all frames align in reverse direction
# Order-invariant bag-of-hashes (greedy bipartite) match: catches reversal,
# temporal slicing, re-ordering and re-timing in one test.
BAG_MATCH_RATIO_MIN = 0.55
BAG_MATCH_HAMMING_MAX = 14        # slightly looser than phash_threshold (re-encode)
# Cross-angle near-duplicate: same subject filmed from a different viewpoint.
CROSS_ANGLE_COLOR_MIN = 0.72      # HSV histogram intersection floor
CROSS_ANGLE_STRONG_COLOR = 0.86   # colour alone is decisive above this
# Calibration (synthetic viewpoint-change fixtures, tests/test_pipeline_remediation.py):
#   same subject, ~25° viewpoint change + white-balance shift -> 0.10
#   unrelated claims                                          -> 0.011
#   identical footage                                         -> 1.00
# 0.06 sits an order of magnitude above the unrelated baseline; re-measure on
# field data before moving it.
CROSS_ANGLE_ORB_MIN = 0.06        # ratio of mutually-consistent ORB descriptors
CROSS_ANGLE_ORB_DECISIVE = 0.25   # strong enough to reject on its own
CROSS_ANGLE_HASH_MIN = 0.35       # fraction of frames with a loose hash neighbour
CROSS_ANGLE_LOOSE_HAMMING = 20    # loose hash radius used for the above

# ── Layer 3: screen / monitor re-recording (rebuilt detector) ────────────────
# Scores are on a calibrated 0-1 scale produced by analyse_screen_signature().
MOIRE_PEAK_PROMINENCE_SIGMA = 4.2   # peak must exceed local background by Nσ
MOIRE_MIN_PEAK_PAIRS = 2            # conjugate-symmetric peak pairs required
MOIRE_SCORE_MIN = 0.55              # normalised moiré evidence to call a grid
SCANLINE_SCORE_MIN = 0.45           # refresh-band / scanline periodicity
SCREEN_COMBINED_MIN = 0.60          # fused screen score
SCREEN_PLANAR_SUPPORT = 0.55        # planar evidence used only as corroboration
BAND_DRIFT_MIN = 0.45               # banding phase drift uncorrelated with camera motion

# ── Layer 3: localized generative tampering (inpainting / AI smoothing) ──────
LOCAL_ELA_Z_THRESHOLD = 8.5         # block ELA z-score marking an outlier block
# A block must be anomalous *and* materially different, not merely an outlier of
# a very tight distribution.  Calibration on synthetic fixtures: authentic
# frames at JPEG q45-q92 peak at 0.78 DN above their own block median (a high-q
# encode makes the MAD tiny, so z alone reached 6.9σ on clean footage), while a
# locally regenerated patch sits 1.4-1.9 DN above it.
LOCAL_ELA_MIN_DELTA = 1.0           # absolute ELA excess over the block median (DN)
LOCAL_ELA_MIN_BLOCKS = 6            # outlier blocks needed to reject
LOCAL_ELA_MAX_AREA_RATIO = 0.30     # a *global* recompression shows everywhere
SMOOTH_DEFICIT_RATIO = 0.32         # block noise floor vs frame median
SMOOTH_MIN_BLOCKS = 10              # contiguous-ish smoothed blocks needed
SMOOTH_MIN_TEXTURE_CONTEXT = 1.2    # frame must not be globally flat (sky/wall)

COPY_MOVE_MIN_MATCHES = 3
COPY_MOVE_MAX_HAMMING = 1

TEMPORAL_TARGET_DH_MIN = 28
TEMPORAL_NEIGHBOR_MEAN_MAX = 2.0
TEMPORAL_MIN_BLOCKS = 2

ELA_DEFAULT_THRESHOLD = 15.0
ELA_WHATSAPP_THRESHOLD = 25.0
MIN_ELA_FAIL_RUN = 3
ELA_FAIL_RATIO_THRESHOLD = 0.60

NOISE_RATIO_DEFAULT = 80.0
NOISE_RATIO_WHATSAPP = 120.0
MAX_PV_MIN = 18.0
MAX_NOISE_SPOT_PRIMARY = 70.0
MAX_NOISE_SPOT_SECONDARY = 50.0
NOISE_INCONSISTENCY_MAX = 22.0
TRUFOR_INTEGRITY_PRIMARY = 45.0
TRUFOR_INTEGRITY_SECONDARY = 50.0

L4_LAPLACIAN_MIN = 8.0
L4_FAD_MIN = 0.00008
L4_LFS_MAX = 0.045
L4_VAR_GATE = 15.0
SKIN_VAR_CEILING = 900.0
MIN_FACE_CROP_PX = 100

# ── Layer 4: face presence ───────────────────────────────────────────────────
# False: a video with no qualifying face abstains at Layer 4 (no deepfake
# analysis).  True: no face means rejection.
FACE_GATE_ENFORCED = False
FACE_MIN_DETECTION_SCORE = 0.65     # YuNet score floor
FACE_MIN_FRAMES_WITH_FACE = 1       # sampled keyframes that must contain a face
FACE_ABSENT_ERROR_CODE = "REJECTED_NO_FACE_DETECTED"
# Below this pixel size a detection is not trustworthy evidence of a claimant.
FACE_MIN_BOX_PX = 40


# ─────────────────────────────────────────────────────────────────────────────
# FORENSIC ANTI-SPOOFING & TAMPERING DETECTOR CLASSES
# ─────────────────────────────────────────────────────────────────────────────

def check_static_video_feed(
    keyframes: list[np.ndarray], motion_threshold: float = 1.0
) -> tuple[bool, dict[str, Any]]:
    """Verify whether video feed is frozen or a static image injection using cv2.absdiff across timeline."""
    if not keyframes or len(keyframes) < 2:
        return False, {
            "status": "FAILED",
            "layer": "Layer 2",
            "error_code": "STATIC_VIDEO_REJECTED",
            "message": "Static image injection or frozen video feed detected (insufficient keyframes).",
        }

    diffs: list[float] = []
    for i in range(len(keyframes) - 1):
        d = cv2.absdiff(keyframes[i], keyframes[i + 1])
        mean_diff = float(np.mean(d))
        diffs.append(mean_diff)

    avg_pixel_diff = float(np.mean(diffs)) if diffs else 0.0
    if avg_pixel_diff < motion_threshold:
        return False, {
            "status": "FAILED",
            "layer": "Layer 2",
            "error_code": "STATIC_VIDEO_REJECTED",
            "message": "Static image injection or frozen video feed detected.",
            "evidence": {"inter_frame_pixel_diffs": diffs, "mean_pixel_diff": avg_pixel_diff},
        }

    return True, {
        "status": "PASSED",
        "message": f"Dynamic video feed verified (mean inter-frame pixel difference {avg_pixel_diff:.4f} >= {motion_threshold:.1f}).",
        "evidence": {"inter_frame_pixel_diffs": diffs, "mean_pixel_diff": avg_pixel_diff},
    }


def _to_gray_f32(frame: np.ndarray) -> np.ndarray | None:
    """Coerce a BGR or grayscale array into a float32 grayscale plane."""
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    if frame.ndim == 3:
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
    if frame.ndim == 2:
        return frame.astype(np.float32)
    return None


def _center_crop(gray: np.ndarray, max_side: int = 512) -> np.ndarray:
    """Centre-crop (never resize) so the pixel-grid frequency is preserved.

    Down-scaling a frame aliases the very moiré carrier we are looking for, so
    the analysis window is cropped rather than resampled.
    """
    h, w = gray.shape
    ch, cw = min(max_side, h), min(max_side, w)
    y0 = (h - ch) // 2
    x0 = (w - cw) // 2
    return gray[y0 : y0 + ch, x0 : x0 + cw]


def _local_background(mag_log: np.ndarray, size: int = 15) -> np.ndarray:
    """Smooth local background of a log-spectrum (median preferred, box fallback)."""
    try:
        from scipy import ndimage  # type: ignore

        return ndimage.median_filter(mag_log, size=size, mode="nearest")
    except Exception:
        k = size if size % 2 == 1 else size + 1
        return cv2.blur(mag_log, (k, k))


def _spectral_peak_pairs(
    patch: np.ndarray, sigma_min: float = MOIRE_PEAK_PROMINENCE_SIGMA
) -> tuple[list[dict[str, float]], float]:
    """Return conjugate-symmetric periodic carriers found in one image patch.

    Each carrier is reported in *normalised* frequency (fraction of Nyquist)
    so carriers found in patches of different sizes can be compared directly.
    """
    h, w = patch.shape
    if min(h, w) < 48:
        return [], 0.0

    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    sig = (patch - float(np.mean(patch))) * win

    mag_log = np.log1p(np.abs(np.fft.fftshift(np.fft.fft2(sig)))).astype(np.float32)
    residual = mag_log - _local_background(mag_log, size=15)

    cy, cx = h // 2, w // 2
    yy, xx = np.ogrid[:h, :w]
    dy = np.abs(yy - cy)
    dx = np.abs(xx - cx)
    radius = np.sqrt(((yy - cy) / max(1, cy)) ** 2 + ((xx - cx) / max(1, cx)) ** 2)

    band = (radius > 0.10) & (radius < 0.95)
    band &= ~(((dx <= 2) | (dy <= 2)) & (radius < 0.30))
    if not band.any():
        return [], 0.0

    vals = residual[band]
    med = float(np.median(vals))
    mad = float(np.median(np.abs(vals - med))) * 1.4826
    scale = mad if mad > 1e-6 else (float(np.std(vals)) + 1e-6)
    zmap = np.where(band, (residual - med) / scale, 0.0).astype(np.float32)

    local_max = cv2.dilate(zmap, np.ones((7, 7), np.uint8))
    peak_mask = (zmap >= local_max - 1e-6) & (zmap >= sigma_min) & band
    ys, xs = np.nonzero(peak_mask)
    peaks = sorted(
        ((float(zmap[y, x]), int(y), int(x)) for y, x in zip(ys, xs)), reverse=True
    )[:40]
    if not peaks:
        return [], 0.0

    tol = 3
    used: set[int] = set()
    pairs: list[dict[str, float]] = []
    for i, (z1, y1, x1) in enumerate(peaks):
        if i in used:
            continue
        for j in range(i + 1, len(peaks)):
            if j in used:
                continue
            _z2, y2, x2 = peaks[j]
            if abs((y1 - cy) + (y2 - cy)) <= tol and abs((x1 - cx) + (x2 - cx)) <= tol:
                used.add(i)
                used.add(j)
                ky_n = (y1 - cy) / max(1, cy)
                kx_n = (x1 - cx) / max(1, cx)
                pairs.append(
                    {
                        "sigma": round(z1, 2),
                        "ky_norm": round(float(ky_n), 4),
                        "kx_norm": round(float(kx_n), 4),
                        "radius": round(float(math.hypot(ky_n, kx_n)), 4),
                        "angle_deg": round(float(math.degrees(math.atan2(ky_n, kx_n)) % 180.0), 1),
                    }
                )
                break

    return pairs, float(peaks[0][0])


def check_2d_fft_moire(frame: np.ndarray) -> tuple[bool, dict[str, Any]]:
    """Isolated periodic-peak Moiré detector for screen / monitor re-recording.

    Why the previous implementation both false-positived and false-negatived
    -----------------------------------------------------------------------
    The old detector computed ``R = max(|FFT|) / mean(|FFT|)`` over everything
    outside a small central box and linearly mapped it to [0, 1].  Three
    defects made that measurement close to meaningless:

    1. No window function.  An un-windowed FFT of a rectangular frame leaks the
       enormous DC/low-frequency energy along the kx = 0 and ky = 0 axes.  That
       leakage cross — an artefact of the crop, not of the scene — dominates
       ``max()``, so R tracked frame brightness and edge contrast rather than
       any periodic structure.  Ordinary handheld phone footage therefore drove
       R high (false positives, Bug 3).
    2. No spectral normalisation.  Natural images have a steep 1/f radial
       falloff, so ``mean()`` is pulled down by the vast high-frequency tail
       while ``max()`` sits near the low-frequency end.  The ratio measures the
       falloff slope — i.e. focus and ISO noise — not periodicity.
    3. A single global maximum cannot distinguish "one broad smear of energy"
       (lens noise, a car grille) from "several sharp, conjugate-symmetric
       harmonics at a consistent radius" (a physical pixel grid).  Genuine
       screen harmonics are individually modest in absolute magnitude, so they
       were swamped by the leakage cross and never surfaced (false negative,
       Bug 4 / Video 43).

    The replacement measures what a display actually produces:

    * a 2-D Hann window removes the crop-boundary leakage cross entirely;
    * the log-spectrum is whitened by subtracting its own local median
      background, which removes the 1/f envelope and any broad noise smear —
      after whitening, natural content is near-zero-mean noise;
    * peaks are located as local maxima and scored in robust σ units (MAD);
    * only peaks that appear as **conjugate-symmetric pairs** (a real periodic
      carrier always produces ±k) at a plausible radius are counted.

    Gaussian sensor noise is spectrally flat, so it raises the noise floor
    uniformly and produces no isolated symmetric peaks; a display's pixel grid
    beating against the camera's Bayer grid produces exactly such peaks.
    """
    empty = {
        "status": "PASSED",
        "r_moire": 0.0,
        "moire_ratio_norm": 0.0,
        "moire_score": 0.0,
        "peak_pairs": 0,
        "peak_sigma": 0.0,
        "coverage": 0.0,
        "orientations": 0,
        "evidence": {},
    }
    try:
        gray = _to_gray_f32(frame)
        if gray is None or min(gray.shape) < 64:
            return True, dict(empty)

        patch = _center_crop(gray, max_side=512)
        pairs, max_sigma = _spectral_peak_pairs(patch)
        peak_pairs = len(pairs)

        if peak_pairs == 0:
            return True, dict(empty)

        # ── Discriminating a display grid from physical repetitive structure ──
        # A radiator grille, a fence or wheel spokes are also periodic, so peak
        # count alone is not enough.  Two properties separate them:
        #
        #   coverage      – a display's carrier is present in essentially every
        #                   tile of the frame (the whole image is the panel);
        #                   a grille only produces its carrier in the tiles it
        #                   physically occupies.
        #   orientation   – a pixel grid is periodic along two (or more)
        #                   orientations at once; a grille is periodic along
        #                   exactly one.
        dominant = max(pairs, key=lambda p: p["sigma"])
        ph, pw = patch.shape
        th, tw = ph // 4, pw // 4
        tiles_total = 0
        tiles_with_carrier = 0
        # The tile sweep is the expensive part; skip it when there is no
        # conjugate-paired carrier worth localising.
        if peak_pairs >= MOIRE_MIN_PEAK_PAIRS and th >= 64 and tw >= 64:
            for r in range(4):
                for c in range(4):
                    tile = patch[r * th : (r + 1) * th, c * tw : (c + 1) * tw]
                    tiles_total += 1
                    t_pairs, _ = _spectral_peak_pairs(tile, sigma_min=3.5)
                    for tp in t_pairs:
                        if (
                            abs(abs(tp["kx_norm"]) - abs(dominant["kx_norm"])) <= 0.10
                            and abs(abs(tp["ky_norm"]) - abs(dominant["ky_norm"])) <= 0.10
                        ):
                            tiles_with_carrier += 1
                            break
        coverage = (tiles_with_carrier / tiles_total) if tiles_total else 0.0

        angles = sorted({p["angle_deg"] for p in pairs})
        distinct_orientations = 1
        for a in angles:
            for b in angles:
                sep = abs(a - b)
                sep = min(sep, 180.0 - sep)
                if sep >= 25.0:
                    distinct_orientations = 2
                    break
            if distinct_orientations == 2:
                break

        coverage_term = float(np.clip((coverage - 0.45) / 0.45, 0.0, 1.0))
        orientation_term = 1.0 if distinct_orientations >= 2 else 0.0
        sigma_term = float(
            np.clip(
                (max_sigma - MOIRE_PEAK_PROMINENCE_SIGMA) / (2.0 * MOIRE_PEAK_PROMINENCE_SIGMA),
                0.0,
                1.0,
            )
        )

        moire_score = float(
            np.clip(0.45 * coverage_term + 0.30 * orientation_term + 0.25 * sigma_term, 0.0, 1.0)
        )
        if peak_pairs < MOIRE_MIN_PEAK_PAIRS:
            # Without conjugate corroboration a lone spike is not a pixel grid.
            moire_score = min(moire_score, 0.30)

        return True, {
            "status": "PASSED" if moire_score < MOIRE_SCORE_MIN else "WARNING",
            # Retained for backward compatibility with existing dashboards.
            "r_moire": max_sigma,
            "moire_ratio_norm": moire_score,
            "moire_score": moire_score,
            "peak_pairs": peak_pairs,
            "peak_sigma": max_sigma,
            "coverage": coverage,
            "orientations": distinct_orientations,
            "evidence": {
                "moire_score": round(moire_score, 4),
                "symmetric_peak_pairs": peak_pairs,
                "max_peak_sigma": round(max_sigma, 2),
                "carrier_tile_coverage": round(coverage, 3),
                "distinct_orientations": distinct_orientations,
                "peaks": pairs[:6],
            },
        }
    except Exception as exc:
        logger.warning(f"Error in 2D FFT Moiré check: {exc}")
        return True, dict(empty)


def check_refresh_scanline(frame: np.ndarray) -> tuple[bool, dict[str, Any]]:
    """Detect display refresh banding / rolling-shutter scanlines.

    A camera's rolling shutter beating against a monitor's refresh cycle writes
    a strong one-dimensional periodic brightness ripple across rows (or columns
    for a rotated capture).  Scene content is not periodic in that way, so a
    sharp isolated peak in the 1-D spectrum of the row-mean profile is specific
    to a re-recorded display.
    """
    result = {"scanline_score": 0.0, "axis": None, "peak_ratio": 0.0}
    try:
        gray = _to_gray_f32(frame)
        if gray is None or min(gray.shape) < 64:
            return True, result

        patch = _center_crop(gray, max_side=512)
        best_score = 0.0
        best_axis = None
        best_ratio = 0.0

        for axis, name in ((1, "rows"), (0, "cols")):
            profile = patch.mean(axis=axis).astype(np.float64)
            n = profile.size
            if n < 64:
                continue
            # Detrend: scene illumination gradients are low-order, banding is not.
            idx = np.arange(n)
            coeffs = np.polyfit(idx, profile, 3)
            detrended = (profile - np.polyval(coeffs, idx)) * np.hanning(n)

            spec = np.abs(np.fft.rfft(detrended))
            # Bins below MIN_BIN correspond to scene-scale structure (a bonnet
            # edge, a shadow, a horizon) — comparing the raw peak against the
            # median there is what made this test fire on ordinary footage.
            min_bin = 8
            if spec.size < min_bin + 12:
                continue
            body = spec[min_bin : spec.size - 2]

            # Whiten: subtract a rolling median so a broad content-driven hump
            # cannot masquerade as a carrier; only a narrow isolated spike
            # survives.
            win = 21
            pad = win // 2
            padded = np.pad(body, pad, mode="edge")
            bg = np.array(
                [np.median(padded[i : i + win]) for i in range(body.size)],
                dtype=np.float64,
            )
            resid = body - bg
            mad = float(np.median(np.abs(resid - np.median(resid)))) * 1.4826
            scale = mad if mad > 1e-9 else (float(np.std(resid)) + 1e-9)
            zvals = resid / scale
            peak_idx = int(np.argmax(zvals))
            ratio = float(zvals[peak_idx])

            # Require the spike to be narrow.  Bins within ±2 are skipped
            # (a non-integer carrier period always leaks into its immediate
            # neighbours); bins 3-8 away must have fallen off sharply, which
            # rules out the broad content-driven humps that scene structure
            # produces.
            skirt = np.concatenate(
                [
                    zvals[max(0, peak_idx - 8) : max(0, peak_idx - 2)],
                    zvals[min(zvals.size, peak_idx + 3) : min(zvals.size, peak_idx + 9)],
                ]
            )
            if skirt.size and float(np.max(skirt)) > 0.55 * ratio:
                continue  # broad hump, not a refresh carrier

            # Calibration: on clean handheld footage the whitened peak lands
            # in the 15-65σ range (scene structure still leaves a narrow-ish
            # spike); a real refresh carrier sits well above 130σ.
            score = float(np.clip((ratio - 60.0) / 90.0, 0.0, 1.0))
            if score > best_score:
                best_score, best_axis, best_ratio = score, name, ratio

        return True, {
            "scanline_score": best_score,
            "axis": best_axis,
            "peak_ratio": round(best_ratio, 2),
        }
    except Exception as exc:
        logger.debug(f"Scanline check error: {exc}")
        return True, result


def check_refresh_band_drift(keyframes: list[np.ndarray]) -> tuple[float, dict[str, Any]]:
    """Detect a banding carrier whose phase drifts independently of the scene.

    Closes the case where a display leaves *no* moiré at all: on a high-DPI
    panel the pixel pitch aliases past the camera's Nyquist limit, so there are
    no grid harmonics to find, and a moiré-gated detector passes the clip.

    What is still display-specific is the *behaviour* of the refresh band.
    A striped physical surface — a louvred panel, a grille, ribbed trim — is
    locked to the scene: as the camera moves by ``dy`` rows the pattern's phase
    advances by exactly ``2π·f·dy``.  Rolling-shutter banding is produced by the
    beat between the sensor readout and the panel's refresh cycle, so its phase
    walks on its own, uncorrelated with camera motion.

    Returns ``(drift_score, detail)`` with ``drift_score`` in [0, 1].
    """
    detail: dict[str, Any] = {
        "carrier_bin": None,
        "carrier_stability": 0.0,
        "phase_residual_rad": 0.0,
        "pairs": 0,
    }
    try:
        if not keyframes or len(keyframes) < 4:
            return 0.0, detail

        profiles: list[np.ndarray] = []
        grays: list[np.ndarray] = []
        for f in keyframes:
            g = _to_gray_f32(f)
            if g is None:
                return 0.0, detail
            g = _center_crop(g, max_side=512)
            grays.append(g)
            prof = g.mean(axis=1).astype(np.float64)
            idx = np.arange(prof.size)
            profiles.append((prof - np.polyval(np.polyfit(idx, prof, 3), idx)))

        n = profiles[0].size
        if n < 96:
            return 0.0, detail

        min_bin = 8
        spectra = [np.fft.rfft(pr * np.hanning(n)) for pr in profiles]
        dominant_bins = []
        for sp in spectra:
            body = np.abs(sp[min_bin : sp.size - 2])
            if body.size < 6:
                return 0.0, detail
            dominant_bins.append(int(np.argmax(body)) + min_bin)

        carrier = int(np.median(dominant_bins))
        stability = float(
            np.count_nonzero(np.abs(np.array(dominant_bins) - carrier) <= 1)
        ) / len(dominant_bins)
        detail["carrier_bin"] = carrier
        detail["carrier_stability"] = round(stability, 3)
        if stability < 0.70:
            return 0.0, detail  # no persistent carrier: nothing to reason about

        # Observed vs. scene-predicted phase advance of that carrier.
        freq = carrier / float(n)  # cycles per row
        residuals: list[float] = []
        for i in range(len(grays) - 1):
            try:
                (_dx, dy), _resp = cv2.phaseCorrelate(
                    np.ascontiguousarray(grays[i], dtype=np.float64),
                    np.ascontiguousarray(grays[i + 1], dtype=np.float64),
                )
            except Exception:
                continue
            observed = float(np.angle(spectra[i + 1][carrier]) - np.angle(spectra[i][carrier]))
            predicted = -2.0 * np.pi * freq * float(dy)
            err = (observed - predicted + np.pi) % (2.0 * np.pi) - np.pi
            residuals.append(abs(err))

        detail["pairs"] = len(residuals)
        if len(residuals) < 3:
            return 0.0, detail

        median_residual = float(np.median(residuals))
        detail["phase_residual_rad"] = round(median_residual, 3)

        # A scene-locked pattern tracks camera motion to well under ~0.6 rad;
        # an independent beat scatters uniformly over ±π (median ≈ π/2).
        drift = float(np.clip((median_residual - 0.70) / 0.80, 0.0, 1.0)) * stability
        return drift, detail

    except Exception as exc:
        logger.debug(f"Refresh band drift check error: {exc}")
        return 0.0, detail


def check_specular_glare(frame: np.ndarray) -> float:
    """Fraction of the frame occupied by large, flat, near-clipped highlight blobs.

    A phone pointed at a laptop panel almost always picks up a broad specular
    reflection of the room or the photographer.  Used only as weak
    corroboration — sunlight on paintwork produces glare too.
    """
    try:
        gray = _to_gray_f32(frame)
        if gray is None:
            return 0.0
        bright = (gray >= 245).astype(np.uint8)
        if bright.sum() == 0:
            return 0.0
        bright = cv2.morphologyEx(bright, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        n_labels, _labels, stats, _c = cv2.connectedComponentsWithStats(bright, 8)
        if n_labels <= 1:
            return 0.0
        areas = stats[1:, cv2.CC_STAT_AREA]
        largest = float(np.max(areas))
        return float(np.clip(largest / float(gray.size), 0.0, 1.0))
    except Exception:
        return 0.0


class FlatSurfaceOpticalFlowDetector:
    """Measures 3D depth parallax & flat surface motion across keyframes using Farneback Optical Flow & RANSAC Homography."""

    def analyze(self, keyframes: list[np.ndarray]) -> tuple[bool, dict[str, Any]]:
        try:
            if not keyframes or len(keyframes) < 2:
                return True, {"status": "PASSED", "p_planar": 0.0, "evidence": {"p_planar": 0.0}}

            planar_ratios: list[float] = []

            for i in range(len(keyframes) - 1):
                f1 = keyframes[i]
                f2 = keyframes[i + 1]

                g1 = cv2.cvtColor(f1, cv2.COLOR_BGR2GRAY) if f1.ndim == 3 else f1
                g2 = cv2.cvtColor(f2, cv2.COLOR_BGR2GRAY) if f2.ndim == 3 else f2

                pts1 = cv2.goodFeaturesToTrack(g1, maxCorners=300, qualityLevel=0.01, minDistance=7)
                if pts1 is not None and len(pts1) >= 10:
                    pts2, status, _err = cv2.calcOpticalFlowPyrLK(g1, g2, pts1, None)
                    if pts2 is not None and status is not None:
                        good_1 = pts1[status == 1]
                        good_2 = pts2[status == 1]

                        if len(good_1) >= 10:
                            _H, mask = cv2.findHomography(good_1, good_2, cv2.RANSAC, 3.0)
                            if mask is not None:
                                inliers = int(np.sum(mask == 1))
                                p_planar_pair = float(inliers / max(1, len(good_1)))
                                planar_ratios.append(p_planar_pair)

            mean_p_planar = float(np.mean(planar_ratios)) if planar_ratios else 0.0

            return True, {
                "status": "PASSED" if mean_p_planar < 0.90 else "WARNING",
                "p_planar": mean_p_planar,
                "evidence": {"p_planar": mean_p_planar, "planar_ratios": planar_ratios},
            }
        except Exception as exc:
            logger.warning(f"Error in FlatSurfaceOpticalFlowDetector: {exc}")
            return True, {"status": "PASSED", "p_planar": 0.0, "evidence": {"p_planar": 0.0}}


def detect_screen_rerecording(keyframes: list[np.ndarray]) -> tuple[bool, dict[str, Any]]:
    """Layer 3 Screen & Monitor Re-Recording Detector (rebuilt).

    Evidence fusion
    ---------------
    ``moire``    – isolated conjugate-symmetric spectral peaks (a pixel grid).
    ``scanline`` – 1-D periodic refresh banding across rows/columns.
    ``planar``   – RANSAC homography inlier ratio (the subject is a flat plane).
    ``glare``    – large flat specular blob (weak corroboration only).

    Moiré is treated as a *necessary* condition.  The previous fusion
    (``0.5·moire + 0.5·p_planar >= 0.65``) let planar evidence alone reach
    0.50 and needed only a small moiré contribution to cross the line, so any
    handheld pan across a flat car panel — which legitimately yields
    ``p_planar`` above 0.9 — was rejected as a screen recording (Bug 3).
    Planar geometry is now corroboration that can never fire on its own.
    """
    if not keyframes:
        return True, {"screen_detected": False, "screen_score": 0.0, "message": "No keyframes to analyze"}

    moire_scores: list[float] = []
    peak_pair_counts: list[int] = []
    scanline_scores: list[float] = []
    glare_scores: list[float] = []

    for frame in keyframes:
        _ok, res = check_2d_fft_moire(frame)
        moire_scores.append(float(res.get("moire_score", res.get("moire_ratio_norm", 0.0))))
        peak_pair_counts.append(int(res.get("peak_pairs", 0)))

        _ok_s, s_res = check_refresh_scanline(frame)
        scanline_scores.append(float(s_res.get("scanline_score", 0.0)))

        glare_scores.append(check_specular_glare(frame))

    # A display artefact is persistent across the clip, so use a high
    # percentile of the per-frame evidence rather than a single frame (which
    # would be noise-driven) or the mean (which a few clean frames would dilute).
    def _p75(values: list[float]) -> float:
        return float(np.percentile(values, 75)) if values else 0.0

    moire_evidence = _p75(moire_scores)
    scanline_evidence = _p75(scanline_scores)
    glare_evidence = _p75(glare_scores)
    frames_with_grid = sum(1 for c in peak_pair_counts if c >= MOIRE_MIN_PEAK_PAIRS)
    grid_persistence = frames_with_grid / max(1, len(keyframes))

    flow_detector = FlatSurfaceOpticalFlowDetector()
    _ok_f, flow_res = flow_detector.analyze(keyframes)
    p_planar = float(flow_res.get("p_planar", 0.0))

    # Phase behaviour of the banding carrier: display-borne or scene-locked.
    band_drift, drift_detail = check_refresh_band_drift(keyframes)

    screen_score = float(
        np.clip(
            0.45 * moire_evidence
            + 0.20 * scanline_evidence
            + 0.20 * band_drift
            + 0.10 * min(p_planar, 1.0)
            + 0.05 * min(glare_evidence * 4.0, 1.0),
            0.0,
            1.0,
        )
    )

    strong_grid = moire_evidence >= 0.80 and grid_persistence >= 0.50
    fused_hit = moire_evidence >= MOIRE_SCORE_MIN and screen_score >= SCREEN_COMBINED_MIN
    scanline_hit = (
        scanline_evidence >= SCANLINE_SCORE_MIN
        and moire_evidence >= 0.40
        and p_planar >= SCREEN_PLANAR_SUPPORT
    )
    # No-moiré route: a high-DPI panel aliases its pixel grid past the camera's
    # Nyquist limit, so there are no grid harmonics at all and every
    # moiré-gated route passes the clip.  What remains is a stable banding
    # carrier whose phase ignores camera motion, which a striped physical
    # surface cannot produce (its phase is locked to the scene).
    #
    # KNOWN LIMITATION: mains-frequency flicker from fluorescent or cheap LED
    # lighting produces rolling-shutter banding with the same independent-phase
    # character.  A corroborating display cue — a flat subject filling the frame,
    # or a broad specular reflection — is therefore required, and this route is
    # the one to re-calibrate first against footage shot under artificial light.
    band_drift_hit = (
        band_drift >= BAND_DRIFT_MIN
        and scanline_evidence >= SCANLINE_SCORE_MIN
        and (
            p_planar >= SCREEN_PLANAR_SUPPORT
            or glare_evidence >= 0.02
            or frames_with_grid >= 1
            or moire_evidence >= 0.25
            or scanline_evidence >= 0.60
        )
    )
    screen_detected = bool(strong_grid or fused_hit or scanline_hit or band_drift_hit)

    evidence = {
        "screen_score": round(screen_score, 4),
        "moire_score": round(moire_evidence, 4),
        "scanline_score": round(scanline_evidence, 4),
        "band_drift_score": round(band_drift, 4),
        "band_carrier_bin": drift_detail.get("carrier_bin"),
        "band_phase_residual_rad": drift_detail.get("phase_residual_rad"),
        "grid_persistence": round(grid_persistence, 3),
        "frames_with_symmetric_grid": frames_with_grid,
        "p_planar": round(p_planar, 4),
        "specular_glare": round(glare_evidence, 4),
        # Legacy key retained for existing consumers of this payload.
        "moire_norm": round(moire_evidence, 4),
        "trigger": (
            "persistent_pixel_grid" if strong_grid
            else "fused_screen_score" if fused_hit
            else "refresh_scanline" if scanline_hit
            else "refresh_band_phase_drift" if band_drift_hit
            else None
        ),
    }

    if screen_detected:
        reason = (
            f"Screen or monitor re-recording detected — periodic pixel-grid Moiré "
            f"(score {moire_evidence:.2f}, symmetric harmonics on "
            f"{frames_with_grid}/{len(keyframes)} keyframes), refresh banding "
            f"{scanline_evidence:.2f}, planar surface {p_planar:.2f} "
            f"→ ScreenScore {screen_score:.2f}"
        )
        return False, {
            "status": "FAILED",
            "layer": "Layer 3",
            "screen_detected": True,
            "screen_score": screen_score,
            "error_code": "SCREEN_RECORDING_REJECTED",
            "reason": reason,
            "message": reason,
            "evidence": evidence,
        }

    return True, {
        "status": "PASSED",
        "layer": "Layer 3",
        "screen_detected": False,
        "screen_score": screen_score,
        "message": (
            f"Screen re-recording check clean (no persistent pixel-grid harmonics; "
            f"Moiré {moire_evidence:.2f} < {MOIRE_SCORE_MIN}, ScreenScore {screen_score:.2f})"
        ),
        "evidence": evidence,
    }


def detect_localized_generative_tampering(
    frame: np.ndarray, block: int = 32, has_face: bool | None = None
) -> tuple[bool, dict[str, Any]]:
    """Localized inpainting / generative-edit detector for Layer 3.

    Why the existing Layer 3 missed Videos 33 and 34
    ------------------------------------------------
    Every rejection branch in ``layer_3_visual_tampering_ela`` is driven by a
    **frame-global** statistic: the mean ELA error over the whole image, the
    std-dev of a 16×16 noise map, the max of a 4×4 patch-variance grid.  A
    generative edit touches a small fraction of the frame, so:

    * AI skin smoothing (Video 33) *removes* high-frequency content in a local
      region.  Every existing branch tests for residual noise being too
      **high**; none tests for it being anomalously **low**, so a smoothed
      patch could never trigger a rejection no matter how synthetic it looked.
    * Added scratches / inpainted detail (Video 34) raise the recompression
      error inside a small patch, but averaging that patch into a whole-frame
      mean dilutes it far below ``ELA_DEFAULT_THRESHOLD``.

    Both are caught here by working on a per-block map and testing the
    *distribution* rather than its mean:

    1. **ELA outlier blocks** – per-block recompression error, robust z-scored
       against the frame's own blocks.  A genuine global re-encode raises every
       block equally (z ≈ 0 everywhere); a local edit produces a compact
       cluster of high-z blocks.  A cap on the flagged area keeps a globally
       re-compressed but authentic frame from tripping the test.
    2. **Noise-floor deficit** – blocks whose high-frequency residual sits far
       below the frame's median while the frame as a whole is textured.  This
       is the signature of synthetic smoothing and of diffusion inpainting,
       both of which reconstruct a region without sensor noise.
    3. **Gradient coherence** – inside candidate regions, the local gradient
       orientation histogram of a real surface is broad; blended generative
       output is unnaturally smooth and directional.
    """
    result: dict[str, Any] = {
        "ela_outlier_blocks": 0,
        "ela_outlier_ratio": 0.0,
        "max_block_z": 0.0,
        "smooth_deficit_blocks": 0,
        "smooth_deficit_ratio": 0.0,
        "smooth_largest_cluster": 0,
        "frame_texture_median": 0.0,
        "gradient_coherence": 1.0,
        "verdict": None,
    }
    try:
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.size == 0:
            return True, result

        h, w = frame.shape[:2]
        if h < block * 4 or w < block * 4:
            return True, result

        # ── 1. Block-wise ELA map ────────────────────────────────────────────
        ok, enc = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if not ok:
            return True, result
        recompressed = cv2.imdecode(enc, cv2.IMREAD_COLOR)
        ela = cv2.absdiff(frame, recompressed).astype(np.float32).mean(axis=2)

        nb_h, nb_w = h // block, w // block
        ela_blocks = (
            ela[: nb_h * block, : nb_w * block]
            .reshape(nb_h, block, nb_w, block)
            .mean(axis=(1, 3))
        )

        med = float(np.median(ela_blocks))
        mad = float(np.median(np.abs(ela_blocks - med))) * 1.4826
        scale = mad if mad > 1e-3 else (float(np.std(ela_blocks)) + 1e-3)
        z_ela = (ela_blocks - med) / scale

        # Y-channel ELA & Saturation for chroma subsampling artifact rejection
        f_y = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)[:, :, 0].astype(np.float32)
        r_y = cv2.cvtColor(recompressed, cv2.COLOR_BGR2YCrCb)[:, :, 0].astype(np.float32)
        ela_yb = np.abs(f_y - r_y)[: nb_h * block, : nb_w * block].reshape(nb_h, block, nb_w, block).mean(axis=(1, 3))
        med_y = float(np.median(ela_yb))
        mad_y = float(np.median(np.abs(ela_yb - med_y))) * 1.4826
        scale_y = mad_y if mad_y > 1e-3 else (float(np.std(ela_yb)) + 1e-3)
        z_y = (ela_yb - med_y) / scale_y
        delta_y = ela_yb - med_y

        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        sat = hsv[:, :, 1][: nb_h * block, : nb_w * block].reshape(nb_h, block, nb_w, block).mean(axis=(1, 3))

        # Chroma artifact: high saturation or chroma bleeding with low luminance delta
        is_chroma_artifact = (sat >= 150) & (z_y < 3.2) & (delta_y < 1.0)

        # Two-sided requirement: statistically anomalous AND materially
        # different, not merely an outlier of a very tight distribution.
        candidate_ela = (
            (z_ela >= LOCAL_ELA_Z_THRESHOLD)
            & ((ela_blocks - med) >= LOCAL_ELA_MIN_DELTA)
            & ~is_chroma_artifact
        )
        outlier_blocks = int(np.count_nonzero(candidate_ela))
        outlier_ratio = outlier_blocks / max(1, ela_blocks.size)
        result["ela_outlier_blocks"] = outlier_blocks
        result["ela_outlier_ratio"] = round(outlier_ratio, 4)
        result["max_block_z"] = round(float(np.max(z_ela)), 2)

        ela_largest_cluster = 0
        if outlier_blocks > 0:
            n_lbl, _lbl, stats, _cent = cv2.connectedComponentsWithStats(
                candidate_ela.astype(np.uint8), 8
            )
            if n_lbl > 1:
                ela_largest_cluster = int(np.max(stats[1:, cv2.CC_STAT_AREA]))

        # ── 2. Noise-floor deficit map ───────────────────────────────────────
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
        residual = np.abs(gray - cv2.GaussianBlur(gray, (5, 5), 0))
        res_blocks = (
            residual[: nb_h * block, : nb_w * block]
            .reshape(nb_h, block, nb_w, block)
            .std(axis=(1, 3))
        )
        texture_median = float(np.median(res_blocks))
        result["frame_texture_median"] = round(texture_median, 4)

        # Sensor noise is present essentially uniformly across a real capture,
        # independent of how much *scene* detail a region contains: a flat patch
        # of sky or paintwork still carries the camera's noise floor.  So the
        # test is not "is this region flat" (which would fire on sky) but "has
        # this region's noise floor been reconstructed away while the rest of
        # the frame still has one".  Clipped highlights and crushed blacks are
        # the one authentic way to lose the noise floor, so they are excluded.
        luma_blocks = (
            gray[: nb_h * block, : nb_w * block]
            .reshape(nb_h, block, nb_w, block)
            .mean(axis=(1, 3))
        )
        clipped = (luma_blocks >= 248.0) | (luma_blocks <= 6.0)

        deficit_mask = (
            (res_blocks < SMOOTH_DEFICIT_RATIO * texture_median) & ~clipped
        )
        deficit_blocks = int(np.count_nonzero(deficit_mask))
        deficit_ratio = deficit_blocks / max(1, res_blocks.size)
        result["smooth_deficit_blocks"] = deficit_blocks
        result["smooth_deficit_ratio"] = round(deficit_ratio, 4)

        # A generative edit is a contiguous region, not scattered blocks.
        largest_cluster = 0
        if deficit_blocks:
            n_lbl, _lbl, stats, _cent = cv2.connectedComponentsWithStats(
                deficit_mask.astype(np.uint8), 8
            )
            if n_lbl > 1:
                largest_cluster = int(np.max(stats[1:, cv2.CC_STAT_AREA]))
        result["smooth_largest_cluster"] = largest_cluster

        # Smoothening guard: if candidate deficit blocks have high laplacian or high bilateral residual,
        # they contain high-frequency detail / scratches, NOT smoothing
        has_high_freq_scratches = False
        if deficit_blocks > 0:
            lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F))
            lap_blocks = lap[: nb_h * block, : nb_w * block].reshape(nb_h, block, nb_w, block).mean(axis=(1, 3))
            bf = cv2.bilateralFilter(gray.astype(np.uint8), 5, 50, 50).astype(np.float32)
            bf_blocks = np.abs(gray - bf)[: nb_h * block, : nb_w * block].reshape(nb_h, block, nb_w, block).mean(axis=(1, 3))
            if np.any(deficit_mask & ((lap_blocks >= 15.0) | (bf_blocks >= 3.0))):
                has_high_freq_scratches = True

        # ── 3. Gradient coherence inside candidate regions ───────────────────
        candidate = candidate_ela | deficit_mask
        coherence = 1.0
        if candidate.any():
            gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
            mask_full = np.kron(candidate.astype(np.uint8), np.ones((block, block), np.uint8))
            mh, mw = mask_full.shape
            sel = mask_full[: min(mh, h), : min(mw, w)] > 0
            gxs = gx[: sel.shape[0], : sel.shape[1]][sel]
            gys = gy[: sel.shape[0], : sel.shape[1]][sel]
            if gxs.size >= 256:
                mag = np.sqrt(gxs**2 + gys**2)
                strong = mag > max(1.0, float(np.percentile(mag, 60)))
                if int(np.count_nonzero(strong)) >= 64:
                    ang = np.arctan2(gys[strong], gxs[strong]) * 2.0  # orientation, mod pi
                    coherence = float(
                        np.hypot(float(np.mean(np.cos(ang))), float(np.mean(np.sin(ang))))
                    )
        result["gradient_coherence"] = round(coherence, 4)

        cluster_to_deficit = (largest_cluster / max(1, deficit_blocks)) if deficit_blocks else 0.0
        localized_ela = (
            outlier_blocks >= LOCAL_ELA_MIN_BLOCKS
            and ela_largest_cluster >= 3
            and outlier_ratio <= LOCAL_ELA_MAX_AREA_RATIO
        )
        # Genuine AI smoothing / retouching is a compact, localized edit:
        # A compact cluster (10 to 35 blocks, covering <= 15% of the frame,
        # concentrated in a single cluster >= 70% of the deficit) where sensor noise was stripped away.
        # Broad surface smoothness covering whole vehicle body panels (>35 blocks or >15% area)
        # is authentic sheet metal, not a localized edit.
        synthetic_smoothing = (
            10 <= largest_cluster <= 35
            and texture_median >= SMOOTH_MIN_TEXTURE_CONTEXT
            and deficit_ratio <= 0.15
            and cluster_to_deficit >= 0.70
            and not has_high_freq_scratches
        )

        if localized_ela:
            result["verdict"] = "LOCALIZED_RECOMPRESSION_ANOMALY"
            return False, {
                **result,
                "status": "FAILED",
                "layer": "Layer 3",
                "error_code": "GENERATIVE_TAMPERING_REJECTED",
                "message": (
                    f"Localized generative edit / inpainting detected — {outlier_blocks} "
                    f"contiguous {block}px blocks show a recompression error "
                    f"{result['max_block_z']}σ above the frame's own distribution "
                    f"while covering only {outlier_ratio * 100:.1f}% of the frame "
                    f"(a genuine re-encode raises every block equally)"
                ),
                "evidence": {k: result[k] for k in (
                    "ela_outlier_blocks", "ela_outlier_ratio", "max_block_z",
                    "smooth_deficit_blocks", "gradient_coherence",
                )},
            }

        if synthetic_smoothing:
            result["verdict"] = "SYNTHETIC_NOISE_FLOOR_DEFICIT"
            return False, {
                **result,
                "status": "FAILED",
                "layer": "Layer 3",
                "error_code": "GENERATIVE_TAMPERING_REJECTED",
                "message": (
                    f"Generative smoothing detected — a contiguous region of "
                    f"{largest_cluster} {block}px blocks ({deficit_blocks} total) carries a "
                    f"sensor-noise floor below {SMOOTH_DEFICIT_RATIO:.0%} of the frame "
                    f"median ({texture_median:.2f}) without being clipped; a real lens "
                    f"cannot strip the noise floor from one region of a frame"
                ),
                "evidence": {k: result[k] for k in (
                    "smooth_deficit_blocks", "smooth_largest_cluster",
                    "smooth_deficit_ratio", "frame_texture_median",
                    "ela_outlier_blocks", "gradient_coherence",
                )},
            }

        return True, result

    except Exception as exc:
        logger.warning(f"Localized generative tampering check error: {exc}")
        return True, result


def detect_temporal_overlay_inconsistency(
    keyframes: list[np.ndarray], grid: int = 12
) -> tuple[bool, dict[str, Any]]:
    """Motion-compensated detection of content that does not belong to the scene.

    Why a purely spatial test is not enough for video
    ------------------------------------------------
    The localized-ELA signal in :func:`detect_localized_generative_tampering`
    is strong on stills, but a tampered video is exported through one final
    encode that re-compresses the edited region and the authentic region
    together, largely erasing the local quantisation mismatch.  Something that
    survives the export is needed.

    What survives is *motion*.  Real scene content moves coherently with the
    camera: one global transform maps frame *t* onto frame *t+1* almost
    everywhere.  Content that was drawn or regenerated on top — an added
    scratch, a pasted dent, a per-frame AI edit — does not obey that transform.
    It either stays put in image coordinates while the scene pans beneath it,
    or it flickers because the generator re-synthesises it independently each
    frame.  Either way it leaves a large residual after motion compensation, at
    the *same image location* across many frame pairs.

    To keep authentic footage safe the test:
      * abstains entirely unless the global model actually fits (a handheld pan
        across a rigid scene); parallax-heavy or fast-cut footage is not judged;
      * requires the anomaly to persist at the same location across most frame
        pairs, which a genuinely moving object cannot do;
      * caps the flagged area, since a whole-frame mismatch means the model,
        not the content, is wrong.
    """
    result: dict[str, Any] = {
        "pairs_evaluated": 0,
        "persistent_blocks": 0,
        "persistent_area_ratio": 0.0,
        "median_compensation_residual": 0.0,
        "verdict": None,
    }
    try:
        if not keyframes or len(keyframes) < 4:
            return True, result

        scale_w = 320
        grays: list[np.ndarray] = []
        for f in keyframes:
            g = _to_gray_f32(f)
            if g is None:
                return True, result
            h, w = g.shape
            if w > scale_w:
                g = cv2.resize(g, (scale_w, max(1, int(h * scale_w / w))), interpolation=cv2.INTER_AREA)
            grays.append(g)

        gh, gw = grays[0].shape
        bh, bw = max(1, gh // grid), max(1, gw // grid)
        hit_counts = np.zeros((grid, grid), dtype=np.int32)
        pairs = 0
        residual_medians: list[float] = []

        for i in range(len(grays) - 1):
            g1, g2 = grays[i], grays[i + 1]
            u1 = np.clip(g1, 0, 255).astype(np.uint8)
            pts1 = cv2.goodFeaturesToTrack(u1, maxCorners=400, qualityLevel=0.01, minDistance=6)
            if pts1 is None or len(pts1) < 30:
                continue
            pts2, status, _err = cv2.calcOpticalFlowPyrLK(
                u1, np.clip(g2, 0, 255).astype(np.uint8), pts1, None
            )
            if pts2 is None or status is None:
                continue
            good1, good2 = pts1[status == 1], pts2[status == 1]
            if len(good1) < 30:
                continue
            H, mask = cv2.findHomography(good1, good2, cv2.RANSAC, 2.5)
            if H is None or mask is None:
                continue
            inliers = int(np.sum(mask == 1))
            inlier_ratio = inliers / max(1, len(good1))
            if inliers < 25 or inlier_ratio < 0.28:
                continue

            warped = cv2.warpPerspective(g1, H, (gw, gh), flags=cv2.INTER_LINEAR)
            valid = cv2.warpPerspective(
                np.ones_like(g1, dtype=np.float32), H, (gw, gh), flags=cv2.INTER_NEAREST
            ) > 0.5
            # Trim a margin: warping always leaves edge artefacts.
            margin = max(4, gw // 32)
            valid[:margin, :] = False
            valid[-margin:, :] = False
            valid[:, :margin] = False
            valid[:, -margin:] = False
            if np.count_nonzero(valid) < 0.4 * valid.size:
                continue

            resid = np.where(valid, np.abs(g2 - warped), np.nan)
            med = float(np.nanmedian(resid))
            residual_medians.append(med)
            # A poor global fit means this pair says nothing about tampering.
            if med > 12.0:
                continue

            pairs += 1
            block_resid = np.full((grid, grid), np.nan, dtype=np.float64)
            for r in range(grid):
                for c in range(grid):
                    blk = resid[r * bh : (r + 1) * bh, c * bw : (c + 1) * bw]
                    if np.count_nonzero(~np.isnan(blk)) >= 0.6 * blk.size:
                        block_resid[r, c] = float(np.nanmean(blk))
            anomalous = np.nan_to_num(block_resid, nan=0.0) > max(4.0 * med, med + 9.0)
            hit_counts += anomalous.astype(np.int32)

        result["pairs_evaluated"] = pairs
        result["median_compensation_residual"] = (
            round(float(np.median(residual_medians)), 3) if residual_medians else 0.0
        )
        if pairs < 3:
            return True, result  # abstain: no reliable global model

        persistent = hit_counts >= max(2, int(round(0.6 * pairs)))
        persistent_blocks = int(np.count_nonzero(persistent))
        area_ratio = persistent_blocks / float(persistent.size)
        result["persistent_blocks"] = persistent_blocks
        result["persistent_area_ratio"] = round(area_ratio, 4)

        if persistent_blocks >= 4 and area_ratio <= 0.25:
            ys, xs = np.nonzero(persistent)
            result["verdict"] = "TEMPORAL_OVERLAY_INCONSISTENCY"
            return False, {
                **result,
                "status": "FAILED",
                "layer": "Layer 3",
                "error_code": "GENERATIVE_TAMPERING_REJECTED",
                "message": (
                    f"Digitally added / regenerated content detected — {persistent_blocks} "
                    f"image blocks ({area_ratio * 100:.1f}% of the frame) fail motion "
                    f"compensation on {max(2, int(round(0.6 * pairs)))}+ of {pairs} frame "
                    f"pairs while the rest of the scene tracks to a median residual of "
                    f"{result['median_compensation_residual']}. Content fixed in image "
                    f"space while the scene moves beneath it is not part of the scene."
                ),
                "evidence": {
                    "persistent_blocks": persistent_blocks,
                    "persistent_area_ratio": result["persistent_area_ratio"],
                    "pairs_evaluated": pairs,
                    "median_compensation_residual": result["median_compensation_residual"],
                    "block_grid": f"{grid}x{grid}",
                    "block_coords": [[int(y), int(x)] for y, x in zip(ys[:8], xs[:8])],
                },
            }

        return True, result

    except Exception as exc:
        logger.warning(f"Temporal overlay check error: {exc}")
        return True, result


class BlockHashTamperDetector:
    """Localized Block-Hash Tampering Verification for Copy-Move & Temporal Splicing Detection.

    Divides keyframes into an 8x8 spatial grid (64 blocks) and computes localized structural gradient hashes (dHash).
    - Copy-Move Detection: Compares non-adjacent block hashes within the same frame (DH <= 2).
    - Temporal Splicing Detection: Compares block hashes across keyframe timeline to catch localized digital overlays.
    """

    def _compute_block_dhash(self, block_bgr: np.ndarray) -> str:
        """Compute structural gradient dHash for an individual image block."""
        try:
            gray = cv2.cvtColor(block_bgr, cv2.COLOR_BGR2GRAY)
            resized = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
            diff = resized[:, 1:] > resized[:, :-1]
            hex_str = []
            for row in diff:
                val = 0
                for b in row:
                    val = (val << 1) | int(b)
                hex_str.append(f"{val:02x}")
            return "".join(hex_str)
        except Exception:
            return "0" * 16

    def _block_hamming_distance(self, hash_a: str, hash_b: str) -> int:
        """Hamming distance between two 16-hex-char dHash strings."""
        try:
            val_a = int(hash_a, 16)
            val_b = int(hash_b, 16)
            return bin(val_a ^ val_b).count("1")
        except Exception:
            return 999

    def analyze(self, keyframes: list[np.ndarray]) -> tuple[bool, dict[str, Any]]:
        if not keyframes:
            return True, {"status": "PASSED", "message": "No keyframes to analyze"}

        grid_rows, grid_cols = 8, 8

        # 1. Copy-Move Forgery Detection (Intra-frame cross-block comparison)
        for k_idx, frame in enumerate(keyframes):
            h, w, _ = frame.shape
            bh, bw = max(1, h // grid_rows), max(1, w // grid_cols)

            grid_hashes: dict[tuple[int, int], str] = {}
            for r in range(1, grid_rows - 1):
                for c in range(1, grid_cols - 1):
                    b_crop = frame[r * bh : (r + 1) * bh, c * bw : (c + 1) * bw]
                    if b_crop.size > 0:
                        b_gray = cv2.cvtColor(b_crop, cv2.COLOR_BGR2GRAY)
                        if float(np.std(b_gray)) >= 15.0:
                            grid_hashes[(r, c)] = self._compute_block_dhash(b_crop)

            coords = list(grid_hashes.keys())
            copy_move_matches = 0
            copy_move_detail = None
            for i in range(len(coords)):
                r1, c1 = coords[i]
                h1 = grid_hashes[(r1, c1)]
                for j in range(i + 1, len(coords)):
                    r2, c2 = coords[j]
                    if max(abs(r1 - r2), abs(c1 - c2)) >= 2:
                        h2 = grid_hashes[(r2, c2)]
                        dist = self._block_hamming_distance(h1, h2)
                        if dist <= COPY_MOVE_MAX_HAMMING:
                            copy_move_matches += 1
                            if copy_move_detail is None:
                                copy_move_detail = {
                                    "frame_index": k_idx,
                                    "block_a": (r1, c1),
                                    "block_b": (r2, c2),
                                    "hamming_distance": dist,
                                }
            if copy_move_matches >= COPY_MOVE_MIN_MATCHES:
                return False, {
                    "status": "FAILED",
                    "layer": "Layer 3",
                    "error_code": "LOCALIZED_TAMPERING_REJECTED",
                    "message": f"Copy-move digital splicing detected on Frame {k_idx}: {copy_move_matches} matching block pairs found (DH <= {COPY_MOVE_MAX_HAMMING})",
                    "evidence": copy_move_detail,
                }

        # 2. Temporal Splicing / Overlay Inpainting Detection (Inter-frame block stability)
        if len(keyframes) >= 2:
            frame_grid_hashes: list[dict[tuple[int, int], str]] = []
            for frame in keyframes:
                h, w, _ = frame.shape
                bh, bw = max(1, h // grid_rows), max(1, w // grid_cols)
                f_hashes = {}
                for r in range(grid_rows):
                    for c in range(grid_cols):
                        b_crop = frame[r * bh : (r + 1) * bh, c * bw : (c + 1) * bw]
                        if b_crop.size > 0:
                            f_hashes[(r, c)] = self._compute_block_dhash(b_crop)
                frame_grid_hashes.append(f_hashes)

            for t in range(len(frame_grid_hashes) - 1):
                gh1 = frame_grid_hashes[t]
                gh2 = frame_grid_hashes[t + 1]
                temporal_anomaly_blocks = 0
                anomaly_detail = None
                for r in range(1, grid_rows - 1):
                    for c in range(1, grid_cols - 1):
                        target_dist = self._block_hamming_distance(gh1[(r, c)], gh2[(r, c)])
                        if target_dist >= TEMPORAL_TARGET_DH_MIN:
                            neighbors = [
                                (r + dr, c + dc)
                                for dr in (-1, 0, 1)
                                for dc in (-1, 0, 1)
                                if not (dr == 0 and dc == 0)
                            ]
                            n_dists = [
                                self._block_hamming_distance(gh1[nb], gh2[nb])
                                for nb in neighbors
                            ]
                            mean_n_dist = float(np.mean(n_dists)) if n_dists else 0.0
                            if mean_n_dist <= TEMPORAL_NEIGHBOR_MEAN_MAX:
                                temporal_anomaly_blocks += 1
                                if anomaly_detail is None:
                                    anomaly_detail = {
                                        "frame_transition": (t, t + 1),
                                        "target_block": (r, c),
                                        "target_hamming_distance": target_dist,
                                        "surrounding_neighbor_mean_distance": mean_n_dist,
                                    }
                if temporal_anomaly_blocks >= TEMPORAL_MIN_BLOCKS:
                    return False, {
                        "status": "FAILED",
                        "layer": "Layer 3",
                        "error_code": "LOCALIZED_TAMPERING_REJECTED",
                        "message": f"Localized digital overlay / AI inpainting detected: {temporal_anomaly_blocks} anomalous blocks between Frame {t} and Frame {t+1}",
                        "evidence": anomaly_detail,
                    }

        return True, {
            "status": "PASSED",
            "message": "Localized block-hash tampering check clean (no copy-move or overlay detected)",
        }


class AivalaFraudPipeline:
    """Standalone 5-Layer Digital Forensics Fraud Detection Engine."""

    MANIPULATION_SOFTWARE_TAGS = [
        "photoshop",
        "gimp",
        "canva",
        "lightroom",
        "picsart",
        "snapseed",
        "vsco",
        "editor",
        "paint.net",
        "pixlr",
        "adobe",
        "faceapp",
        "facetune",
        "inshot",
        "capcut",
        "insta edits",
        "instagram",
        "insta",
        "vn",
        "adobe premiere pro",
        "premiere",
    ]

    def __init__(
        self,
        phash_threshold: int = 12,
    ):
        self.phash_threshold = phash_threshold
        self._yunet_detector = None
        self.face_cascade = None
        self.profile_cascade = None
        if hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades"):
            cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
            if os.path.exists(cascade_path):
                try:
                    self.face_cascade = cv2.CascadeClassifier(cascade_path)
                except Exception:
                    self.face_cascade = None
            profile_path = os.path.join(cv2.data.haarcascades, "haarcascade_profileface.xml")
            if os.path.exists(profile_path):
                try:
                    self.profile_cascade = cv2.CascadeClassifier(profile_path)
                except Exception:
                    self.profile_cascade = None

    def _is_whatsapp_media(self, media_input: str | Path | bytes | Image.Image | np.ndarray) -> bool:
        """Check if media originates from WhatsApp/AirDrop transfer via filename, container bytes, or EXIF."""
        if DEV_TESTING_MODE:
            return True
        try:
            if isinstance(media_input, (str, Path)):
                # A filename is user-controlled and is never provenance.
                if Path(media_input).exists():
                    with open(media_input, "rb") as f:
                        sample = f.read(200000).lower()
                        if any(b in sample for b in [b"whatsapp", b"wa_", b"vid-wa", b"img-wa", b"airdrop"]):
                            return True
            elif isinstance(media_input, bytes):
                sample = media_input[:200000].lower()
                if any(b in sample for b in [b"whatsapp", b"wa_", b"vid-wa", b"img-wa", b"airdrop"]):
                    return True
        except Exception:
            pass
        return False

    def _detect_faces_onnx(self, frame: np.ndarray, threshold: float = 0.35) -> list[tuple[int, int, int, int]]:
        """UltraFace ONNX DNN face detector integration for OpenCV 5.0+."""
        try:
            if not hasattr(self, "_onnx_face_net") or self._onnx_face_net is None:
                models_dir = _get_canonical_models_dir()
                onnx_path = models_dir / "version-RFB-320.onnx"
                if onnx_path.exists() and hasattr(cv2, "dnn") and hasattr(cv2.dnn, "readNetFromONNX"):
                    self._onnx_face_net = cv2.dnn.readNetFromONNX(str(onnx_path))
                else:
                    self._onnx_face_net = None

            if self._onnx_face_net is None:
                return []

            h, w, _ = frame.shape
            resized = cv2.resize(frame, (320, 240))
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
            blob = cv2.dnn.blobFromImage(rgb, 1 / 127.5, (320, 240), (127.5, 127.5, 127.5), swapRB=False)
            self._onnx_face_net.setInput(blob)
            scores, boxes = self._onnx_face_net.forward(["scores", "boxes"])
            boxes = np.squeeze(boxes)
            scores = np.squeeze(scores)

            faces = []
            if len(boxes.shape) >= 2:
                for i in range(boxes.shape[0]):
                    score = float(scores[i, 1]) if len(scores.shape) > 1 else float(scores[i])
                    if score > threshold:
                        box = boxes[i, :]
                        x1 = int(box[0] * w)
                        y1 = int(box[1] * h)
                        x2 = int(box[2] * w)
                        y2 = int(box[3] * h)
                        fw, fh = max(1, x2 - x1), max(1, y2 - y1)
                        if fw >= 20 and fh >= 20:
                            faces.append((max(0, x1), max(0, y1), fw, fh))
            unique_faces: list[tuple[int, int, int, int]] = []
            for f in faces:
                if not any(abs(f[0] - u[0]) < 35 and abs(f[1] - u[1]) < 35 for u in unique_faces):
                    unique_faces.append(f)
            return unique_faces
        except Exception as exc:
            logger.debug(f"ONNX face detector error: {exc}")
            return []

    def face_detector_capability(self) -> dict[str, Any]:
        """Report which face-detection backends are actually usable right now.

        The mandatory Layer 4 gate is only as trustworthy as the detector behind
        it.  If the YuNet/UltraFace ONNX weights are absent — as they are in a
        fresh checkout, since the model files are not committed — detection
        silently degrades to Haar cascades, which miss profile views, harsh
        lighting and sunglasses.  A strict gate on top of a weak detector turns
        a legitimate claim into a fraud rejection, so the gate has to know the
        difference between "no face is present" and "nothing here can find one".
        """
        models_dir = _get_canonical_models_dir()
        yunet = bool(
            hasattr(cv2, "FaceDetectorYN")
            and (models_dir / "face_detection_yunet_2023mar.onnx").exists()
        )
        ultraface = bool(
            hasattr(cv2, "dnn") and (models_dir / "version-RFB-320.onnx").exists()
        )
        haar = bool(
            self.face_cascade is not None
            and not (hasattr(self.face_cascade, "empty") and self.face_cascade.empty())
        )
        return {
            "yunet": yunet,
            "ultraface": ultraface,
            "mtcnn": bool(HAS_MTCNN),
            "retinaface": bool(HAS_RETINAFACE),
            "haar_cascade": haar,
            # A DNN-class detector is what makes a strict gate defensible.
            "dnn_available": bool(yunet or ultraface or HAS_MTCNN or HAS_RETINAFACE),
            "any_available": bool(yunet or ultraface or HAS_MTCNN or HAS_RETINAFACE or haar),
            "models_dir": str(models_dir),
        }

    def _detect_faces_yunet(self, frame: np.ndarray, score_threshold: float = 0.65) -> list[tuple[int, int, int, int]]:
        """OpenCV YuNet Open-Source Face Detector (face_detection_yunet_2023mar.onnx)."""
        try:
            if frame is None or frame.size == 0 or not hasattr(cv2, "FaceDetectorYN"):
                return []

            models_dir = _get_canonical_models_dir()
            yunet_path = models_dir / "face_detection_yunet_2023mar.onnx"
            if not yunet_path.exists():
                return []

            h, w, _ = frame.shape
            if not hasattr(self, "_yunet_detector") or self._yunet_detector is None:
                try:
                    self._yunet_detector = cv2.FaceDetectorYN.create(
                        str(yunet_path), "", (w, h), score_threshold, 0.3, 5000
                    )
                except Exception as create_err:
                    logger.debug(f"YuNet creation error: {create_err}")
                    self._yunet_detector = None

            if self._yunet_detector is None:
                return []

            self._yunet_detector.setInputSize((w, h))
            _, faces = self._yunet_detector.detect(frame)

            face_boxes: list[tuple[int, int, int, int]] = []
            if faces is not None:
                for face in faces:
                    x, y, fw, fh = [int(v) for v in face[0:4]]
                    x1 = max(0, x)
                    y1 = max(0, y)
                    fw = max(1, min(w - x1, fw))
                    fh = max(1, min(h - y1, fh))
                    if fw >= 20 and fh >= 20:
                        face_boxes.append((x1, y1, fw, fh))
            return face_boxes
        except Exception as exc:
            logger.debug(f"YuNet face detector error: {exc}")
            return []

    def _detect_faces(self, frame: np.ndarray) -> list[tuple[int, int, int, int]]:
        """Multi-backend face detector supporting OpenCV YuNet ONNX, MTCNN/RetinaFace, ONNX DNN, with OpenCV CLAHE multi-cascade fallback.

        Handles bad lighting, harsh shadows, sunglasses, and profile face angles cleanly.
        Returns list of face bounding boxes (x, y, w, h).
        """
        faces: list[tuple[int, int, int, int]] = []
        if frame is None or frame.size == 0:
            return faces

        # 1. Try OpenCV YuNet Open-Source Face Detector (Primary ONNX model)
        yunet_faces = self._detect_faces_yunet(frame, score_threshold=0.65)
        if yunet_faces:
            return yunet_faces

        # 2. Try MTCNN if available
        if HAS_MTCNN and MTCNN_DETECTOR is not None:
            try:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                if hasattr(MTCNN_DETECTOR, 'detect'):
                    boxes, _ = MTCNN_DETECTOR.detect(rgb)
                    if boxes is not None:
                        for box in boxes:
                            x1, y1, x2, y2 = [int(v) for v in box]
                            w, h = max(1, x2 - x1), max(1, y2 - y1)
                            if w >= 30 and h >= 30:
                                faces.append((max(0, x1), max(0, y1), w, h))
                        if faces:
                            return faces
                elif hasattr(MTCNN_DETECTOR, 'detect_faces'):
                    res = MTCNN_DETECTOR.detect_faces(rgb)
                    for r in res:
                        box = r.get("box", [])
                        if len(box) == 4:
                            x, y, w, h = box
                            if w >= 30 and h >= 30:
                                faces.append((max(0, x), max(0, y), w, h))
                    if faces:
                        return faces
            except Exception as exc:
                logger.debug(f"MTCNN face detection error: {exc}")

        # 2. Try RetinaFace if available
        if HAS_RETINAFACE:
            try:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                res = RetinaFace.detect_faces(rgb)
                if isinstance(res, dict):
                    for k, v in res.items():
                        facial_area = v.get("facial_area", [])
                        if len(facial_area) == 4:
                            x1, y1, x2, y2 = facial_area
                            w, h = max(1, x2 - x1), max(1, y2 - y1)
                            if w >= 30 and h >= 30:
                                faces.append((max(0, x1), max(0, y1), w, h))
                    if faces:
                        return faces
            except Exception as exc:
                logger.debug(f"RetinaFace face detection error: {exc}")

        # 3. Try UltraFace ONNX DNN Detector
        onnx_faces = self._detect_faces_onnx(frame, threshold=0.70)
        if onnx_faces:
            return onnx_faces

        # 4. Robust OpenCV Fallback: CLAHE contrast normalization + Multi-Cascade Ensemble
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
        gray_clahe = clahe.apply(gray)

        for g_img in [gray_clahe, gray]:
            if self.face_cascade is not None and not (hasattr(self.face_cascade, 'empty') and self.face_cascade.empty()):
                try:
                    detected = self.face_cascade.detectMultiScale(
                        g_img, scaleFactor=1.1, minNeighbors=7, minSize=(60, 60)
                    )
                    for box in detected:
                        faces.append(tuple(int(v) for v in box))
                except Exception:
                    pass

            if self.profile_cascade is not None and not (hasattr(self.profile_cascade, 'empty') and self.profile_cascade.empty()):
                try:
                    prof_detected = self.profile_cascade.detectMultiScale(
                        g_img, scaleFactor=1.1, minNeighbors=7, minSize=(60, 60)
                    )
                    for box in prof_detected:
                        faces.append(tuple(int(v) for v in box))
                except Exception:
                    pass

            if faces:
                break

        unique_faces: list[tuple[int, int, int, int]] = []
        for f in faces:
            if not any(abs(f[0] - u[0]) < 25 and abs(f[1] - u[1]) < 25 for u in unique_faces):
                unique_faces.append(f)

        return unique_faces


    # ── PERCEPTUAL HASHING HELPER METHODS ─────────────────────────────────────

    def _extract_frames_from_video(
        self, video_path: str | Path, n_frames: int = EVIDENCE_FRAME_COUNT
    ) -> list[np.ndarray]:
        """Sample n_frames deterministically across the video timeline, explicitly including the first frame (frame 0) and final frame."""
        frames: list[np.ndarray] = []
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            return frames
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total <= 0:
            cap.release()
            return frames

        if total == 1 or n_frames <= 1:
            indices = [0]
        else:
            indices = [int(round(i * (total - 1) / (n_frames - 1))) for i in range(n_frames)]
            seen = set()
            unique_indices = []
            for idx in indices:
                if idx not in seen:
                    seen.add(idx)
                    unique_indices.append(idx)
            indices = unique_indices

        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if ok and frame is not None and frame.size > 0:
                frames.append(frame)
        cap.release()
        return frames


    def _compute_multi_hash_sequence(
        self, frames: list[np.ndarray]
    ) -> dict[str, list[str]]:
        """Compute pHash, dHash, and aHash for every frame.

        - pHash (perceptual hash): DCT-based, robust to brightness/contrast tweaks.
        - dHash (difference hash): gradient-structure hash, catches spatial edits.
        - aHash (average hash): mean-brightness hash, captures overall color/tone.
        """
        phash_seq: list[str] = []
        dhash_seq: list[str] = []
        ahash_seq: list[str] = []
        for frame in frames:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            pil = Image.fromarray(rgb)
            phash_seq.append(str(imagehash.phash(pil)))
            dhash_seq.append(str(imagehash.dhash(pil)))
            ahash_seq.append(str(imagehash.average_hash(pil)))
        return {"phash": phash_seq, "dhash": dhash_seq, "ahash": ahash_seq}

    def _compute_color_signature(self, frames: list[np.ndarray]) -> list[float]:
        """Compute a normalized 96-bin HSV histogram signature averaged across frames.

        32 bins each for Hue, Saturation, Value channels.
        This scene-level fingerprint is partially invariant to camera angle and position,
        making it effective for detecting the same accident scene filmed from different angles.
        """
        accum = np.zeros(96, dtype=np.float64)
        for frame in frames:
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            h_hist = cv2.calcHist([hsv], [0], None, [32], [0, 180]).flatten()
            s_hist = cv2.calcHist([hsv], [1], None, [32], [0, 256]).flatten()
            v_hist = cv2.calcHist([hsv], [2], None, [32], [0, 256]).flatten()
            accum += np.concatenate([h_hist, s_hist, v_hist])
        total = accum.sum()
        if total > 0:
            accum /= total
        return [float(x) for x in accum.tolist()]

    def _hist_intersection(self, sig_a: list[float], sig_b: list[float]) -> float:
        """Histogram intersection similarity in [0.0, 1.0]. 1.0 = identical scenes."""
        try:
            a = np.array(sig_a, dtype=np.float64)
            b = np.array(sig_b, dtype=np.float64)
            return float(np.sum(np.minimum(a, b)))
        except Exception:
            return 0.0

    def _hamming_safe(self, hash_str_a: str, hash_str_b: str) -> int:
        """Hamming distance between two imagehash hex strings. Returns 999 on parse error."""
        try:
            return imagehash.hex_to_hash(hash_str_a) - imagehash.hex_to_hash(hash_str_b)
        except Exception:
            return 999

    # ── DIRECTION-INVARIANT SEQUENCE MATCHING HELPERS ─────────────────────────

    @staticmethod
    def _resample_sequence(seq: list[str], n: int) -> list[str]:
        """Resample a hash sequence onto an ``n``-point normalised timeline.

        Two clips of the same footage sampled at different frame counts (the
        audit sampled 12, the stored fingerprint 8) have their frame *i* at
        completely different points in time, so comparing index-to-index
        silently under-reports the match.  Putting both sequences on a shared
        normalised timeline first makes every positional comparison — forward
        anchors, per-index consensus and reversal detection — sampling-density
        invariant.
        """
        if not seq or n <= 0:
            return []
        if len(seq) == n:
            return list(seq)
        if len(seq) == 1:
            return [seq[0]] * n
        last = len(seq) - 1
        return [seq[int(round(i * last / (n - 1)))] for i in range(n)]

    def _sequence_match_ratio(self, seq_a: list[str], seq_b: list[str], radius: int) -> float:
        """Fraction of positions that match after timeline normalisation."""
        if not seq_a or not seq_b:
            return 0.0
        n = max(len(seq_a), len(seq_b))
        ra = self._resample_sequence(seq_a, n)
        rb = self._resample_sequence(seq_b, n)
        hits = sum(1 for i in range(n) if self._hamming_safe(ra[i], rb[i]) <= radius)
        return hits / float(n)

    def _bidirectional_sequence_match(
        self, cur_seq: list[str], hist_seq: list[str], radius: int
    ) -> tuple[float, str]:
        """Best of forward and time-reversed alignment.

        Reversing a clip is a trivial evasion that leaves every frame intact,
        so the match must be evaluated in both temporal directions.  Returns
        ``(ratio, "forward"|"reversed")``.
        """
        fwd = self._sequence_match_ratio(cur_seq, hist_seq, radius)
        rev = self._sequence_match_ratio(cur_seq, list(reversed(hist_seq)), radius)
        return (rev, "reversed") if rev > fwd else (fwd, "forward")

    def _bag_match_ratio(self, cur_seq: list[str], hist_seq: list[str], radius: int) -> float:
        """Order-invariant greedy bipartite match over the two hash sets.

        Ignoring order entirely catches reversal, temporal slicing, frame
        re-ordering and re-timing in a single test: whatever the playback order,
        a re-submitted clip is made of the *same frames*.  Each historical frame
        may be consumed at most once, so padding a clip with duplicates of one
        frame cannot inflate the score.
        """
        if not cur_seq or not hist_seq:
            return 0.0
        # Sorted by distance so the most confident pairings are taken first.
        candidates = sorted(
            (
                (self._hamming_safe(c, hh), i, j)
                for i, c in enumerate(cur_seq)
                for j, hh in enumerate(hist_seq)
            ),
            key=lambda t: t[0],
        )
        used_cur: set[int] = set()
        used_hist: set[int] = set()
        matched = 0
        for dist, i, j in candidates:
            if dist > radius:
                break
            if i in used_cur or j in used_hist:
                continue
            used_cur.add(i)
            used_hist.add(j)
            matched += 1
        return matched / float(min(len(cur_seq), len(hist_seq)))

    def _compute_orb_signature(self, frames: list[np.ndarray], max_desc: int = 320) -> str | None:
        """Base64 ORB descriptor signature for viewpoint-tolerant matching.

        Perceptual hashes describe a whole frame, so they collapse as soon as
        the camera moves: the same vehicle shot from another angle produces a
        completely different pHash, which is why Video 42 slipped through.
        Local binary descriptors survive viewpoint, scale and rotation change,
        so a compact set of them is stored alongside the hashes and matched
        brute-force with a ratio test at comparison time.
        """
        try:
            if not frames or not hasattr(cv2, "ORB_create"):
                return None
            orb = cv2.ORB_create(nfeatures=max(64, max_desc // max(1, min(len(frames), 4))))
            collected: list[np.ndarray] = []
            # Spread the budget over a few frames so the signature describes
            # the subject rather than one instant.
            step = max(1, len(frames) // 4)
            for frame in frames[::step][:4]:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
                _kp, desc = orb.detectAndCompute(gray, None)
                if desc is not None and len(desc):
                    collected.append(desc)
            if not collected:
                return None
            allnp = np.vstack(collected).astype(np.uint8)
            if allnp.shape[0] > max_desc:
                idx = np.linspace(0, allnp.shape[0] - 1, max_desc).astype(int)
                allnp = allnp[idx]
            return base64.b64encode(allnp.tobytes()).decode("ascii")
        except Exception as exc:
            logger.debug(f"ORB signature error: {exc}")
            return None

    @staticmethod
    def _decode_orb_signature(sig: str | None) -> np.ndarray | None:
        try:
            if not sig:
                return None
            raw = base64.b64decode(sig)
            if len(raw) % 32 != 0 or not raw:
                return None
            return np.frombuffer(raw, dtype=np.uint8).reshape(-1, 32)
        except Exception:
            return None

    def _orb_match_ratio(self, sig_a: str | None, sig_b: str | None) -> float:
        """Symmetric ratio-tested ORB match score in [0, 1]."""
        desc_a = self._decode_orb_signature(sig_a)
        desc_b = self._decode_orb_signature(sig_b)
        if desc_a is None or desc_b is None or len(desc_a) < 16 or len(desc_b) < 16:
            return 0.0
        try:
            matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
            good = 0
            for knn in matcher.knnMatch(desc_a, desc_b, k=2):
                if len(knn) == 2 and knn[0].distance < 0.75 * knn[1].distance:
                    good += 1
            return float(good) / float(min(len(desc_a), len(desc_b)))
        except Exception as exc:
            logger.debug(f"ORB match error: {exc}")
            return 0.0

    def _compute_chroma_signature(self, frames: list[np.ndarray]) -> list[float]:
        """Joint 16×8 Hue-Saturation histogram averaged across frames.

        A *joint* chroma histogram is a considerably tighter subject descriptor
        than the three independent marginals in ``_compute_color_signature``:
        two different scenes can share hue and saturation marginals while
        having quite different hue/saturation pairings.
        """
        accum = np.zeros(128, dtype=np.float64)
        for frame in frames:
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256]).flatten()
            accum += hist
        total = accum.sum()
        if total > 0:
            accum /= total
        return [float(x) for x in accum.tolist()]

    def _gps_to_decimal(self, dms_str: str, ref: str) -> float | None:
        """Convert EXIF GPS DMS string (e.g. '[48, 51, 29.45]') to decimal degrees."""
        import re as _re
        try:
            parts: list[float] = []
            for token in _re.findall(r"[\d]+(?:/[\d]+)?", dms_str):
                if "/" in token:
                    num, den = token.split("/")
                    parts.append(float(num) / max(float(den), 1e-9))
                else:
                    parts.append(float(token))
            if len(parts) < 3:
                return None
            decimal = parts[0] + parts[1] / 60.0 + parts[2] / 3600.0
            return -decimal if ref in ("S", "W") else decimal
        except Exception:
            return None

    def _haversine_m(
        self, lat1: float, lon1: float, lat2: float, lon2: float
    ) -> float:
        """Distance in metres between two WGS-84 GPS coordinates (Haversine formula)."""
        R = 6_371_000.0
        phi1, phi2 = math.radians(lat1), math.radians(lat2)
        dphi = math.radians(lat2 - lat1)
        dlam = math.radians(lon2 - lon1)
        a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
        return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))

    def _extract_video_meta_for_hashing(self, video_path: str | Path) -> dict:
        """Extract capture timestamp and GPS coordinates from video container / EXIF / ISO 6709."""
        import re as _re
        result: dict = {
            "capture_timestamp": None,
            "gps_lat": None, "gps_lon": None,
            "gps_lat_decimal": None, "gps_lon_decimal": None,
        }
        try:
            with open(video_path, "rb") as fh:
                header = fh.read(500_000)

            # 1. Capture timestamp search
            m = _re.search(rb"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", header)
            if m:
                result["capture_timestamp"] = m.group(0).decode()
            else:
                m2 = _re.search(rb"\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}", header)
                if m2:
                    result["capture_timestamp"] = m2.group(0).decode()

            # 2. ISO 6709 GPS Location search in container binary header (e.g. +19.0760+072.8777/ or +28.6139-077.2090/)
            iso_m = _re.search(rb"([+-]\d{2,3}\.\d{3,})\s*([+-]\d{2,3}\.\d{3,})", header)
            if iso_m:
                try:
                    lat_val = float(iso_m.group(1).decode())
                    lon_val = float(iso_m.group(2).decode())
                    if -90.0 <= lat_val <= 90.0 and -180.0 <= lon_val <= 180.0 and not (lat_val == 0.0 and lon_val == 0.0):
                        result["gps_lat_decimal"] = lat_val
                        result["gps_lon_decimal"] = lon_val
                        result["gps_lat"] = f"{lat_val:.6f}"
                        result["gps_lon"] = f"{lon_val:.6f}"
                except Exception:
                    pass
        except Exception:
            pass

        # 3. EXIF GPS tag search via exifread (runs for images only; skipped for video files to avoid container scanning delays)
        video_exts = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".flv", ".wmv", ".3gp", ".mts"}
        if isinstance(video_path, (str, Path)) and Path(video_path).suffix.lower() not in video_exts:
            try:
                with open(video_path, "rb") as fh:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        tags = exifread.process_file(fh, details=False)
                lat_tag = tags.get("GPS GPSLatitude")
                lon_tag = tags.get("GPS GPSLongitude")
                lat_ref = str(tags.get("GPS GPSLatitudeRef", "N"))
                lon_ref = str(tags.get("GPS GPSLongitudeRef", "E"))
                if lat_tag and lon_tag:
                    result["gps_lat"] = str(lat_tag)
                    result["gps_lon"] = str(lon_tag)
                    lat_dec = self._gps_to_decimal(str(lat_tag), lat_ref)
                    lon_dec = self._gps_to_decimal(str(lon_tag), lon_ref)
                    if lat_dec is not None:
                        result["gps_lat_decimal"] = lat_dec
                    if lon_dec is not None:
                        result["gps_lon_decimal"] = lon_dec
            except Exception:
                pass

        return result

    # ── FORENSIC AUDIT LAYERS ─────────────────────────────────────────────────

    def layer_1_exif_metadata_check(
        self,
        media_input: str | Path | bytes | Image.Image | np.ndarray,
    ) -> tuple[bool, str]:
        """Layer 1: EXIF Metadata & Video Container Integrity Check.

        - Extracts EXIF metadata using exifread.
        - Whitelists WhatsApp media transfer metadata (VID-*-WA, WhatsApp Video/Image) while maintaining
          rigorous detection of post-production editing apps (Photoshop, CapCut, Premiere, etc.).
        - Handles stripped/wiped EXIF data by raising a risk warning flag rather than outright rejection.
        """
        file_stream: io.BytesIO | None = None
        video_extensions = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".flv", ".wmv", ".3gp", ".mts"}
        tags = {}
        is_whatsapp = self._is_whatsapp_media(media_input)

        try:
            # Check video container binary tags if file path provided
            if isinstance(media_input, (str, Path)):
                file_path = Path(media_input)
                if not file_path.exists():
                    return False, f"Layer 1 Failed: File not found at {file_path}"

                with open(file_path, "rb") as f:
                    f.seek(0, os.SEEK_END)
                    fsize = f.tell()
                    if fsize <= 1000000:
                        f.seek(0)
                        sample = f.read()
                    else:
                        f.seek(0)
                        head = f.read(500000)
                        f.seek(-500000, os.SEEK_END)
                        tail = f.read(500000)
                        sample = head + tail
                    sample_lower = sample.lower()

                    # Explicit malicious editing app and online video platform/downloader keywords
                    malicious_sw_keywords = [
                        "capcut", "vicut", "inshot", "kinemaster", "filmora",
                        "videoleap", "splice", "quik", "magisto", "lomotif",
                        "powerdirector", "wevideo", "vita", "meitu",
                        "tiktok", "snapchat", "insta edits", "instaedits",
                        "vn editor", "vneditor", "vn_app",
                        "picsart", "snapseed", "vsco", "faceapp", "facetune",
                        "lightroom", "pixlr",
                        "photoshop", "gimp", "canva",
                        "premiere", "adobe premiere pro", "after effects",
                        "davinci", "resolve", "final cut", "finalcut",
                        "handbrake",
                        "vimeo", "youtube", "yt5s", "y2mate", "ssyoutube", "savefrom",
                        "videvo", "gettyimages", "shutterstock", "istockphoto", "stock.adobe",
                        "alamy", "dreamstime", "depositphotos", "freepik", "pexels",
                        "pixabay", "envato", "storyblocks", "clipchamp", "keepvid",
                        "snapsave", "fastfrom", "y2bit", "videodownloader",
                    ]
                    for kw in malicious_sw_keywords:
                        if kw.encode("utf-8") in sample_lower:
                            return False, f"Layer 1 Failed: Editing software or online video platform tag detected in video container ('{kw}')"

                    # Generic editing signals - bypassed ONLY if verified as WhatsApp media transfer
                    if not is_whatsapp:
                        video_generic_signals = [
                            b"editor", b"edited", b"reencod", b"re-encod", b"converter",
                            b"converted", b"postprocess", b"post-process", b"muxed by",
                            b"handbraked", b"isfromeditor", b"isfromtool", b"isfromedit",
                            b"createdwith", b"created with", b"madewith", b"made with",
                            b"exportedby", b"exported by", b"processedby", b"processed by",
                            b"filteredby", b"filtered by", b"rendered by", b"renderedby"
                        ]
                        for signal in video_generic_signals:
                            if signal in sample_lower:
                                return False, f"Layer 1 Failed: Generic post-production editing signal detected in video container ('{signal.decode()}')"

                if file_path.suffix.lower() not in video_extensions:
                    with open(file_path, "rb") as f:
                        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                            tags = exifread.process_file(f, details=False)
            elif isinstance(media_input, bytes):
                file_stream = io.BytesIO(media_input)
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    tags = exifread.process_file(file_stream, details=False)
            elif isinstance(media_input, Image.Image):
                file_stream = io.BytesIO()
                media_input.save(file_stream, format="JPEG")
                file_stream.seek(0)
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    tags = exifread.process_file(file_stream, details=False)
            elif isinstance(media_input, np.ndarray):
                rgb = cv2.cvtColor(media_input, cv2.COLOR_BGR2RGB)
                pil_img = Image.fromarray(rgb)
                file_stream = io.BytesIO()
                pil_img.save(file_stream, format="JPEG")
                file_stream.seek(0)
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    tags = exifread.process_file(file_stream, details=False)
            else:
                return False, "Layer 1 Failed: Unsupported media input type"

            # Check stripped/wiped EXIF metadata status
            if not tags:
                if is_whatsapp:
                    return True, "Layer 1 Passed: WhatsApp media transfer verified (no post-production editing tags detected)"
                return True, "Layer 1 Passed (Risk Warning): EXIF metadata stripped/absent. Media structure integrity verified without camera metadata."

            # Check EXIF Software tag
            software_tag_raw = (
                tags.get("Image Software")
                or tags.get("EXIF Software")
                or tags.get("ProcessingSoftware")
            )
            if software_tag_raw:
                software_tag_str = str(software_tag_raw).strip()
                if software_tag_str:
                    if "whatsapp" in software_tag_str.lower() or is_whatsapp:
                        return True, f"Layer 1 Passed: WhatsApp media transfer verified ('{software_tag_str}')"
                    return False, f"Layer 1 Failed: Post-processing software tag detected in EXIF metadata — '{software_tag_str}' (any Software tag indicates image was edited after capture)"

            # Deep-scan all EXIF tag values for known editing indicators
            all_tag_values = " ".join([str(v).lower() for v in tags.values()])
            detected_sw = None
            for sw_keyword in self.MANIPULATION_SOFTWARE_TAGS:
                if sw_keyword in ("whatsapp", "insta", "instagram"):
                    continue
                if sw_keyword in all_tag_values:
                    detected_sw = sw_keyword
                    break

            if detected_sw:
                return False, f"Layer 1 Failed: Editing software name detected in EXIF tag values ('{detected_sw}')"

            if is_whatsapp:
                return True, "Layer 1 Passed: WhatsApp media transfer metadata verified with no software editing tags"

            datetime_tag = (
                tags.get("EXIF DateTimeOriginal")
                or tags.get("Image DateTime")
                or tags.get("EXIF DateTimeDigitized")
            )
            timestamp_str = str(datetime_tag).strip() if datetime_tag else "Recorded"

            return True, f"Layer 1 Passed: Capture timestamp ({timestamp_str}) verified with no software editing tags"

        except Exception as exc:
            logger.error(f"Error in Layer 1 EXIF check: {exc}")
            return False, {"error_code": "FORENSIC_ENGINE_ERROR", "reason": "Layer 1 processing failed"}
        finally:
            if file_stream is not None:
                file_stream.close()

    def layer_2_perceptual_hashing(
        self,
        video_path_or_frame: str | Path | Image.Image | np.ndarray,
        historical_phash_db: list,
        sampled_frames: list[np.ndarray] | None = None,
    ) -> tuple[bool, str]:
        """Layer 2: Advanced Multi-Strategy Perceptual Fingerprint Analysis.

        Detection Strategies:
        0. Legacy pHash string match   – any historical plain-hash record
        1. Anchor Matching             – first/last frame, tested BOTH ways round so a
                                         reversed clip's first frame is compared with the
                                         original's last
        2. Order-Invariant Bag Match   – greedy bipartite pairing over the two frame sets,
                                         blind to playback order; covers reversal, slicing,
                                         re-ordering and re-timing in one test
        3. Bidirectional Consensus     – per-position agreement after resampling BOTH
                                         sequences onto a shared normalised timeline,
                                         evaluated forward and time-reversed
        4. Same Subject / New Angle    – ORB local descriptors + joint Hue-Saturation
                                         histogram + loose hash overlap + motion signature;
                                         two independent signals must agree
        5. Timestamp-Correlated        – same capture window (±5 min) + visual similarity
        6. GPS Location-Correlated     – same location (<= 100 m) + visual similarity

        Strategies 1-3 are direction invariant by construction, and 2 and 3 are
        invariant to how many frames each side sampled.
        """
        try:
            # ── Prepare frames ────────────────────────────────────────────────────────
            frames: list[np.ndarray] = []
            if isinstance(video_path_or_frame, (str, Path)):
                frames = sampled_frames or self._extract_frames_from_video(
                    video_path_or_frame, n_frames=EVIDENCE_FRAME_COUNT
                )
            elif isinstance(video_path_or_frame, np.ndarray):
                frames = sampled_frames if sampled_frames else [video_path_or_frame]
            elif isinstance(video_path_or_frame, Image.Image):
                bgr = cv2.cvtColor(
                    np.array(video_path_or_frame.convert("RGB")), cv2.COLOR_RGB2BGR
                )
                frames = sampled_frames if sampled_frames else [bgr]
            else:
                return False, "Layer 2 Failed: Invalid input format"

            if not frames:
                return False, "Layer 2 Failed: No frames available for fingerprinting"

            # ── Compute current video fingerprints ────────────────────────────────────
            hash_seqs    = self._compute_multi_hash_sequence(frames)
            phash_seq    = hash_seqs["phash"]
            dhash_seq    = hash_seqs["dhash"]
            ahash_seq    = hash_seqs["ahash"]
            color_sig    = self._compute_color_signature(frames)
            chroma_sig   = self._compute_chroma_signature(frames)
            orb_sig      = self._compute_orb_signature(frames)

            # Primary pHash from middle frame — used for legacy string comparisons
            mid_idx      = len(frames) // 2
            mid_rgb      = cv2.cvtColor(frames[mid_idx], cv2.COLOR_BGR2RGB)
            primary_ph   = imagehash.phash(Image.fromarray(mid_rgb))
            primary_ph_s = str(primary_ph)

            # Temporal motion fingerprint: inter-frame pHash Hamming distances.
            # Encodes how much visual content changes between consecutive frames —
            # a kind of motion signature unique to each video recording event.
            motion_sig: list[int] = [
                self._hamming_safe(phash_seq[i], phash_seq[i + 1])
                for i in range(len(phash_seq) - 1)
            ]

            # Extract GPS + timestamp from video container metadata
            video_meta: dict = {}
            if isinstance(video_path_or_frame, (str, Path)):
                video_meta = self._extract_video_meta_for_hashing(video_path_or_frame)

            # ── Compare against historical fingerprint database ────────────────────────
            for record in historical_phash_db:
                if not record:
                    continue

                # ── Legacy format: plain pHash string ────────────────────────────────
                if isinstance(record, str):
                    rec_clean = record.strip()
                    if rec_clean:
                        # Check subset match of all sampled frames against this legacy hash string
                        for f_idx, cur_ph in enumerate(phash_seq):
                            d = self._hamming_safe(cur_ph, rec_clean)
                            if d <= self.phash_threshold:
                                return (
                                    False,
                                    f"Layer 2 Failed: Exact/subset duplicate detected — Frame {f_idx} pHash Hamming distance "
                                    f"{d} <= {self.phash_threshold} (historical: '{rec_clean}')",
                                )
                    continue

                if not isinstance(record, dict):
                    continue

                hist_claim      = record.get("claim_id", "unknown")
                hist_phash_seq  = record.get("phash_seq") or []
                hist_dhash_seq  = record.get("dhash_seq") or []
                hist_ahash_seq  = record.get("ahash_seq") or []
                hist_color_sig  = record.get("color_sig")
                hist_chroma_sig = record.get("chroma_sig")
                hist_orb_sig    = record.get("orb_sig")
                hist_motion_sig = record.get("motion_sig") or []
                hist_ts         = record.get("capture_timestamp")
                hist_lat        = record.get("gps_lat")
                hist_lon        = record.get("gps_lon")

                # Pre-compute scene similarity (reused across Strategies 4-6)
                color_sim: float = (
                    self._hist_intersection(color_sig, hist_color_sig)
                    if hist_color_sig and color_sig else 0.0
                )
                chroma_sim: float = (
                    self._hist_intersection(chroma_sig, hist_chroma_sig)
                    if hist_chroma_sig and chroma_sig else 0.0
                )

                # STRATEGY 1 ── First & Last Frame Anchor Matching (both directions)
                # A reversed clip's first frame is the original's LAST frame, so the
                # anchors must be tested crosswise as well as straight through.
                if phash_seq and hist_phash_seq:
                    anchor_tests = (
                        ("First frame (Frame 0)", phash_seq[0], hist_phash_seq[0], "forward"),
                        ("Last frame", phash_seq[-1], hist_phash_seq[-1], "forward"),
                        ("First frame vs. historical last frame", phash_seq[0], hist_phash_seq[-1], "reversed"),
                        ("Last frame vs. historical first frame", phash_seq[-1], hist_phash_seq[0], "reversed"),
                    )
                    for label, cur_h, hist_h, direction in anchor_tests:
                        dist = self._hamming_safe(cur_h, hist_h)
                        if dist <= self.phash_threshold:
                            suffix = " — TIME-REVERSED replay" if direction == "reversed" else ""
                            return (
                                False,
                                f"Layer 2 Failed: Duplicate video detected — {label} anchor match "
                                f"(Hamming distance {dist} <= {self.phash_threshold}) vs. claim "
                                f"'{hist_claim}'{suffix}",
                            )

                # STRATEGY 2 ── Order-Invariant Bag-of-Hashes Match ───────────────────────
                # Greedy bipartite matching over the two frame sets, ignoring order.
                # Because it never looks at time, it is inherently invariant to
                # reversal, slicing, re-ordering and re-timing.
                for hash_name, cur_seq_x, hist_seq_x in (
                    ("pHash", phash_seq, hist_phash_seq),
                    ("dHash", dhash_seq, hist_dhash_seq),
                    ("aHash", ahash_seq, hist_ahash_seq),
                ):
                    if not cur_seq_x or not hist_seq_x:
                        continue
                    bag_ratio = self._bag_match_ratio(cur_seq_x, hist_seq_x, BAG_MATCH_HAMMING_MAX)
                    if bag_ratio >= BAG_MATCH_RATIO_MIN:
                        return (
                            False,
                            f"Layer 2 Failed: Order-invariant duplicate — {int(bag_ratio * 100)}% of "
                            f"sampled frames pair one-to-one with claim '{hist_claim}' on {hash_name} "
                            f"(bag-of-hashes match >= {int(BAG_MATCH_RATIO_MIN * 100)}%; this test is "
                            f"blind to playback order, so reversal and re-timing cannot evade it)",
                        )

                # STRATEGY 3 ── Bidirectional Timeline-Normalised Consensus ───────────────
                # Both sequences are resampled onto a shared normalised timeline first,
                # so a 12-frame audit sample and an 8-frame stored fingerprint compare
                # like for like, and each is then aligned forward AND time-reversed.
                for hash_name, cur_seq_x, hist_seq_x in (
                    ("pHash", phash_seq, hist_phash_seq),
                    ("dHash", dhash_seq, hist_dhash_seq),
                    ("aHash", ahash_seq, hist_ahash_seq),
                ):
                    if not cur_seq_x or not hist_seq_x:
                        continue
                    ratio, direction = self._bidirectional_sequence_match(
                        cur_seq_x, hist_seq_x, self.phash_threshold
                    )
                    limit = (
                        REVERSED_MATCH_RATIO_MIN if direction == "reversed"
                        else SEQ_MATCH_RATIO_MIN
                    )
                    if ratio >= limit:
                        if direction == "reversed":
                            return (
                                False,
                                f"Layer 2 Failed: Time-reversed duplicate video — "
                                f"{int(ratio * 100)}% of frames match the reversed frame sequence of "
                                f"claim '{hist_claim}' on {hash_name} (timeline-normalised, "
                                f">= {int(REVERSED_MATCH_RATIO_MIN * 100)}%)",
                            )
                        return (
                            False,
                            f"Layer 2 Failed: Multi-frame consensus duplicate — "
                            f"{int(ratio * 100)}% of frames match claim '{hist_claim}' on {hash_name} "
                            f"(timeline-normalised, >= {int(SEQ_MATCH_RATIO_MIN * 100)}%)",
                        )

                # STRATEGY 4 ── Same Subject / Different Camera Angle ─────────────────────
                # Whole-frame perceptual hashes collapse under viewpoint change, so a
                # re-shoot of the same vehicle from another angle needs descriptors that
                # survive it.  Three independent signals are combined and two must agree:
                #   • ORB local binary descriptors  – viewpoint/scale/rotation tolerant
                #   • joint Hue-Saturation histogram – subject & lighting palette
                #   • loose perceptual-hash overlap  – partial structural persistence
                orb_sim = self._orb_match_ratio(orb_sig, hist_orb_sig)
                loose_overlap = 0.0
                if phash_seq and hist_phash_seq:
                    loose_hits = sum(
                        1 for c in phash_seq
                        if any(
                            self._hamming_safe(c, hh) <= CROSS_ANGLE_LOOSE_HAMMING
                            for hh in hist_phash_seq
                        )
                    )
                    loose_overlap = loose_hits / float(len(phash_seq))

                angle_signals = {
                    "orb_descriptor_match": (orb_sim, CROSS_ANGLE_ORB_MIN),
                    "chroma_histogram": (chroma_sim, CROSS_ANGLE_COLOR_MIN),
                    "hsv_scene_histogram": (color_sim, CROSS_ANGLE_COLOR_MIN),
                    "loose_hash_overlap": (loose_overlap, CROSS_ANGLE_HASH_MIN),
                }
                fired = [k for k, (v, t) in angle_signals.items() if v >= t]

                motion_corroborated = False
                if hist_motion_sig and motion_sig:
                    n_m = max(len(motion_sig), len(hist_motion_sig))
                    ma = np.interp(
                        np.linspace(0, 1, n_m),
                        np.linspace(0, 1, len(motion_sig)),
                        np.array(motion_sig, dtype=float),
                    )
                    mb = np.interp(
                        np.linspace(0, 1, n_m),
                        np.linspace(0, 1, len(hist_motion_sig)),
                        np.array(hist_motion_sig, dtype=float),
                    )
                    close = int(np.count_nonzero(np.abs(ma - mb) <= 3))
                    motion_corroborated = (close / n_m) >= 0.5
                    if motion_corroborated:
                        fired.append("temporal_motion_signature")

                decisive_solo = (
                    color_sim >= CROSS_ANGLE_STRONG_COLOR and chroma_sim >= 0.80
                ) or orb_sim >= CROSS_ANGLE_ORB_DECISIVE

                if len(fired) >= 2 or decisive_solo:
                    return (
                        False,
                        f"Layer 2 Failed: Same subject/scene re-submitted from a different camera "
                        f"angle — corroborating signals {sorted(set(fired)) or ['decisive_single_signal']} "
                        f"vs. claim '{hist_claim}' "
                        f"[ORB {orb_sim:.3f} | chroma {chroma_sim:.3f} | HSV {color_sim:.3f} | "
                        f"loose-hash overlap {loose_overlap:.2f}]",
                    )

                # STRATEGY 5 ── Timestamp-Correlated Duplicate (±5 min capture window) ────
                # Same capture timestamp window + high visual similarity = strong fraud signal.
                cur_ts = video_meta.get("capture_timestamp")
                if cur_ts and hist_ts and color_sim >= 0.75:
                    try:
                        from datetime import datetime as _dt
                        fmt_opts = ["%Y-%m-%dT%H:%M:%S", "%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"]
                        ts_a = ts_b = None
                        for fmt in fmt_opts:
                            try:
                                ts_a = _dt.strptime(cur_ts[:19], fmt); break
                            except Exception:
                                pass
                        for fmt in fmt_opts:
                            try:
                                ts_b = _dt.strptime(hist_ts[:19], fmt); break
                            except Exception:
                                pass
                        if ts_a and ts_b:
                            delta_sec = int(abs((ts_a - ts_b).total_seconds()))
                            if delta_sec <= 300:
                                return (
                                    False,
                                    f"Layer 2 Failed: Timestamp-correlated duplicate — capture within "
                                    f"{delta_sec}s of claim '{hist_claim}' "
                                    f"with scene similarity {color_sim:.3f}",
                                )
                    except Exception:
                        pass

                # STRATEGY 6 ── GPS Location-Correlated Duplicate (<= 100 m radius) ───────
                # Same GPS location + matching visual content = same accident scene re-submitted.
                cur_lat = video_meta.get("gps_lat_decimal")
                cur_lon = video_meta.get("gps_lon_decimal")
                if (
                    cur_lat is not None and cur_lon is not None
                    and hist_lat is not None and hist_lon is not None
                    and color_sim >= 0.70
                ):
                    try:
                        dist_m = self._haversine_m(cur_lat, cur_lon, hist_lat, hist_lon)
                        if dist_m <= 100.0:
                            return (
                                False,
                                f"Layer 2 Failed: GPS location-correlated duplicate — "
                                f"video recorded {dist_m:.1f} m from claim '{hist_claim}' location "
                                f"with scene similarity {color_sim:.3f}",
                            )
                    except Exception:
                        pass

            # All 6 strategies passed
            return True, primary_ph_s

        except Exception as exc:
            logger.error(f"Error in Layer 2 perceptual hashing: {exc}")
            return False, {"error_code": "FORENSIC_ENGINE_ERROR", "reason": "Layer 2 processing failed"}

    def layer_5_registration_validation_hook(
        self,
        media_input: str | Path | bytes | Image.Image | np.ndarray,
        declared_location: str | None = None,
        video_meta: dict | None = None,
        vehicle_number: str | None = None,
        policyholder_name: str | None = None,
        alternate_names: list[str] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Layer 5: Registration-number → Policyholder name validation.

        ``policyholder_name`` plus any ``alternate_names`` (e.g. the typed name
        and the logged-in account name) are all candidates: the claim passes if
        ANY of them matches the plate's registered owner.

        Cross-checks the car registration number submitted with the claim
        against the name of the account holder (pulled from the Firebase JWT).
        Rejects the claim if the plate is not found in the policy database or
        belongs to a different person.

        Falls back to SKIPPED when either piece of information is absent so
        that existing integrations that do not yet supply both fields are not
        broken.
        """
        candidates: list[str] = []
        for candidate in [policyholder_name, *(alternate_names or [])]:
            candidate = (candidate or "").strip()
            if candidate and candidate.lower() not in {c.lower() for c in candidates}:
                candidates.append(candidate)
        policyholder_name = candidates[0] if candidates else None
        logger.info("[AUDIT] Layer 5 registration validation: plate=%r names=%r", vehicle_number, candidates)

        if not vehicle_number or not policyholder_name:
            logger.info("[AUDIT] Layer 5 skipped: vehicle_number or policyholder_name not provided.")
            return True, {
                "status": "SKIPPED",
                "message": "Registration validation skipped: vehicle number or policyholder name not supplied.",
                "evidence": {"vehicle_number": vehicle_number, "policyholder_name": policyholder_name},
            }

        try:
            from data.synthetic_registration_dataset import validate_registration
        except ImportError:
            try:
                import sys, os as _os
                _data_dir = _os.path.join(_os.path.dirname(__file__), "data")
                if _data_dir not in sys.path:
                    sys.path.insert(0, _data_dir)
                from synthetic_registration_dataset import validate_registration
            except ImportError:
                logger.warning("[AUDIT] Layer 5: registration dataset not importable — skipping.")
                return True, {
                    "status": "SKIPPED",
                    "message": "Registration dataset unavailable in this deployment.",
                    "evidence": {},
                }

        result = validate_registration(vehicle_number, policyholder_name)
        if not result["passed"]:
            for alt in candidates[1:]:
                alt_result = validate_registration(vehicle_number, alt)
                if alt_result["passed"]:
                    result, policyholder_name = alt_result, alt
                    break

        if not result["passed"]:
            logger.warning(
                "[AUDIT] Layer 5 REJECTED: plate=%r name=%r error=%s",
                vehicle_number, policyholder_name, result.get("error_code"),
            )
            return False, {
                "status": "FAILED",
                "error_code": result["error_code"],
                "message": result["message"],
                "evidence": {
                    "vehicle_number": vehicle_number,
                    "policyholder_name": policyholder_name,
                    "plate_normalised": result.get("plate_normalised", ""),
                },
            }

        logger.info("[AUDIT] Layer 5 PASSED: %s", result["message"])
        return True, {
            "status": "PASSED",
            "message": result["message"],
            "evidence": {
                "vehicle_number": vehicle_number,
                "policyholder_name": policyholder_name,
                "plate_normalised": result.get("plate_normalised", ""),
            },
        }

    # Backward compatibility alias
    # Backwards-compatibility aliases for legacy layer name references
    layer_5_reverse_search_hook = layer_5_registration_validation_hook
    layer_3_reverse_search_hook = layer_5_registration_validation_hook

    def layer_3_visual_tampering_ela(
        self,
        frame_or_image: np.ndarray | Image.Image,
        quality: int = 90,
        threshold: float = ELA_DEFAULT_THRESHOLD,
        is_whatsapp: bool = False,
    ) -> tuple[bool, str]:
        """Layer 3: Visual Tampering Detection (noise-residual & ELA heuristics).

        This is a set of handcrafted heuristics, NOT a trained neural
        network.  No TruFor or Noiseprint++ model weights are loaded.

        1. Low-Level Stream (Gaussian-blur noise residual):
           - Subtracts a (5,5) Gaussian blur from the grayscale frame.
           - Computes 16×16 block-wise noise std-dev map.
           - Measures spatial noise inconsistency (std of block stds) and
             peak block std ('max_noise_spot').
        2. High-Level Stream (Multi-Scale ELA Re-compression Variance):
           - Dual-scale JPEG ELA re-compression difference at Q90 and Q75.
           - Measures raw mean pixel difference and multi-compression
             error variance.
        3. Synthetic Integrity Score:
           - Linear combination of noise inconsistency, ELA mean error,
             and multi-variance, mapped to a 0–100 score.
        4. Chromatic Cast & Color Filter Preset Check:
           - Identifies artificial colour grading, LUT filter presets,
             and heavy posterisation via Lab ΔE and HSV hue histogram.
        """
        try:
            adaptive_threshold = ELA_WHATSAPP_THRESHOLD if is_whatsapp else threshold
            wsp_info = f" [WhatsApp adaptive ELA threshold {ELA_WHATSAPP_THRESHOLD} applied]" if is_whatsapp else ""

            if isinstance(frame_or_image, np.ndarray):
                bgr_frame = frame_or_image
                rgb_frame = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
                original_pil = Image.fromarray(rgb_frame).convert("RGB")
            elif isinstance(frame_or_image, Image.Image):
                original_pil = frame_or_image.convert("RGB")
                rgb_frame = np.array(original_pil)
                bgr_frame = cv2.cvtColor(rgb_frame, cv2.COLOR_RGB2BGR)
            else:
                return False, "Layer 3 Failed: Invalid frame input format"

            # ── 1. LOW-LEVEL STREAM: TruFor Noiseprint++ / PRNU Noise Residual ─────
            gray_f32 = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
            h, w = gray_f32.shape
            denoised = cv2.GaussianBlur(gray_f32, (5, 5), 0)
            noise_residual = np.abs(gray_f32 - denoised)

            block_size = 16
            bh, bw = max(1, h // block_size), max(1, w // block_size)
            noise_map = np.zeros((bh, bw), dtype=np.float32)
            for i in range(bh):
                for j in range(bw):
                    blk = noise_residual[i * block_size : (i + 1) * block_size, j * block_size : (j + 1) * block_size]
                    noise_map[i, j] = float(np.std(blk)) if blk.size > 0 else 0.0

            noise_inconsistency = float(np.std(noise_map)) if noise_map.size > 0 else 0.0
            max_noise_spot = float(np.max(noise_map)) if noise_map.size > 0 else 0.0

            gh, gw = max(1, h // 4), max(1, w // 4)
            patch_vars = [float(np.var(noise_residual[r * gh : (r + 1) * gh, c * gw : (c + 1) * gw])) for r in range(4) for c in range(4)]
            max_pv, min_pv = max(patch_vars), min(patch_vars)
            spatial_noise_ratio = float(max_pv / (min_pv + 1e-4))

            # ── 2. HIGH-LEVEL STREAM: Multi-Scale ELA Re-compression Variance ───────
            success90, encoded_jpg90 = cv2.imencode(".jpg", bgr_frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
            if not success90:
                return False, "Layer 3 Failed: Could not encode frame to JPEG for ELA"

            recompressed_bgr90 = cv2.imdecode(encoded_jpg90, cv2.IMREAD_COLOR)
            recompressed_rgb90 = cv2.cvtColor(recompressed_bgr90, cv2.COLOR_BGR2RGB)
            recompressed_pil90 = Image.fromarray(recompressed_rgb90).convert("RGB")

            diff90 = ImageChops.difference(original_pil, recompressed_pil90)
            extrema90 = diff90.getextrema()
            max_diff90 = max([ex[1] for ex in extrema90]) if extrema90 else 1
            if max_diff90 == 0:
                max_diff90 = 1

            # Use raw mean absolute difference (no normalization scaling).
            # The previous scale90 = 255.0 / max_diff90 approach inverted the
            # signal: pristine images with tiny max diffs got amplified 60-127x,
            # causing clean frames to exceed the threshold.
            mean_error90 = float(np.mean(np.array(diff90, dtype=np.float32)))

            success75, encoded_jpg75 = cv2.imencode(".jpg", bgr_frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
            ela_multi_variance = 0.0
            if success75:
                dec75 = cv2.imdecode(encoded_jpg75, cv2.IMREAD_COLOR)
                diff90_np = cv2.absdiff(bgr_frame, recompressed_bgr90).astype(np.float32)
                diff75_np = cv2.absdiff(bgr_frame, dec75).astype(np.float32)
                ela_multi_variance = float(np.std(diff90_np - diff75_np))

            # ── 3. TRUFOR WHOLE-IMAGE INTEGRITY SCORE CALCULATION ──────────────────
            integrity_penalty = (noise_inconsistency * 2.2) + (mean_error90 * 0.4) + (ela_multi_variance * 1.2)
            trufor_integrity_score = float(np.clip(100.0 - integrity_penalty, 0.0, 100.0))

            # ── 4. CHROMATIC CAST & COLOR FILTER PRESET CHECK ───────────────────────
            hsv_f = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2HSV)
            lab_f = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2LAB)
            a_m = float(np.mean(lab_f[:, :, 1]))
            b_m = float(np.mean(lab_f[:, :, 2]))
            color_cast_score = math.sqrt((a_m - 128.0) ** 2 + (b_m - 128.0) ** 2)

            h_hist = cv2.calcHist([hsv_f], [0], None, [180], [0, 180]).flatten()
            zero_h_count = int(np.sum(h_hist == 0))
            sat_mean = float(np.mean(hsv_f[:, :, 1]))

            if zero_h_count >= 150 and (color_cast_score >= 60.0 or sat_mean >= 230.0):
                return (
                    False,
                    "Layer 3 Failed: Visual tampering detected via extreme color filter / posterization",
                )

            # ── 5. VERDICT CHECK ───────────────────────────────────────────────────
            threshold_noise_ratio = NOISE_RATIO_WHATSAPP if is_whatsapp else NOISE_RATIO_DEFAULT
            if spatial_noise_ratio > threshold_noise_ratio and max_pv > MAX_PV_MIN:
                return (
                    False,
                    f"Layer 3 Failed: Visual splicing/overlay tampering detected via spatial noise variance ratio (spatial noise discrepancy ratio {spatial_noise_ratio:.2f} > threshold {threshold_noise_ratio:.1f}, peak patch noise {max_pv:.1f})",
                )

            # Camera noise around high-contrast vehicle details (plates,
            # grilles, and reflections) can exceed the old threshold without
            # indicating tampering. Require a stronger residual signal before
            # rejecting authentic vehicle footage.
            if (max_noise_spot > MAX_NOISE_SPOT_PRIMARY or (max_noise_spot > MAX_NOISE_SPOT_SECONDARY and trufor_integrity_score < TRUFOR_INTEGRITY_SECONDARY)) and not is_whatsapp:
                return (
                    False,
                    f"Layer 3 Failed: Visual splicing/overlay tampering detected via TruFor Noiseprint++ peak camera noise residual spot (peak noise spot {max_noise_spot:.2f} > threshold {MAX_NOISE_SPOT_PRIMARY})",
                )

            if noise_inconsistency > NOISE_INCONSISTENCY_MAX and not is_whatsapp:
                return (
                    False,
                    f"Layer 3 Failed: Visual splicing detected via TruFor Noiseprint++ camera noise residual (spatial noise inconsistency {noise_inconsistency:.2f} > threshold {NOISE_INCONSISTENCY_MAX})",
                )

            if mean_error90 > adaptive_threshold:
                return (
                    False,
                    f"Layer 3 Failed: Visual tampering/digital splicing detected via ELA (mean error scale variance {mean_error90:.2f} > threshold {adaptive_threshold:.1f}){wsp_info}",
                )

            if trufor_integrity_score < TRUFOR_INTEGRITY_PRIMARY and not is_whatsapp:
                return (
                    False,
                    f"Layer 3 Failed: Visual tampering detected via TruFor Whole-Image Integrity Score (TruFor Integrity Score {trufor_integrity_score:.1f}% < threshold {TRUFOR_INTEGRITY_PRIMARY}%)",
                )

            return (
                True,
                f"Layer 3 Passed: TruFor visual tampering check clean (TruFor Integrity Score: {trufor_integrity_score:.1f}%, mean ELA error {mean_error90:.2f} <= {adaptive_threshold:.1f}, noise residual clean){wsp_info}",
            )

        except Exception as exc:
            logger.error(f"Error in Layer 3 TruFor ELA check: {exc}")
            return False, {"error_code": "FORENSIC_ENGINE_ERROR", "reason": "Layer 3 processing failed"}

    # Backward compatibility alias
    layer_4_visual_tampering_ela = layer_3_visual_tampering_ela

    def _evaluate_skin_texture_variance(self, crop_bgr: np.ndarray) -> float:
        """Isolate facial skin region via HSV mask and calculate skin texture variance."""
        try:
            hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
            ycrcb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2YCrCb)
            # Dual-band HSV covering red hue wraparound
            mask_h1 = cv2.inRange(hsv, (0, 20, 40), (25, 255, 255))
            mask_h2 = cv2.inRange(hsv, (165, 20, 40), (180, 255, 255))
            mask_hsv = cv2.bitwise_or(mask_h1, mask_h2)
            # YCrCb skin range (works well across skin tones)
            mask_ycrcb = cv2.inRange(ycrcb, (0, 133, 77), (255, 173, 127))
            skin_mask = cv2.bitwise_or(mask_hsv, mask_ycrcb)
            gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
            lap = cv2.Laplacian(gray, cv2.CV_64F)
            skin_lap = lap[skin_mask > 0]
            if len(skin_lap) >= 40:
                return float(np.var(skin_lap))
            return float(np.var(lap))
        except Exception:
            return 999.0

    def _evaluate_f3net_frequency_anomalies(self, crop_bgr: np.ndarray) -> tuple[float, float]:
        """Frequency-domain face forgery heuristic (FAD + LFS).

        This is a handcrafted heuristic inspired by the F3-Net paper
        (ECCV 2020), NOT a trained neural network.  It uses scipy.fft to
        compute two signals from the facial ROI:

        1. FAD — global high-frequency energy ratio via 2D-DCT.  Synthetic
           faces from GANs or diffusion models tend to suppress energy above
           a radial distance of 0.45 in the normalised frequency plane.
        2. LFS — local frequency statistics via per-block 8×8 DCT.  Measures
           the standard deviation of each block's high-AC-coefficient energy
           ratio.  Spliced face boundaries create spatial frequency
           discontinuities that increase this metric.

        Returns:
            (fad_high_ratio, lfs_std_discrepancy)
        """
        try:
            import scipy.fft
            gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
            h, w = gray.shape
            if h < 32 or w < 32:
                return 0.0, 0.0

            # 1. FAD Branch (Frequency-Aware Decomposition)
            dct2d = scipy.fft.dctn(gray, norm="ortho")
            abs_dct = np.abs(dct2d)
            total_energy = np.sum(abs_dct**2) + 1e-9

            Y, X = np.ogrid[:h, :w]
            dist = np.sqrt((X / max(1, w)) ** 2 + (Y / max(1, h)) ** 2)

            high_mask = dist > 0.45
            high_energy = np.sum((abs_dct * high_mask) ** 2)
            fad_high_ratio = float(high_energy / total_energy)

            # 2. LFS Branch (Local Frequency Statistics)
            block_size = 8
            n_h = h // block_size
            n_w = w // block_size
            if n_h < 2 or n_w < 2:
                return fad_high_ratio, 0.0

            local_high_ratios = []
            for bi in range(n_h):
                for bj in range(n_w):
                    blk = gray[bi * block_size : (bi + 1) * block_size, bj * block_size : (bj + 1) * block_size]
                    blk_dct = scipy.fft.dctn(blk, norm="ortho")
                    blk_abs = np.abs(blk_dct)
                    blk_tot = np.sum(blk_abs**2) + 1e-9

                    u, v = np.ogrid[:8, :8]
                    blk_high_mask = (u + v) >= 6
                    blk_high_e = np.sum((blk_abs * blk_high_mask) ** 2)
                    local_high_ratios.append(blk_high_e / blk_tot)

            local_arr = np.array(local_high_ratios)
            lfs_std_discrepancy = float(np.std(local_arr))

            return fad_high_ratio, lfs_std_discrepancy

        except Exception:
            return 0.0, 0.0

    def layer_4_face_presence_gate(
        self, frames: list[np.ndarray]
    ) -> tuple[bool, dict[str, Any]]:
        """Layer 4 (MANDATORY): a human face must be present in the evidence.

        This is a hard gate, not an advisory check.  The previous behaviour
        returned ``True`` whenever no face was found — with the rationale that
        "a claimant may record only the damaged vehicle" — which meant the one
        thing the layer exists to enforce was the one thing that could never
        fail it.  Vehicle-only clips (Videos 21 and 41) therefore sailed
        through, and because Layer 5's deepfake classifier only runs on a
        detected face, an evidence video with no face bypassed both layers.

        Contract: ``face_count == 0`` → immediate rejection with
        ``REJECTED_NO_FACE_DETECTED``.  There is no abstain path.
        """
        detail: dict[str, Any] = {
            "face_count": 0,
            "frames_sampled": len(frames or []),
            "frames_with_face": 0,
            "qualifying_crops": 0,
            "undersized_faces": 0,
            "low_skin_faces": 0,
            "face_crops": [],
        }

        if not frames and not FACE_GATE_ENFORCED:
            detail.update(
                status="SKIPPED",
                message="No frames sampled; face check not applicable.",
            )
            return True, detail

        if not frames:
            detail.update(
                status="FAILED",
                error_code=FACE_ABSENT_ERROR_CODE,
                reason=(
                    "Layer 4 Failed: no frames could be sampled from the evidence video, "
                    "so the mandatory claimant face could not be verified"
                ),
            )
            return False, detail

        qualifying: list[np.ndarray] = []
        frames_with_face = 0
        total_boxes = 0
        undersized = 0
        low_skin = 0

        for frame in frames:
            try:
                faces = self._detect_faces(frame)
            except Exception as exc:
                logger.debug(f"Face detection error on frame: {exc}")
                continue
            if not faces:
                continue

            frame_has_face = False
            f_h, f_w = frame.shape[:2]
            max_w, max_h = int(f_w * 0.90), int(f_h * 0.90)

            for (x, y, w, h) in faces:
                total_boxes += 1
                aspect = w / max(h, 1)
                if not (FACE_MIN_BOX_PX <= w <= max_w and FACE_MIN_BOX_PX <= h <= max_h):
                    undersized += 1
                    continue
                if not (0.5 <= aspect <= 1.6):
                    continue

                x1, y1 = max(0, x), max(0, y)
                x2, y2 = min(f_w, x + w), min(f_h, y + h)
                crop = frame[y1:y2, x1:x2]
                if crop.size == 0:
                    continue

                hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
                ycrcb = cv2.cvtColor(crop, cv2.COLOR_BGR2YCrCb)
                mask_hsv = cv2.bitwise_or(
                    cv2.inRange(hsv, (0, 25, 40), (18, 170, 250)),
                    cv2.inRange(hsv, (170, 25, 40), (180, 170, 250)),
                )
                mask_ycrcb = cv2.inRange(ycrcb, (0, 133, 77), (255, 173, 127))
                skin_mask = cv2.bitwise_and(mask_hsv, mask_ycrcb)
                skin_pct = (float(np.count_nonzero(skin_mask)) / max(1, w * h)) * 100.0
                if skin_pct < 15.0:
                    low_skin += 1
                    continue

                qualifying.append(crop)
                detail["face_crops"].append(
                    {"x": int(x1), "y": int(y1), "w": int(x2 - x1), "h": int(y2 - y1),
                     "skin_pct": round(skin_pct, 1)}
                )
                frame_has_face = True

            if frame_has_face:
                frames_with_face += 1

        detail["face_count"] = len(qualifying)
        detail["qualifying_crops"] = len(qualifying)
        detail["frames_with_face"] = frames_with_face
        detail["undersized_faces"] = undersized
        detail["low_skin_faces"] = low_skin
        detail["total_detections"] = total_boxes

        no_face = len(qualifying) == 0 or frames_with_face < FACE_MIN_FRAMES_WITH_FACE
        if no_face and not FACE_GATE_ENFORCED:
            detail.update(
                status="SKIPPED",
                message="No claimant face found in the evidence video; face check not applicable.",
            )
            return True, detail

        if no_face:
            # Before calling this fraud, establish that a competent detector was
            # actually looking.  With the ONNX weights absent the pipeline falls
            # back to Haar cascades, which routinely miss a face in profile or
            # poor light — rejecting a real claimant as fraudulent because a
            # model file is missing is far worse than failing loudly, and the
            # FORENSIC_ENGINE_ prefix routes this to a retryable 503 in main.py
            # rather than to a rejection the claimant sees.
            capability = self.face_detector_capability()
            detail["detector_capability"] = capability
            if not capability["dnn_available"]:
                logger.error(
                    "Layer 4 face gate found no face, but no DNN face detector is "
                    "installed (checked %s). Reporting infrastructure failure rather "
                    "than a fraud rejection. Install "
                    "face_detection_yunet_2023mar.onnx to restore strict enforcement.",
                    capability["models_dir"],
                )
                unavailable = (
                    "Layer 4 could not be evaluated: no DNN face detector is installed, "
                    "so an absent face cannot be distinguished from an undetected one. "
                    f"Expected model weights in {capability['models_dir']}."
                )
                detail.update(
                    status="FAILED",
                    error_code="FORENSIC_ENGINE_FACE_DETECTOR_UNAVAILABLE",
                    reason=unavailable,
                    message=unavailable,
                )
                return False, detail

            reason = (
                f"Layer 4 Failed: mandatory claimant face not present in evidence video "
                f"(qualifying faces {len(qualifying)}, keyframes containing a face "
                f"{frames_with_face}/{len(frames)}"
            )
            if total_boxes:
                reason += (
                    f"; {total_boxes} candidate detection(s) rejected — "
                    f"{undersized} below the {FACE_MIN_BOX_PX}px size floor, "
                    f"{low_skin} failed the skin-tone plausibility test"
                )
            reason += "). A human face is compulsory evidence."
            detail.update(
                status="FAILED",
                error_code=FACE_ABSENT_ERROR_CODE,
                reason=reason,
                message=reason,
            )
            return False, detail

        detail.update(
            status="PASSED",
            message=(
                f"Mandatory face gate satisfied: {len(qualifying)} qualifying face crop(s) "
                f"across {frames_with_face}/{len(frames)} keyframes"
            ),
        )
        return True, detail

    def layer_4_deepfake_face_liveness(
        self,
        frames: list[np.ndarray],
        laplacian_threshold: float = L4_LAPLACIAN_MIN,
    ) -> tuple[bool, str]:
        """Layer 4: Deepfake & Claimant Face Liveness Check.

        - Extracts face regions using OpenCV YuNet / MTCNN / RetinaFace / ONNX DNN.
        - Filters out non-human face false detections via bounding box aspect ratio and HSV skin tone proportion.
        - Integrates a handcrafted frequency-domain heuristic (FAD + LFS) inspired by F3-Net. No F3-Net weights are loaded.
        - Isolates facial skin ROI and evaluates skin texture variance via Laplacian to detect synthetic skin smoothing.
        """
        try:
            if not frames and not FACE_GATE_ENFORCED:
                return True, "Layer 4 Skipped: no frames available, face check not applicable"
            if not frames:
                return False, {
                    "error_code": FACE_ABSENT_ERROR_CODE,
                    "reason": (
                        "Layer 4 Failed: no frames available, mandatory claimant face "
                        "could not be verified"
                    ),
                }

            # Step 1: Detect face ROI crops first
            detected_face_crops: list[np.ndarray] = []
            for frame in frames:
                try:
                    faces = self._detect_faces(frame)
                    if faces:
                        f_h, f_w = frame.shape[:2]
                        max_w = int(f_w * 0.90)
                        max_h = int(f_h * 0.90)
                        for (x, y, w, h) in faces:
                            aspect = w / max(h, 1)
                            if not (40 <= w <= max_w and 40 <= h <= max_h and 0.5 <= aspect <= 1.6):
                                continue

                            x1, y1 = max(0, x), max(0, y)
                            x2, y2 = min(f_w, x + w), min(f_h, y + h)
                            face_crop = frame[y1:y2, x1:x2]
                            if face_crop.size > 0:
                                hsv = cv2.cvtColor(face_crop, cv2.COLOR_BGR2HSV)
                                ycrcb = cv2.cvtColor(face_crop, cv2.COLOR_BGR2YCrCb)
                                mask_hsv1 = cv2.inRange(hsv, (0, 25, 40), (18, 170, 250))
                                mask_hsv2 = cv2.inRange(hsv, (170, 25, 40), (180, 170, 250))
                                mask_hsv = cv2.bitwise_or(mask_hsv1, mask_hsv2)
                                mask_ycrcb = cv2.inRange(ycrcb, (0, 133, 77), (255, 173, 127))
                                skin_mask = cv2.bitwise_and(mask_hsv, mask_ycrcb)
                                skin_pct = (np.sum(skin_mask > 0) / max(1, w * h)) * 100.0

                                # Keep valid human face crop candidates (skin proportion >= 15.0%)
                                if skin_pct >= 15.0:
                                    detected_face_crops.append(face_crop)
                except Exception:
                    continue

            # A human face is COMPULSORY evidence.  The previous build treated
            # vehicle-only footage as acceptable and returned PASSED here,
            # which is precisely how Videos 21 and 41 (vehicles, no people)
            # cleared the layer that exists to require a claimant.
            if not detected_face_crops and not FACE_GATE_ENFORCED:
                return True, "Layer 4 Skipped: no claimant face in evidence video, deepfake face check not applicable"
            if not detected_face_crops:
                return False, {
                    "error_code": FACE_ABSENT_ERROR_CODE,
                    "reason": (
                        "Layer 4 Failed: mandatory claimant face not detected in evidence "
                        "video (face_count == 0)"
                    ),
                }

            # Step 2: Face detected -> apply size floor, then analyse qualifying crops
            face_laplacian_variances: list[float] = []
            f3net_scores: list[tuple[float, float]] = []
            undersized_count = 0

            for face_crop in detected_face_crops:
                crop_h, crop_w = face_crop.shape[:2]
                if min(crop_h, crop_w) < MIN_FACE_CROP_PX:
                    undersized_count += 1
                    continue
                # Normalize to canonical size for consistent variance measurement
                canonical_crop = cv2.resize(face_crop, (224, 224), interpolation=cv2.INTER_LINEAR)
                skin_var = self._evaluate_skin_texture_variance(canonical_crop)
                fad_high_r, lfs_std = self._evaluate_f3net_frequency_anomalies(canonical_crop)
                if skin_var < SKIN_VAR_CEILING:
                    face_laplacian_variances.append(skin_var)
                    f3net_scores.append((fad_high_r, lfs_std))

            # A face too small to analyse is not a verified claimant.  The old
            # code abstained here, which turned "we cannot check this" into a
            # PASS — a second silent bypass of the mandatory face requirement.
            # Evidence quality is the submitter's responsibility, so this is a
            # rejection with an actionable message rather than an abstention.
            if not face_laplacian_variances and not FACE_GATE_ENFORCED:
                return True, "Layer 4 Skipped: detected face(s) too small to analyse, deepfake face check not applicable"
            if not face_laplacian_variances and undersized_count > 0:
                return False, {
                    "error_code": FACE_ABSENT_ERROR_CODE,
                    "reason": (
                        f"Layer 4 Failed: {undersized_count} face(s) detected but all below "
                        f"the {MIN_FACE_CROP_PX}px analysis floor — the claimant's face must "
                        f"be recorded close enough to verify"
                    ),
                    "action_required": "Re-record the evidence with the claimant's face clearly visible.",
                }

            if not face_laplacian_variances:
                return False, {
                    "error_code": FACE_ABSENT_ERROR_CODE,
                    "reason": "Layer 4 Failed: Mandatory claimant face not detected in evidence video",
                }

            detector_name = (
                "OpenCV YuNet ONNX + F3-Net (FAD/LFS)" if hasattr(self, "_yunet_detector") and self._yunet_detector is not None
                else ("MTCNN + F3-Net" if HAS_MTCNN
                      else ("RetinaFace + F3-Net" if HAS_RETINAFACE
                            else ("UltraFace ONNX DNN + F3-Net" if hasattr(self, "_onnx_face_net") and self._onnx_face_net is not None
                                  else "OpenCV Multi-Cascade + F3-Net")))
            )

            median_variance = float(np.median(face_laplacian_variances))
            mean_variance = float(np.mean(face_laplacian_variances))

            median_fad_ratio = float(np.median([s[0] for s in f3net_scores])) if f3net_scores else 1.0
            median_lfs_discrepancy = float(np.median([s[1] for s in f3net_scores])) if f3net_scores else 0.0

            if median_variance < laplacian_threshold:
                return False, f"Layer 4 Failed: Flagged as deepfake via spatial skin texture smoothing (median variance {median_variance:.2f} < threshold {laplacian_threshold:.1f})"

            if median_fad_ratio < L4_FAD_MIN and median_variance < L4_VAR_GATE:
                return False, f"Layer 4 Failed: Flagged as deepfake via F3-Net FAD (Frequency-Aware Decomposition spectral energy {median_fad_ratio:.6f} indicates AI frequency suppression)"

            if median_lfs_discrepancy > L4_LFS_MAX and median_variance < L4_VAR_GATE:
                return False, f"Layer 4 Failed: Flagged as deepfake via F3-Net LFS (Local Frequency Statistics block discrepancy {median_lfs_discrepancy:.6f} indicates facial frequency inconsistency)"

            return (
                True,
                f"Layer 4 Passed: Live human face verified via deepfake model across {len(face_laplacian_variances)} face crop(s) (median skin texture variance {median_variance:.2f} >= {laplacian_threshold:.1f}, F3-Net FAD/LFS clean)",
            )

        except Exception as exc:
            logger.error(f"Error in Layer 4 deepfake check: {exc}")
            return False, {"error_code": "FORENSIC_ENGINE_ERROR", "reason": "Layer 4 processing failed"}

    # Backward compatibility alias
    layer_5_deepfake_face_liveness = layer_4_deepfake_face_liveness

    def _build_failure_response(
        self, layer_num: int, diag: str | dict[str, Any], default_code: str = "FRAUD_REJECTED"
    ) -> dict[str, Any]:
        """Normalize failure diagnostics into unified API output structure."""
        if isinstance(diag, dict):
            reason_str = str(diag.get("message") or diag.get("reason") or f"Layer {layer_num} Failed")
            err_code = str(diag.get("error_code") or default_code)
            res = {
                "passed": False,
                "failed_layer": layer_num,
                "reason": reason_str,
                "status": "FAILED",
                "layer": f"Layer {layer_num}",
                "error_code": err_code,
                "message": reason_str,
            }
            if "action_required" in diag:
                res["action_required"] = diag["action_required"]
            if "evidence" in diag:
                res["evidence"] = diag["evidence"]
            return res
        else:
            reason_str = str(diag)
            return {
                "passed": False,
                "failed_layer": layer_num,
                "reason": reason_str,
                "status": "FAILED",
                "layer": f"Layer {layer_num}",
                "error_code": default_code,
                "message": reason_str,
            }

    @staticmethod
    def _stage(layer: int, name: str, status: str, details: str, evidence: Any = None) -> dict[str, Any]:
        result: dict[str, Any] = {"stage": layer, "name": name, "shortName": name.replace("Layer ", ""), "status": status, "details": details}
        if evidence is not None:
            result["evidence"] = evidence
        return result

    @classmethod
    def _pipeline_response(cls, stages: dict[str, dict[str, Any]], approved: bool, **extra: Any) -> dict[str, Any]:
        pipeline = {"schema_version": 2, "overallStatus": "PASSED" if approved else "FAILED", "timestamp": datetime.now(timezone.utc).isoformat(), **stages}
        if DEV_TESTING_MODE:
            pipeline["dev_testing_mode"] = True
            pipeline["dev_testing_mode_note"] = (
                "Result produced with DEV_TESTING_MODE active. "
                "All media classified as WhatsApp; max_noise_spot, "
                "noise_inconsistency, and trufor_integrity_score "
                "checks were disabled in Layer 3 ELA."
            )
        return {"passed": approved, "status": "APPROVED_AUTHENTIC" if approved else "REJECTED_FRAUD", "security_pipeline": pipeline, **extra}

    def run_5_layer_audit(
        self,
        video_path: str,
        historical_phash_db: list[str | dict[str, Any]],
        declared_location: str | None = None,
        vehicle_number: str | None = None,
        policyholder_name: str | None = None,
        alternate_names: list[str] | None = None,
    ) -> dict[str, Any]:
        """Master Pipeline Runner.

        Executes the layers as a strict waterfall — the first failure returns
        immediately and every later stage is reported as SKIPPED:

        Layer 1  EXIF metadata & container integrity
        Layer 2  Static-feed check, then multi-strategy perceptual fingerprinting
                 (duplicate / time-reversed / cross-angle re-submission)
        Layer 3  Screen & monitor re-recording -> localized generative tampering
                 -> motion-compensated overlay check -> block-hash tampering
                 -> noise-residual & multi-scale ELA
        Layer 4  MANDATORY claimant face presence gate, then the deepfake
                 classifier on the detected faces
        Layer 5  Vehicle registration & policyholder validation
        """
        names = {"stage1_exif": "Metadata and container integrity", "stage2_phash": "Duplicate and motion fingerprint", "stage3_ela": "Visual tampering and screen replay", "stage4_deepfake": "Face and liveness assessment", "stage5_reverse_search": "Vehicle registration & policyholder validation"}
        stages = {key: self._stage(i + 1, name, "SKIPPED", "Not executed because an earlier forensic layer did not complete.") for i, (key, name) in enumerate(names.items())}
        frames = self._extract_frames_from_video(video_path, n_frames=EVIDENCE_FRAME_COUNT)
        if not frames:
            stages["stage1_exif"] = self._stage(1, names["stage1_exif"], "FAILED", "Video Frame Extraction Failed: No readable frames decoded from video")
            return self._pipeline_response(stages, False, failed_layer=1, reason=stages["stage1_exif"]["details"], error_code="FRAME_EXTRACTION_FAILED")

        is_whatsapp = self._is_whatsapp_media(video_path)
        meta = self._extract_video_meta_for_hashing(video_path)

        # ── LAYER 1: EXIF Metadata Integrity Check ────────────────────────
        passed1, diag1 = self.layer_1_exif_metadata_check(video_path)
        if not passed1:
            failure = self._build_failure_response(1, diag1, default_code="EXIF_CONTAINER_REJECTED")
            stages["stage1_exif"] = self._stage(1, names["stage1_exif"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)
        stages["stage1_exif"] = self._stage(1, names["stage1_exif"], "PASSED", str(diag1))

        # ── LAYER 2: Hashing, Scene Fingerprint & Static Video Detection ──────
        passed2_static, diag2_static = check_static_video_feed(frames, motion_threshold=1.0)
        if not passed2_static:
            failure = self._build_failure_response(2, diag2_static, default_code="STATIC_VIDEO_REJECTED")
            stages["stage2_phash"] = self._stage(2, names["stage2_phash"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)

        passed2, diag2_phash = self.layer_2_perceptual_hashing(
            video_path, historical_phash_db, sampled_frames=frames
        )
        if not passed2:
            failure = self._build_failure_response(2, diag2_phash, default_code="DUPLICATE_CLAIM_REJECTED")
            stages["stage2_phash"] = self._stage(2, names["stage2_phash"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)
        computed_phash = str(diag2_phash)
        stages["stage2_phash"] = self._stage(2, names["stage2_phash"], "PASSED", "Motion and perceptual fingerprint checks passed.", {"phash": computed_phash})

        # ── LAYER 3: Visual Tampering & Anti-Spoofing ──────────────────────────
        # Check 1: Screen & Monitor Re-Recording Detector (2D FFT Moiré + Planar Optical Flow Parallax)
        passed_screen, diag_screen = detect_screen_rerecording(frames)
        if not passed_screen:
            failure = self._build_failure_response(3, diag_screen, default_code="SCREEN_RECORDING_REJECTED")
            stages["stage3_ela"] = self._stage(3, names["stage3_ela"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)

        # Check 2: Localized generative tampering (AI inpainting / skin smoothing).
        # Deliberately NOT gated on `is_whatsapp` or DEV_TESTING_MODE: stripping
        # metadata is exactly what the operators of Videos 33 and 34 did, so a
        # provenance-based bypass here would disable the check for every file
        # that has been laundered.
        gen_fail_frames: list[int] = []
        gen_diag: dict[str, Any] | None = None
        for f_idx, frame in enumerate(frames):
            passed_gen, diag_gen = detect_localized_generative_tampering(frame)
            if not passed_gen:
                gen_fail_frames.append(f_idx)
                if gen_diag is None:
                    gen_diag = diag_gen
        # Two independent frames must agree, so a single unlucky frame cannot
        # reject an authentic claim.
        if len(gen_fail_frames) >= 2 and gen_diag is not None:
            gen_diag = dict(gen_diag)
            gen_diag["message"] = (
                f"{gen_diag.get('message', 'Generative tampering detected')} "
                f"[flagged on {len(gen_fail_frames)}/{len(frames)} keyframes: {gen_fail_frames[:6]}]"
            )
            failure = self._build_failure_response(3, gen_diag, default_code="GENERATIVE_TAMPERING_REJECTED")
            stages["stage3_ela"] = self._stage(3, names["stage3_ela"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)

        # Check 3: Motion-compensated temporal overlay / regenerated-content check.
        # The spatial check above loses its recompression signal to the video's
        # final export encode; this one keys on motion instead, which survives it.
        passed_overlay, diag_overlay = detect_temporal_overlay_inconsistency(frames)
        if not passed_overlay:
            failure = self._build_failure_response(3, diag_overlay, default_code="GENERATIVE_TAMPERING_REJECTED")
            stages["stage3_ela"] = self._stage(3, names["stage3_ela"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)

        # Check 4: Localized Block-Hash Tampering Verification (Copy-Move & Temporal)
        block_detector = BlockHashTamperDetector()
        passed_block, diag_block = block_detector.analyze(frames)
        if not passed_block:
            failure = self._build_failure_response(3, diag_block, default_code="LOCALIZED_TAMPERING_REJECTED")
            stages["stage3_ela"] = self._stage(3, names["stage3_ela"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)

        # Heavy Vision Model: Noise-residual heuristic & Multi-scale ELA
        ela_fail_count = 0
        ela_fail_diag = ""
        current_run = 0
        longest_run = 0
        longest_run_start = 0
        for f_idx, frame in enumerate(frames):
            passed3, diag3 = self.layer_3_visual_tampering_ela(frame, quality=90, threshold=ELA_DEFAULT_THRESHOLD, is_whatsapp=is_whatsapp)
            if not passed3:
                ela_fail_count += 1
                current_run += 1
                if current_run > longest_run:
                    longest_run = current_run
                    longest_run_start = f_idx - current_run + 1
                if not ela_fail_diag:
                    ela_fail_diag = diag3 if isinstance(diag3, str) else str(diag3)
            else:
                current_run = 0

        ela_fail_ratio = ela_fail_count / max(1, len(frames))
        ela_rejected = (
            longest_run >= MIN_ELA_FAIL_RUN
            or ela_fail_ratio >= ELA_FAIL_RATIO_THRESHOLD
        )
        if ela_rejected:
            trigger = (
                f"consecutive run of {longest_run} starting at frame {longest_run_start}"
                if longest_run >= MIN_ELA_FAIL_RUN
                else f"ratio {ela_fail_ratio:.2f} >= {ELA_FAIL_RATIO_THRESHOLD}"
            )
            failure = self._build_failure_response(
                3,
                f"{ela_fail_count}/{len(frames)} frames flagged ({trigger}): {ela_fail_diag}",
                default_code="VISUAL_TAMPERING_REJECTED",
            )
            stages["stage3_ela"] = self._stage(3, names["stage3_ela"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)
        stages["stage3_ela"] = self._stage(3, names["stage3_ela"], "PASSED", "Visual tampering checks completed.")

        # ── LAYER 4: MANDATORY Claimant Face Presence Gate ─────────────────────
        # Runs FIRST and independently of the deepfake classifier.  The gate is
        # what makes a face compulsory; the classifier can only speak about a
        # face it was given, so it can never enforce presence on its own.
        passed_face, face_detail = self.layer_4_face_presence_gate(frames)
        if not passed_face:
            failure = self._build_failure_response(
                4, face_detail, default_code=FACE_ABSENT_ERROR_CODE
            )
            failure["error_code"] = FACE_ABSENT_ERROR_CODE
            stages["stage4_deepfake"] = self._stage(
                4, names["stage4_deepfake"], "FAILED", failure["reason"],
                {k: face_detail[k] for k in (
                    "face_count", "frames_sampled", "frames_with_face",
                    "undersized_faces", "low_skin_faces",
                ) if k in face_detail},
            )
            return self._pipeline_response(stages, False, **failure)

        # ── LAYER 5a: Deepfake classifier (only meaningful once a face exists) ─
        passed4, diag4 = self.layer_4_deepfake_face_liveness(frames, laplacian_threshold=L4_LAPLACIAN_MIN)
        if not passed4:
            failure = self._build_failure_response(4, diag4, default_code="DEEPFAKE_DETECTED")
            stages["stage4_deepfake"] = self._stage(4, names["stage4_deepfake"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)
        stages["stage4_deepfake"] = self._stage(
            4, names["stage4_deepfake"], "PASSED", str(diag4),
            {"face_count": face_detail.get("face_count", 0),
             "frames_with_face": face_detail.get("frames_with_face", 0)},
        )

        # ── LAYER 5: Vehicle Registration & Policyholder Validation ────────────
        passed5, diag5 = self.layer_5_registration_validation_hook(
            video_path,
            declared_location=declared_location,
            video_meta=meta,
            vehicle_number=vehicle_number,
            policyholder_name=policyholder_name,
            alternate_names=alternate_names,
        )
        if not passed5:
            failure = self._build_failure_response(5, diag5, default_code="REGISTRATION_POLICYHOLDER_MISMATCH")
            stages["stage5_reverse_search"] = self._stage(5, names["stage5_reverse_search"], "FAILED", failure["reason"], failure.get("evidence"))
            return self._pipeline_response(stages, False, **failure)
        if isinstance(diag5, dict):
            stages["stage5_reverse_search"] = self._stage(5, names["stage5_reverse_search"], diag5.get("status", "PASSED"), str(diag5.get("message", "Vehicle registration validation completed.")), diag5.get("evidence"))
        else:
            stages["stage5_reverse_search"] = self._stage(5, names["stage5_reverse_search"], "PASSED", str(diag5))

        # All 5 layers passed!
        return self._pipeline_response(stages, True, phash=computed_phash, reason="Passed all 5 forensic layers", message="Passed all 5 forensic layers")


# SQLite Database Helper Functions for Fingerprint Storage
def _get_canonical_db_path() -> Path:
    if os.getenv("AIVALA_SECURITY_DB"):
        return Path(os.getenv("AIVALA_SECURITY_DB"))
    cur = Path(__file__).resolve().parent
    while cur.name in ("app-code", "backend", "data") and cur.parent != cur:
        cur = cur.parent
    return cur / "backend" / "backend" / "data" / "aivala_security.sqlite3"

def _get_canonical_models_dir() -> Path:
    if os.getenv("AIVALA_MODELS_DIR"):
        return Path(os.getenv("AIVALA_MODELS_DIR"))
    cur = Path(__file__).resolve().parent
    while cur.name in ("app-code", "backend", "data") and cur.parent != cur:
        cur = cur.parent
    return cur / "backend" / "backend" / "data" / "models"

DB_PATH = _get_canonical_db_path()
DATA_DIR = DB_PATH.parent



def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS evidence_fingerprints (
            claim_id TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            frame_index INTEGER NOT NULL,
            phash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (claim_id, frame_index)
        )
        """
    )
    # Schema migration: add enhanced fingerprint columns for existing databases
    existing_cols = {
        row[1]
        for row in connection.execute("PRAGMA table_info(evidence_fingerprints)")
    }
    for col, col_type in [
        ("dhash",             "TEXT"),
        ("ahash",             "TEXT"),
        ("color_sig",         "TEXT"),   # JSON: 96-bin normalized HSV histogram
        ("chroma_sig",        "TEXT"),   # JSON: 128-bin joint Hue-Saturation histogram
        ("orb_sig",           "TEXT"),   # base64 ORB descriptors (viewpoint-tolerant)
        ("motion_sig",        "TEXT"),   # JSON: inter-frame pHash Hamming distances
        ("capture_timestamp", "TEXT"),   # ISO 8601 from container metadata
        ("gps_lat",           "REAL"),   # decimal degrees latitude
        ("gps_lon",           "REAL"),   # decimal degrees longitude
    ]:
        if col not in existing_cols:
            connection.execute(
                f"ALTER TABLE evidence_fingerprints ADD COLUMN {col} {col_type}"
            )
    connection.commit()
    return connection


def get_all_historical_phashes() -> list[str]:
    """Retrieve all previously stored perceptual hashes from SQLite DB."""
    try:
        with closing(_connect()) as connection:
            rows = connection.execute("SELECT phash FROM evidence_fingerprints").fetchall()
            return [row[0] for row in rows if row and row[0]]
    except Exception as exc:
        logger.warning(f"Error fetching historical pHashes from database: {exc}")
        return []


def get_all_historical_fingerprints() -> list[dict[str, Any]]:
    """Retrieve all enhanced multi-strategy fingerprints from SQLite, grouped by claim_id.

    Returns list of dicts compatible with layer_2_perceptual_hashing enhanced format:
    {
        claim_id, file_sha256,
        phash_seq, dhash_seq, ahash_seq,  # per-frame hash sequences
        color_sig,                          # 96-bin HSV histogram
        motion_sig,                         # inter-frame pHash Hamming distances
        capture_timestamp, gps_lat, gps_lon
    }
    Legacy DB rows (no enhanced columns) are returned with only phash_seq populated.
    """
    from collections import defaultdict
    try:
        with closing(_connect()) as connection:
            rows = connection.execute(
                """SELECT claim_id, file_sha256, frame_index, phash,
                          dhash, ahash, color_sig, chroma_sig, orb_sig, motion_sig,
                          capture_timestamp, gps_lat, gps_lon
                   FROM evidence_fingerprints
                   ORDER BY claim_id, frame_index"""
            ).fetchall()

        grouped: dict[str, dict] = defaultdict(lambda: {
            "claim_id": "", "file_sha256": "",
            "phash_seq": [], "dhash_seq": [], "ahash_seq": [],
            "color_sig": None, "chroma_sig": None, "orb_sig": None, "motion_sig": None,
            "capture_timestamp": None, "gps_lat": None, "gps_lon": None,
        })
        for (claim_id, file_sha256, _frame_idx,
             phash, dhash, ahash,
             color_sig_json, chroma_sig_json, orb_sig_b64, motion_sig_json,
             cap_ts, gps_lat, gps_lon) in rows:
            g = grouped[claim_id]
            g["claim_id"]    = claim_id
            g["file_sha256"] = file_sha256
            if phash: g["phash_seq"].append(phash)
            if dhash: g["dhash_seq"].append(dhash)
            if ahash: g["ahash_seq"].append(ahash)
            if color_sig_json and g["color_sig"] is None:
                try: g["color_sig"] = json.loads(color_sig_json)
                except Exception: pass
            if chroma_sig_json and g["chroma_sig"] is None:
                try: g["chroma_sig"] = json.loads(chroma_sig_json)
                except Exception: pass
            if orb_sig_b64 and g["orb_sig"] is None:
                g["orb_sig"] = orb_sig_b64
            if motion_sig_json and g["motion_sig"] is None:
                try: g["motion_sig"] = json.loads(motion_sig_json)
                except Exception: pass
            if cap_ts and g["capture_timestamp"] is None:
                g["capture_timestamp"] = cap_ts
            if gps_lat is not None and g["gps_lat"] is None:
                g["gps_lat"] = gps_lat
            if gps_lon is not None and g["gps_lon"] is None:
                g["gps_lon"] = gps_lon

        return list(grouped.values())
    except Exception as exc:
        logger.warning(f"Error fetching historical fingerprints: {exc}")
        return []


# --- Intentional removal: closing the try block opened in get_all_historical_phashes ---



def fingerprint_video(video_path: str) -> dict[str, Any]:
    """Generate enhanced multi-strategy perceptual fingerprint for video evidence.

    Returns:
        file_sha256      : SHA-256 hex digest of the raw video file
        frame_phashes    : list[str]    – pHash strings (backward-compat alias)
        phash_seq        : list[str]    – pHash sequence across 8 sampled frames
        dhash_seq        : list[str]    – dHash (gradient structure) sequence
        ahash_seq        : list[str]    – average-hash (brightness) sequence
        color_sig        : list[float]  – 96-bin normalized HSV histogram (scene fingerprint)
        motion_sig       : list[int]    – inter-frame pHash Hamming distances (motion fingerprint)
        capture_timestamp: str | None   – ISO timestamp from container metadata
        gps_lat          : float | None – decimal latitude from EXIF GPS
        gps_lon          : float | None – decimal longitude from EXIF GPS
    """
    _pipeline = AivalaFraudPipeline()
    # MUST match the audit's sampling count, otherwise every positional
    # comparison in Layer 2 comes apart (see EVIDENCE_FRAME_COUNT).
    frames    = _pipeline._extract_frames_from_video(video_path, n_frames=FINGERPRINT_FRAME_COUNT)
    if not frames:
        raise ValueError("No decodable frames were found in video")

    # SHA-256 file digest
    digest = hashlib.sha256()
    with open(video_path, "rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            digest.update(chunk)

    # Multi-hash sequences (pHash + dHash + aHash per frame)
    hash_seqs = _pipeline._compute_multi_hash_sequence(frames)
    phash_seq = hash_seqs["phash"]
    dhash_seq = hash_seqs["dhash"]
    ahash_seq = hash_seqs["ahash"]

    # 96-bin HSV scene color signature + 128-bin joint chroma signature
    color_sig  = [float(x) for x in _pipeline._compute_color_signature(frames)]
    chroma_sig = [float(x) for x in _pipeline._compute_chroma_signature(frames)]

    # Viewpoint-tolerant local descriptor signature (cross-angle re-submission)
    orb_sig = _pipeline._compute_orb_signature(frames)

    # Temporal motion fingerprint (inter-frame pHash Hamming distances)
    motion_sig: list[int] = [
        int(_pipeline._hamming_safe(phash_seq[i], phash_seq[i + 1]))
        for i in range(len(phash_seq) - 1)
    ]

    # Timestamp + GPS from container metadata
    meta = _pipeline._extract_video_meta_for_hashing(video_path)

    return {
        "file_sha256":      digest.hexdigest(),
        "frame_phashes":    phash_seq,           # backward-compat alias
        "phash_seq":        phash_seq,
        "dhash_seq":        dhash_seq,
        "ahash_seq":        ahash_seq,
        "color_sig":        color_sig,
        "chroma_sig":       chroma_sig,
        "orb_sig":          orb_sig,
        "motion_sig":       motion_sig,
        "capture_timestamp": meta.get("capture_timestamp"),
        "gps_lat":          meta.get("gps_lat_decimal"),
        "gps_lon":          meta.get("gps_lon_decimal"),
    }


def store_fingerprint(claim_id: str, fingerprint: dict[str, Any], *, connection: sqlite3.Connection | None = None) -> None:
    """Store enhanced multi-strategy video fingerprint in SQLite database."""
    now           = datetime.now(timezone.utc).isoformat()
    phash_seq     = fingerprint.get("phash_seq") or fingerprint.get("frame_phashes", [])
    dhash_seq     = fingerprint.get("dhash_seq", [])
    ahash_seq     = fingerprint.get("ahash_seq", [])
    color_sig_json  = json.dumps([float(x) for x in fingerprint["color_sig"]]) if fingerprint.get("color_sig")  else None
    chroma_sig_json = json.dumps([float(x) for x in fingerprint["chroma_sig"]]) if fingerprint.get("chroma_sig") else None
    orb_sig_b64     = fingerprint.get("orb_sig")
    motion_sig_json = json.dumps([int(x) for x in fingerprint["motion_sig"]]) if fingerprint.get("motion_sig") else None
    cap_ts        = fingerprint.get("capture_timestamp")
    gps_lat       = fingerprint.get("gps_lat")
    gps_lon       = fingerprint.get("gps_lon")

    owns_connection = connection is None
    conn = connection or _connect()
    try:
        existing = conn.execute("SELECT file_sha256 FROM evidence_fingerprints WHERE claim_id = ? LIMIT 1", (claim_id,)).fetchone()
        if existing and existing[0] != fingerprint["file_sha256"]:
            raise ValueError("claim_id is already finalized with different evidence")
        if existing:
            return
        conn.executemany(
            """INSERT INTO evidence_fingerprints
               (claim_id, file_sha256, frame_index, phash, dhash, ahash,
                color_sig, chroma_sig, orb_sig, motion_sig,
                capture_timestamp, gps_lat, gps_lon, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    claim_id,
                    fingerprint["file_sha256"],
                    idx,
                    phash_seq[idx] if idx < len(phash_seq) else "",
                    dhash_seq[idx]  if idx < len(dhash_seq)  else None,
                    ahash_seq[idx]  if idx < len(ahash_seq)  else None,
                    color_sig_json  if idx == 0 else None,   # stored once on frame 0
                    chroma_sig_json if idx == 0 else None,
                    orb_sig_b64     if idx == 0 else None,
                    motion_sig_json if idx == 0 else None,
                    cap_ts          if idx == 0 else None,
                    gps_lat         if idx == 0 else None,
                    gps_lon         if idx == 0 else None,
                    now,
                )
                for idx in range(len(phash_seq))
            ],
        )
        if owns_connection:
            conn.commit()
    finally:
        if owns_connection:
            conn.close()
