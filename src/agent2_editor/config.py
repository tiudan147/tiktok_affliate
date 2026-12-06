"""Configuration loader for Agent 2 (`config/editor.yaml`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_EDITOR_CONFIG_PATH = Path("config/editor.yaml")


@dataclass(slots=True)
class TransformConfig:
    trim_start_min_sec: float = 0.15
    trim_start_max_sec: float = 0.35
    trim_end_min_sec: float = 0.15
    trim_end_max_sec: float = 0.35
    min_keep_duration_sec: float = 5.5
    speed_min: float = 1.03
    speed_max: float = 1.07
    zoom_min_pct: float = 4.5
    zoom_max_pct: float = 8.0
    brightness_jitter: float = 0.03
    contrast_min: float = 1.02
    contrast_max: float = 1.07
    saturation_min: float = 1.02
    saturation_max: float = 1.08
    grain_strength: int = 2
    enable_vignette: bool = False
    target_width: int = 1080
    target_height: int = 1920
    target_fps: int = 30
    video_crf: int = 18
    video_preset: str = "medium"
    audio_mode: str = "mute"  # "mute" | "altered_original"
    always_on_tricks: list[str] = field(
        default_factory=lambda: ["trim_edges", "asym_crop", "crisp_sharpen", "strip_sei"]
    )
    available_tricks: list[str] = field(
        default_factory=lambda: [
            "trim_edges",
            "hflip",
            "asym_crop",
            "micro_tilt",
            "breathing_zoom",
            "speed_shift",
            "fps_resample",
            "color_eq",
            "color_balance",
            "crisp_sharpen",
            "micro_grain",
            "subtle_frame",
            "micro_fade",
            "strip_sei",
            "vignette",
        ]
    )
    combo_optional_count: int = 5


@dataclass(slots=True)
class HookConfig:
    enabled: bool = False
    duration_sec: float = 3.5
    font_size: int = 46
    font_path: str = ""
    max_chars_per_line: int = 22
    templates: list[str] = field(
        default_factory=lambda: [
            "Phối đồ chuẩn dáng cực tôn eo",
            "Set này mặc đi chơi auto nổi bật",
            "Gợi ý outfit nhẹ nhàng mà cuốn",
            "Form này lên dáng gọn người lắm",
        ]
    )


@dataclass(slots=True)
class QcConfig:
    enabled: bool = True
    sample_frames: int = 5
    min_hash_distance: float = 4.0
    min_ssim: float = 0.20
    min_sharpness_ratio: float = 0.45
    require_clean_metadata: bool = True
    retry_on_low_hash: bool = True


@dataclass(slots=True)
class WorkflowConfig:
    max_videos_per_run: int = 10
    keep_raw_after_edit: bool = True
    raw_retention_days: int = 0
    db_path: Path = Path("data/db/scout.db")
    raw_dir: Path = Path("data/1_raw")
    edited_dir: Path = Path("data/2_edited")
    reject_edited_dir: Path = Path("data/0_reject_edited")
    fonts_dir: Path = Path("assets/fonts")


@dataclass(slots=True)
class EditorConfig:
    transform: TransformConfig = field(default_factory=TransformConfig)
    hook: HookConfig = field(default_factory=HookConfig)
    qc: QcConfig = field(default_factory=QcConfig)
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)


def _apply_dict(dc_obj: Any, values: dict[str, Any] | None) -> None:
    if not isinstance(values, dict):
        return
    for key, val in values.items():
        if not hasattr(dc_obj, key) or val is None:
            continue
        cur = getattr(dc_obj, key)
        if isinstance(cur, Path):
            setattr(dc_obj, key, Path(str(val)))
        else:
            setattr(dc_obj, key, val)


def load_editor_config(config_path: Path = DEFAULT_EDITOR_CONFIG_PATH) -> EditorConfig:
    """Load `config/editor.yaml` with safe defaults if omitted."""
    cfg = EditorConfig()
    if not config_path.exists():
        return cfg

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return cfg

    _apply_dict(cfg.transform, raw.get("transform"))
    _apply_dict(cfg.hook, raw.get("hook"))
    _apply_dict(cfg.qc, raw.get("qc"))
    _apply_dict(cfg.workflow, raw.get("workflow"))
    return cfg


def _parse_scalar(raw_val: str) -> Any:
    lower = raw_val.strip().lower()
    if lower in ("true", "false"):
        return lower == "true"
    try:
        return int(raw_val)
    except ValueError:
        pass
    try:
        return float(raw_val)
    except ValueError:
        return raw_val


def set_editor_config_value(
    config_path: Path, dotted_key: str, raw_value: str
) -> tuple[str, Any]:
    """Update a scalar setting in `editor.yaml` via `section.key`."""
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Invalid config key {dotted_key!r}; expected 'section.key'.")

    section, key = parts
    cfg = load_editor_config(config_path)
    sec_obj = getattr(cfg, section, None)
    if sec_obj is None or not hasattr(sec_obj, key):
        raise KeyError(f"Unknown editor config key: {dotted_key!r}")
    if isinstance(getattr(sec_obj, key), list):
        items = [x.strip() for x in raw_value.replace(",", " ").split() if x.strip()]
        if key in ("always_on_tricks", "available_tricks"):
            from src.agent2_editor.tricks import parse_tricks_spec

            items = parse_tricks_spec(items)
        parsed: Any = items
    else:
        parsed = _parse_scalar(raw_value)
    raw: dict[str, Any] = {}
    if config_path.exists():
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded
    sec_dict = raw.setdefault(section, {})
    if not isinstance(sec_dict, dict):
        sec_dict = {}
        raw[section] = sec_dict
    sec_dict[key] = parsed

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return dotted_key, parsed
