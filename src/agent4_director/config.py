"""Configuration loader for Agent 4 (`config/director.yaml`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from src.agent3_publisher.config import FeedbackConfig

DEFAULT_DIRECTOR_CONFIG_PATH = Path("config/director.yaml")


@dataclass(slots=True)
class DirectorFeedbackConfig(FeedbackConfig):
    bad_hashtag_uses_threshold: int = 3


@dataclass(slots=True)
class StrategyConfig:
    min_posts_for_strategy: int = 3
    chronic_flop_min_posts: int = 2
    chronic_flop_max_avg_views: int = 120
    pause_flop_kol_days: int = 7
    auto_apply_safe_actions: bool = False
    sync_max_posts: int = 20
    fetch_video_analytics: bool = True


@dataclass(slots=True)
class DirectorPathsConfig:
    db_path: Path = Path("data/db/scout.db")
    profile_dir: Path = Path("data/tiktok_profile")
    scout_config_path: Path = Path("config/scout.yaml")
    editor_config_path: Path = Path("config/editor.yaml")
    publisher_config_path: Path = Path("config/publisher.yaml")
    raw_dir: Path = Path("data/1_raw")
    edited_dir: Path = Path("data/2_edited")
    published_dir: Path = Path("data/3_published")
    journals_dir: Path = Path("data/journals")


@dataclass(slots=True)
class DirectorConfig:
    feedback: DirectorFeedbackConfig = field(default_factory=DirectorFeedbackConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    paths: DirectorPathsConfig = field(default_factory=DirectorPathsConfig)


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


def load_director_config(
    config_path: Path = DEFAULT_DIRECTOR_CONFIG_PATH,
) -> DirectorConfig:
    """Load `config/director.yaml` with safe defaults if omitted."""
    cfg = DirectorConfig()
    if not config_path.exists():
        return cfg

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return cfg

    _apply_dict(cfg.feedback, raw.get("feedback"))
    _apply_dict(cfg.strategy, raw.get("strategy"))
    _apply_dict(cfg.paths, raw.get("paths"))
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


def set_director_config_value(
    config_path: Path, dotted_key: str, raw_value: str
) -> tuple[str, Any]:
    """Update a scalar setting in `director.yaml` via `section.key`."""
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"Invalid config key {dotted_key!r}; expected 'section.key'.")

    section, key = parts
    cfg = load_director_config(config_path)
    sec_obj = getattr(cfg, section, None)
    if sec_obj is None or not hasattr(sec_obj, key):
        raise KeyError(f"Unknown director config key: {dotted_key!r}")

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
