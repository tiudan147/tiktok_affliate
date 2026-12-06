"""Configuration loader for Agent 3 (`config/publisher.yaml`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PUBLISHER_CONFIG_PATH = Path("config/publisher.yaml")


@dataclass(slots=True)
class PublishSettings:
    mode: str = "post"  # "post" | "schedule"
    sound_mode: str = "auto"  # "auto" | "none"
    default_hashtags: list[str] = field(
        default_factory=lambda: ["thoitrangnu", "phoidoxinh", "outfit", "ootd"]
    )
    max_posts_per_run: int = 1
    min_hours_between_posts: float = 4.0
    daily_post_cap: int = 3


@dataclass(slots=True)
class FeedbackConfig:
    viral_views_threshold: int = 1000
    low_view_cap: int = 200
    min_hours_before_eval: int = 24
    preset_reward_step: float = 0.2
    preset_penalty_step: float = 0.25
    kol_reward_points: float = 5.0
    kol_penalty_points: float = 6.0


@dataclass(slots=True)
class PublisherWorkflowConfig:
    db_path: Path = Path("data/db/scout.db")
    edited_dir: Path = Path("data/2_edited")
    published_dir: Path = Path("data/3_published")
    profile_dir: Path = Path("data/tiktok_profile")
    delete_raw_after_publish: bool = True
    archive_to_published_dir: bool = True


@dataclass(slots=True)
class HashtagRadarConfig:
    enabled: bool = True
    seed_queries: list[str] = field(
        default_factory=lambda: ["phối đồ nữ", "váy body", "đầm dự tiệc", "set đồ nữ"]
    )
    core_hashtags: list[str] = field(
        default_factory=lambda: ["thoitrangnu", "phoidoxinh", "outfit", "ootd"]
    )
    blocked_hashtags: list[str] = field(
        default_factory=lambda: [
            "fyp",
            "xuhuong",
            "viral",
            "tiktok",
            "trending",
            "foryou",
            "foryoupage",
            "reels",
            "xuhuongtiktok",
            "tiktokfashion",
            "nam",
            "trai",
            "mebe",
            "mypham",
            "skincare",
            "makeup",
            "doan",
            "thucung",
        ]
    )
    use_creative_center: bool = True
    max_queries_per_scan: int = 3
    target_core_count: int = 2
    target_wave_count: int = 2
    target_douyin_count: int = 2
    max_hashtags_per_post: int = 6
    bad_hashtag_uses_threshold: int = 3


@dataclass(slots=True)
class PublisherConfig:
    publish: PublishSettings = field(default_factory=PublishSettings)
    feedback: FeedbackConfig = field(default_factory=FeedbackConfig)
    workflow: PublisherWorkflowConfig = field(default_factory=PublisherWorkflowConfig)
    hashtag_radar: HashtagRadarConfig = field(default_factory=HashtagRadarConfig)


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


def load_publisher_config(
    config_path: Path = DEFAULT_PUBLISHER_CONFIG_PATH,
) -> PublisherConfig:
    """Load `config/publisher.yaml` with safe defaults if omitted."""
    cfg = PublisherConfig()
    if not config_path.exists():
        return cfg

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return cfg

    _apply_dict(cfg.publish, raw.get("publish"))
    _apply_dict(cfg.feedback, raw.get("feedback"))
    _apply_dict(cfg.workflow, raw.get("workflow"))
    _apply_dict(cfg.hashtag_radar, raw.get("hashtag_radar"))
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


def set_publisher_config_value(
    config_path: Path, dotted_key: str, raw_value: str
) -> tuple[str, Any]:
    """Update a scalar setting in `publisher.yaml` via `section.key`."""
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Invalid config key {dotted_key!r}; expected 'section.key'.")

    section, key = parts
    cfg = load_publisher_config(config_path)
    sec_obj = getattr(cfg, section, None)
    if sec_obj is None or not hasattr(sec_obj, key):
        raise KeyError(f"Unknown publisher config key: {dotted_key!r}")
    if isinstance(getattr(sec_obj, key), list):
        raise ValueError(f"List key {dotted_key!r} cannot be updated with scalar set.")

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
