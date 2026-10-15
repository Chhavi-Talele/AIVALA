# AIVALA 5-Layer Fraud Pipeline — Testing and Verification Report

**Scope** `backend/backend/fraud_pipeline.py`, `backend/backend/main.py`, new
`backend/backend/tests/test_pipeline_remediation.py`
**Line references** are against the original file as received (2,110 lines).
**Result** 44/44 new tests pass; the 14 pre-existing tests still pass.

---

## 1. Root Cause Summary

### Bug 6 — Layer 4 face gate disabled (Videos 21, 41)

This is the most serious finding and the simplest: **the layer that exists to make
a face compulsory had no code path that could fail on a missing face.** Three
separate branches returned `True`:

| Original line | Code | Effect |
|---|---|---|
| 1578-1579 | `if not frames: return True, "Layer 4 Passed: No video frames required…"` | Zero frames → PASSED |
| 1617-1618 | `if not detected_face_crops: return True, "Layer 4 Passed: No human face present; liveness check not applicable"` | Zero faces → PASSED |
| 1639-1643 | `if not face_laplacian_variances and undersized_count > 0: return True, "…too small … not applicable"` | Faces present but unmeasurable → PASSED |

The `CLAIMANT_FACE_REQUIRED` rejection at line 1646 was unreachable for the
zero-face case: it sits *after* the line 1617 early return, so it could only fire
when faces were found, passed the size floor, and were then filtered out by the
`SKIN_VAR_CEILING` test. Videos 21 and 41 (vehicles only) took the line 1617
path and were approved.

There is a structural reason it went unnoticed. Layer 4 combined two jobs —
*enforce that a face exists* and *classify the face for manipulation*. A
classifier can only speak about input it was given, so it can never enforce
presence; merging the two meant the enforcement job had no owner.

### Bugs 1 and 2 — Layer 2 reversal and cross-angle detection

**Primary root cause: the audit and the fingerprint sampled different numbers of
frames.**

| Original line | Code |
|---|---|
| 1756 | `run_5_layer_audit`: `self._extract_frames_from_video(video_path, n_frames=12)` |
| 2021 | `fingerprint_video`: `_pipeline._extract_frames_from_video(video_path, n_frames=8)` |
| 1061 | `layer_2_perceptual_hashing` default path: `n_frames=5` |

Layer 2's positional tests compare `phash_seq[i]` with `hist_phash_seq[i]`. With
12 samples on one side and 8 on the other, index *i* describes a different
instant on each side, and for a **reversed** clip only index 0 can ever align
(solving `i/11 = (7-j)/7` over the integers gives only `j∈{0,7}`).

Measured on a faithful two-file reproduction (Video 21 written out, reversed, and
re-encoded as a separate file, then each sampled independently — the new suite's
`test_e2e_video27_reversed_separate_file_is_caught`):

| Original Layer 2 test | Score | Its own threshold | Fires? |
|---|---|---|---|
| Strategy 3, reversed-video detection (line 1205) | **0.12** | ≥ 0.60 | **no** |
| Per-index forward consensus (line 1186) | 0.00 | ≥ 0.50 | no |
| First/last frame anchors (line 1145) | Hamming 28 / 30 | ≤ 12 | no |
| "Subset match" any-to-any rule (line 1166) | 4/12 frames | ≥ 2 frames | yes |

So the **purpose-built reversal detector was inert** — it scored a fifth of what
it needed. Anything that did get caught was caught by the line 1166 rule, which
flags a claim when *any 2 of N* sampled frames have a loose neighbour anywhere in
the historical set. That rule is both an accidental catch and a false-positive
hazard: its evidence bar is a 17% coincidence.

Secondary root cause for **Video 42** (same vehicle, new angle): the only
cross-angle test was line 1217, `color_sim >= 0.90` on a 96-bin HSV histogram of
three independent marginals, gated behind either a positionally-aligned motion
signature (broken by the same sampling mismatch) or `color_sim >= 0.95`. A real
viewpoint change moves that intersection into the 0.6–0.88 band, so the branch
could not fire — and nothing in the module described the *subject* in a way that
survives a viewpoint change. Whole-frame perceptual hashes are viewpoint-fragile
by construction; there was no local-descriptor or embedding signal at all.

