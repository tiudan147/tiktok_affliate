"""Cross-agent feedback scoring, multi-lever trending analytics & executive directives for Agent 4."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import sqlite3
import time
from typing import Any, Callable

from src.agent3_publisher.config import FeedbackConfig, PublisherConfig
from src.agent3_publisher.repository import PublisherRepository
from src.agent4_director.config import DirectorConfig
from src.common.config import ScoutConfig

_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_INELIGIBLE_TOKENS = (
    "muted",
    "ineligible",
    "unoriginal",
    "violation",
    "not recommended",
    "tắt tiếng",
    "vi phạm",
    "không đủ điều kiện",
    "không phải là nguyên tác",
    "hạn chế",
    "chất lượng thấp",
    "reup",
)


def is_flagged_ineligible(eligibility_status: str) -> bool:
    """Return True when TikTok flagged a video as muted, unoriginal, or ineligible."""
    low = str(eligibility_status or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _INELIGIBLE_TOKENS)


def classify_post_outcome(
    row: dict[str, Any],
    cfg: FeedbackConfig,
) -> tuple[str, dict[str, Any]]:
    """Classify one post and return (outcome_label, adjustment_deltas)."""
    eligibility = str(row.get("eligibility_status") or "")
    views = int(row.get("views") or 0)
    full_watch = float(row.get("full_watch_pct") or 0.0)
    fyp_pct = float(row.get("fyp_pct") or 0.0)
    share_rate = float(row.get("share_rate") or 0.0)
    like_rate = float(row.get("like_rate") or 0.0)

    if is_flagged_ineligible(eligibility):
        return (
            "flagged_ineligible",
            {
                "preset_delta": -abs(cfg.preset_penalty_step),
                "kol_delta": -abs(cfg.kol_penalty_points),
                "keyword_points_delta": -1.0,
                "vn_hashtag_delta": -1.0,
                "preset_rejected": True,
            },
        )

    is_viral = (
        views >= cfg.viral_views_threshold
        or (full_watch >= 30.0 and fyp_pct >= 50.0 and views >= max(cfg.low_view_cap, 300))
        or (share_rate >= 0.02 and views >= max(cfg.low_view_cap, 200))
    )
    if is_viral:
        return (
            "viral_winner",
            {
                "preset_delta": abs(cfg.preset_reward_step),
                "kol_delta": abs(cfg.kol_reward_points),
                "keyword_points_delta": 2.0,
                "vn_hashtag_delta": 1.0,
                "preset_rejected": False,
            },
        )

    is_healthy = views >= cfg.low_view_cap and (
        full_watch >= 20.0 or like_rate >= 0.04 or fyp_pct >= 35.0 or views >= cfg.low_view_cap * 2
    )
    if is_healthy:
        return (
            "healthy",
            {
                "preset_delta": round(abs(cfg.preset_reward_step) * 0.5, 4),
                "kol_delta": round(abs(cfg.kol_reward_points) * 0.5, 2),
                "keyword_points_delta": 1.0,
                "vn_hashtag_delta": 0.5,
                "preset_rejected": False,
            },
        )

    return (
        "underperforming",
        {
            "preset_delta": -round(abs(cfg.preset_penalty_step) * 0.5, 4),
            "kol_delta": -round(abs(cfg.kol_penalty_points) * 0.5, 2),
            "keyword_points_delta": 0.0,
            "vn_hashtag_delta": -0.5,
            "preset_rejected": False,
        },
    )


def evaluate_published_feedback(
    repo: PublisherRepository,
    cfg: FeedbackConfig,
    *,
    bad_hashtag_uses_threshold: int = 3,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Evaluate mature or flagged TikTok posts and write rewards/penalties back to Agent 1, 2 & VN tags."""
    rows = repo.get_metrics_rows_for_feedback(cfg.min_hours_before_eval, now_ts=now_ts)
    counts = {
        "viral_winner": 0,
        "healthy": 0,
        "underperforming": 0,
        "flagged_ineligible": 0,
    }
    updated: list[dict[str, Any]] = []
    removed_vn_tags: list[str] = []

    for row in rows:
        label, deltas = classify_post_outcome(row, cfg)
        counts[label] += 1
        pid = int(row["id"])
        kol_uid = str(row.get("kol_sec_uid") or "")
        preset_id = str(row.get("preset_id") or "")
        keyword = str(row.get("discovery_keyword") or "")
        views = int(row.get("views") or 0)

        repo.apply_video_feedback(
            pid,
            kol_sec_uid=kol_uid,
            preset_id=preset_id,
            kol_delta=float(deltas["kol_delta"]),
            preset_delta=float(deltas["preset_delta"]),
            applied_tricks=str(row.get("applied_tricks") or ""),
            keyword=keyword,
            keyword_points_delta=float(deltas["keyword_points_delta"]),
            preset_rejected=bool(deltas["preset_rejected"]),
            now_ts=now_ts,
        )
        pruned_tags = repo.update_vn_hashtag_feedback(
            str(row.get("hashtags") or ""),
            points_delta=float(deltas["vn_hashtag_delta"]),
            views=views,
            bad_uses_threshold=bad_hashtag_uses_threshold,
            now_ts=now_ts,
        )
        removed_vn_tags.extend(t for t in pruned_tags if t not in removed_vn_tags)
        updated.append(
            {
                "published_id": pid,
                "tiktok_video_id": str(row.get("tiktok_video_id") or ""),
                "outcome": label,
                "views": views,
                "eligibility_status": str(row.get("eligibility_status") or ""),
                "preset_id": preset_id,
                "preset_delta": float(deltas["preset_delta"]),
                "kol_sec_uid": kol_uid,
                "kol_delta": float(deltas["kol_delta"]),
                "discovery_keyword": keyword,
                "keyword_points_delta": float(deltas["keyword_points_delta"]),
                "vn_hashtag_delta": float(deltas["vn_hashtag_delta"]),
            }
        )

    return {
        "evaluated_count": len(updated),
        "viral_count": counts["viral_winner"],
        "healthy_count": counts["healthy"],
        "underperforming_count": counts["underperforming"],
        "flagged_count": counts["flagged_ineligible"],
        "removed_vn_hashtags": removed_vn_tags,
        "updated": updated,
    }


