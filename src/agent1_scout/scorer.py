"""Fashion-focused viral & intent scoring engine."""

from __future__ import annotations

import math
import time

from src.agent1_scout.models import VideoMetadata
from src.common.config import ScoringConfig, VideoFilterConfig


def score_fashion_video(
    meta: VideoMetadata,
    filter_cfg: VideoFilterConfig,
    now_ts: int | None = None,
    *,
    keyword_weights: dict[str, float] | None = None,
    scoring_cfg: ScoringConfig | None = None,
) -> float:
    """Score a video using configurable weights for engagement, intent, freshness, HD, and niche fit."""
    ts = now_ts if now_ts is not None else int(time.time())
    sc = scoring_cfg or ScoringConfig()

    # Engagement & trend signal: viral likes, views (when available), saves, shares, comments.
    weighted_engagement = (
        meta.digg_count * 1.5
        + meta.collect_count * 4.0
        + meta.share_count * 3.0
        + meta.comment_count * 1.5
        + meta.play_count * 0.05
    )
    w_eng = max(0.0, sc.weight_engagement)
    engagement_score = (
        min(w_eng, math.log10(max(1.0, weighted_engagement)) * (w_eng / 5.0))
        if w_eng > 0
        else 0.0
    )

    # Save-to-like ratio bonus.
    w_save = max(0.0, sc.weight_save_ratio)
    save_ratio = meta.collect_count / max(1, meta.digg_count)
    intent_bonus = min(w_save, save_ratio * (w_save * 4.0)) if w_save > 0 else 0.0

    # Freshness decay: newer videos earn up to `weight_freshness`.
    w_fresh = max(0.0, sc.weight_freshness)
    if w_fresh <= 0:
        freshness_bonus = 0.0
    elif meta.create_time > 0:
        age_days = max(0.0, (ts - meta.create_time) / 86400.0)
        freshness_bonus = max(0.0, w_fresh * math.exp(-age_days / 21.0))
    else:
        freshness_bonus = w_fresh * 0.25

    # Resolution bonus for 1080p vertical content.
    hd_bonus = max(0.0, sc.weight_hd) if (meta.width >= 1080 and meta.height >= 1920) else 0.0

    # Niche keyword fit: reward clean keywords more, shrink penalized keywords.
    w_kw = max(0.0, sc.weight_keyword)
    desc_lower = meta.desc.lower()
    weights = keyword_weights or {}
    weighted_kw_hits = sum(
        float(weights.get(kw.lower(), 1.0))
        for kw in filter_cfg.boost_keywords
        if kw.lower() in desc_lower
    )
    keyword_bonus = (
        min(w_kw, weighted_kw_hits * max(0.0, sc.keyword_hit_points)) if w_kw > 0 else 0.0
    )

    return round(
        engagement_score + intent_bonus + freshness_bonus + hd_bonus + keyword_bonus,
        2,
    )
