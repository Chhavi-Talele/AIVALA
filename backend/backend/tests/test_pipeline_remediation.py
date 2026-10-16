"""Remediation regression suite for the AIVALA 5-layer fraud pipeline.

Every test here is self-contained: fixtures are synthesised with numpy/OpenCV,
nothing touches the network, the model directory or the production SQLite
database.  Each test is tagged with the field case it stands in for so a
failure points straight at the regression it guards.

Field cases covered
-------------------
    Video 21  vehicle-only clip, no human face          -> must FAIL Layer 4
    Video 27  time-reversed copy of Video 21            -> must FAIL Layer 2
    Video 33  AI skin smoothing, metadata stripped      -> must FAIL Layer 3
    Video 34  AI-inpainted scratches, metadata stripped -> must FAIL Layer 3
    Video 41  vehicle-only clip, no human face          -> must FAIL Layer 4
    Video 42  same vehicle, different camera angle      -> must FAIL Layer 2
    Video 43  phone recording of a laptop screen        -> must FAIL Layer 3

Alongside those, negative controls assert that authentic handheld phone
footage is *not* rejected — a fraud detector that fails everything is not a
fix.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fraud_pipeline as fpmod  # noqa: E402
from fraud_pipeline import (  # noqa: E402
    AivalaFraudPipeline,
    BAG_MATCH_RATIO_MIN,
    EVIDENCE_FRAME_COUNT,
    FACE_ABSENT_ERROR_CODE,
    FINGERPRINT_FRAME_COUNT,
    MOIRE_SCORE_MIN,
    check_2d_fft_moire,
    detect_localized_generative_tampering,
    detect_screen_rerecording,
)

FRAME_H, FRAME_W = 480, 640


# ─────────────────────────────────────────────────────────────────────────────
# Synthetic fixture builders
# ─────────────────────────────────────────────────────────────────────────────

def _base_scene(seed: int = 0) -> np.ndarray:
    """A deterministic, texture-rich 'accident scene' with no human face."""
    rng = np.random.default_rng(seed)
    bg = cv2.GaussianBlur(
        rng.integers(0, 255, (FRAME_H, FRAME_W, 3), dtype=np.uint8).astype(np.float32),
        (61, 61),
        0,
    )
    bg = cv2.normalize(bg, None, 35, 215, cv2.NORM_MINMAX)
    # Vehicle body (deliberately cool-toned: nothing that reads as skin).
    cv2.rectangle(bg, (90, 210), (560, 420), (140, 118, 96), -1)
    cv2.rectangle(bg, (150, 150), (470, 215), (120, 100, 82), -1)
    cv2.circle(bg, (190, 425), 46, (45, 45, 48), -1)
    cv2.circle(bg, (455, 425), 46, (45, 45, 48), -1)
    # Panel detail and a damaged area with fine texture.
    for x in range(180, 440, 19):
        cv2.line(bg, (x, 232), (x, 300), (95, 82, 70), 2)
    cv2.ellipse(bg, (330, 350), (70, 34), 12, 0, 360, (168, 150, 132), -1)
    return bg


def phone_frame(seed: int = 0, shift: int = 0, jpeg_q: int = 72) -> np.ndarray:
    """One frame of authentic handheld phone footage.

    Carries the two things that made the old Layer 3 misfire: Gaussian sensor
    /ISO noise and lossy block compression.
    """
    rng = np.random.default_rng(1000 + seed)
    scene = _base_scene(0)
    m = np.float32([[1, 0, shift], [0, 1, shift * 0.35]])
    scene = cv2.warpAffine(scene, m, (FRAME_W, FRAME_H), borderMode=cv2.BORDER_REFLECT)
    noisy = np.clip(scene + rng.normal(0, 9.0, scene.shape), 0, 255).astype(np.uint8)
    ok, enc = cv2.imencode(".jpg", noisy, [cv2.IMWRITE_JPEG_QUALITY, jpeg_q])
    assert ok
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def phone_clip(n: int = EVIDENCE_FRAME_COUNT, seed: int = 0) -> list[np.ndarray]:
    """Authentic clip with real inter-frame motion (passes the static-feed check)."""
    return [phone_frame(seed + i, shift=i * 7) for i in range(n)]


def different_scene_clip(n: int = EVIDENCE_FRAME_COUNT) -> list[np.ndarray]:
    """An unrelated claim, used as the false-positive control for Layer 2."""
    rng = np.random.default_rng(77)
    frames = []
    for i in range(n):
        bg = cv2.GaussianBlur(
            rng.integers(0, 255, (FRAME_H, FRAME_W, 3), dtype=np.uint8).astype(np.float32),
            (45, 45), 0,
        )
        bg = cv2.normalize(bg, None, 10, 245, cv2.NORM_MINMAX)
        cv2.circle(bg, (120 + i * 30, 300), 120, (30, 190, 60), -1)
        cv2.rectangle(bg, (400, 60), (620, 240), (220, 40, 30), -1)
        frames.append(np.clip(bg + rng.normal(0, 7, bg.shape), 0, 255).astype(np.uint8))
    return frames


def angle_shifted_clip(source: list[np.ndarray]) -> list[np.ndarray]:
    """Video 42: the same vehicle re-shot from a different viewpoint.

    A perspective warp plus a white-balance shift and an independent noise
    realisation — i.e. what a second recording of the same car from another
    side actually looks like to a hasher: every whole-frame perceptual hash
    changes, but the subject's local structure does not.
    """
    rng = np.random.default_rng(4242)
    src_pts = np.float32([[0, 0], [FRAME_W, 0], [FRAME_W, FRAME_H], [0, FRAME_H]])
    dst_pts = np.float32(
        [[68, 26], [FRAME_W - 18, 62], [FRAME_W - 74, FRAME_H - 30], [24, FRAME_H - 66]]
    )
    warp = cv2.getPerspectiveTransform(src_pts, dst_pts)
    out = []
    for f in source:
        w = cv2.warpPerspective(f, warp, (FRAME_W, FRAME_H), borderMode=cv2.BORDER_REFLECT)
        w = cv2.convertScaleAbs(w, alpha=1.06, beta=6)  # different white balance
        w = np.clip(w.astype(np.float32) + rng.normal(0, 6, w.shape), 0, 255).astype(np.uint8)
        ok, enc = cv2.imencode(".jpg", w, [cv2.IMWRITE_JPEG_QUALITY, 70])
        out.append(cv2.imdecode(enc, cv2.IMREAD_COLOR))
    return out


def screen_recorded_frame(seed: int = 0, shift: int = 0) -> np.ndarray:
    """Video 43: a phone recording of the clip playing on a laptop panel.

    Superimposes the three artefacts a display actually contributes: two
    orthogonal pixel-grid carriers (moiré), a refresh/rolling-shutter band, and
    a broad specular reflection.
    """
    f = phone_frame(seed, shift=shift).astype(np.float32)
    yy, xx = np.mgrid[0:FRAME_H, 0:FRAME_W]
    grid = (
        9.0 * np.sin(2 * np.pi * xx * 0.221)          # horizontal pixel pitch
        + 8.0 * np.sin(2 * np.pi * yy * 0.263)        # vertical pixel pitch
        + 5.0 * np.sin(2 * np.pi * yy / 29.0)         # refresh banding
    )
    f = f + grid[..., None]
    cv2.ellipse(f, (470, 130), (110, 58), 20, 0, 360, (252, 252, 252), -1)  # glare
    return np.clip(f, 0, 255).astype(np.uint8)


def smoothed_frame(seed: int = 0, shift: int = 0) -> np.ndarray:
    """Video 33: a region reconstructed by an AI 'smooth/retouch' edit."""
    f = phone_frame(seed, shift=shift).copy()
    y0, y1, x0, x1 = 230, 400, 200, 430
    roi = f[y0:y1, x0:x1]
    f[y0:y1, x0:x1] = cv2.bilateralFilter(cv2.GaussianBlur(roi, (9, 9), 0), 9, 90, 90)
    return f


def scratched_frame(seed: int = 0, shift: int = 0) -> np.ndarray:
    """Video 34: digitally added scratches inpainted by a generative editor.

    Models the two things such an edit leaves behind, not just the visible
    scratches: the region is *regenerated*, so it comes back without the
    camera's sensor-noise floor, and it is written back at a different
    compression point from the rest of the frame.
    """
    f = phone_frame(seed, shift=shift).copy()
    y0, y1, x0, x1 = 240, 380, 220, 420
    overlay = f.copy()
    for i in range(8):
        y = 250 + i * 15
        cv2.line(overlay, (235, y), (400, y + 7), (216, 213, 209), 2)
    patch = cv2.addWeighted(overlay[y0:y1, x0:x1], 0.8, f[y0:y1, x0:x1], 0.2, 0)
    # Generative output is reconstructed, not captured: no sensor noise.
    patch = cv2.bilateralFilter(patch, 7, 60, 60)
    ok, enc = cv2.imencode(".jpg", patch, [cv2.IMWRITE_JPEG_QUALITY, 98])
    assert ok
    f[y0:y1, x0:x1] = cv2.imdecode(enc, cv2.IMREAD_COLOR)
    return f


def high_dpi_screen_frame(seed: int = 0) -> np.ndarray:
    """Video 43, harder variant: a high-DPI laptop panel with no moiré at all.

    When the panel's pixel pitch aliases past the camera's Nyquist limit there
    are no grid harmonics to find.  What is left is refresh banding whose phase
    walks independently of the camera, plus glare and a flat subject.
    """
    rng = np.random.default_rng(300 + seed)
    f = cv2.GaussianBlur(phone_frame(seed, shift=seed * 2).astype(np.float32), (5, 5), 0)
    yy, _xx = np.mgrid[0:FRAME_H, 0:FRAME_W]
    # Phase advances on its own, uncorrelated with the camera's motion.
    f = f + (7.0 * np.sin(2 * np.pi * yy / 33.0 + seed * 1.9))[..., None]
    cv2.ellipse(f, (470, 120), (130, 64), 18, 0, 360, (250, 250, 250), -1)
    f = np.clip(f + rng.normal(0, 3, f.shape), 0, 255).astype(np.uint8)
    ok, enc = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 80])
    assert ok
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def striped_flat_panel_frame(seed: int = 0) -> np.ndarray:
    """AUTHENTIC footage that the previous detector rejected (Bug 3).

    A ribbed flat panel with a registration plate, filling the frame: fine
    high-contrast periodic texture plus a near-planar subject.  The old
    ``0.5·moire + 0.5·p_planar`` fusion saturated on exactly this and returned
    a ScreenScore above 0.9 for a perfectly genuine recording.  Its banding is
    *scene-locked*, which is what separates it from a display.
    """
    rng = np.random.default_rng(700 + seed)
    f = np.full((FRAME_H, FRAME_W, 3), 150, np.uint8)
    for y in range(0, FRAME_H, 6):
        cv2.line(f, (0, y), (FRAME_W, y), (205, 200, 196), 1)
    cv2.putText(f, "REG-1234", (60, 300), cv2.FONT_HERSHEY_SIMPLEX, 3.2, (20, 20, 20), 9)
    cv2.rectangle(f, (30, 60), (610, 180), (90, 88, 86), -1)
    m = np.float32([[1, 0, seed * 4], [0, 1, seed * 5]])
    f = cv2.warpAffine(f, m, (FRAME_W, FRAME_H), borderMode=cv2.BORDER_REFLECT)
    f = np.clip(f.astype(np.float32) + rng.normal(0, 14, f.shape), 0, 255).astype(np.uint8)
    ok, enc = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 62])
    assert ok
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def fast_motion_frame(i: int) -> np.ndarray:
    """A frame from a clip with genuine rotation, zoom and translation.

    Slow footage makes every sampled frame look alike, which lets a loose
    "any frame matches any frame" rule catch a reversal by accident.  This clip
    gives every sampled instant a distinct perceptual hash, so reversal
    detection has to actually work.
    """
    rng = np.random.default_rng(2000 + i)
    scene = _base_scene(0)
    m = cv2.getRotationMatrix2D((FRAME_W / 2, FRAME_H / 2), i * 7.0, 1.0 + i * 0.05)
    m[0, 2] += i * 26
    m[1, 2] -= i * 11
    f = cv2.warpAffine(scene, m, (FRAME_W, FRAME_H), borderMode=cv2.BORDER_REFLECT)
    f = np.clip(f + rng.normal(0, 9, f.shape), 0, 255).astype(np.uint8)
    ok, enc = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, 72])
    assert ok
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def skin_face_frame() -> np.ndarray:
    """A frame whose central region is skin-toned, for face-gate positive control."""
    rng = np.random.default_rng(9)
    f = phone_frame(3)
    cv2.ellipse(f, (320, 240), (70, 90), 0, 0, 360, (120, 150, 205), -1)  # BGR skin tone
    f = np.clip(f.astype(np.float32) + rng.normal(0, 4, f.shape), 0, 255).astype(np.uint8)
    return f


def write_video(path: Path, frames: list[np.ndarray], fps: int = 12) -> Path:
    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (FRAME_W, FRAME_H)
    )
    assert writer.isOpened(), "OpenCV could not open an mp4v writer"
    for f in frames:
        writer.write(f)
    writer.release()
    assert path.exists() and path.stat().st_size > 0
    return path


@pytest.fixture(scope="module")
def pipeline() -> AivalaFraudPipeline:
    return AivalaFraudPipeline()


def build_history_record(
    pipeline: AivalaFraudPipeline, frames: list[np.ndarray], claim_id: str
) -> dict:
    """Build a historical fingerprint record from frames, bypassing SQLite."""
    seqs = pipeline._compute_multi_hash_sequence(frames)
    phash_seq = seqs["phash"]
    return {
        "claim_id": claim_id,
        "file_sha256": "0" * 64,
        "phash_seq": phash_seq,
        "dhash_seq": seqs["dhash"],
        "ahash_seq": seqs["ahash"],
        "color_sig": pipeline._compute_color_signature(frames),
        "chroma_sig": pipeline._compute_chroma_signature(frames),
        "orb_sig": pipeline._compute_orb_signature(frames),
        "motion_sig": [
            pipeline._hamming_safe(phash_seq[i], phash_seq[i + 1])
            for i in range(len(phash_seq) - 1)
        ],
        "capture_timestamp": None,
        "gps_lat": None,
        "gps_lon": None,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Root-cause guard: the sampling-count mismatch that broke every positional
# Layer 2 comparison.
# ─────────────────────────────────────────────────────────────────────────────

def test_audit_and_fingerprint_sample_the_same_frame_count():
    """run_5_layer_audit sampled 12 frames while fingerprint_video stored 8.

    Layer 2 compares frame i to frame i, so the two sequences described
    different instants and reversal/consensus matching could never align.
    """
    assert EVIDENCE_FRAME_COUNT == FINGERPRINT_FRAME_COUNT


def test_resample_puts_sequences_on_a_shared_timeline(pipeline):
    seq12 = [f"{i:016x}" for i in range(12)]
    assert len(pipeline._resample_sequence(seq12, 8)) == 8
    assert pipeline._resample_sequence(seq12, 12) == seq12
    # Endpoints are always preserved: the anchors must survive resampling.
    r = pipeline._resample_sequence(seq12, 5)
    assert r[0] == seq12[0] and r[-1] == seq12[-1]


# ─────────────────────────────────────────────────────────────────────────────
# TEST A — Layer 2 must flag a time-reversed frame sequence   [Video 27 / 21]
# ─────────────────────────────────────────────────────────────────────────────

def test_A_reversed_sequence_triggers_layer2_duplicate(pipeline):
    """Video 27 is Video 21 played backwards and previously PASSED Layer 2."""
    original = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    reversed_clip = list(reversed(original))

    history = [build_history_record(pipeline, original, "CLAIM_VIDEO_21")]
    passed, reason = pipeline.layer_2_perceptual_hashing(
        reversed_clip[0], history, sampled_frames=reversed_clip
    )

    assert passed is False, "Reversed replay of an existing claim must fail Layer 2"
    text = str(reason).lower()
    assert any(k in text for k in ("reversed", "order-invariant", "duplicate")), reason
    assert "CLAIM_VIDEO_21" in str(reason)


def test_A_bidirectional_matcher_reports_the_reversed_direction(pipeline):
    """Direct unit assertion on the direction-invariant matcher itself."""
    original = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    seq = pipeline._compute_multi_hash_sequence(original)["phash"]
    ratio, direction = pipeline._bidirectional_sequence_match(
        list(reversed(seq)), seq, pipeline.phash_threshold
    )
    assert direction == "reversed"
    assert ratio >= fpmod.REVERSED_MATCH_RATIO_MIN, f"reversed match ratio {ratio}"


def test_A_bag_of_hashes_is_order_invariant(pipeline):
    """The order-invariant test also covers slicing and re-ordering."""
    original = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    seq = pipeline._compute_multi_hash_sequence(original)["phash"]
    shuffled = list(seq)
    np.random.default_rng(3).shuffle(shuffled)
    for variant in (list(reversed(seq)), shuffled, seq[3:] + seq[:3]):
        ratio = pipeline._bag_match_ratio(variant, seq, fpmod.BAG_MATCH_HAMMING_MAX)
        assert ratio >= BAG_MATCH_RATIO_MIN, f"bag ratio {ratio} for reordered clip"


def test_A_sampling_mismatch_no_longer_hides_a_reversal(pipeline):
    """Regression on the sampling failure mode."""
    original = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    stored = pipeline._compute_multi_hash_sequence(original[::2])["phash"]  # 6 frames
    current = pipeline._compute_multi_hash_sequence(list(reversed(original)))["phash"]
    ratio, direction = pipeline._bidirectional_sequence_match(
        current, stored, pipeline.phash_threshold
    )
    assert direction == "reversed"
    assert ratio >= fpmod.REVERSED_MATCH_RATIO_MIN


# ─────────────────────────────────────────────────────────────────────────────
# TEST B — Layer 2 must flag a near-duplicate / cross-angle re-shoot [Video 42]
# ─────────────────────────────────────────────────────────────────────────────

def test_B_cross_angle_reshoot_triggers_layer2(pipeline):
    """Video 42 is Video 41's vehicle from another angle and previously PASSED."""
    original = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    other_angle = angle_shifted_clip(original)

    history = [build_history_record(pipeline, original, "CLAIM_VIDEO_41")]
    passed, reason = pipeline.layer_2_perceptual_hashing(
        other_angle[0], history, sampled_frames=other_angle
    )

    assert passed is False, "Same vehicle from a different angle must fail Layer 2"
    assert "CLAIM_VIDEO_41" in str(reason)