def _duration_bucket(duration_sec: float) -> str:
    if duration_sec <= 0:
        return "unknown"
    if duration_sec <= 12.0:
        return "short_6_12s"
    if duration_sec <= 22.0:
        return "mid_12_22s"
    return "long_22s_plus"


def _summarize_bucket(items: list[dict[str, Any]], key: str) -> dict[str, Any]:
    n = len(items)
    if n == 0:
        return {"key": key, "count": 0}
    total_views = sum(int(r.get("views") or 0) for r in items)
    return {
        "key": key,
        "count": n,
        "avg_views": round(total_views / n, 1),
        "avg_early_3h_views": round(sum(int(r.get("views_early_3h") or 0) for r in items) / n, 1),
        "avg_watch_sec": round(sum(float(r.get("avg_watch_sec") or 0.0) for r in items) / n, 2),
        "avg_full_watch_pct": round(sum(float(r.get("full_watch_pct") or 0.0) for r in items) / n, 2),
        "avg_fyp_pct": round(sum(float(r.get("fyp_pct") or 0.0) for r in items) / n, 2),
        "avg_share_rate": round(sum(float(r.get("share_rate") or 0.0) for r in items) / n, 4),
        "avg_like_rate": round(sum(float(r.get("like_rate") or 0.0) for r in items) / n, 4),
        "avg_hash_distance": round(sum(float(r.get("hash_distance") or 0.0) for r in items) / n, 2),
        "flagged_count": sum(1 for r in items if is_flagged_ineligible(str(r.get("eligibility_status") or ""))),
    }