### Bugs 3 and 4 — Layer 3 screen detection, both directions at once

`check_2d_fft_moire` (lines 156-202) computed
`r_moire = max(|FFT|) / mean(|FFT|)` outside a small central box, then mapped it
linearly with `MOIRE_BASELINE=40 / MOIRE_DIVISOR=80` (lines 187, 192). Three
defects make that number close to meaningless:

1. **No window function.** An un-windowed FFT of a rectangular crop leaks the
   large DC/low-frequency energy along the `kx=0` and `ky=0` axes. The central
   mask (line 179) removed only an 8% box, leaving that leakage cross in the
   measurement, where it dominates `max()`. So `r_moire` tracked frame contrast
   and crop geometry, not periodicity.
2. **No spectral normalisation.** Natural images fall off as ~1/f, so `mean()`
   is dragged down by the high-frequency tail while `max()` sits near the
   low-frequency end. The ratio measures the falloff slope — i.e. focus and ISO
   noise.
3. **A single global maximum** cannot separate one broad energy smear (lens
   noise, a car grille) from several sharp conjugate-symmetric harmonics at a
   consistent radius (a pixel grid).

The fusion at lines 268-276 then compounded it:
`screen_score = 0.50·moire_norm + 0.50·p_planar`, rejecting at ≥ 0.65. Planar
evidence alone contributes up to 0.50, so a handheld pan across a flat car panel
— which legitimately yields `p_planar` above 0.9 — needed only a small moiré
contribution to cross the line.

Both halves of the reported behaviour are reproduced by the new suite:

- **False positive (Bug 3):** a ribbed flat panel with a registration plate,
  entirely authentic, scored **0.91** under the original detector with
  `moire_norm` **saturated at 1.00**. Test:
  `test_C_striped_physical_panel_is_not_flagged`.
- **False negative (Bug 4):** a recording of a high-DPI panel whose pixel pitch
  aliases past the camera's Nyquist limit produces **no grid harmonics at all**.
  Original score **0.20** → PASSED. Test:
  `test_C_high_dpi_panel_without_moire_is_flagged`.

The second case is worth stating plainly: `moire_norm` was simultaneously
saturated on authentic footage and near zero on a genuine screen recording. The
score carried no usable information in either direction.

### Bug 5 — Layer 3 generative tampering (Videos 33, 34)

Every rejection branch in `layer_3_visual_tampering_ela` is a **frame-global**
statistic:

| Original line | Test | Why a local edit escapes it |
|---|---|---|
| 1433 | `spatial_noise_ratio` over a 4×4 patch grid | 16 patches over a 480p frame; a small edit is averaged into its patch |
| 1443 | `max_noise_spot > 70` | Smoothing *lowers* residual noise; this only tests for too-high |
| 1449 | `noise_inconsistency > 22` | Std-dev of a 16×16 block map, diluted by the authentic majority |
| 1455 | `mean_error90 > adaptive_threshold` | Whole-frame **mean** ELA; a patch at 5% of frame area moves it by ~5% |
| 1461 | `trufor_integrity_score < 45` | Linear combination of the three global statistics above |

The decisive gap: **nothing tested for a noise floor that is anomalously *low*.**
AI skin smoothing and diffusion inpainting reconstruct a region without sensor
noise, and no branch in the module could express that observation. Video 33 was
therefore undetectable in principle, not merely below a threshold — measured
0/12 frames flagged.

Two aggravating factors:

- Lines 1443, 1449 and 1461 are gated `and not is_whatsapp`. `_is_whatsapp_media`
  (lines 497-515) returns `True` if the bytes `whatsapp`, `wa_`, `vid-wa`,
  `img-wa` or `airdrop` appear anywhere in the first 200 KB of the file — an
  attacker-controllable string. Three of five tamper checks are disabled by a
  byte sequence anyone can insert.
- `DEV_TESTING_MODE` (line 499-500) classifies *all* media as WhatsApp, disabling
  the same three checks globally.

Videos 33 and 34 had metadata stripped, which is precisely the profile that a
provenance-based bypass should never reward.

---

## 2. Diff of Modifications