def test_B_orb_signature_survives_viewpoint_change(pipeline):
    """Whole-frame hashes collapse under a viewpoint change; ORB must not."""
    original = phone_clip(8, seed=0)
    other_angle = angle_shifted_clip(original)

    sig_a = pipeline._compute_orb_signature(original)
    sig_b = pipeline._compute_orb_signature(other_angle)
    sig_unrelated = pipeline._compute_orb_signature(different_scene_clip(8))

    same_subject = pipeline._orb_match_ratio(sig_a, sig_b)
    unrelated = pipeline._orb_match_ratio(sig_a, sig_unrelated)

    assert same_subject >= fpmod.CROSS_ANGLE_ORB_MIN, f"ORB same-subject {same_subject}"
    assert same_subject > unrelated, (same_subject, unrelated)


def test_B_exact_duplicate_still_fails(pipeline):
    """The straightforward case must not regress while chasing the hard ones."""
    clip = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    history = [build_history_record(pipeline, clip, "CLAIM_ORIGINAL")]
    passed, reason = pipeline.layer_2_perceptual_hashing(
        clip[0], history, sampled_frames=clip
    )
    assert passed is False
    assert "CLAIM_ORIGINAL" in str(reason)


def test_B_unrelated_claim_passes_layer2(pipeline):
    """False-positive control: a genuinely new claim must clear Layer 2."""
    history = [build_history_record(pipeline, phone_clip(seed=0), "CLAIM_OTHER")]
    fresh = different_scene_clip(EVIDENCE_FRAME_COUNT)
    passed, reason = pipeline.layer_2_perceptual_hashing(
        fresh[0], history, sampled_frames=fresh
    )
    assert passed is True, f"Unrelated footage wrongly rejected: {reason}"