def _group_metrics(
    rows: list[dict[str, Any]],
    key_fn: Callable[[dict[str, Any]], str | list[str]],
) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        keys = key_fn(row)
        if isinstance(keys, str):
            keys = [keys] if keys else []
        for k in keys:
            if k:
                buckets[k].append(row)
    summaries = [_summarize_bucket(items, key) for key, items in buckets.items()]
    summaries.sort(key=lambda s: (s["avg_views"], s["avg_full_watch_pct"], s["count"]), reverse=True)
    return summaries


def build_trending_insights(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate channel stats across Agent 1/2/3 levers for strategic analysis."""
    if not rows:
        return {
            "total_posts": 0,
            "total_views": 0,
            "avg_views": 0.0,
            "avg_watch_sec": 0.0,
            "avg_full_watch_pct": 0.0,
            "flagged_posts": 0,
            "by_hour": [],
            "by_weekday": [],
            "by_duration_bucket": [],
            "by_sound": [],
            "by_preset": [],
            "by_trick": [],
            "by_hashtag": [],
            "by_caption_style": [],
            "by_kol": [],
            "by_discovery_keyword": [],
        }

    total_posts = len(rows)
    total_views = sum(int(r.get("views") or 0) for r in rows)
    by_hour = _group_metrics(
        rows,
        lambda r: f"{int(r['posted_hour']):02d}:00" if int(r.get("posted_hour", -1)) >= 0 else "",
    )
    by_weekday = _group_metrics(
        rows,
        lambda r: (
            _WEEKDAY_NAMES[int(r["posted_weekday"])]
            if 0 <= int(r.get("posted_weekday", -1)) < 7
            else ""
        ),
    )
    by_duration = _group_metrics(rows, lambda r: _duration_bucket(float(r.get("duration_sec") or 0.0)))
    by_sound = _group_metrics(rows, lambda r: str(r.get("sound_title") or "").strip() or "muted_or_default")
    by_preset = _group_metrics(rows, lambda r: str(r.get("preset_id") or "").strip() or "unknown")
    by_trick = _group_metrics(
        rows,
        lambda r: [
            tid.strip()
            for tid in str(r.get("applied_tricks") or "").split(",")
            if tid.strip()
        ],
    )
    by_caption_style = _group_metrics(rows, lambda r: str(r.get("caption_style") or "").strip() or "default")
    by_kol = _group_metrics(
        rows,
        lambda r: str(r.get("kol_nickname") or "").strip() or str(r.get("kol_sec_uid") or "").strip(),
    )
    by_keyword = _group_metrics(rows, lambda r: str(r.get("discovery_keyword") or "").strip())
    by_hashtag = _group_metrics(
        rows,
        lambda r: [
            tag.strip().lstrip("#").lower()
            for tag in str(r.get("hashtags") or "").replace(",", " ").split()
            if tag.strip().lstrip("#")
        ],
    )

    return {
        "total_posts": total_posts,
        "total_views": total_views,
        "avg_views": round(total_views / total_posts, 1),
        "avg_watch_sec": round(sum(float(r.get("avg_watch_sec") or 0.0) for r in rows) / total_posts, 2),
        "avg_full_watch_pct": round(sum(float(r.get("full_watch_pct") or 0.0) for r in rows) / total_posts, 2),
        "flagged_posts": sum(1 for r in rows if is_flagged_ineligible(str(r.get("eligibility_status") or ""))),
        "by_hour": by_hour,
        "by_weekday": by_weekday,
        "by_duration_bucket": by_duration,
        "by_sound": by_sound[:15],
        "by_preset": by_preset,
        "by_trick": by_trick[:20],
        "by_hashtag": by_hashtag[:20],
        "by_caption_style": by_caption_style,
        "by_kol": by_kol[:20],
        "by_discovery_keyword": by_keyword[:15],
    }


def _count_mp4s(folder: Path) -> int:
    if not folder.exists():
        return 0
    return sum(1 for p in folder.glob("*.mp4") if p.is_file())


def inspect_system_inventory(
    conn: sqlite3.Connection,
    cfg: DirectorConfig,
) -> dict[str, Any]:
    """Snapshot physical queues and SQLite counts across Agent 1, Agent 2, Agent 3."""
    kol_rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM kols GROUP BY status").fetchall()
    kols_by_status = {str(r["status"]): int(r["cnt"]) for r in kol_rows}

    kw_rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM keyword_runs GROUP BY status").fetchall()
    keywords_by_status = {str(r["status"]): int(r["cnt"]) for r in kw_rows}

    raw_mp4 = _count_mp4s(cfg.paths.raw_dir)
    edited_mp4 = _count_mp4s(cfg.paths.edited_dir)
    published_mp4 = _count_mp4s(cfg.paths.published_dir)

    pending_edit_rows = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM videos v
        WHERE v.status = 'DOWNLOADED'
          AND v.local_path != ''
          AND NOT EXISTS (
              SELECT 1 FROM edited_videos e
              WHERE e.raw_aweme_id = v.aweme_id AND e.status IN ('EDITED', 'REJECTED')
          )
        """
    ).fetchone()
    pending_publish_rows = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM edited_videos e
        WHERE e.status = 'EDITED' AND e.edited_path != ''
          AND NOT EXISTS (
              SELECT 1 FROM published_videos p
              WHERE p.edited_video_id = e.id AND p.status IN ('POSTED', 'SCHEDULED')
          )
        """
    ).fetchone()
    vn_wave_cnt = conn.execute(
        "SELECT COUNT(*) AS cnt FROM vn_trending_hashtags WHERE tier = 'wave' AND status = 'ACTIVE'"
    ).fetchone()

    return {
        "raw_mp4_count": raw_mp4,
        "edited_mp4_count": edited_mp4,
        "published_mp4_count": published_mp4,
        "pending_edit_count": int(pending_edit_rows["cnt"] or 0) if pending_edit_rows else 0,
        "pending_publish_count": int(pending_publish_rows["cnt"] or 0) if pending_publish_rows else 0,
        "kols_by_status": kols_by_status,
        "keywords_by_status": keywords_by_status,
        "vn_wave_tags_count": int(vn_wave_cnt["cnt"] or 0) if vn_wave_cnt else 0,
    }


def _find_chronic_flop_kols(
    rows: list[dict[str, Any]],
    *,
    min_posts: int,
    max_avg_views: int,
    min_age_hours: int = 24,
    now_ts: int | None = None,
) -> list[dict[str, Any]]:
    by_uid: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        uid = str(r.get("kol_sec_uid") or "").strip()
        if uid:
            by_uid[uid].append(r)

    min_age_sec = max(0, int(min_age_hours)) * 3600
    flops: list[dict[str, Any]] = []
    for uid, items in by_uid.items():
        flagged = sum(1 for x in items if is_flagged_ineligible(str(x.get("eligibility_status") or "")))
        mature_items = [
            x
            for x in items
            if now_ts is None
            or int(x.get("posted_at") or 0) <= 0
            or (now_ts - int(x.get("posted_at") or 0)) >= min_age_sec
        ]
        mature_avg = (
            sum(int(x.get("views") or 0) for x in mature_items) / len(mature_items)
            if mature_items
            else None
        )
        low_mature = mature_avg is not None and len(mature_items) >= max(1, min_posts) and mature_avg <= max_avg_views
        if low_mature or flagged >= 2:
            basis_items = mature_items if low_mature else items
            basis_avg = mature_avg if low_mature and mature_avg is not None else (sum(int(x.get("views") or 0) for x in items) / len(items))
            flops.append(
                {
                    "sec_uid": uid,
                    "nickname": str(items[0].get("kol_nickname") or uid),
                    "posts_count": len(basis_items),
                    "avg_views": round(basis_avg, 1),
                    "flagged_count": flagged,
                }
            )
    flops.sort(key=lambda x: (x["flagged_count"], -x["avg_views"]), reverse=True)
    return flops


def generate_system_directives(
    *,
    inventory: dict[str, Any],
    insights: dict[str, Any],
    bridge: dict[str, Any],
    published_rows: list[dict[str, Any]],
    director_cfg: DirectorConfig,
    scout_cfg: ScoutConfig,
    publisher_cfg: PublisherConfig,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Produce actionable strategic directives across Agent 1, Agent 2, and Agent 3."""
    total_posts = int(insights.get("total_posts") or 0)
    enough_data = total_posts >= director_cfg.strategy.min_posts_for_strategy
    flagged_posts = int(insights.get("flagged_posts") or 0)
    edited_remaining = int(inventory.get("edited_mp4_count") or 0)

    if flagged_posts > 0 and total_posts > 0 and (flagged_posts / total_posts) >= 0.3:
        overall_stance = "fix_anti_reup"
        headline = (
            f"Cảnh báo chất lượng: {flagged_posts}/{total_posts} bài bị tắt tiếng hoặc hạn chế đề xuất — "
            "cần siết preset Agent 2 trước khi đẩy thêm lượng."
        )
    elif edited_remaining > 0 and total_posts < director_cfg.strategy.min_posts_for_strategy:
        overall_stance = "drain_queue_build_data"
        headline = (
            f"Kho đang có {edited_remaining} video sạch ở 2_edited nhưng mới đăng {total_posts} bài — "
            "ưu tiên cho Agent 3 đăng đều và chạy Agent 4 gom thêm dữ liệu view thực tế."
        )
    elif enough_data and float(insights.get("avg_views") or 0.0) >= director_cfg.feedback.viral_views_threshold:
        overall_stance = "scale_winners"
        headline = (
            f"Kênh đang bắt sóng tốt ({total_posts} bài, TB {insights['avg_views']:.0f} view) — "
            "giữ đúng công thức giờ vàng + thời lượng thắng và nhân rộng nguồn KOL/từ khóa top."
        )
    elif edited_remaining > 0:
        overall_stance = "optimize_and_publish"
        headline = (
            f"Tiếp tục xả {edited_remaining} video trong 2_edited theo khung giờ tối ưu, "
            "đồng thời loại bớt nguồn yếu dựa trên hiệu suất thật."
        )
    else:
        overall_stance = "refill_pipeline"
        headline = "Kho 2_edited đã trống — mở đường cho Agent 1 săn lô nguồn mới theo sóng Việt–Trung."

    # Agent 1 directives
    agent1: list[dict[str, Any]] = []
    if edited_remaining > 0 and scout_cfg.require_empty_edited_before_scout:
        agent1.append(
            {
                "code": "hold_douyin_until_edited_empty",
                "summary": f"Giữ phanh cào Douyin vì data\\2_edited còn {edited_remaining} video chưa đăng.",
                "command": "",
            }
        )
    else:
        agent1.append(
            {
                "code": "run_scout_batch",
                "summary": "Kho 2_edited đã sạch — Agent 1 có thể chạy săn lô video mới ngay.",
                "command": ".\\.venv\\Scripts\\python.exe -m src.agent1_scout.cli run --json",
            }
        )

    flop_kols = _find_chronic_flop_kols(
        published_rows,
        min_posts=director_cfg.strategy.chronic_flop_min_posts,
        max_avg_views=director_cfg.strategy.chronic_flop_max_avg_views,
        min_age_hours=director_cfg.feedback.min_hours_before_eval,
        now_ts=now_ts,
    )
    for fk in flop_kols[:3]:
        if int(fk.get("flagged_count") or 0) >= 2:
            agent1.append(
                {
                    "code": "ban_ai_source_kol",
                    "sec_uid": fk["sec_uid"],
                    "nickname": fk["nickname"],
                    "summary": (
                        f"Kênh '{fk['nickname']}' có tới {fk['flagged_count']} bài bị TikTok đánh cờ "
                        "-> nguồn Douyin này có thể dùng filter AI/mặt giả hoặc reup gốc, nên cân nhắc ban vĩnh viễn bên Agent 1."
                    ),
                    "command": f".\\.venv\\Scripts\\python.exe -m src.agent1_scout.cli ban {fk['sec_uid']} --reason \"source_flagged_ai_or_unoriginal\" --json",
                }
            )
        agent1.append(
            {
                "code": "pause_flop_kol",
                "sec_uid": fk["sec_uid"],
                "nickname": fk["nickname"],
                "summary": (
                    f"Kênh '{fk['nickname']}' có {fk['posts_count']} bài đăng TikTok chỉ đạt "
                    f"TB {fk['avg_views']:.0f} view ({fk['flagged_count']} cảnh báo) -> tạm nghỉ {director_cfg.strategy.pause_flop_kol_days} ngày."
                ),
                "command": f".\\.venv\\Scripts\\python.exe -m src.agent1_scout.cli kol pause {fk['sec_uid']} --days {director_cfg.strategy.pause_flop_kol_days} --json",
            }
        )

    by_dur = insights.get("by_duration_bucket") or []
    if enough_data and by_dur and float(by_dur[0].get("avg_views") or 0.0) > 0:
        best_dur = by_dur[0]["key"]
        if best_dur == "short_6_12s" and scout_cfg.video_filter.max_duration_sec > 25:
            agent1.append(
                {
                    "code": "tighten_duration_to_short_sweet_spot",
                    "summary": (
                        f"Nhóm video ngắn (<=12s) đạt TB {by_dur[0]['avg_views']:.0f} view -> "
                        "nên hạ max_duration_sec xuống 20s để lọc trúng clip gọn dễ xem hết."
                    ),
                    "command": ".\\.venv\\Scripts\\python.exe -m src.agent1_scout.cli config set video_filter.max_duration_sec 20 --json",
                }
            )

    vn_waves = [w["tag"] for w in (bridge.get("vn_wave_hashtags") or [])[:5]]
    douyin_tags = [d["hashtag"] for d in (bridge.get("douyin_trusted_hashtags") or [])[:5]]
    if vn_waves and douyin_tags:
        agent1.append(
            {
                "code": "pair_viet_trung_keywords",
                "vn_waves": vn_waves,
                "douyin_trusted_hashtags": douyin_tags,
                "summary": (
                    f"Kết hợp sóng VN ({', '.join('#' + t for t in vn_waves[:3])}) "
                    f"với gu Douyin ({', '.join(douyin_tags[:3])}) để nạp từ khóa lai mới cho Agent 1."
                ),
                "command": ".\\.venv\\Scripts\\python.exe -m src.agent1_scout.cli keyword add discovery \"<từ_khóa_lai>\" --json",
            }
        )

    # Agent 2 directives
    agent2: list[dict[str, Any]] = []
    if int(inventory.get("pending_edit_count") or 0) > 0:
        agent2.append(
            {
                "code": "edit_pending_raw",
                "summary": f"Còn {inventory['pending_edit_count']} video gốc trong 1_raw chưa dựng -> chạy Agent 2.",
                "command": ".\\.venv\\Scripts\\python.exe -m src.agent2_editor.cli run --json",
            }
        )
    by_preset = insights.get("by_preset") or []
    for p in by_preset:
        if int(p.get("flagged_count") or 0) > 0:
            agent2.append(
                {
                    "code": "review_flagged_preset",
                    "preset_id": p["key"],
                    "summary": (
                        f"Preset '{p['key']}' dính {p['flagged_count']} bài tắt tiếng/hạn chế "
                        f"(độ lệch hash TB {p.get('avg_hash_distance', 0):.1f}) — cần đổi tổ hợp trick mạnh hơn "
                        "(hflip + breathing_zoom + fps_resample + subtle_frame + crisp_sharpen + strip_sei)."
                    ),
                    "command": ".\\.venv\\Scripts\\python.exe -m src.agent2_editor.cli set-tricks <target> \"hflip,asym_crop,breathing_zoom,fps_resample,crisp_sharpen,color_balance,subtle_frame,strip_sei\" --json",
                }
            )
            break

    # Agent 3 directives (publishing execution)
    agent3: list[dict[str, Any]] = []
    by_hour = insights.get("by_hour") or []
    if enough_data and by_hour and float(by_hour[0].get("avg_views") or 0.0) > 0:
        best_hr = by_hour[0]
        agent3.append(
            {
                "code": "prefer_best_posting_hour",
                "best_hour": best_hr["key"],
                "summary": (
                    f"Khung giờ {best_hr['key']} hiện đạt hiệu quả cao nhất ({best_hr['count']} bài, "
                    f"TB {best_hr['avg_views']:.0f} view) — ưu tiên lên lịch hoặc chạy Agent 3 quanh giờ này."
                ),
                "command": "",
            }
        )
    if (
        enough_data
        and float(insights.get("avg_views") or 0.0) >= director_cfg.feedback.viral_views_threshold
        and publisher_cfg.publish.daily_post_cap < 4
    ):
        agent3.append(
            {
                "code": "scale_daily_post_cap",
                "summary": (
                    f"Kênh đạt TB {insights['avg_views']:.0f} view/bài (>= {director_cfg.feedback.viral_views_threshold}) — "
                    "có thể tăng giới hạn đăng lên 4 bài/ngày."
                ),
                "command": ".\\.venv\\Scripts\\python.exe -m src.agent3_publisher.cli config set publish.daily_post_cap 4 --json",
            }
        )

    # Agent 4 self-directives (market research / VN hashtag radar)
    agent4: list[dict[str, Any]] = []
    if int(inventory.get("vn_wave_tags_count") or 0) < 6:
        agent4.append(
            {
                "code": "refresh_vn_hashtag_radar",
                "summary": f"Kho sóng hashtag Việt Nam còn ít ({int(inventory.get('vn_wave_tags_count') or 0)} < 6) — Agent 4 tự chạy discover-tags lấy trend VN mới.",
                "command": ".\\.venv\\Scripts\\python.exe -m src.agent4_director.cli discover-tags --json",
            }
        )

    return {
        "overall_stance": overall_stance,
        "headline": headline,
        "agent1_scout": agent1,
        "agent2_editor": agent2,
        "agent3_publisher": agent3,
        "agent4_director": agent4,
    }


