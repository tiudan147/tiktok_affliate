"""Configuration loader for TikTok Affiliate automation."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

KeywordGroup = Literal["discovery", "boost", "reject", "niche"]

_VIDEO_FILTER_GROUP_KEYS: dict[str, str] = {
    "boost": "boost_keywords",
    "reject": "reject_keywords",
    "niche": "niche_keywords",
}

DEFAULT_CONFIG_PATH = Path("config/scout.yaml")
DEFAULT_DB_PATH = Path("data/db/scout.db")
DEFAULT_RAW_DIR = Path("data/1_raw")
DEFAULT_REJECT_KOL_DIR = Path("data/0_reject_kol")


@dataclass(slots=True)
class VideoFilterConfig:
    min_duration_sec: int = 6
    max_duration_sec: int = 60
    require_vertical: bool = True
    min_width: int = 720
    min_height: int = 1280
    min_digg_count: int = 200
    min_collect_count: int = 25
    require_fashion_keyword: bool = True
    reject_chinese_text: bool = True
    chinese_text_sample_frames: int = 5
    chinese_text_min_chars: int = 3
    chinese_text_min_frames: int = 2
    chinese_text_min_confidence: float = 0.55
    niche_keywords: list[str] = field(default_factory=list)
    reject_keywords: list[str] = field(default_factory=list)
    boost_keywords: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ScoringConfig:
    min_video_score: float = 35.0
    metadata_pool_target: int = 30
    min_distinct_kols_in_pool: int = 5
    min_downloads_per_run: int = 5
    max_downloads_per_run: int = 10
    max_diversity_per_kol: int = 2
    max_downloads_per_kol: int = 2
    max_downloads_per_trusted_kol: int = 4
    weight_engagement: float = 52.0
    weight_save_ratio: float = 20.0
    weight_freshness: float = 28.0
    weight_hd: float = 3.0
    weight_keyword: float = 5.0
    keyword_hit_points: float = 2.5


@dataclass(slots=True)
class KolLifecycleConfig:
    trial_promote_min_accepted: int = 3
    trial_max_rejected: int = 5
    consecutive_bad_runs_to_downgrade: int = 3
    consecutive_bad_runs_to_prune: int = 5
    stale_days_to_downgrade: int = 21
    stale_days_to_prune: int = 45
    kol_scan_cooldown_hours: int = 12
    downgraded_scan_cooldown_hours: int = 72
    keywords_per_run: int = 1
    discover_cooldown_hours: int = 4
    discover_max_scrolls: int = 3
    discover_target_new_kols: int = 2
    max_active_kols: int = 25
    min_discovery_keywords: int = 3
    max_discovery_keywords: int = 10
    keyword_min_searches: int = 3
    keyword_max_consecutive_empty: int = 3
    trusted_bypass_engagement: bool = False
    credibility_weight_video: float = 15.0
    credibility_weight_niche: float = 5.0
    credibility_weight_engagement: float = 50.0
    credibility_weight_hd: float = 5.0
    credibility_weight_freshness: float = 20.0
    credibility_weight_scale: float = 5.0
    credibility_reject_penalty: float = 15.0
    credibility_high_min: float = 65.0
    credibility_low_max: float = 38.0
    credibility_max_reject_hits: int = 3
    chinese_text_trust_penalty: float = 8.0


@dataclass(slots=True)
class ScoutConfig:
    niche: str = "fashion"
    direction: str = "Thời trang nữ tôn dáng, sexy gợi cảm vừa phải hướng đến phái nữ mua đồ mặc"
    video_filter: VideoFilterConfig = field(default_factory=VideoFilterConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    kol_lifecycle: KolLifecycleConfig = field(default_factory=KolLifecycleConfig)
    discovery_keywords: list[str] = field(
        default_factory=lambda: ["女装穿搭", "ootd穿搭", "显瘦穿搭", "日常穿搭"]
    )
    request_delay_min_sec: float = 2.0
    request_delay_max_sec: float = 5.0
    db_path: Path = DEFAULT_DB_PATH
    raw_dir: Path = DEFAULT_RAW_DIR
    reject_kol_dir: Path = DEFAULT_REJECT_KOL_DIR
    edited_dir: Path | None = None
    require_empty_edited_before_scout: bool = True


def _apply_dict(dc_obj: Any, values: dict[str, Any] | None) -> None:
    if not isinstance(values, dict):
        return
    for key, val in values.items():
        if hasattr(dc_obj, key) and val is not None:
            setattr(dc_obj, key, val)


def load_scout_config(config_path: Path = DEFAULT_CONFIG_PATH) -> ScoutConfig:
    """Load `scout.yaml` with safe defaults if fields are omitted."""
    cfg = ScoutConfig()
    if not config_path.exists():
        return cfg

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return cfg

    if isinstance(raw.get("niche"), str):
        cfg.niche = raw["niche"]
    if isinstance(raw.get("direction"), str):
        cfg.direction = raw["direction"]
    if isinstance(raw.get("require_empty_edited_before_scout"), bool):
        cfg.require_empty_edited_before_scout = raw["require_empty_edited_before_scout"]
    if isinstance(raw.get("edited_dir"), str) and raw["edited_dir"].strip():
        cfg.edited_dir = Path(raw["edited_dir"].strip())
    _apply_dict(cfg.video_filter, raw.get("video_filter"))
    _apply_dict(cfg.scoring, raw.get("scoring"))
    _apply_dict(cfg.kol_lifecycle, raw.get("kol_lifecycle"))
    if isinstance(raw.get("discovery_keywords"), list):
        cfg.discovery_keywords = [str(k) for k in raw["discovery_keywords"] if k]
    rate_limit = raw.get("rate_limit")
    if isinstance(rate_limit, dict):
        if rate_limit.get("request_delay_min_sec") is not None:
            cfg.request_delay_min_sec = float(rate_limit["request_delay_min_sec"])
        if rate_limit.get("request_delay_max_sec") is not None:
            cfg.request_delay_max_sec = float(rate_limit["request_delay_max_sec"])
    return cfg


def _get_keyword_list_ref(raw: dict[str, Any], group: KeywordGroup) -> list[str]:
    if group == "discovery":
        items = raw.setdefault("discovery_keywords", [])
        if not isinstance(items, list):
            items = []
            raw["discovery_keywords"] = items
        return items

    vf = raw.setdefault("video_filter", {})
    if not isinstance(vf, dict):
        vf = {}
        raw["video_filter"] = vf
    key = _VIDEO_FILTER_GROUP_KEYS[group]
    items = vf.setdefault(key, [])
    if not isinstance(items, list):
        items = []
        vf[key] = items
    return items


def list_keywords(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, list[str]]:
    """Return configured discovery, niche, boost, and reject keyword lists."""
    cfg = load_scout_config(config_path)
    return {
        "discovery": list(cfg.discovery_keywords),
        "niche": list(cfg.video_filter.niche_keywords),
        "boost": list(cfg.video_filter.boost_keywords),
        "reject": list(cfg.video_filter.reject_keywords),
    }


def update_keyword(
    config_path: Path,
    group: KeywordGroup,
    keyword: str,
    action: Literal["add", "remove"],
) -> tuple[bool, list[str]]:
    """Safely add or remove a keyword in YAML config and return (changed, updated_list)."""
    clean_kw = keyword.strip()
    if not clean_kw:
        raise ValueError("Keyword must not be empty.")

    raw: dict[str, Any] = {}
    if config_path.exists():
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded

    items = _get_keyword_list_ref(raw, group)
    normalized = [str(x) for x in items if str(x).strip()]

    if action == "add":
        if any(x.lower() == clean_kw.lower() for x in normalized):
            return False, normalized
        normalized.append(clean_kw)
    elif action == "remove":
        filtered = [x for x in normalized if x.lower() != clean_kw.lower()]
        if len(filtered) == len(normalized):
            return False, normalized
        normalized = filtered
    else:
        raise ValueError(f"Unsupported action: {action!r}")

    if group == "discovery":
        raw["discovery_keywords"] = normalized
    else:
        key = _VIDEO_FILTER_GROUP_KEYS[group]
        raw["video_filter"][key] = normalized

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return True, normalized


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


def set_config_value(
    config_path: Path, dotted_key: str, raw_value: str
) -> tuple[str, Any]:
    """Update a scalar setting in `scout.yaml` via dotted key (e.g. `scoring.max_downloads_per_run`)."""
    parts = [p.strip() for p in dotted_key.split(".") if p.strip()]
    if not parts or len(parts) > 2:
        raise ValueError(f"Invalid config key {dotted_key!r}; expected 'section.key' or 'key'.")

    cfg = load_scout_config(config_path)
    raw: dict[str, Any] = {}
    if config_path.exists():
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded

    parsed = _parse_scalar(raw_value)
    if len(parts) == 1:
        key = parts[0]
        if not hasattr(cfg, key) or isinstance(getattr(cfg, key), (VideoFilterConfig, ScoringConfig, KolLifecycleConfig, list)):
            raise KeyError(f"Unsupported scalar config key: {dotted_key!r}")
        raw[key] = parsed
    else:
        section, key = parts
        section_obj = getattr(cfg, section, None)
        if section == "rate_limit":
            if key not in ("request_delay_min_sec", "request_delay_max_sec"):
                raise KeyError(f"Unknown key {dotted_key!r}")
        elif section_obj is None or not hasattr(section_obj, key):
            raise KeyError(f"Unknown config key: {dotted_key!r}")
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