# ─────────────────────────────────────────────────────────────────────────────
# TEST C — Layer 3 screen detector: flag the grid, ignore the noise  [Video 43]
# ─────────────────────────────────────────────────────────────────────────────

def test_C_screen_detector_flags_synthetic_display_grid():
    """Video 43 (phone -> laptop panel) previously PASSED Layer 3."""
    frames = [screen_recorded_frame(i, shift=i * 5) for i in range(6)]
    passed, detail = detect_screen_rerecording(frames)

    assert passed is False, f"Screen re-recording not detected: {detail}"
    assert detail["error_code"] == "SCREEN_RECORDING_REJECTED"
    assert detail["evidence"]["moire_score"] >= MOIRE_SCORE_MIN
    assert detail["evidence"]["frames_with_symmetric_grid"] >= 3


def test_C_screen_detector_ignores_phone_sensor_noise():
    """The false-positive half of the same bug: ISO noise is not a pixel grid."""
    frames = phone_clip(6, seed=5)
    passed, detail = detect_screen_rerecording(frames)

    assert passed is True, f"Authentic phone footage wrongly flagged: {detail}"
    assert detail["evidence"]["moire_score"] < MOIRE_SCORE_MIN


def test_C_pure_gaussian_noise_produces_no_moire_peaks():
    """Flat-spectrum noise cannot produce isolated conjugate-symmetric peaks."""
    rng = np.random.default_rng(11)
    for sigma in (4.0, 12.0, 25.0):
        noise = np.clip(
            128 + rng.normal(0, sigma, (FRAME_H, FRAME_W, 3)), 0, 255
        ).astype(np.uint8)
        _ok, res = check_2d_fft_moire(noise)
        assert res["moire_score"] < MOIRE_SCORE_MIN, (sigma, res)