def apply_safe_directives(
    conn: sqlite3.Connection,
    directives: dict[str, Any],
    director_cfg: DirectorConfig,
    *,
    now_ts: int | None = None,
) -> list[dict[str, Any]]:
    """Apply safe, reversible operational actions (pause chronic-flop KOLs; adjust safe cadence) when enabled."""
    ts = now_ts if now_ts is not None else int(time.time())
    applied: list[dict[str, Any]] = []

    for act in directives.get("agent1_scout") or []:
        if act.get("code") == "pause_flop_kol" and act.get("sec_uid"):
            pause_until = ts + max(1, director_cfg.strategy.pause_flop_kol_days) * 86400
            row = conn.execute(
                "SELECT status FROM kols WHERE sec_uid = ?",
                (act["sec_uid"],),
            ).fetchone()
            if row and str(row["status"]) in ("TRUSTED", "TRIAL", "DOWNGRADED"):
                conn.execute(
                    """
                    UPDATE kols
                    SET resume_status = status,
                        status = 'PAUSED',
                        paused_until = ?,
                        updated_at = ?
                    WHERE sec_uid = ?
                    """,
                    (pause_until, ts, act["sec_uid"]),
                )
                applied.append(
                    {
                        "agent": "agent1_scout",
                        "action": "pause_flop_kol",
                        "target": act["sec_uid"],
                        "days": director_cfg.strategy.pause_flop_kol_days,
                    }
                )
    if applied:
        conn.commit()
    return applied
