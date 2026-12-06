"""Hard filters to reject non-video, low-quality, or off-niche Douyin posts."""

from __future__ import annotations

from src.agent1_scout.models import FilterResult, VideoCandidate
from src.common.config import VideoFilterConfig


def evaluate_hard_filters(
    candidate: VideoCandidate,
    cfg: VideoFilterConfig,
    *,
    trusted_kol: bool = False,
    check_boost_keyword: bool = True,
) -> FilterResult:
    """Apply deterministic rules before scoring or downloading.

    Trusted KOLs retain vertical/HD/duration/anti-spam/no-reject-keyword checks,
    but bypass low-engagement and caption-keyword gates so steady quality isn't wasted.
    On KOL wall scans (`check_boost_keyword=False`), all reject_keywords remain enforced
    while caption boost keywords only influence ranking score rather than rejecting posts.
    """
    meta = candidate.metadata

    if not meta.aweme_id:
        return FilterResult(False, "missing_aweme_id")
    if candidate.is_slideshow:
        return FilterResult(False, "slideshow_not_video")
    if candidate.is_ads:
        return FilterResult(False, "sponsored_ad")
    if not meta.play_urls:
        return FilterResult(False, "no_playable_url")

    duration_sec = meta.duration_ms / 1000.0
    if duration_sec < cfg.min_duration_sec:
        return FilterResult(False, f"too_short ({duration_sec:.1f}s)")
    if duration_sec > cfg.max_duration_sec:
        return FilterResult(False, f"too_long ({duration_sec:.1f}s)")

    if cfg.require_vertical and meta.width > 0 and meta.height > 0:
        if meta.height <= meta.width:
            return FilterResult(False, f"not_vertical ({meta.width}x{meta.height})")

    if meta.width > 0 and meta.height > 0:
        if meta.width < cfg.min_width or meta.height < cfg.min_height:
            return FilterResult(False, f"low_resolution ({meta.width}x{meta.height})")

    desc_lower = meta.desc.lower()
    for kw in cfg.reject_keywords:
        if kw.lower() in desc_lower:
            return FilterResult(False, f"reject_keyword:{kw}")

    if trusted_kol:
        return FilterResult(True, "")

    if meta.digg_count < cfg.min_digg_count:
        return FilterResult(False, f"low_likes ({meta.digg_count})")
    if meta.collect_count < cfg.min_collect_count:
        return FilterResult(False, f"low_collects ({meta.collect_count})")

    if check_boost_keyword and cfg.require_fashion_keyword and cfg.boost_keywords:
        if not any(kw.lower() in desc_lower for kw in cfg.boost_keywords):
            return FilterResult(False, "no_fashion_keyword")

    if not check_boost_keyword and cfg.require_fashion_keyword and cfg.niche_keywords:
        wall_pool = [kw.lower() for kw in (cfg.niche_keywords + cfg.boost_keywords)]
        if not any(kw in desc_lower for kw in wall_pool):
            return FilterResult(False, "off_niche_video")

    return FilterResult(True, "")