def test_C_periodic_physical_structure_is_not_a_screen():
    """A radiator grille is periodic too — coverage and orientation separate them."""
    frames = []
    for i in range(6):
        f = phone_frame(i, shift=i * 6).copy()
        for x in range(180, 440, 11):          # one orientation, one region only
            cv2.line(f, (x + i, 240), (x + i, 300), (60, 60, 65), 3)
        frames.append(f)
    passed, detail = detect_screen_rerecording(frames)
    assert passed is True, f"Vehicle grille misread as a display: {detail}"


def test_C_high_dpi_panel_without_moire_is_flagged():
    """Video 43 with the pixel grid aliased away: no harmonics to find at all.

    Every moiré-gated route passes this clip; it is caught by the refresh
    carrier's phase drifting independently of the camera's motion.
    """
    frames = [high_dpi_screen_frame(i) for i in range(8)]
    passed, detail = detect_screen_rerecording(frames)
    assert passed is False, f"Moiré-free display recording missed: {detail}"
    assert detail["evidence"]["trigger"] == "refresh_band_phase_drift"
    assert detail["evidence"]["moire_score"] < MOIRE_SCORE_MIN  # genuinely no grid


def test_C_striped_physical_panel_is_not_flagged():
    """Direct reproduction of the reported false-positive class (Bug 3).

    Ribbed flat panel + registration plate, near-planar and finely textured.
    """
    frames = [striped_flat_panel_frame(i) for i in range(8)]
    passed, detail = detect_screen_rerecording(frames)
    assert passed is True, f"Authentic ribbed flat panel rejected: {detail}"
    assert detail["evidence"]["p_planar"] >= 0.5, "fixture should be near-planar"
    assert detail["evidence"]["band_drift_score"] < fpmod.BAND_DRIFT_MIN


