"""VN Hashtag Radar filtering, 5-6 tag mix builder, and Viet-Trung trend bridge."""

from __future__ import annotations

from collections import defaultdict
import re
from typing import Any
import unicodedata

from src.agent3_publisher.config import HashtagRadarConfig

_HASHTAG_RE = re.compile(r"#([a-zA-Z0-9_\u00C0-\u1EF9]{3,32})")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def strip_accents_ascii(text: str) -> str:
    """Fold Vietnamese diacritics to ASCII for matching blocked/core tokens."""
    norm = unicodedata.normalize("NFKD", str(text or ""))
    no_marks = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return no_marks.replace("đ", "d").replace("Đ", "D").lower()


def normalize_vn_hashtag(raw: str) -> str:
    """Clean one hashtag token into lowercase alphanumeric+underscore form without '#'."""
    cleaned = str(raw or "").strip().lstrip("#").strip()
    cleaned = re.sub(r"[^\w]", "", cleaned, flags=re.UNICODE).lower()
    if len(cleaned) < 3 or len(cleaned) > 32:
        return ""
    if cleaned.isdigit():
        return ""
    if _CJK_RE.search(cleaned):
        return ""
    return cleaned


def extract_hashtags_from_captions(
    caption_items: list[dict[str, Any]],
    *,
    seed_query: str = "",
    source: str = "tiktok_search",
) -> list[dict[str, Any]]:
    """Aggregate raw hashtag candidates from scraped TikTok caption/card dicts."""
    agg: dict[str, dict[str, Any]] = {}
    for item in caption_items:
        text = str(item.get("text") or item.get("caption") or "")
        likes = max(0, int(item.get("likes") or 0))
        explicit_tags = item.get("hashtags") or []
        found = list(explicit_tags) + _HASHTAG_RE.findall(text)
        seen_in_item: set[str] = set()
        for raw_tag in found:
            tag = normalize_vn_hashtag(str(raw_tag))
            if not tag or tag in seen_in_item:
                continue
            seen_in_item.add(tag)
            bucket = agg.setdefault(
                tag,
                {
                    "tag": tag,
                    "source": source,
                    "seed_query": seed_query,
                    "seen_count": 0,
                    "sample_videos": 0,
                    "total_sample_likes": 0,
                },
            )
            bucket["seen_count"] += 1
            bucket["sample_videos"] += 1
            bucket["total_sample_likes"] += likes
    return list(agg.values())


def filter_vn_hashtag_candidates(
    candidates: list[dict[str, Any]],
    cfg: HashtagRadarConfig,
) -> list[dict[str, Any]]:
    """Filter spam/off-niche tags and classify into 'core' vs 'wave'."""
    core_folded = {strip_accents_ascii(normalize_vn_hashtag(t)): normalize_vn_hashtag(t) for t in cfg.core_hashtags}
    blocked_folded = {strip_accents_ascii(normalize_vn_hashtag(t)) for t in cfg.blocked_hashtags if normalize_vn_hashtag(t)}

    merged: dict[str, dict[str, Any]] = {}
    for item in candidates:
        tag = normalize_vn_hashtag(str(item.get("tag") or ""))
        if not tag:
            continue
        folded = strip_accents_ascii(tag)
        if not folded or folded in blocked_folded:
            continue
        if any(tok and len(tok) >= 4 and tok in folded for tok in blocked_folded):
            # Reject obvious compound off-niche/spam tags (e.g. myphamchinhhang, xuhuong2026)
            continue

        tier = "core" if folded in core_folded else "wave"
        cur = merged.setdefault(
            tag,
            {
                "tag": tag,
                "tier": tier,
                "source": str(item.get("source") or "tiktok_search"),
                "seed_query": str(item.get("seed_query") or ""),
                "seen_count": 0,
                "sample_videos": 0,
                "total_sample_likes": 0,
            },
        )
        cur["seen_count"] += max(1, int(item.get("seen_count") or 1))
        cur["sample_videos"] += max(0, int(item.get("sample_videos") or 0))
        cur["total_sample_likes"] += max(0, int(item.get("total_sample_likes") or 0))

    result = list(merged.values())
    result.sort(
        key=lambda r: (
            1 if r["tier"] == "wave" else 0,
            r["seen_count"],
            r["total_sample_likes"],
        ),
        reverse=True,
    )
    return result


