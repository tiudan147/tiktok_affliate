"""Data models for Agent 2 (Video Anti-Reup Editor & Localizer)."""

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class EditStatus(StrEnum):
    EDITED = "EDITED"
    QC_FAILED = "QC_FAILED"
    FAILED = "FAILED"
    REJECTED_BY_USER = "REJECTED_BY_USER"


@dataclass(slots=True)
class EditPreset:
    """Randomized per-video FFmpeg transformation profile."""

    preset_id: str
    trim_start_sec: float = 0.2
    trim_end_sec: float = 0.2
    speed: float = 1.04
    zoom_pct: float = 6.0
    crop_offset_x: float = 0.0  # -0.20..+0.20 shift from center crop
    crop_offset_y: float = 0.0
    tilt_deg: float = 0.8
    brightness: float = 0.015
    contrast: float = 1.04
    saturation: float = 1.05
    gamma: float = 1.0
    hue_deg: float = 0.0
    grain_strength: int = 3
    use_vignette: bool = True
    hook_position: str = "top"  # "top" | "bottom"
    hook_style: str = "dark_pill"  # "dark_pill" | "warm_box" | "clean_outline"
    applied_tricks: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class QcReport:
    """Pre-publish visual/metadata audit comparing raw vs edited MP4."""

    passed: bool
    sampled_frames: int = 0
    mean_hash_distance: float = 0.0
    min_frame_hash_distance: float = 0.0
    mean_ssim: float = 0.0
    sharpness_ratio: float = 1.0
    metadata_clean: bool = True
    leaked_tags: list[str] = field(default_factory=list)
    width: int = 0
    height: int = 0
    duration_sec: float = 0.0
    has_audio: bool = False
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EditedVideoRecord:
    """Persisted record from `edited_videos` table."""

    id: int
    raw_aweme_id: str
    raw_path: str
    raw_sha256: str
    edited_path: str
    edited_sha256: str
    status: str
    preset_id: str
    hook_text: str
    audio_mode: str
    duration_sec: float
    width: int
    height: int
    hash_distance: float
    ssim_score: float = 0.0
    metadata_clean: bool = False
    qc_passed: bool = False
    reject_reason: str = ""
    created_at: int = 0
    updated_at: int = 0
    applied_tricks: str = ""
    ssim_score: float
    metadata_clean: bool
    qc_passed: bool
    reject_reason: str
    created_at: int
    updated_at: int