def test_C_band_drift_separates_display_from_scene_locked_texture():
    """The discriminator itself: is the carrier's phase locked to the scene?"""
    display_drift, d_detail = fpmod.check_refresh_band_drift(
        [high_dpi_screen_frame(i) for i in range(8)]
    )
    scene_drift, s_detail = fpmod.check_refresh_band_drift(
        [striped_flat_panel_frame(i) for i in range(8)]
    )
    assert display_drift >= fpmod.BAND_DRIFT_MIN, d_detail
    assert scene_drift < fpmod.BAND_DRIFT_MIN, s_detail
    assert d_detail["phase_residual_rad"] > s_detail["phase_residual_rad"]


def test_C_planarity_alone_can_never_reject():
    """Planar geometry is corroboration only — it was 50% of the old score."""
    frames = phone_clip(8, seed=5)
    _passed, detail = detect_screen_rerecording(frames)
    ev = detail["evidence"]
    # Whatever p_planar turns out to be, with no moiré and no drift the fused
    # score must stay below the rejection line.
    assert ev["screen_score"] < fpmod.SCREEN_COMBINED_MIN
    assert 0.10 * min(ev["p_planar"], 1.0) <= 0.10


def test_C_moire_score_separates_screen_from_phone():
    screen = check_2d_fft_moire(screen_recorded_frame(0))[1]
    phone = check_2d_fft_moire(phone_frame(0))[1]
    assert screen["moire_score"] > phone["moire_score"] + 0.35, (screen, phone)
    assert screen["orientations"] >= 2
    assert screen["coverage"] >= 0.6


# ─────────────────────────────────────────────────────────────────────────────
# TEST D — Layer 3 localized generative tampering          [Videos 33 and 34]
# ─────────────────────────────────────────────────────────────────────────────

def test_D_generative_smoothing_is_detected():
    """Video 33: skin/panel smoothing with metadata stripped, previously PASSED."""
    passed, detail = detect_localized_generative_tampering(smoothed_frame(0))
    assert passed is False, f"Generative smoothing missed: {detail}"
    assert detail["error_code"] == "GENERATIVE_TAMPERING_REJECTED"
    assert detail["verdict"] == "SYNTHETIC_NOISE_FLOOR_DEFICIT"


def test_D_inpainted_scratches_are_detected():
    """Video 34: digitally added scratches, metadata stripped, previously PASSED."""
    passed, detail = detect_localized_generative_tampering(scratched_frame(0))
    assert passed is False, f"Inpainted scratch patch missed: {detail}"
    assert detail["error_code"] == "GENERATIVE_TAMPERING_REJECTED"
    assert detail["verdict"] == "LOCALIZED_RECOMPRESSION_ANOMALY"


@pytest.mark.parametrize("jpeg_q", [45, 60, 75, 92])
def test_D_authentic_frames_survive_any_compression_level(jpeg_q):
    """A whole-frame re-encode is provenance, not a local edit."""
    passed, detail = detect_localized_generative_tampering(phone_frame(2, jpeg_q=jpeg_q))
    assert passed is True, f"Authentic q{jpeg_q} frame flagged: {detail}"


def test_D_temporal_overlay_detector_flags_added_content():
    """Video 34 through a video export: motion compensation is the signal that
    survives the final encode, which erases the local recompression mismatch."""
    frames = [scratched_frame(i, shift=i * 7) for i in range(EVIDENCE_FRAME_COUNT)]
    passed, detail = fpmod.detect_temporal_overlay_inconsistency(frames)
    assert passed is False, f"Added overlay content missed: {detail}"
    assert detail["verdict"] == "TEMPORAL_OVERLAY_INCONSISTENCY"
    assert detail["persistent_blocks"] >= 4


