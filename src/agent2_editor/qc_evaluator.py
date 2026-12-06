"""Tier-1 Pre-Publish QC evaluator: frame dHash distance, SSIM clarity, and metadata check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from src.agent2_editor.config import QcConfig
from src.agent2_editor.ffmpeg_ops import probe_video
from src.agent2_editor.models import QcReport


def compute_dhash_bits(gray_frame: np.ndarray) -> np.ndarray:
    """Compute a 64-bit difference hash (dHash) from a grayscale frame."""
    import cv2

    resized = cv2.resize(gray_frame, (9, 8), interpolation=cv2.INTER_AREA)
    diff = resized[:, 1:] > resized[:, :-1]
    return diff.flatten()


def compute_phash_bits(gray_frame: np.ndarray) -> np.ndarray:
    """Compute a 64-bit DCT perceptual hash (pHash) from a grayscale frame."""
    import cv2

    small = cv2.resize(gray_frame, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct_coeff = cv2.dct(small)
    low_freq = dct_coeff[:8, :8]
    med = float(np.median(low_freq.flatten()[1:]))
    return (low_freq > med).flatten()


def hamming_distance_bits(bits_a: np.ndarray, bits_b: np.ndarray) -> int:
    return int(np.count_nonzero(bits_a != bits_b))


def compute_ssim_gray(frame_a: np.ndarray, frame_b: np.ndarray) -> float:
    """Compute structural similarity (SSIM) on downscaled normalized grayscale frames."""
    import cv2

    a = cv2.resize(frame_a, (180, 320), interpolation=cv2.INTER_AREA).astype(np.float64) / 255.0
    b = cv2.resize(frame_b, (180, 320), interpolation=cv2.INTER_AREA).astype(np.float64) / 255.0

    c1 = 0.01 ** 2
    c2 = 0.03 ** 2

    mu_a = cv2.GaussianBlur(a, (11, 11), 1.5)
    mu_b = cv2.GaussianBlur(b, (11, 11), 1.5)

    mu_a_sq = mu_a * mu_a
    mu_b_sq = mu_b * mu_b
    mu_ab = mu_a * mu_b

    sigma_a_sq = cv2.GaussianBlur(a * a, (11, 11), 1.5) - mu_a_sq
    sigma_b_sq = cv2.GaussianBlur(b * b, (11, 11), 1.5) - mu_b_sq
    sigma_ab = cv2.GaussianBlur(a * b, (11, 11), 1.5) - mu_ab

    num = (2.0 * mu_ab + c1) * (2.0 * sigma_ab + c2)
    den = (mu_a_sq + mu_b_sq + c1) * (sigma_a_sq + sigma_b_sq + c2)
    ssim_map = num / np.where(den == 0, 1e-12, den)
    return float(np.clip(np.mean(ssim_map), 0.0, 1.0))


def compute_sharpness_laplacian(gray_frame: np.ndarray) -> float:
    """Measure edge sharpness via variance of Laplacian on a normalized frame."""
    import cv2

    scaled = cv2.resize(gray_frame, (360, 640), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(scaled, cv2.CV_64F).var())


def _sample_gray_frames(video_path: Path, count: int) -> tuple[list[np.ndarray], int, int, float]:
    import cv2

    cap = cv2.VideoCapture(str(video_path))
    frames: list[np.ndarray] = []
    width = 0
    height = 0
    duration_sec = 0.0
    try:
        if not cap.isOpened():
            return frames, width, height, duration_sec
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if total > 0 and fps > 0:
            duration_sec = total / fps

        if total > 1:
            if count == 1:
                indices = [total // 2]
            else:
                indices = [
                    min(total - 1, max(0, int(total * (0.15 + 0.70 * i / (count - 1)))))
                    for i in range(count)
                ]
            for idx in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ok, frame = cap.read()
                if ok and frame is not None:
                    frames.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        else:
            while len(frames) < count:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                frames.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
    finally:
        cap.release()
    return frames, width, height, duration_sec


def evaluate_edited_video(
    raw_path: Path,
    edited_path: Path,
    qc_cfg: QcConfig,
    *,
    ffprobe_bin: str | None = None,
    hflipped: bool = False,
) -> QcReport:
    """Compare original vs edited video on frame dHash divergence, SSIM clarity, and metadata."""
    probe = probe_video(ffprobe_bin, edited_path)
    meta_clean = bool(probe["metadata_clean"])
    leaked_tags = list(probe["leaked_tags"])
    width = int(probe["width"])
    height = int(probe["height"])
    duration_sec = float(probe["duration_sec"])
    has_audio = bool(probe["has_audio"])

    raw_frames, _, _, _ = _sample_gray_frames(raw_path, max(1, qc_cfg.sample_frames))
    edit_frames, e_w, e_h, e_dur = _sample_gray_frames(
        edited_path, max(1, qc_cfg.sample_frames)
    )
    if width == 0:
        width = e_w
    if height == 0:
        height = e_h
    if duration_sec == 0.0:
        duration_sec = e_dur

    pairs = min(len(raw_frames), len(edit_frames))
    distances: list[int] = []
    ssims: list[float] = []
    raw_sharps: list[float] = []
    edit_sharps: list[float] = []
    for idx in range(pairs):
        phash_dist = hamming_distance_bits(
            compute_phash_bits(raw_frames[idx]),
            compute_phash_bits(edit_frames[idx]),
        )
        dhash_dist = hamming_distance_bits(
            compute_dhash_bits(raw_frames[idx]),
            compute_dhash_bits(edit_frames[idx]),
        )
        distances.append(max(phash_dist, dhash_dist))
        ssim_ref = np.fliplr(raw_frames[idx]) if hflipped else raw_frames[idx]
        ssims.append(compute_ssim_gray(ssim_ref, edit_frames[idx]))
        raw_sharps.append(compute_sharpness_laplacian(raw_frames[idx]))
        edit_sharps.append(compute_sharpness_laplacian(edit_frames[idx]))

    mean_dist = sum(distances) / len(distances) if distances else 0.0
    min_dist = float(min(distances)) if distances else 0.0
    mean_ssim = sum(ssims) / len(ssims) if ssims else 0.0
    avg_raw_sharp = sum(raw_sharps) / len(raw_sharps) if raw_sharps else 0.0
    avg_edit_sharp = sum(edit_sharps) / len(edit_sharps) if edit_sharps else 0.0
    sharpness_ratio = (avg_edit_sharp / avg_raw_sharp) if avg_raw_sharp > 1e-6 else 1.0

    reasons: list[str] = []
    if qc_cfg.enabled:
        if pairs == 0:
            reasons.append("no_decodable_frames")
        else:
            if mean_dist < qc_cfg.min_hash_distance:
                reasons.append(f"low_hash_distance ({mean_dist:.1f} < {qc_cfg.min_hash_distance:.1f})")
            if mean_ssim < qc_cfg.min_ssim:
                reasons.append(f"low_ssim ({mean_ssim:.2f} < {qc_cfg.min_ssim:.2f})")
            if sharpness_ratio < qc_cfg.min_sharpness_ratio:
                reasons.append(f"blurry_output ({sharpness_ratio:.2f} < {qc_cfg.min_sharpness_ratio:.2f})")
        if qc_cfg.require_clean_metadata and not meta_clean:
            reasons.append(f"leaked_metadata ({', '.join(leaked_tags[:2])})")
        if width > 0 and height > 0 and (height <= width or width < 720):
            reasons.append(f"invalid_resolution ({width}x{height})")

    return QcReport(
        passed=len(reasons) == 0,
        sampled_frames=pairs,
        mean_hash_distance=round(mean_dist, 2),
        min_frame_hash_distance=round(min_dist, 2),
        mean_ssim=round(mean_ssim, 4),
        sharpness_ratio=round(sharpness_ratio, 3),
        metadata_clean=meta_clean,
        leaked_tags=leaked_tags,
        width=width,
        height=height,
        duration_sec=round(duration_sec, 2),
        has_audio=has_audio,
        reasons=reasons,
    )