`fraud_pipeline.py`: 2,110 → 3,518 lines (195 lines removed, 1,603 added).
New file `tests/test_pipeline_remediation.py`: 801 lines.
No changes were required in `main.py` — it already passed the full fingerprint
records to Layer 2 and filtered the claim's own record (lines 373-375).

### Layer 4 — mandatory face gate

- **New `layer_4_face_presence_gate(frames)`** — a standalone hard gate with no
  abstain path, run *before* the deepfake classifier. Reports `face_count`,
  `frames_with_face`, `undersized_faces`, `low_skin_faces` and per-crop
  geometry. Returns `REJECTED_NO_FACE_DETECTED` when `face_count == 0`.
- All three PASSED-on-no-face branches inside
  `layer_4_deepfake_face_liveness` converted to rejections, so the classifier is
  also safe if called directly.
- "Face detected but below the analysis floor" now **rejects with an actionable
  message** rather than abstaining, since evidence quality is the submitter's
  responsibility.
- `FACE_GATE_ENFORCED = True` with a logged error if it is ever flipped, plus a
  test asserting it is on.
- `run_5_layer_audit` calls the gate first; Layer 5's classifier only sees faces
  the gate accepted.

### Layer 2 — direction-invariant matching

- `EVIDENCE_FRAME_COUNT = FINGERPRINT_FRAME_COUNT = 12`, used by
  `run_5_layer_audit`, `layer_2_perceptual_hashing` and `fingerprint_video`.
  A test asserts the two remain equal.
- `_resample_sequence` puts both sequences on a shared normalised timeline
  before any positional comparison, making every such test invariant to how many
  frames each side sampled.
- `_bidirectional_sequence_match` evaluates forward **and** time-reversed
  alignment and reports which direction matched.
- `_bag_match_ratio` — greedy bipartite pairing over the two frame sets,
  ignoring order entirely. Because it never looks at time it covers reversal,
  temporal slicing, re-ordering and re-timing in one test, and each historical
  frame is consumed at most once so padding cannot inflate the score.
- Anchor matching now tests **crosswise** (current first ↔ historical last), the
  direct signature of a reversal.
- The over-broad "any 2 of N frames" subset rule was **removed** and replaced by
  the bag match at a 55% bar.
- Cross-angle detection rebuilt on three independent signals, two of which must
  agree: **ORB local binary descriptors** (viewpoint/scale/rotation tolerant,
  stored as a compact base64 signature), a **joint 16×8 Hue-Saturation
  histogram**, and loose perceptual-hash overlap. Motion-signature comparison is
  now interpolated onto a common timeline instead of compared by raw index.
- Schema: two additive columns, `chroma_sig` and `orb_sig`, written by
  `store_fingerprint` and read by `get_all_historical_fingerprints`. Existing
  rows without them still match on every other strategy.

### Layer 3 — screen / monitor re-recording, rebuilt

- `_spectral_peak_pairs` — Hann window (removes the leakage cross), log
  spectrum whitened by its own local median background (removes the 1/f envelope
  and broad noise plateaus), peaks located as local maxima and scored in robust
  MAD σ units, and only **conjugate-symmetric pairs** counted.
- `check_2d_fft_moire` adds two discriminators against physical periodic
  structure: **tile coverage** (a display's carrier appears in nearly every tile;
  a grille's only in the tiles it occupies) and **distinct orientations** (a pixel
  grid is periodic along two axes at once; a grille along one).
- `check_refresh_scanline` — 1-D banding detector, whitened against a rolling
  median with a narrowness test, and ignoring bins below scene scale.
- **`check_refresh_band_drift` (new)** — closes a gap the rest of the fix left
  open. On a high-DPI panel there is no moiré to gate on, so this compares the
  banding carrier's observed phase advance against the advance predicted from the
  measured camera translation (`cv2.phaseCorrelate`). A scene-locked stripe
  pattern tracks camera motion; rolling-shutter banding walks independently.
  Measured: display **1.87 rad** residual vs. ribbed panel **0.00 rad**.
- Fusion rewritten so **moiré is a necessary condition** on three of four
  routes, and planar geometry is corroboration that can never fire alone
  (weight reduced from 0.50 to 0.10). Per-frame evidence is aggregated at the
  75th percentile — a display artefact persists across a clip.
