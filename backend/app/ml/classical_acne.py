"""Inference runner for ACNE04 Classical PCVK V2 and V3 (.joblib) models.

Keeps V2 (224 features) and V3 (294 features + Stage 1 Patch Verifier + Clear-Skin Gate)
100% consistent with their respective Colab training & prediction notebooks, while
exposing a clean 5-class IGA0-IGA4 probability interface for DermaScan backend.
"""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import cv2
import joblib
import mediapipe as mp
from mediapipe.tasks.python import BaseOptions, vision
import numpy as np
from PIL import Image, ImageOps
from scipy.special import erf
from skimage.feature import graycomatrix, graycoprops, local_binary_pattern, peak_local_max

LANDMARK_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/latest/face_landmarker.task"
)

FACE_OVAL = [
    10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288,
    397, 365, 379, 378, 400, 377, 152, 148, 176, 149, 150, 136,
    172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109,
]
EXCLUDE = {
    "left_eye": [249, 263, 362, 373, 374, 380, 381, 382, 384, 385, 386, 387, 388, 390, 398, 466],
    "right_eye": [7, 33, 133, 144, 145, 153, 154, 155, 157, 158, 159, 160, 161, 163, 173, 246],
    "left_eyebrow": [276, 282, 283, 285, 293, 295, 296, 300, 334, 336],
    "right_eyebrow": [46, 52, 53, 55, 63, 65, 66, 70, 105, 107],
    "lips": [
        0, 13, 14, 17, 37, 39, 40, 61, 78, 80, 81, 82, 84, 87, 88, 91, 95, 146, 178,
        181, 185, 191, 267, 269, 270, 291, 308, 310, 311, 312, 314, 317, 318, 321,
        324, 375, 402, 405, 409, 415,
    ],
}
# MediaPipe 468 landmarks for nostril openings & alar creases (excluded in Clear-Skin Gate ROI only)
NOSTRIL_LANDMARKS = [
    2, 19, 20, 44, 48, 49, 59, 60, 64, 75, 79, 94, 97, 98, 99, 102, 115, 166,
    218, 219, 220, 235, 237, 238, 239, 240, 241, 242,
    250, 274, 278, 279, 289, 290, 294, 305, 309, 326, 327, 328, 331, 344, 392,
    438, 439, 440, 455, 457, 458, 459, 460, 461, 462,
]

# Shared thread-safe vision detectors across all ClassicalAcneModel instances
_DETECTOR_LOCK = threading.Lock()
_SHARED_DETECTORS: dict | None = None


def _get_shared_detectors(model_dir: Path) -> dict:
    global _SHARED_DETECTORS
    with _DETECTOR_LOCK:
        if _SHARED_DETECTORS is not None:
            return _SHARED_DETECTORS

        if not hasattr(cv2, "CascadeClassifier"):
            raise RuntimeError(
                "OpenCV tidak memiliki CascadeClassifier (kemungkinan terpasang OpenCV 5.x). "
                'Pasang OpenCV 4.x: pip install "opencv-contrib-python>=4.10,<5"'
            )
        cv2.setNumThreads(1)
        frontal = cv2.CascadeClassifier(
            str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml")
        )
        profile = cv2.CascadeClassifier(
            str(Path(cv2.data.haarcascades) / "haarcascade_profileface.xml")
        )
        if frontal.empty() or profile.empty():
            raise RuntimeError("File XML Haar Cascade bawaan OpenCV gagal dimuat.")

        lm_path = model_dir / "face_landmarker.task"
        if not lm_path.exists():
            lm_path.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(LANDMARK_URL, lm_path)

        def _make_lm(conf: float):
            opts = vision.FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=str(lm_path)),
                running_mode=vision.RunningMode.IMAGE,
                num_faces=2,
                min_face_detection_confidence=conf,
                min_face_presence_confidence=conf,
            )
            return vision.FaceLandmarker.create_from_options(opts)

        _SHARED_DETECTORS = {
            "frontal": frontal,
            "profile": profile,
            "lm_primary": _make_lm(0.5),
            "lm_secondary": _make_lm(0.25),
        }
        return _SHARED_DETECTORS


def _box_area(box) -> int:
    return int(box[2]) * int(box[3])


def _crop_from_xywh(original: Image.Image, small_size, box_xywh, margin: float, crop_max_side: int) -> np.ndarray:
    sw, sh = small_size
    x, y, bw, bh = [float(v) for v in box_xywh]
    sx = original.width / sw
    sy = original.height / sh
    left = max(0, int((x - margin * bw) * sx))
    top = max(0, int((y - margin * bh) * sy))
    right = min(original.width, int(np.ceil((x + (1.0 + margin) * bw) * sx)))
    bottom = min(original.height, int(np.ceil((y + (1.0 + margin) * bh) * sy)))
    if right <= left + 10 or bottom <= top + 10:
        left, top, right, bottom = 0, 0, original.width, original.height
    crop = original.crop((left, top, right, bottom))
    crop = ImageOps.contain(crop, (crop_max_side, crop_max_side), Image.Resampling.LANCZOS)
    return np.array(crop)


def _detect_landmarks(image: np.ndarray, landmarker):
    mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(image))
    faces = landmarker.detect(mp_img).face_landmarks or []
    h, w = image.shape[:2]
    largest = 0.0
    selected = None
    for face in faces:
        coords = np.array([[p.x, p.y] for p in face], dtype=float)
        if len(coords) < 468 or not np.isfinite(coords).all():
            continue
        pts = np.rint(coords * [w - 1, h - 1]).astype(np.int32)
        pts[:, 0] = np.clip(pts[:, 0], 0, w - 1)
        pts[:, 1] = np.clip(pts[:, 1], 0, h - 1)
        area = abs(cv2.contourArea(cv2.convexHull(pts[:468])))
        if area > largest:
            largest = area
            selected = pts
    return selected


def _strict_skin_color_mask(image: np.ndarray, cfg: dict) -> np.ndarray:
    ycrcb = cv2.cvtColor(image, cv2.COLOR_RGB2YCrCb)
    cr, cb = ycrcb[:, :, 1], ycrcb[:, :, 2]
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    skin = (
        (cr >= cfg["skin_cr_min"]) & (cr <= cfg["skin_cr_max"]) &
        (cb >= cfg["skin_cb_min"]) &
        ((cb <= cfg["skin_cb_max"]) | ((cr >= cfg["skin_cr_cool_min"]) & (cb <= cfg["skin_cb_cool_max"]))) &
        (s >= cfg["skin_s_min"]) & (v >= cfg["skin_v_min"]) &
        ~((v > cfg["glare_v_min"]) & (s < cfg["glare_s_max"]))
    )
    mask = (skin.astype(np.uint8)) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), dtype=np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), dtype=np.uint8))
    return mask


def _gentle_artifact_mask(image: np.ndarray, cfg: dict) -> np.ndarray:
    ycrcb = cv2.cvtColor(image, cv2.COLOR_RGB2YCrCb)
    cr, cb = ycrcb[:, :, 1], ycrcb[:, :, 2]
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    ok = (
        (v >= cfg["hull_min_v"]) &
        ~((v > cfg["hull_glare_v_min"]) & (s < cfg["hull_glare_s_max"])) &
        (cr >= cfg["hull_min_cr"]) & (cb <= cfg["hull_max_cb"])
    )
    return cv2.morphologyEx((ok.astype(np.uint8)) * 255, cv2.MORPH_CLOSE, np.ones((5, 5), dtype=np.uint8))


def _safe_skew(values: np.ndarray) -> float:
    if len(values) < 3:
        return 0.0
    mu = float(np.mean(values))
    sd = float(np.std(values))
    return 0.0 if sd < 1e-6 else float(np.mean(((values - mu) / sd) ** 3))