def test_D_temporal_overlay_detector_clears_authentic_motion():
    """A handheld pan over a rigid scene must compensate cleanly."""
    passed, detail = fpmod.detect_temporal_overlay_inconsistency(
        phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    )
    assert passed is True, f"Authentic camera motion flagged: {detail}"
    assert detail["persistent_blocks"] == 0


def test_D_temporal_overlay_detector_abstains_without_a_global_model():
    """Unrelated frame-to-frame content yields no reliable model; abstain."""
    passed, detail = fpmod.detect_temporal_overlay_inconsistency(
        different_scene_clip(6) + phone_clip(6, seed=3)
    )
    assert passed is True, detail


def test_D_flat_and_blown_out_regions_are_not_smoothing():
    """Sky keeps its noise floor; clipped highlights are excluded by design."""
    flat = phone_frame(4).copy()
    flat[:180, :] = np.clip(
        np.full((180, FRAME_W, 3), 205, np.float32)
        + np.random.default_rng(2).normal(0, 9, (180, FRAME_W, 3)),
        0, 255,
    ).astype(np.uint8)
    assert detect_localized_generative_tampering(flat)[0] is True

    blown = phone_frame(4).copy()
    blown[60:240, 320:600] = 255
    assert detect_localized_generative_tampering(blown)[0] is True


# ─────────────────────────────────────────────────────────────────────────────
# TEST E — Layer 4 mandatory face gate                     [Videos 21 and 41]
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def strict_face_gate(monkeypatch):
    """Enforce the face gate: no face means rejection."""
    monkeypatch.setattr(fpmod, "FACE_GATE_ENFORCED", True)


def test_E_zero_face_video_abstains_when_gate_not_enforced(pipeline):
    """With the gate not enforced, a vehicle-only clip abstains and passes."""
    frames = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    passed, detail = pipeline.layer_4_face_presence_gate(frames)
    assert passed is True, detail
    assert detail["face_count"] == 0
    assert detail["status"] == "SKIPPED"

    passed, diag = pipeline.layer_4_deepfake_face_liveness(frames)
    assert passed is True, diag
    assert pipeline.layer_4_face_presence_gate([])[0] is True
    assert pipeline.layer_4_deepfake_face_liveness([])[0] is True


def test_E_zero_face_video_is_hard_rejected(pipeline, strict_face_gate):
    """Strict mode: Videos 21 and 41 (vehicles only) must fail Layer 4."""
    frames = phone_clip(EVIDENCE_FRAME_COUNT, seed=0)
    passed, detail = pipeline.layer_4_face_presence_gate(frames)

    assert passed is False, "A vehicle-only clip must fail the mandatory face gate"
    assert detail["error_code"] == FACE_ABSENT_ERROR_CODE == "REJECTED_NO_FACE_DETECTED"
    assert detail["face_count"] == 0


def test_E_empty_frame_list_is_rejected_not_abstained(pipeline, strict_face_gate):
    passed, detail = pipeline.layer_4_face_presence_gate([])
    assert passed is False
    assert detail["error_code"] == FACE_ABSENT_ERROR_CODE


def test_E_deepfake_layer_no_longer_passes_a_faceless_clip(pipeline, strict_face_gate):
    """Strict mode: the old code returned PASSED from three no-face branches."""
    passed, diag = pipeline.layer_4_deepfake_face_liveness(phone_clip(4, seed=0))
    assert passed is False
    assert isinstance(diag, dict)
    assert diag["error_code"] == FACE_ABSENT_ERROR_CODE

    passed_empty, diag_empty = pipeline.layer_4_deepfake_face_liveness([])
    assert passed_empty is False
    assert diag_empty["error_code"] == FACE_ABSENT_ERROR_CODE


def test_E_undersized_face_is_rejected_not_abstained(pipeline, monkeypatch, strict_face_gate):
    """'Too small to analyse' used to return PASSED — a silent second bypass."""
    frame = skin_face_frame()
    monkeypatch.setattr(
        AivalaFraudPipeline, "_detect_faces", lambda self, f: [(290, 200, 50, 60)]
    )
    passed, diag = pipeline.layer_4_deepfake_face_liveness([frame] * 3)
    assert passed is False
    assert isinstance(diag, dict)
    assert diag["error_code"] == FACE_ABSENT_ERROR_CODE


def test_E_qualifying_face_passes_the_gate(pipeline, monkeypatch):
    """Positive control: the gate must not reject evidence that does have a face."""
    frame = skin_face_frame()
    monkeypatch.setattr(
        AivalaFraudPipeline, "_detect_faces", lambda self, f: [(250, 150, 140, 180)]
    )
    passed, detail = pipeline.layer_4_face_presence_gate([frame] * 4)
    assert passed is True, detail
    assert detail["face_count"] == 4
    assert detail["frames_with_face"] == 4


def test_E_missing_detector_is_infrastructure_failure_not_fraud(pipeline, monkeypatch, strict_face_gate):
    """A missing model file must never be reported to a claimant as fraud.

    The ONNX weights are not committed to the repository, so a fresh checkout
    silently degrades to Haar cascades. A strict gate on top of a weak detector
    would reject legitimate claimants filmed in profile or poor light. When no
    DNN detector is installed the gate reports a retryable infrastructure
    failure instead — `main.py` routes any `FORENSIC_ENGINE*` code to a 503.
    """
    monkeypatch.setattr(
        AivalaFraudPipeline,
        "face_detector_capability",
        lambda self: {
            "yunet": False, "ultraface": False, "mtcnn": False, "retinaface": False,
            "haar_cascade": True, "dnn_available": False, "any_available": True,
            "models_dir": "/nonexistent",
        },
    )
    passed, detail = pipeline.layer_4_face_presence_gate(phone_clip(4, seed=0))
    assert passed is False
    assert detail["error_code"] == "FORENSIC_ENGINE_FACE_DETECTOR_UNAVAILABLE"
    assert detail["error_code"] != FACE_ABSENT_ERROR_CODE
    assert detail["error_code"].startswith("FORENSIC_ENGINE"), "must route to a 503"