def build_hashtag_mix(
    active_vn_tags: list[dict[str, Any]],
    cfg: HashtagRadarConfig,
    *,
    douyin_tags: list[str] | None = None,
) -> dict[str, Any]:
    """Assemble balanced 5-6 hashtag mix: 2 core + 2 VN wave + 1-2 localized Douyin tags."""
    chosen: list[str] = []
    chosen_folded: set[str] = set()

    def _try_add(raw_tag: str, dest_list: list[str]) -> bool:
        clean = normalize_vn_hashtag(raw_tag)
        if not clean:
            return False
        folded = strip_accents_ascii(clean)
        if folded in chosen_folded or len(chosen) >= cfg.max_hashtags_per_post:
            return False
        chosen.append(clean)
        chosen_folded.add(folded)
        dest_list.append(clean)
        return True

    core_picked: list[str] = []
    wave_picked: list[str] = []
    douyin_picked: list[str] = []

    db_core = [t["tag"] for t in active_vn_tags if str(t.get("tier") or "") == "core"]
    for c_tag in [*db_core, *cfg.core_hashtags]:
        if len(core_picked) >= cfg.target_core_count:
            break
        _try_add(str(c_tag), core_picked)

    db_wave = [t for t in active_vn_tags if str(t.get("tier") or "wave") == "wave"]
    for w_row in db_wave:
        if len(wave_picked) >= cfg.target_wave_count:
            break
        _try_add(str(w_row["tag"]), wave_picked)

    for d_tag in (douyin_tags or []):
        if len(douyin_picked) >= cfg.target_douyin_count:
            break
        _try_add(str(d_tag), douyin_picked)

    # Top up to max_hashtags_per_post (preferring remaining wave, then core) if slots remain
    for w_row in db_wave:
        if len(chosen) >= min(cfg.max_hashtags_per_post, cfg.target_core_count + cfg.target_wave_count + len(douyin_picked)):
            break
        _try_add(str(w_row["tag"]), wave_picked)
    for c_tag in cfg.core_hashtags:
        if len(chosen) >= max(4, cfg.target_core_count + cfg.target_wave_count):
            break
        _try_add(str(c_tag), core_picked)

    return {
        "hashtags": chosen,
        "core": core_picked,
        "vn_wave": wave_picked,
        "douyin_wave": douyin_picked,
    }


def summarize_tag_tiers(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize VN hashtag inventory counts by tier and source for UI/JSON."""
    by_tier: dict[str, int] = defaultdict(int)
    by_source: dict[str, int] = defaultdict(int)
    for r in rows:
        by_tier[str(r.get("tier") or "wave")] += 1
        by_source[str(r.get("source") or "unknown")] += 1
    return {
        "total_active": len(rows),
        "by_tier": dict(by_tier),
        "by_source": dict(by_source),
    }


def run_vn_hashtag_discovery(
    repo: Any,
    radar_cfg: HashtagRadarConfig,
    client: Any,
    *,
    seed_queries: list[str] | None = None,
    max_queries: int | None = None,
    use_creative_center: bool | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Run VN fashion hashtag scraping, filtering, DB upsert, and Viet-Trung bridge summary."""
    import time

    ts = now_ts if now_ts is not None else int(time.time())
    queries = (
        [q.strip() for q in seed_queries if q.strip()]
        if seed_queries
        else list(radar_cfg.seed_queries)
    )
    eff_max = max(1, int(max_queries if max_queries is not None else radar_cfg.max_queries_per_scan))
    eff_cc = radar_cfg.use_creative_center if use_creative_center is None else use_creative_center

    raw_res: dict[str, Any] = {
        "queries_scanned": [],
        "candidates": [],
        "creative_center_captcha_blocked": False,
    }
    if client is not None and hasattr(client, "scrape_vn_trending_hashtags"):
        raw_res = client.scrape_vn_trending_hashtags(
            queries,
            use_creative_center=eff_cc,
            max_queries=eff_max,
        )

    raw_candidates = list(raw_res.get("candidates") or [])
    filtered = filter_vn_hashtag_candidates(raw_candidates, radar_cfg)
    upsert_stats = repo.upsert_vn_hashtags(filtered, now_ts=ts)
    active_wave = repo.list_vn_hashtags(tier="wave", status="ACTIVE", limit=20)
    active_all = repo.list_vn_hashtags(status="ACTIVE", limit=60)
    mix_preview = build_hashtag_mix(active_all[:40], radar_cfg)
    bridge = repo.get_viet_trung_bridge_sources()
    return {
        "queries_scanned": list(raw_res.get("queries_scanned") or queries[:eff_max]),
        "raw_candidates_count": len(raw_candidates),
        "filtered_count": len(filtered),
        "stored": upsert_stats,
        "creative_center_captcha_blocked": bool(raw_res.get("creative_center_captcha_blocked", False)),
        "inventory_summary": summarize_tag_tiers(active_all),
        "top_wave_tags": active_wave,
        "default_mix_preview": mix_preview,
        "viet_trung_bridge": bridge,
    }