def _lbp_hist_masked(channel_u8: np.ndarray, mask_u8: np.ndarray, radius: int, method: str = "uniform", min_px: int = 100) -> np.ndarray:
    p = 8 * radius
    n_bins = (p * (p - 1) + 3) if method == "nri_uniform" else (p + 2)
    k = 2 * radius + 1
    kernel = np.ones((k, k), dtype=np.uint8)
    interior = cv2.erode(mask_u8, kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    if np.count_nonzero(interior) < min_px:
        interior = cv2.erode(
            np.full(channel_u8.shape[:2], 255, dtype=np.uint8),
            kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0,
        )
    if np.count_nonzero(interior) == 0:
        h = np.zeros(n_bins, dtype=np.float64)
        h[0] = 1.0
        return h
    lbp = local_binary_pattern(channel_u8, p, radius, method=method)
    vals = np.clip(lbp[interior > 0].astype(int), 0, n_bins - 1)
    hist = np.bincount(vals, minlength=n_bins).astype(np.float64)
    return hist / max(hist.sum(), 1.0)


def _resize_channel_and_mask(channel_u8: np.ndarray, mask_u8: np.ndarray, scale: float):
    h, w = channel_u8.shape[:2]
    nw = max(24, int(round(w * scale)))
    nh = max(24, int(round(h * scale)))
    return (
        cv2.resize(channel_u8, (nw, nh), interpolation=cv2.INTER_AREA),
        cv2.resize(mask_u8, (nw, nh), interpolation=cv2.INTER_NEAREST),
    )


def _prepare_matrix(X: np.ndarray, hist_count: int) -> np.ndarray:
    X_out = np.asarray(X, dtype=np.float64).copy()
    if hist_count > 0:
        X_out[:, :hist_count] = np.sqrt(np.clip(X_out[:, :hist_count], 0.0, None))
    return X_out


def _ordinal_probs_from_binary(p_ge: np.ndarray) -> np.ndarray:
    p1, p2, p3 = p_ge[:, 0], p_ge[:, 1], p_ge[:, 2]
    p2 = np.minimum(p1, p2)
    p3 = np.minimum(p2, p3)
    probs = np.column_stack([
        np.clip(1.0 - p1, 0.0, 1.0),
        np.clip(p1 - p2, 0.0, 1.0),
        np.clip(p2 - p3, 0.0, 1.0),
        np.clip(p3, 0.0, 1.0),
    ])
    return probs / np.maximum(probs.sum(axis=1, keepdims=True), 1e-12)


def _count_to_proba(z_pred: np.ndarray, thresholds, sigma: float) -> np.ndarray:
    t0, t1, t2 = thresholds
    s = max(float(sigma), 0.15)
    cdf = lambda x: 0.5 * (1.0 + erf(x / np.sqrt(2.0)))
    c0, c1, c2 = cdf((t0 - z_pred) / s), cdf((t1 - z_pred) / s), cdf((t2 - z_pred) / s)
    probs = np.column_stack([
        np.clip(c0, 0.0, 1.0),
        np.clip(c1 - c0, 0.0, 1.0),
        np.clip(c2 - c1, 0.0, 1.0),
        np.clip(1.0 - c2, 0.0, 1.0),
    ])
    return probs / np.maximum(probs.sum(axis=1, keepdims=True), 1e-12)


def _predict_bundle(bundle: dict, X: np.ndarray) -> np.ndarray:
    mtype = bundle["model_type"]
    Xp = _prepare_matrix(X, bundle.get("hist_count", 0))
    if mtype == "sklearn_proba":
        return bundle["estimator"].predict_proba(Xp)[0]
    if mtype == "sklearn_svc_plain":
        scores = np.asarray(bundle["estimator"].decision_function(Xp)[0], dtype=np.float64)
        e = np.exp(scores - np.max(scores))
        return e / np.maximum(e.sum(), 1e-12)
    if mtype == "ordinal_svm":
        p_ge = np.column_stack([m.predict_proba(Xp)[:, 1] for m in bundle["binary_models"]])
        return _ordinal_probs_from_binary(p_ge)[0]
    if mtype == "count_regressor":
        z_pred = bundle["regressor"].predict(Xp)
        return _count_to_proba(z_pred, bundle["thresholds"], bundle["sigma"])[0]
    if mtype in ("ensemble", "ensemble_blend"):
        ws = np.asarray(bundle["weights"], dtype=np.float64)
        ws = ws / ws.sum()
        p_sum = np.zeros(4, dtype=np.float64)
        for comp, w in zip(bundle["components"], ws):
            p_sum += w * _predict_bundle(comp, X)
        return p_sum / max(p_sum.sum(), 1e-12)
    if mtype == "stack_l2":
        meta_X = np.hstack([_predict_bundle(c, X).reshape(1, -1) for c in bundle["components"]])
        return bundle["meta_clf"].predict_proba(meta_X)[0]
    raise ValueError(f"Tipe model klasik tidak dikenal: {mtype}")


# ============================================================================
# V2 PIPELINE (224 fitur)
# ============================================================================

def _v2_preprocess(original: Image.Image, dets: dict, cfg: dict):
    max_det = int(cfg["haar_detection_max_side"])
    crop_side = int(cfg["crop_max_side"])
    small = ImageOps.contain(original, (max_det, max_det))
    gray = cv2.cvtColor(np.array(small), cv2.COLOR_RGB2GRAY)
    hkw = dict(
        scaleFactor=float(cfg["haar_scale_factor"]),
        minNeighbors=int(cfg["haar_min_neighbors"]),
        minSize=tuple(int(v) for v in cfg["haar_min_size"]),
    )
    boxes = dets["frontal"].detectMultiScale(gray, **hkw)
    if len(boxes) == 0:
        cand = [[int(v) for v in b] for b in dets["profile"].detectMultiScale(gray, **hkw)]
        ws = gray.shape[1]
        for b in dets["profile"].detectMultiScale(cv2.flip(gray, 1), **hkw):
            cand.append([max(0, ws - (int(b[0]) + int(b[2]))), int(b[1]), int(b[2]), int(b[3])])
        boxes = cand

    if len(boxes) == 0:
        crop = np.array(ImageOps.contain(original, (crop_side, crop_side), Image.Resampling.LANCZOS))
    else:
        crop = _crop_from_xywh(original, small.size, max(boxes, key=_box_area), float(cfg["haar_margin"]), crop_side)

    h, w = crop.shape[:2]
    k3 = np.ones((3, 3), dtype=np.uint8)
    min_px = int(cfg["min_interior_pixels"])
    skin_color = _strict_skin_color_mask(crop, cfg)

    pts = _detect_landmarks(crop, dets["lm_primary"])
    if pts is None:
        pts = _detect_landmarks(crop, dets["lm_secondary"])

    if pts is not None:
        lm_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(lm_mask, cv2.convexHull(pts[:468]), 255)
        excl = np.zeros((h, w), dtype=np.uint8)
        for idxs in EXCLUDE.values():
            cv2.fillConvexPoly(excl, cv2.convexHull(pts[idxs]), 255)
        dk = int(cfg["exclude_dilate_kernel"])
        if dk > 1:
            excl = cv2.dilate(excl, np.ones((dk, dk), dtype=np.uint8))
        lm_mask[excl > 0] = 0
        combined = cv2.bitwise_and(lm_mask, skin_color)
        comb_int = np.count_nonzero(cv2.erode(combined, k3, borderType=cv2.BORDER_CONSTANT, borderValue=0))
        lm_int = np.count_nonzero(cv2.erode(lm_mask, k3, borderType=cv2.BORDER_CONSTANT, borderValue=0))
        if comb_int >= max(200, int(0.25 * max(lm_int, 1))):
            return crop, combined
        if lm_int >= min_px:
            return crop, lm_mask

    if np.count_nonzero(cv2.erode(skin_color, k3, borderType=cv2.BORDER_CONSTANT, borderValue=0)) >= max(200, int(0.10 * h * w)):
        return crop, skin_color
    return crop, np.full((h, w), 255, dtype=np.uint8)


def _v2_extract_features(image: np.ndarray, mask: np.ndarray, cfg: dict) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    lab_u8 = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)
    L_f = lab_u8[:, :, 0].astype(np.float32) * (100.0 / 255.0)
    a_f = lab_u8[:, :, 1].astype(np.float32) - 128.0
    a_u8 = lab_u8[:, :, 1]
    r_f = np.maximum(image[:, :, 0].astype(np.float32), 1.0)
    g_f = np.maximum(image[:, :, 1].astype(np.float32), 1.0)
    ei_f = np.log10(r_f / g_f) * 100.0

    dog_a_s = cv2.GaussianBlur(a_f, (0, 0), 1.5) - cv2.GaussianBlur(a_f, (0, 0), 7.0)
    dog_a_m = cv2.GaussianBlur(a_f, (0, 0), 3.0) - cv2.GaussianBlur(a_f, (0, 0), 15.0)
    dog_ei_m = cv2.GaussianBlur(ei_f, (0, 0), 2.5) - cv2.GaussianBlur(ei_f, (0, 0), 14.0)
    dog_L_m = cv2.GaussianBlur(-L_f, (0, 0), 2.5) - cv2.GaussianBlur(-L_f, (0, 0), 14.0)
    lesion_map = (
        np.maximum(0.0, dog_a_s) + np.maximum(0.0, dog_a_m)
        + 0.50 * np.maximum(0.0, dog_ei_m) + 0.25 * np.maximum(0.0, dog_L_m)
    )

    min_px = int(cfg["min_interior_pixels"])
    hist_parts = [_lbp_hist_masked(gray, mask, r, "uniform", min_px) for r in [1, 2, 3]]
    gray_half, mask_half = _resize_channel_and_mask(gray, mask, 0.5)
    gray_qtr, mask_qtr = _resize_channel_and_mask(gray, mask, 0.25)
    hist_parts.append(_lbp_hist_masked(gray_half, mask_half, 2, "uniform", 50))
    hist_parts.append(_lbp_hist_masked(gray_qtr, mask_qtr, 2, "uniform", 25))
    a_half, _ = _resize_channel_and_mask(a_u8, mask, 0.5)
    hist_parts.append(_lbp_hist_masked(a_half, mask_half, 1, "uniform", 50))
    hist_parts.append(_lbp_hist_masked(a_half, mask_half, 2, "uniform", 50))

    valid = mask > 0
    if np.count_nonzero(valid) < 50:
        valid = np.ones(image.shape[:2], dtype=bool)

    h_shift = ((hsv[:, :, 0].astype(np.int32) + 30) % 180).astype(np.float32)
    h_hist, _ = np.histogram(np.clip(h_shift[valid], 0.0, 64.999), bins=16, range=(0.0, 65.0))
    hist_parts.append(h_hist.astype(np.float64) / max(h_hist.sum(), 1.0))

    s_hist, _ = np.histogram(hsv[:, :, 1][valid], bins=16, range=(0, 256))
    hist_parts.append(s_hist.astype(np.float64) / max(s_hist.sum(), 1.0))

    a_hist, _ = np.histogram(np.clip(a_u8[valid].astype(np.float32), 120.0, 183.999), bins=16, range=(120.0, 184.0))
    hist_parts.append(a_hist.astype(np.float64) / max(a_hist.sum(), 1.0))

    a_vals = a_f[valid]
    a_rel = a_vals - float(np.median(a_vals))
    arel_hist, _ = np.histogram(np.clip(a_rel, -8.0, 23.999), bins=16, range=(-8.0, 24.0))
    hist_parts.append(arel_hist.astype(np.float64) / max(arel_hist.sum(), 1.0))
    hist_vec = np.concatenate(hist_parts)

    ei_vals = ei_f[valid]
    ei_rel = ei_vals - float(np.median(ei_vals))
    color_stats = np.array([
        float(np.std(a_rel)), _safe_skew(a_rel),
        float(np.percentile(a_rel, 75)), float(np.percentile(a_rel, 90)),
        float(np.percentile(a_rel, 95)), float(np.percentile(a_rel, 99)),
        float(np.mean(a_rel > 3.0)), float(np.mean(a_rel > 6.0)), float(np.mean(a_rel > 10.0)),
        float(np.percentile(ei_rel, 90)), float(np.percentile(ei_rel, 95)), float(np.mean(ei_rel > 4.0)),
    ], dtype=np.float64)

    dog_int = cv2.erode(mask, np.ones((15, 15), dtype=np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0) > 0
    if np.count_nonzero(dog_int) < 200:
        dog_int = valid
    rv = lesion_map[dog_int]
    skin_area = float(max(np.count_nonzero(dog_int), 1))
    thrs = [float(t) for t in cfg["dog_thresholds"]]
    dog_stats = [
        float(np.mean(rv)), float(np.std(rv)),
        float(np.percentile(rv, 90)), float(np.percentile(rv, 95)), float(np.percentile(rv, 98)),
        float(np.mean(rv > thrs[0])), float(np.mean(rv > thrs[1])), float(np.mean(rv > thrs[2])),
    ]
    min_a, max_a = int(cfg["blob_min_area"]), int(cfg["blob_max_area"])
    for thr in thrs:
        bw = ((lesion_map > thr) & dog_int).astype(np.uint8)
        n_lbl, lbl_img, stats, _ = cv2.connectedComponentsWithStats(bw, connectivity=8)
        v_blobs, tot_a, p_sum = 0, 0, 0.0
        for cid in range(1, n_lbl):
            area = int(stats[cid, cv2.CC_STAT_AREA])
            if min_a <= area <= max_a:
                v_blobs += 1
                tot_a += area
                x0, y0 = int(stats[cid, cv2.CC_STAT_LEFT]), int(stats[cid, cv2.CC_STAT_TOP])
                bw_w, bw_h = int(stats[cid, cv2.CC_STAT_WIDTH]), int(stats[cid, cv2.CC_STAT_HEIGHT])
                p_sum += float(lesion_map[y0:y0 + bw_h, x0:x0 + bw_w][lbl_img[y0:y0 + bw_h, x0:x0 + bw_w] == cid].max())
        dog_stats.extend([
            float(np.log1p(v_blobs)),
            float(v_blobs / (skin_area / 10000.0)),
            float(tot_a / skin_area),
            float(p_sum / v_blobs) if v_blobs > 0 else 0.0,
        ])

    # Masked gray GLCM (V2)
    levels = int(cfg["glcm_levels"])
    distances = [int(d) for d in cfg["glcm_distances"]]
    q = np.zeros_like(gray, dtype=np.uint8)
    q[valid] = (np.clip((gray[valid].astype(np.int32) * levels) // 256, 0, levels - 1) + 1).astype(np.uint8)
    angles = [0.0, np.pi / 4.0, np.pi / 2.0, 3.0 * np.pi / 4.0]
    sub = graycomatrix(q, distances=distances, angles=angles, levels=levels + 1, symmetric=True, normed=False)[1:, 1:, :, :].astype(np.float64)
    glcm_out = []
    for d_idx in range(len(distances)):
        sl = sub[:, :, d_idx:d_idx + 1, :].copy()
        ok = 0
        for a_idx in range(len(angles)):
            s = sl[:, :, 0, a_idx].sum()
            if s > 0:
                sl[:, :, 0, a_idx] /= s
                ok += 1
        if ok == 0:
            glcm_out.extend([0.0, 0.0, 1.0, 1.0, 0.0])
        else:
            for prop in ["contrast", "dissimilarity", "homogeneity", "energy", "correlation"]:
                v = float(np.mean(graycoprops(sl, prop)))
                glcm_out.append(v if np.isfinite(v) else 0.0)

    return np.concatenate([hist_vec, color_stats, np.array(dog_stats, dtype=np.float64), np.array(glcm_out, dtype=np.float64)])


# ============================================================================
# V3 PIPELINE (294 fitur + Stage 1 Patch Verifier + Clear-Skin Gate)
# ============================================================================

def _build_gabor_bank(cfg: dict):
    kernels = []
    n_ori = int(cfg["gabor_n_orientations"])
    for lam in cfg["gabor_wavelengths"]:
        sigma = 0.56 * float(lam)
        ksize = int(2 * round(2.5 * sigma) + 1)
        if ksize % 2 == 0:
            ksize += 1
        ori_k = []
        for k in range(n_ori):
            kern = cv2.getGaborKernel((ksize, ksize), sigma, k * np.pi / n_ori, float(lam), 0.7, 0.0, ktype=cv2.CV_32F)
            kern -= kern.mean()
            d = float(np.sum(np.abs(kern)))
            if d > 1e-6:
                kern /= d
            ori_k.append(kern)
        kernels.append((float(lam), ori_k))
    return kernels


def _build_patch_geometry(cfg: dict) -> dict:
    pr = int(cfg["patch_ring_r"])
    yy, xx = np.mgrid[-pr:pr + 1, -pr:pr + 1]
    rr = np.hypot(xx, yy)
    sec_ring = (rr >= 5.0) & (rr <= 11.0)
    return {
        "pr": pr,
        "inner": rr <= float(cfg["patch_inner_r"]),
        "mid": (rr > float(cfg["patch_inner_r"])) & (rr <= float(cfg["patch_mid_r"])),
        "ring": (rr >= 10.0) & (rr <= float(pr)),
        "secs": (
            sec_ring & (yy < 0) & (np.abs(xx) <= np.abs(yy)),
            sec_ring & (yy > 0) & (np.abs(xx) <= np.abs(yy)),
            sec_ring & (xx > 0) & (np.abs(yy) < np.abs(xx)),
            sec_ring & (xx < 0) & (np.abs(yy) < np.abs(xx)),
        ),
    }


def _v3_preprocess(original: Image.Image, dets: dict, cfg: dict):
    det_side = int(cfg["det_max_side"])
    crop_side = int(cfg["crop_max_side"])
    margin = float(cfg["crop_margin"])
    small = ImageOps.contain(original, (det_side, det_side))
    small_rgb = np.array(small)

    pts_full = _detect_landmarks(small_rgb, dets["lm_primary"])
    if pts_full is None:
        pts_full = _detect_landmarks(small_rgb, dets["lm_secondary"])

    crop = None
    if pts_full is not None:
        x, y, bw, bh = cv2.boundingRect(cv2.convexHull(pts_full[:468]))
        crop = _crop_from_xywh(original, small.size, (x, y, bw, bh), margin, crop_side)
    else:
        gray = cv2.cvtColor(small_rgb, cv2.COLOR_RGB2GRAY)
        hkw = dict(
            scaleFactor=float(cfg["haar_scale_factor"]),
            minNeighbors=int(cfg["haar_min_neighbors"]),
            minSize=tuple(int(v) for v in cfg["haar_min_size"]),
        )
        cands = [[int(v) for v in b] for b in dets["frontal"].detectMultiScale(gray, **hkw)]
        if not cands:
            cands = [[int(v) for v in b] for b in dets["profile"].detectMultiScale(gray, **hkw)]
            ws = gray.shape[1]
            for b in dets["profile"].detectMultiScale(cv2.flip(gray, 1), **hkw):
                cands.append([max(0, ws - (int(b[0]) + int(b[2]))), int(b[1]), int(b[2]), int(b[3])])
        img_area = float(small.width * small.height)
        for b in sorted(cands, key=_box_area, reverse=True):
            if _box_area(b) / max(img_area, 1.0) < float(cfg["haar_min_box_area_frac"]):
                continue
            cand_crop = _crop_from_xywh(original, small.size, b, margin, crop_side)
            if float(np.mean(_strict_skin_color_mask(cand_crop, cfg) > 0)) >= float(cfg["haar_min_skin_ratio"]):
                crop = cand_crop
                break
        if crop is None:
            crop = np.array(ImageOps.contain(original, (crop_side, crop_side), Image.Resampling.LANCZOS))

    ch, cw = crop.shape[:2]
    k3 = np.ones((3, 3), dtype=np.uint8)
    min_px = int(cfg["min_interior_pixels"])
    pts_crop = _detect_landmarks(crop, dets["lm_primary"])
    if pts_crop is None:
        pts_crop = _detect_landmarks(crop, dets["lm_secondary"])

    mask = None
    if pts_crop is not None:
        lm_mask = np.zeros((ch, cw), dtype=np.uint8)
        cv2.fillConvexPoly(lm_mask, cv2.convexHull(pts_crop[:468]), 255)
        excl = np.zeros((ch, cw), dtype=np.uint8)
        for idxs in EXCLUDE.values():
            cv2.fillConvexPoly(excl, cv2.convexHull(pts_crop[idxs]), 255)
        dk = int(cfg["exclude_dilate_kernel"])
        if dk > 1:
            excl = cv2.dilate(excl, np.ones((dk, dk), dtype=np.uint8))
        lm_mask[excl > 0] = 0
        clean_hull = cv2.bitwise_and(lm_mask, _gentle_artifact_mask(crop, cfg))
        c_int = np.count_nonzero(cv2.erode(clean_hull, k3, borderType=cv2.BORDER_CONSTANT, borderValue=0))
        l_int = np.count_nonzero(cv2.erode(lm_mask, k3, borderType=cv2.BORDER_CONSTANT, borderValue=0))
        if c_int >= max(200, int(0.40 * max(l_int, 1))):
            mask = clean_hull
        elif l_int >= min_px:
            mask = lm_mask

    if mask is None:
        skin_fb = _strict_skin_color_mask(crop, cfg)
        if np.count_nonzero(cv2.erode(skin_fb, k3, borderType=cv2.BORDER_CONSTANT, borderValue=0)) >= max(200, int(0.10 * ch * cw)):
            mask = skin_fb
        else:
            mask = np.full((ch, cw), 255, dtype=np.uint8)
    return crop, mask, pts_crop


def _build_clear_gate_roi(crop: np.ndarray, mask: np.ndarray, pts_crop) -> np.ndarray:
    """Build an anatomically clean skin ROI exclusively for Stage 2a Clear-Skin Gate.

    Removes common non-acne false-positive zones (nostril shadows, closed eyelids/lashes,
    eyebrow tails, outer hairline/sideburn rim, and hair strands via morphological black-hat
    reconstruction seeded at the scalp/eyebrow border) while leaving Stage 2's 294-feature
    mask untouched for full training parity.
    """
    h, w = crop.shape[:2]
    roi = mask.copy()
    hull_inner = None

    if pts_crop is not None:
        hull_pts = cv2.convexHull(pts_crop[:468])
        _, _, fbw, fbh = cv2.boundingRect(hull_pts)
        face_scale = max(min(fbw, fbh), 80)

        hull_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(hull_mask, hull_pts, 255)
        k_rim = max(13, int(round(0.085 * face_scale)) | 1)
        hull_inner = cv2.erode(hull_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_rim, k_rim)))

        excl = np.zeros((h, w), dtype=np.uint8)
        k_eye = max(15, int(round(0.080 * face_scale)) | 1)
        k_brow = max(15, int(round(0.075 * face_scale)) | 1)
        k_lip = max(11, int(round(0.055 * face_scale)) | 1)
        k_nostril = max(11, int(round(0.045 * face_scale)) | 1)

        for key, ksz in (
            ("left_eye", k_eye),
            ("right_eye", k_eye),
            ("left_eyebrow", k_brow),
            ("right_eyebrow", k_brow),
            ("lips", k_lip),
        ):
            tmp = np.zeros((h, w), dtype=np.uint8)
            cv2.fillConvexPoly(tmp, cv2.convexHull(pts_crop[EXCLUDE[key]]), 255)
            tmp = cv2.dilate(tmp, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksz, ksz)))
            excl = cv2.bitwise_or(excl, tmp)

        tmp_n = np.zeros((h, w), dtype=np.uint8)
        cv2.fillConvexPoly(tmp_n, cv2.convexHull(pts_crop[NOSTRIL_LANDMARKS]), 255)
        tmp_n = cv2.dilate(tmp_n, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_nostril, k_nostril)))
        excl = cv2.bitwise_or(excl, tmp_n)

        roi = cv2.bitwise_and(roi, hull_inner)
        roi[excl > 0] = 0

    # Classical DullRazor-style morphological black-hat hair filter seeded at hairline & eyebrows
    lab = cv2.cvtColor(crop, cv2.COLOR_RGB2LAB)
    L_u8 = lab[:, :, 0]
    L_f = L_u8.astype(np.float32) * (100.0 / 255.0)
    valid_px = np.count_nonzero(roi)
    if valid_px >= 200:
        L_closed = cv2.morphologyEx(L_u8, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19)))
        blackhat_L = (L_closed.astype(np.float32) - L_u8.astype(np.float32)) * (100.0 / 255.0)
        hair_cand = ((L_f < 32.0) | ((blackhat_L >= 7.5) & (L_f < 68.0))).astype(np.uint8)
        if pts_crop is not None and hull_inner is not None:
            seed = (hull_inner == 0).astype(np.uint8)
            for key in ("left_eyebrow", "right_eyebrow"):
                tmp_b = np.zeros((h, w), dtype=np.uint8)
                cv2.fillConvexPoly(tmp_b, cv2.convexHull(pts_crop[EXCLUDE[key]]), 255)
                tmp_b = cv2.dilate(tmp_b, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
                seed = np.maximum(seed, (tmp_b > 0).astype(np.uint8))
            _, cc_lbl = cv2.connectedComponents(hair_cand, connectivity=8)
            touch_ids = set(np.unique(cc_lbl[seed > 0]).tolist()) - {0}
            hair_mask = (
                np.isin(cc_lbl, list(touch_ids)).astype(np.uint8) * 255
                if touch_ids
                else np.zeros((h, w), dtype=np.uint8)
            )
        else:
            hair_mask = (L_f < 30.0).astype(np.uint8) * 255

        hair_mask = cv2.dilate(hair_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
        roi_no_hair = roi.copy()
        roi_no_hair[hair_mask > 0] = 0
        if np.count_nonzero(roi_no_hair) >= int(0.55 * valid_px):
            roi = roi_no_hair

    return roi


def _v3_extract_features(image: np.ndarray, mask: np.ndarray, cfg: dict, gabor_bank, pgeom: dict, patch_verifier, feature_version: str = "v3_full"):
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
    ycrcb = cv2.cvtColor(image, cv2.COLOR_RGB2YCrCb)
    lab_u8 = cv2.cvtColor(image, cv2.COLOR_RGB2LAB)

    L_f = lab_u8[:, :, 0].astype(np.float32) * (100.0 / 255.0)
    a_f = lab_u8[:, :, 1].astype(np.float32) - 128.0
    b_f = lab_u8[:, :, 2].astype(np.float32) - 128.0
    cr_f = ycrcb[:, :, 1].astype(np.float32)
    s_f = hsv[:, :, 1].astype(np.float32)
    g_f = image[:, :, 1].astype(np.float32)
    r_f = np.maximum(image[:, :, 0].astype(np.float32), 1.0)
    ei_f = np.log10(r_f / np.maximum(g_f, 1.0)) * 100.0

    dog_a_s = cv2.GaussianBlur(a_f, (0, 0), 1.5) - cv2.GaussianBlur(a_f, (0, 0), 7.0)
    dog_a_m = cv2.GaussianBlur(a_f, (0, 0), 3.0) - cv2.GaussianBlur(a_f, (0, 0), 15.0)
    dog_a_l = cv2.GaussianBlur(a_f, (0, 0), 5.0) - cv2.GaussianBlur(a_f, (0, 0), 22.0)
    dog_ei_m = cv2.GaussianBlur(ei_f, (0, 0), 2.5) - cv2.GaussianBlur(ei_f, (0, 0), 14.0)
    dog_L_m = cv2.GaussianBlur(-L_f, (0, 0), 2.5) - cv2.GaussianBlur(-L_f, (0, 0), 14.0)
    cand_map = np.maximum(0.0, dog_a_s) + np.maximum(0.0, dog_a_m) + 0.50 * np.maximum(0.0, dog_ei_m)
    lesion_map = cand_map + 0.25 * np.maximum(0.0, dog_L_m)

    valid = mask > 0
    if np.count_nonzero(valid) < 50:
        valid = np.ones(image.shape[:2], dtype=bool)
    dog_int = cv2.erode(mask, np.ones((15, 15), dtype=np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0) > 0
    if np.count_nonzero(dog_int) < 200:
        dog_int = valid
    dist_map = cv2.distanceTransform((mask > 0).astype(np.uint8), cv2.DIST_L2, 3)

    a_vals, ei_vals = a_f[valid], ei_f[valid]
    face_med_a, face_med_ei = float(np.median(a_vals)), float(np.median(ei_vals))
    a_rel_map = a_f - face_med_a
    ei_rel_map = ei_f - face_med_ei
    a_rel, ei_rel = a_vals - face_med_a, ei_vals - face_med_ei
    b_rel = b_f[valid] - float(np.median(b_f[valid]))
    cr_rel = cr_f[valid] - float(np.median(cr_f[valid]))

    # Candidate peaks + 22 patch descriptors
    cand_smooth = cv2.GaussianBlur(cand_map, (0, 0), 1.0) * dog_int.astype(np.float32)
    coords = peak_local_max(
        cand_smooth,
        min_distance=int(cfg["cand_min_distance"]),
        threshold_abs=float(cfg["cand_threshold_abs"]),
        num_peaks=int(cfg["cand_max_peaks"]),
    )

    h_im, w_im = a_f.shape
    pr = pgeom["pr"]
    patch_rows = []
    for cy_i, cx_i in coords:
        cy, cx = int(cy_i), int(cx_i)
        y0, y1 = max(0, cy - pr), min(h_im, cy + pr + 1)
        x0, x1 = max(0, cx - pr), min(w_im, cx + pr + 1)
        ky0, ky1 = y0 - (cy - pr), (y1 - y0) + (y0 - (cy - pr))
        kx0, kx1 = x0 - (cx - pr), (x1 - x0) + (x0 - (cx - pr))
        in_m = pgeom["inner"][ky0:ky1, kx0:kx1]
        mid_m = pgeom["mid"][ky0:ky1, kx0:kx1]
        ring_m = pgeom["ring"][ky0:ky1, kx0:kx1] & valid[y0:y1, x0:x1]
        if np.count_nonzero(ring_m) < 12:
            ring_m = pgeom["ring"][ky0:ky1, kx0:kx1]
        if np.count_nonzero(in_m) < 4:
            in_m = np.ones_like(in_m, dtype=bool)
        if np.count_nonzero(mid_m) < 4:
            mid_m = in_m

        a_w, ei_w, L_w = a_f[y0:y1, x0:x1], ei_f[y0:y1, x0:x1], L_f[y0:y1, x0:x1]
        b_w, s_w, g_w = b_f[y0:y1, x0:x1], s_f[y0:y1, x0:x1], g_f[y0:y1, x0:x1]
        cm_w = cand_map[y0:y1, x0:x1]
        a_in, a_ring = a_w[in_m], a_w[ring_m]
        ei_in, ei_ring = ei_w[in_m], ei_w[ring_m]
        a_rmed, ei_rmed, g_rmed = float(np.median(a_ring)), float(np.median(ei_ring)), float(np.median(g_w[ring_m]))

        da_mean = float(np.mean(a_in) - a_rmed)
        da_p90 = float(np.percentile(a_in, 90) - a_rmed)
        dei_mean = float(np.mean(ei_in) - ei_rmed)
        dei_p90 = float(np.percentile(ei_in, 90) - ei_rmed)
        dL_mean = float(np.mean(L_w[in_m]) - float(np.median(L_w[ring_m])))
        db_mean = float(np.mean(b_w[in_m]) - float(np.median(b_w[ring_m])))
        dS_mean = float(np.mean(s_w[in_m]) - float(np.median(s_w[ring_m])))
        dG_rel = float((np.mean(g_w[in_m]) - g_rmed) / (g_rmed + 1.0))
        das, dam, dal = float(dog_a_s[cy, cx]), float(dog_a_m[cy, cx]), float(dog_a_l[cy, cx])
        deim, dLm = float(dog_ei_m[cy, cx]), float(dog_L_m[cy, cx])
        da_mid = float(np.mean(a_w[mid_m]) - a_rmed)
        focal_ratio = float(da_mean / (abs(da_mid) + 0.5))
        scale_ratio = float(das / (abs(dal) + 0.5))
        sec_vals = [float(np.mean(a_w[sm[ky0:ky1, kx0:kx1]])) for sm in pgeom["secs"] if np.count_nonzero(sm[ky0:ky1, kx0:kx1]) > 0]
        dir_sym_std = float(np.std(sec_vals)) if len(sec_vals) >= 2 else 0.0
        prominence = float(cand_map[cy, cx] - float(np.median(cm_w[ring_m])))
        ring_a_std = float(np.std(a_ring))
        patch_rows.append(np.nan_to_num(np.array([
            da_mean, da_p90, dei_mean, dei_p90, dL_mean, abs(dL_mean), db_mean, dS_mean, dG_rel,
            das, dam, dal, deim, dLm, focal_ratio, scale_ratio, dir_sym_std, prominence, ring_a_std,
            float(np.mean(a_in) - face_med_a), float(np.mean(ei_in) - face_med_ei),
            float(min(dist_map[cy, cx] / 30.0, 1.0)),
        ], dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0))

    patch_X = np.vstack(patch_rows) if patch_rows else np.zeros((0, 22), dtype=np.float64)
    patch_probs = (
        patch_verifier.predict_proba(patch_X)[:, 1]
        if (patch_verifier is not None and len(patch_X) > 0)
        else np.zeros(0, dtype=np.float64)
    )

    # Blok 1 & 2: Histogram (222 dims for v3_full, 166 dims for v3_8dir)
    a_u8 = lab_u8[:, :, 1]
    min_px = int(cfg["min_interior_pixels"])
    ei_u8 = np.clip((ei_rel_map + 12.0) * (255.0 / 36.0), 0.0, 255.0).astype(np.uint8)
    gray_half, mask_half = _resize_channel_and_mask(gray, mask, 0.5)
    gray_qtr, mask_qtr = _resize_channel_and_mask(gray, mask, 0.25)
    a_half, _ = _resize_channel_and_mask(a_u8, mask, 0.5)
    a_qtr, _ = _resize_channel_and_mask(a_u8, mask, 0.25)
    ei_half, _ = _resize_channel_and_mask(ei_u8, mask, 0.5)
    ei_qtr, _ = _resize_channel_and_mask(ei_u8, mask, 0.25)

    h_shift = ((hsv[:, :, 0].astype(np.int32) + 30) % 180).astype(np.float32)
    h_hist, _ = np.histogram(np.clip(h_shift[valid], 0.0, 64.999), bins=16, range=(0.0, 65.0))
    arel_hist, _ = np.histogram(np.clip(a_rel, -8.0, 23.999), bins=16, range=(-8.0, 24.0))
    eirel_hist, _ = np.histogram(np.clip(ei_rel, -6.0, 17.999), bins=16, range=(-6.0, 18.0))
    color_hist = np.concatenate([
        h_hist.astype(np.float64) / max(h_hist.sum(), 1.0),
        arel_hist.astype(np.float64) / max(arel_hist.sum(), 1.0),
        eirel_hist.astype(np.float64) / max(eirel_hist.sum(), 1.0),
    ])

    if feature_version == "v3_8dir":
        hist_vec = np.concatenate([
            _lbp_hist_masked(gray, mask, 1, "nri_uniform", min_px),
            _lbp_hist_masked(a_half, mask_half, 1, "nri_uniform", 50),
            color_hist,
        ])
    else:
        hist_vec = np.concatenate([
            _lbp_hist_masked(a_u8, mask, 2, "uniform", min_px),
            _lbp_hist_masked(a_half, mask_half, 1, "uniform", 50),
            _lbp_hist_masked(a_half, mask_half, 2, "uniform", 50),
            _lbp_hist_masked(a_qtr, mask_qtr, 1, "uniform", 25),
            _lbp_hist_masked(a_qtr, mask_qtr, 2, "uniform", 25),
            _lbp_hist_masked(ei_half, mask_half, 1, "uniform", 50),
            _lbp_hist_masked(ei_half, mask_half, 2, "uniform", 50),
            _lbp_hist_masked(ei_qtr, mask_qtr, 2, "uniform", 25),
            _lbp_hist_masked(gray, mask, 1, "uniform", min_px),
            _lbp_hist_masked(gray, mask, 3, "uniform", min_px),
            _lbp_hist_masked(gray_qtr, mask_qtr, 2, "uniform", 25),
            color_hist,
        ])

    # Gabor 8-dir (16)
    nw_g, nh_g = max(32, w_im // 2), max(32, h_im // 2)
    a_h_f = cv2.resize(a_f, (nw_g, nh_g), interpolation=cv2.INTER_AREA)
    g_h_f = cv2.resize(gray.astype(np.float32), (nw_g, nh_g), interpolation=cv2.INTER_AREA)
    m_h = cv2.resize(mask, (nw_g, nh_g), interpolation=cv2.INTER_NEAREST)
    g_int = cv2.erode(m_h, np.ones((7, 7), dtype=np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0) > 0
    if np.count_nonzero(g_int) < 50:
        g_int = m_h > 0
    if np.count_nonzero(g_int) < 10:
        g_int = np.ones((nh_g, nw_g), dtype=bool)
    gabor_feats = []
    for ch_im in (a_h_f, g_h_f):
        for _, ori_k in gabor_bank:
            e = np.asarray([float(np.mean(np.abs(cv2.filter2D(ch_im, cv2.CV_32F, kern))[g_int])) for kern in ori_k], dtype=np.float64)
            mu, mx = float(np.mean(e)), float(np.max(e))
            gabor_feats.extend([mu, float(np.std(e)), mx, mx / (mu + 1e-6)])
    gabor_vec = np.asarray(gabor_feats, dtype=np.float64)

    # Masked Color GLCM on a_rel (10)
    levels = int(cfg["glcm_levels"])
    distances = [int(d) for d in cfg["glcm_distances"]]
    q = np.zeros(mask.shape[:2], dtype=np.uint8)
    q[valid] = (np.floor(np.clip((a_rel_map[valid] + 8.0) / 32.0, 0.0, 0.9999) * levels).astype(np.int32) + 1).astype(np.uint8)
    angles = [0.0, np.pi / 4.0, np.pi / 2.0, 3.0 * np.pi / 4.0]
    sub = graycomatrix(q, distances=distances, angles=angles, levels=levels + 1, symmetric=True, normed=False)[1:, 1:, :, :].astype(np.float64)
    glcm_out = []
    for d_idx in range(len(distances)):
        sl = sub[:, :, d_idx:d_idx + 1, :].copy()
        ok = 0
        for a_idx in range(len(angles)):
            s = sl[:, :, 0, a_idx].sum()
            if s > 0:
                sl[:, :, 0, a_idx] /= s
                ok += 1
        if ok == 0:
            glcm_out.extend([0.0, 0.0, 1.0, 1.0, 0.0])
        else:
            for prop in ["contrast", "dissimilarity", "homogeneity", "energy", "correlation"]:
                v = float(np.mean(graycoprops(sl, prop)))
                glcm_out.append(v if np.isfinite(v) else 0.0)
    glcm_vec = np.asarray(glcm_out, dtype=np.float64)

    # Color tails (16) + DoG multi-scale (12)
    color_tails = np.array([
        float(np.std(a_rel)), _safe_skew(a_rel),
        float(np.percentile(a_rel, 90)), float(np.percentile(a_rel, 95)), float(np.percentile(a_rel, 99)),
        float(np.mean(a_rel > 3.0)), float(np.mean(a_rel > 6.0)), float(np.mean(a_rel > 10.0)),
        float(np.percentile(ei_rel, 90)), float(np.percentile(ei_rel, 95)),
        float(np.mean(ei_rel > 4.0)), float(np.mean(ei_rel > 7.0)),
        float(np.percentile(cr_rel, 95)), float(np.mean(cr_rel > 4.0)),
        float(np.std(b_rel)), float(np.percentile(b_rel, 95)),
    ], dtype=np.float64)
    das_v, dam_v, lm_v = dog_a_s[dog_int], dog_a_m[dog_int], lesion_map[dog_int]
    dog_vec = np.array([
        float(np.percentile(das_v, 95)), float(np.percentile(das_v, 98)), float(np.mean(das_v > 2.0)),
        float(np.percentile(dam_v, 95)), float(np.percentile(dam_v, 98)), float(np.mean(dam_v > 2.0)),
        float(np.mean(lm_v)), float(np.std(lm_v)),
        float(np.percentile(lm_v, 90)), float(np.percentile(lm_v, 95)), float(np.percentile(lm_v, 98)),
        float(np.mean(lm_v > 5.5)),
    ], dtype=np.float64)

    # Verified lesion summary (12) + Spatial 2x2 Quadrant spread (6)
    area_unit = float(max(np.count_nonzero(dog_int), 1)) / 10000.0
    ys, xs = np.where(dog_int)
    if len(ys) > 0:
        q_y0, q_y1, q_x0, q_x1 = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
        ym, xm = (q_y0 + q_y1) // 2, (q_x0 + q_x1) // 2
        q_boxes = [(q_y0, ym, q_x0, xm), (q_y0, ym, xm, q_x1 + 1), (ym, q_y1 + 1, q_x0, xm), (ym, q_y1 + 1, xm, q_x1 + 1)]
        q_vis, q_d95 = [], []
        for ry0, ry1, rx0, rx1 in q_boxes:
            qm = dog_int[ry0:ry1, rx0:rx1]
            vis = int(np.count_nonzero(qm)) >= 200
            q_vis.append(vis)
            q_d95.append(float(np.percentile(lesion_map[ry0:ry1, rx0:rx1][qm], 95)) if vis else 0.0)
    else:
        q_boxes, q_vis, q_d95 = [(0, 1, 0, 1)] * 4, [False] * 4, [0.0] * 4

    if len(patch_probs) == 0:
        ver_feats = np.zeros(12, dtype=np.float64)
        q_cnts = [0.0 for vis in q_vis if vis]
    else:
        p = np.asarray(patch_probs, dtype=np.float64)
        n30, n50, n70 = float(np.sum(p >= 0.30)), float(np.sum(p >= 0.50)), float(np.sum(p >= 0.70))
        exp_cnt = float(np.sum(p))
        ps = np.sort(p)[::-1]
        ver_feats = np.array([
            np.log1p(n30), np.log1p(n50), np.log1p(n70),
            n30 / max(area_unit, 0.1), n50 / max(area_unit, 0.1), n70 / max(area_unit, 0.1),
            exp_cnt, np.log1p(exp_cnt), float(ps[0]),
            float(np.mean(ps[:min(3, len(ps))])), float(np.mean(ps[:min(10, len(ps))])), float(np.std(p)),
        ], dtype=np.float64)
        q_cnts = []
        for (ry0, ry1, rx0, rx1), vis in zip(q_boxes, q_vis):
            if not vis:
                continue
            in_q = (coords[:, 0] >= ry0) & (coords[:, 0] < ry1) & (coords[:, 1] >= rx0) & (coords[:, 1] < rx1)
            q_cnts.append(float(np.sum(p[in_q])))

    vis_dog = [d for d, vis in zip(q_d95, q_vis) if vis] or [0.0]
    if not q_cnts:
        q_cnts = [0.0]
    quad_feats = np.array([
        float(np.max(q_cnts)), float(np.mean(q_cnts)), float(np.std(q_cnts)),
        float(np.mean([c >= 0.8 for c in q_cnts])), float(np.max(vis_dog)), float(np.mean(vis_dog)),
    ], dtype=np.float64)

    full_vec = np.concatenate([hist_vec, gabor_vec, glcm_vec, color_tails, dog_vec, ver_feats, quad_feats])
    return full_vec, patch_probs, coords


# ============================================================================
# UNIFIED MODEL RUNNER FOR model-comparator
# ============================================================================

# Calibrated high-confidence Clear-Skin Gate presets for V3 Stage 1 Patch Verifier.
# Compensates for Stage 1's class_weight='balanced' prior shift (where p=0.50 reflects
# ~10% raw probability on background pores/nostril creases, while real lesions score 0.85-0.99).
# Audited on all 1,419 ACNE04 images: 'seimbang' yields <0.6% false-clear on Grade 1+ (n=917)
# and ~1.1% on cnt>=2 while reliably detecting clean faces across brightness/contrast shifts.
V3_CALIBRATED_GATE_PRESETS = {
    "ketat":    {"max_n75": 0, "max_n80": 0, "max_exp70": 0.75, "max_peak_prob": 0.72, "max_top3_prob": 0.62},
    "seimbang": {"max_n75": 1, "max_n80": 0, "max_exp70": 1.60, "max_peak_prob": 0.78, "max_top3_prob": 0.72},
    "longgar":  {"max_n75": 2, "max_n80": 1, "max_exp70": 2.40, "max_peak_prob": 0.82, "max_top3_prob": 0.74},
}


class ClassicalAcneModel:
    """Drop-in runner for .joblib ACNE04 V2 and V3 classical PCVK models."""

    expects_pil = True

    def __init__(self, path: Path, entry: dict | None = None):
        path = Path(path)
        entry = entry or {}
        self.bundle = joblib.load(path)
        cfg_path = path.with_name(f"{path.stem}_config.json")
        if not cfg_path.is_file():
            raise FileNotFoundError(f"File konfigurasi pasangan tidak ditemukan: {cfg_path}")
        self.config = json.loads(cfg_path.read_text(encoding="utf-8"))

        if "v3_preprocessing" in self.config:
            self.pipeline_version = "v3"
            self.cfg = self.config["v3_preprocessing"]
            self.gabor_bank = _build_gabor_bank(self.cfg)
            self.pgeom = _build_patch_geometry(self.cfg)
        elif "v2_preprocessing" in self.config:
            self.pipeline_version = "v2"
            self.cfg = self.config["v2_preprocessing"]
            self.gabor_bank = None
            self.pgeom = None
        else:
            raise ValueError(f"Format config tidak dikenali di {cfg_path}")

        self.input_w = int(self.cfg.get("crop_max_side", 384))
        self.input_h = int(self.cfg.get("crop_max_side", 384))
        self.feature_version = self.bundle.get("feature_version", self.config.get("feature_version", self.pipeline_version))
        self.patch_verifier = self.bundle.get("patch_verifier", None)
        self.clear_gate_enabled = bool(entry.get("clear_gate_enabled", self.pipeline_version == "v3"))
        preset_name = entry.get("clear_gate_preset", "seimbang")
        cfg_presets = self.config.get("clear_gate_presets", {})
        bundle_presets = self.bundle.get("clear_gate_presets", {})
        chosen_preset = cfg_presets.get(preset_name) or bundle_presets.get(preset_name)
        if entry.get("custom_gate"):
            self.gate_cfg = entry["custom_gate"]
        elif isinstance(chosen_preset, dict) and "max_n75" in chosen_preset:
            self.gate_cfg = chosen_preset
        else:
            self.gate_cfg = V3_CALIBRATED_GATE_PRESETS.get(preset_name, V3_CALIBRATED_GATE_PRESETS["seimbang"])

        # Align with model-comparator's 5-class IGA0-IGA4 table unless entry specifies 4 labels
        entry_labels = entry.get("labels", [])
        self.num_classes = 4 if len(entry_labels) == 4 else 5

        self.dets = _get_shared_detectors(path.parent)
        self.lock = threading.Lock()

    def _map_to_5class_iga(self, p_acne: np.ndarray, patch_probs: np.ndarray | None) -> np.ndarray:
        p_acne = np.asarray(p_acne, dtype=np.float64)
        p_acne = p_acne / max(p_acne.sum(), 1e-12)

        if not self.clear_gate_enabled or self.patch_verifier is None or self.gate_cfg is None or patch_probs is None:
            # V2 (no Clear-Skin Gate): IGA0 = 0.0, ACNE04 [mild..very_severe] -> IGA1..IGA4
            return np.concatenate([[0.0], p_acne])

        p = np.asarray(patch_probs, dtype=np.float64)
        if len(p) == 0:
            p_clear = 0.95
            out = np.concatenate([[p_clear], (1.0 - p_clear) * p_acne])
            return out / max(out.sum(), 1e-12)

        if "max_n75" in self.gate_cfg:
            ps = np.sort(p)[::-1]
            n75 = int(np.sum(p >= 0.75))
            n80 = int(np.sum(p >= 0.80))
            exp70 = float(np.sum(p[p >= 0.70]))
            max_p = float(ps[0])
            top3 = float(np.mean(ps[:min(3, len(ps))]))

            tau_n75 = int(self.gate_cfg["max_n75"])
            tau_n80 = int(self.gate_cfg.get("max_n80", tau_n75))
            tau_exp70 = max(float(self.gate_cfg["max_exp70"]), 1e-6)
            tau_peak = max(float(self.gate_cfg["max_peak_prob"]), 1e-6)
            tau_top3 = max(float(self.gate_cfg["max_top3_prob"]), 1e-6)

            is_clear = (
                (n75 <= tau_n75)
                and (n80 <= tau_n80)
                and (exp70 <= tau_exp70)
                and (max_p <= tau_peak)
                and (top3 <= tau_top3)
            )
            if is_clear:
                r_peak = float(np.clip((max_p - 0.35) / max(tau_peak - 0.35, 0.10), 0.0, 1.0))
                r_top3 = float(np.clip((top3 - 0.30) / max(tau_top3 - 0.30, 0.10), 0.0, 1.0))
                r_exp = float(np.clip(exp70 / tau_exp70, 0.0, 1.0))
                severity_ratio = 0.45 * r_peak + 0.35 * r_top3 + 0.20 * r_exp
                p_clear = float(np.clip(0.54 + 0.41 * (1.0 - severity_ratio), 0.54, 0.95))
            else:
                if n75 >= 3 or max_p >= 0.92:
                    p_clear = 0.0
                else:
                    margin = float(np.clip((0.92 - max_p) / max(0.92 - tau_peak, 0.05), 0.0, 1.0))
                    p_clear = float(min(0.18 * margin, 0.45 * float(np.max(p_acne))))
        else:
            # Backward-compatible path for legacy custom_gate dictionaries
            exp_cnt = float(np.sum(p))
            n50 = int(np.sum(p >= 0.50))
            max_p = float(np.max(p))
            tau_exp = max(float(self.gate_cfg["max_expected_lesions"]), 1e-6)
            tau_n50 = int(self.gate_cfg["max_verified_50"])
            tau_peak = max(float(self.gate_cfg["max_peak_prob"]), 1e-6)
            is_clear = (exp_cnt <= tau_exp) and (n50 <= tau_n50) and (max_p <= tau_peak)
            if is_clear:
                ratio = min(max(exp_cnt / tau_exp, max_p / tau_peak), 1.0)
                p_clear = float(np.clip(0.55 + 0.40 * (1.0 - ratio), 0.55, 0.95))
            else:
                p_clear = 0.0 if n50 >= 3 else min(0.12, 0.25 * float(np.max(p_acne)))

        out = np.concatenate([[p_clear], (1.0 - p_clear) * p_acne])
        return out / max(out.sum(), 1e-12)

    def predict_pil(self, img: Image.Image) -> np.ndarray:
        img_rgb = img.convert("RGB")
        with self.lock:
            if self.pipeline_version == "v2":
                crop, mask = _v2_preprocess(img_rgb, self.dets, self.cfg)
                vec = _v2_extract_features(crop, mask, self.cfg)
                p_acne = _predict_bundle(self.bundle, vec.reshape(1, -1))
                patch_probs = None
            else:
                crop, mask, pts_crop = _v3_preprocess(img_rgb, self.dets, self.cfg)
                vec, patch_probs, coords = _v3_extract_features(
                    crop, mask, self.cfg, self.gabor_bank, self.pgeom,
                    self.patch_verifier, feature_version=self.feature_version,
                )
                p_acne = _predict_bundle(self.bundle, vec.reshape(1, -1))
                if self.clear_gate_enabled and len(coords) > 0 and len(patch_probs) == len(coords):
                    gate_roi = _build_clear_gate_roi(crop, mask, pts_crop)
                    keep = np.array([gate_roi[int(cy), int(cx)] > 0 for cy, cx in coords], dtype=bool)
                    patch_probs = patch_probs[keep]

        if self.num_classes == 4:
            return p_acne.astype(np.float32)
        return self._map_to_5class_iga(p_acne, patch_probs).astype(np.float32)