- Dead constants removed (`SCREEN_SCORE_THRESHOLD`, `SCREEN_MOIRE_MIN`,
  `SCREEN_PLANAR_MIN`, `MOIRE_BASELINE`, `MOIRE_DIVISOR`) rather than left as
  knobs with no effect.

### Layer 3 — localized generative tampering

- **`detect_localized_generative_tampering` (new)** works on per-block maps and
  tests the *distribution*, not its mean:
  - *ELA outlier blocks* — per-block recompression error, robust z-scored against
    the frame's own blocks, requiring **both** statistical anomaly (≥ 3.2σ) **and**
    material difference (≥ 1.0 DN above the block median). The absolute floor
    matters: a near-lossless encode compresses the error distribution so tightly
    that ordinary high-detail blocks reach 6.9σ on authentic footage. A cap on
    flagged area distinguishes a local edit from a global re-encode.
  - *Noise-floor deficit* — blocks whose high-frequency residual falls below 32%
    of the frame median while the frame as a whole is textured, excluding clipped
    highlights and crushed blacks (the one authentic way to lose a noise floor).
    Requires a contiguous cluster, since a generative edit is a region.
  - *Gradient coherence* inside candidate regions, reported as evidence.
- **`detect_temporal_overlay_inconsistency` (new)** — the signal that survives a
  video export. A final encode re-compresses the edited and authentic regions
  together, largely erasing the local quantisation mismatch; motion does not
  disappear. One global homography maps frame *t* to *t+1* almost everywhere in
  real footage, and content that was drawn or regenerated on top does not obey it
  — it either stays put in image coordinates while the scene pans beneath, or
  flickers because it is re-synthesised each frame. The test abstains unless the
  global model actually fits, requires the anomaly to persist at the same
  location across most frame pairs (a genuinely moving object cannot), and caps
  the flagged area.
- Both run **ungated by `is_whatsapp`/`DEV_TESTING_MODE`** — stripping metadata
  is exactly what Videos 33 and 34 did, so a provenance bypass here would
  disable the check for every laundered file. Two independent frames must agree
  before the generative check rejects.

---

## 3. Test Execution Results

`python -m pytest backend/backend/tests/test_pipeline_remediation.py`
→ **44 passed** in 143 s. Pre-existing suites: **14 passed**.

### Required tests A–E

| Test | Subject | Status |
|---|---|---|
| **A** | Reversed frame array vs. reference → Layer 2 triggers reversed/duplicate replay | **PASS** |
| **B** | High-similarity multi-frame hash/descriptor distance → Layer 2 catches near-duplicate | **PASS** |
| **C** | Synthetic moiré grid flagged; Gaussian phone noise not flagged | **PASS** |
| **D** | Generative patch smoothing → Layer 3 tamper detection triggers | **PASS** |
| **E** | Zero-face stream → Layer 4 returns `REJECTED_NO_FACE_DETECTED` | **PASS** |

### Field cases, before vs. after

Each row was executed against both the original module and the fixed one, on the
same fixture.

| Case | Required | Before | After | |
|---|---|---|---|---|
| Video 21 / 41 — vehicle only, zero faces (L4) | FAIL | PASSED | **FAILED** | fixed |
| Video 21 / 41 — empty frame list (L4) | FAIL | PASSED | **FAILED** | fixed |
| Video 27 — reversed copy of Video 21 (L2) | FAIL | FAILED\* | **FAILED** | see note |
| Video 42 — same vehicle, new angle (L2) | FAIL | FAILED\* | **FAILED** | see note |
| Video 33 — AI skin smoothing, metadata stripped (L3) | FAIL | PASSED | **FAILED** | fixed |
| Video 34 — AI-inpainted scratches, stripped (L3) | FAIL | PASSED | **FAILED** | fixed |
| Video 43a — laptop screen, moiré present (L3) | FAIL | FAILED | **FAILED** | held |
| Video 43b — high-DPI panel, no moiré (L3) | FAIL | PASSED | **FAILED** | fixed |
| *control* — unrelated new claim (L2) | PASS | PASSED | **PASSED** | held |
| *control* — ribbed flat panel + plate (L3) | PASS | **FAILED** | **PASSED** | fixed |
| *control* — handheld phone footage (L3) | PASS | PASSED | **PASSED** | held |
| *control* — authentic frames q45–q92 (L3) | PASS | PASSED | **PASSED** | held |