def test_E_capable_detector_still_yields_a_fraud_rejection(pipeline, strict_face_gate):
    """With a DNN detector present, a faceless clip is a genuine rejection."""
    capability = pipeline.face_detector_capability()
    if not capability["dnn_available"]:
        pytest.skip("no DNN face detector installed in this environment")
    passed, detail = pipeline.layer_4_face_presence_gate(phone_clip(4, seed=0))
    assert passed is False
    assert detail["error_code"] == FACE_ABSENT_ERROR_CODE


def test_E_detector_capability_reports_something_usable(pipeline):
    cap = pipeline.face_detector_capability()
    assert cap["any_available"] is True, (
        "no face detector at all is available; Layer 4 cannot function"
    )


def test_E_face_gate_enforcement_flag_default():
    """Default no-face behaviour is to abstain."""
    assert fpmod.FACE_GATE_ENFORCED is False


# ─────────────────────────────────────────────────────────────────────────────
# End-to-end waterfall assertions through run_5_layer_audit
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def isolated_db(tmp_path_factory):
    """Point the module's DB helpers at a throwaway file."""
    db = tmp_path_factory.mktemp("aivala-db") / "test_security.sqlite3"
    os.environ["AIVALA_SECURITY_DB"] = str(db)
    fpmod.DB_PATH = db
    fpmod.DATA_DIR = db.parent
    return db


def _audit(pipeline, tmp_path, name, frames, history=None):
    path = write_video(tmp_path / f"{name}.mp4", frames)
    return pipeline.run_5_layer_audit(str(path), history or [])


def test_e2e_video21_vehicle_only_fails_at_layer_4(pipeline, tmp_path, isolated_db, strict_face_gate):
    result = _audit(pipeline, tmp_path, "video21", phone_clip(seed=0))
    assert result["passed"] is False
    assert result["failed_layer"] == 4
    assert result["error_code"] == FACE_ABSENT_ERROR_CODE
    stages = result["security_pipeline"]
    assert stages["stage1_exif"]["status"] == "PASSED"
    assert stages["stage2_phash"]["status"] == "PASSED"
    assert stages["stage3_ela"]["status"] == "PASSED"
    assert stages["stage4_deepfake"]["status"] == "FAILED"
    # Waterfall: nothing after the failing layer may be evaluated.
    assert stages["stage5_reverse_search"]["status"] == "SKIPPED"


def test_e2e_video27_reversed_fails_at_layer_2(pipeline, tmp_path, isolated_db):
    original = phone_clip(seed=0)
    history = [build_history_record(pipeline, original, "CLAIM_VIDEO_21")]
    result = _audit(
        pipeline, tmp_path, "video27", list(reversed(original)), history=history
    )
    assert result["passed"] is False
    assert result["failed_layer"] == 2
    assert result["security_pipeline"]["stage3_ela"]["status"] == "SKIPPED"


def test_e2e_video27_reversed_separate_file_is_caught(pipeline, tmp_path, isolated_db):
    """The faithful Video 21 / 27 pairing: two independently encoded files.

    Video 27 is a separate file, so its keyframes are sampled on its own grid
    and re-encoded — none of them is bit-identical to a stored frame of Video
    21, and the clip has real rotation/zoom so every frame's hash differs.
    This is the case the old 12-vs-8 sampling mismatch hid.
    """
    base = [fast_motion_frame(i) for i in range(40)]
    v21 = write_video(tmp_path / "v21.mp4", base)
    v27 = write_video(tmp_path / "v27.mp4", list(reversed(base)))

    stored = pipeline._extract_frames_from_video(str(v21))
    history = [build_history_record(pipeline, stored, "CLAIM_VIDEO_21")]

    current = pipeline._extract_frames_from_video(str(v27))
    passed, reason = pipeline.layer_2_perceptual_hashing(
        str(v27), history, sampled_frames=current
    )
    assert passed is False, "Re-encoded reversed file must still fail Layer 2"
    assert "CLAIM_VIDEO_21" in str(reason)


def test_e2e_video42_cross_angle_fails_at_layer_2(pipeline, tmp_path, isolated_db):
    original = phone_clip(seed=0)
    history = [build_history_record(pipeline, original, "CLAIM_VIDEO_41")]
    result = _audit(
        pipeline, tmp_path, "video42", angle_shifted_clip(original), history=history
    )
    assert result["passed"] is False
    assert result["failed_layer"] == 2


def test_e2e_video43_screen_recording_fails_at_layer_3(pipeline, tmp_path, isolated_db):
    frames = [screen_recorded_frame(i, shift=i * 5) for i in range(EVIDENCE_FRAME_COUNT)]
    result = _audit(pipeline, tmp_path, "video43", frames)
    assert result["passed"] is False
    assert result["failed_layer"] == 3
    assert result["error_code"] == "SCREEN_RECORDING_REJECTED"
    assert result["security_pipeline"]["stage4_deepfake"]["status"] == "SKIPPED"