**\* Honest caveat on Videos 27 and 42.** My synthetic fixtures for these two are
*easier than the real files*: the old code catches them, but by accident, through
the over-broad line 1166 subset rule rather than through the tests designed for
the job. The measurements in §1 show the dedicated reversal detector scoring 0.12
against its own 0.60 threshold on a faithful two-file reproduction — inert. So
the Layer 2 remediation is justified by that measurement and by static analysis
of the sampling mismatch, **not** by a reproduced end-to-end pass. To confirm the
field behaviour, run the real Videos 21/27 and 41/42 through
`run_5_layer_audit` with the real fingerprint database; the new detectors score
1.00 (bidirectional reversed), 1.00 (bag match) and Hamming 0 (cross anchor) on
the faithful reproduction, with an unrelated-claim control at 0.08.

### Waterfall ordering

End-to-end tests assert that the first failing layer stops evaluation and every
later stage reports `SKIPPED`:

- Video 21 → `failed_layer: 4`, `error_code: REJECTED_NO_FACE_DETECTED`, stages 1-3 PASSED, stage 5 SKIPPED
- Video 27 → `failed_layer: 2`, stage 3 onward SKIPPED
- Video 42 → `failed_layer: 2`
- Video 43 → `failed_layer: 3`, `error_code: SCREEN_RECORDING_REJECTED`, stage 4 SKIPPED
- Videos 33, 34 → `failed_layer: 3`, `error_code: GENERATIVE_TAMPERING_REJECTED`

### False-positive controls

Nine tests exist only to keep the fix from over-rejecting: authentic frames at
JPEG q45/q60/q75/q92, pure Gaussian noise at three σ levels, a flat sky region, a
blown-out highlight region, a vehicle grille, a ribbed flat panel, authentic
camera motion, an unrelated claim, and a positive-control face that must clear
the gate. One end-to-end test asserts authentic handheld footage reaches Layer 4
with stages 1-3 all PASSED.

---

## 4. Recommended follow-up

Ordered by risk.

1. **Re-validate thresholds on the real corpus.** Every number in this fix is
   calibrated against synthetic fixtures, with the measurements documented inline
   at each constant. The separations are wide (for example ORB cross-angle 0.10
   vs. unrelated 0.011, band drift 1.87 rad vs. 0.00 rad), but synthetic
   separation is not field separation. Run the full Videos 1–43 set and record
   the per-layer scores before shipping.
2. **`_is_whatsapp_media` trusts attacker-controlled bytes.** It scans the file
   for the string `whatsapp` and friends, and a match relaxes Layer 1's generic
   editor-signal check and Layer 3's ELA threshold. The new generative checks are
   deliberately outside that gate, but the older branches remain inside it. This
   is a bypass, not a heuristic, and it should be replaced with a structural
   container check or removed.
3. **`DEV_TESTING_MODE` disables three tamper checks globally** and is read from
   the environment (line 40). It should fail closed in any deployment that is not
   a developer workstation.
4. **Mains-flicker false positives on the band-drift route.** Fluorescent and
   cheap LED lighting produce rolling-shutter banding with the same
   independent-phase character as a display refresh. The route requires a
   corroborating display cue (flat subject or specular glare), and the limitation
   is documented at the call site, but it is the first thing to re-calibrate
   against footage shot indoors under artificial light.
5. **The TruFor / Noiseprint++ / F3-Net naming is aspirational.** No trained
   weights for any of them are loaded; these are handcrafted heuristics inspired
   by the papers. The module docstring now says so. Either load real weights or
   rename the functions — a reviewer or regulator reading "TruFor forensic model"
   in an audit trail will reasonably assume a published model produced the score.
6. **Layer 5 is unimplemented.** `layer_5_reverse_search_hook` returns `SKIPPED`
   with no provider configured. It currently returns `True`, so it cannot reject;
   worth confirming that "no reverse-search provider" is the intended posture for
   production rather than a gap.