def test_e2e_video33_smoothed_fails_at_layer_3(pipeline, tmp_path, isolated_db):
    frames = [smoothed_frame(i, shift=i * 7) for i in range(EVIDENCE_FRAME_COUNT)]
    result = _audit(pipeline, tmp_path, "video33", frames)
    assert result["passed"] is False
    assert result["failed_layer"] == 3
    assert result["error_code"] == "GENERATIVE_TAMPERING_REJECTED"


def test_e2e_video34_scratches_fail_at_layer_3(pipeline, tmp_path, isolated_db):
    frames = [scratched_frame(i, shift=i * 7) for i in range(EVIDENCE_FRAME_COUNT)]
    result = _audit(pipeline, tmp_path, "video34", frames)
    assert result["passed"] is False
    assert result["failed_layer"] == 3
    assert result["error_code"] == "GENERATIVE_TAMPERING_REJECTED"


def test_e2e_authentic_clip_reaches_the_face_gate(pipeline, tmp_path, isolated_db):
    """Layers 1-3 must not reject authentic handheld footage.

    The clip has no face, which Layer 4 now tolerates, so it must not fail at
    or before Layer 4.
    """
    result = _audit(pipeline, tmp_path, "authentic", phone_clip(seed=21))
    assert result.get("failed_layer") not in (1, 2, 3, 4), result.get("reason")
    for stage in ("stage1_exif", "stage2_phash", "stage3_ela", "stage4_deepfake"):
        assert result["security_pipeline"][stage]["status"] == "PASSED", stage


def test_e2e_fingerprint_roundtrip_matches_audit_sampling(pipeline, tmp_path, isolated_db):
    """A stored fingerprint must be directly comparable with an audit sample."""
    path = write_video(tmp_path / "roundtrip.mp4", phone_clip(seed=0))
    fp = fpmod.fingerprint_video(str(path))
    assert len(fp["phash_seq"]) == FINGERPRINT_FRAME_COUNT
    assert fp["chroma_sig"] and len(fp["chroma_sig"]) == 128
    assert fp["orb_sig"]

    fpmod.store_fingerprint("CLAIM_RT", fp)
    records = fpmod.get_all_historical_fingerprints()
    stored = next(r for r in records if r["claim_id"] == "CLAIM_RT")
    assert len(stored["phash_seq"]) == FINGERPRINT_FRAME_COUNT
    assert stored["chroma_sig"] and stored["orb_sig"]

    # Re-submitting the same evidence must now be caught from the DB record.
    frames = pipeline._extract_frames_from_video(str(path))
    passed, reason = pipeline.layer_2_perceptual_hashing(
        str(path), records, sampled_frames=frames
    )
    assert passed is False, f"Re-submitted evidence not caught: {reason}"


# ─────────────────────────────────────────────────────────────────────────────
# TEST F — Layer 5 vehicle registration & policyholder validation
# ─────────────────────────────────────────────────────────────────────────────

def test_layer5_matching_registration_passes(pipeline):
    """Registered owner matching policyholder name passes Layer 5."""
    passed, detail = pipeline.layer_5_registration_validation_hook(
        "dummy.mp4",
        vehicle_number="MH-12-AB-1234",
        policyholder_name="Rahul Sharma",
    )
    assert passed is True
    assert detail["status"] == "PASSED"
    assert detail["evidence"]["plate_normalised"] == "MH12AB1234"


def test_layer5_name_mismatch_fails(pipeline):
    """Mismatching policyholder name is rejected at Layer 5."""
    passed, detail = pipeline.layer_5_registration_validation_hook(
        "dummy.mp4",
        vehicle_number="MH-12-AB-1234",
        policyholder_name="Fraudulent Claimant",
    )
    assert passed is False
    assert detail["status"] == "FAILED"
    assert detail["error_code"] == "REGISTRATION_NAME_MISMATCH"


def test_layer5_unknown_plate_fails(pipeline):
    """Unregistered plate number is rejected at Layer 5."""
    passed, detail = pipeline.layer_5_registration_validation_hook(
        "dummy.mp4",
        vehicle_number="XX-99-ZZ-0000",
        policyholder_name="Rahul Sharma",
    )
    assert passed is False
    assert detail["status"] == "FAILED"
    assert detail["error_code"] == "REGISTRATION_NOT_FOUND"


def test_layer5_missing_details_skips(pipeline):
    """When plate or name is omitted, Layer 5 gracefully skips without error."""
    passed, detail = pipeline.layer_5_registration_validation_hook(
        "dummy.mp4",
        vehicle_number=None,
        policyholder_name=None,
    )
    assert passed is True
    assert detail["status"] == "SKIPPED"



def test_layer5_passes_if_any_name_matches(pipeline):
    """Typed name wrong but account name right (or vice versa) still passes."""
    for primary, alternates in (
        ("Wrong Person", ["Rahul Sharma"]),
        ("Rahul Sharma", ["Wrong Person"]),
        ("", ["Rahul Sharma"]),
    ):
        passed, detail = pipeline.layer_5_registration_validation_hook(
            "dummy.mp4",
            vehicle_number="MH12AB1234",
            policyholder_name=primary,
            alternate_names=alternates,
        )
        assert passed is True, (primary, alternates, detail)
        assert detail["evidence"]["policyholder_name"] == "Rahul Sharma"


def test_layer5_fails_if_no_name_matches(pipeline):
    passed, detail = pipeline.layer_5_registration_validation_hook(
        "dummy.mp4",
        vehicle_number="MH12AB1234",
        policyholder_name="Wrong Person",
        alternate_names=["Another Wrong", "wrong person"],
    )
    assert passed is False
    assert detail["error_code"] == "REGISTRATION_NAME_MISMATCH"
