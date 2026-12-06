"""SQLite persistence layer for Agent 3 (TikTok Publisher & Trending Levers)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

from src.agent3_publisher.models import PublishedVideoRecord, PublishStatus, ScrapedPostMetrics
from src.agent3_publisher.vn_hashtag_radar import normalize_vn_hashtag

_DOUYIN_HASHTAG_RE = re.compile(r"#([\w\u4e00-\u9fff]+)")


def _normalize_caption_key(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _extract_keyword_from_source(source: str) -> str:
    src = str(source or "").strip()
    if src.startswith("discovery:"):
        return src.split(":", 1)[1].strip()
    return ""


def _row_to_published(row: sqlite3.Row) -> PublishedVideoRecord:
    keys = set(row.keys())
    return PublishedVideoRecord(
        id=int(row["id"]),
        edited_video_id=int(row["edited_video_id"]),
        raw_aweme_id=str(row["raw_aweme_id"]),
        kol_sec_uid=str(row["kol_sec_uid"]),
        preset_id=str(row["preset_id"]),
        duration_sec=float(row["duration_sec"]),
        edited_path=str(row["edited_path"]),
        published_path=str(row["published_path"]),
        tiktok_video_id=str(row["tiktok_video_id"]),
        tiktok_url=str(row["tiktok_url"]),
        caption=str(row["caption"]),
        hashtags=str(row["hashtags"]),
        caption_style=str(row["caption_style"]),
        sound_query=str(row["sound_query"]),
        sound_title=str(row["sound_title"]),
        cover_sec=float(row["cover_sec"]),
        publish_mode=str(row["publish_mode"]),
        scheduled_for=int(row["scheduled_for"]),
        posted_hour=int(row["posted_hour"]),
        posted_weekday=int(row["posted_weekday"]) if "posted_weekday" in keys else -1,
        status=str(row["status"]),
        error_message=str(row["error_message"]),
        views=int(row["views"]),
        likes=int(row["likes"]),
        comments=int(row["comments"]),
        shares=int(row["shares"]),
        avg_watch_sec=float(row["avg_watch_sec"]) if "avg_watch_sec" in keys else 0.0,
        full_watch_pct=float(row["full_watch_pct"]) if "full_watch_pct" in keys else 0.0,
        fyp_pct=float(row["fyp_pct"]) if "fyp_pct" in keys else 0.0,
        search_pct=float(row["search_pct"]) if "search_pct" in keys else 0.0,
        eligibility_status=str(row["eligibility_status"]) if "eligibility_status" in keys else "",
        views_early_3h=int(row["views_early_3h"]) if "views_early_3h" in keys else 0,
        like_rate=float(row["like_rate"]) if "like_rate" in keys else 0.0,
        comment_rate=float(row["comment_rate"]) if "comment_rate" in keys else 0.0,
        share_rate=float(row["share_rate"]) if "share_rate" in keys else 0.0,
        feedback_applied=bool(row["feedback_applied"]),
        posted_at=int(row["posted_at"]),
        last_checked_at=int(row["last_checked_at"]),
        created_at=int(row["created_at"]),
        updated_at=int(row["updated_at"]),
    )


class PublisherRepository:
    """Persistence layer for Agent 3 inside shared `data/db/scout.db`."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def list_pending_edited_videos(self, limit: int = 20) -> list[dict[str, Any]]:
        """List clean EDITED videos not yet POSTED/SCHEDULED, enriched with Agent 1/2 metadata."""
        rows = self.conn.execute(
            """
            SELECT
                e.id AS edited_video_id,
                e.raw_aweme_id,
                e.raw_path,
                COALESCE(v.local_path, '') AS raw_local_path,
                e.edited_path,
                e.edited_sha256,
                e.preset_id,
                e.hook_text,
                e.duration_sec,
                e.width,
                e.height,
                COALESCE(e.hash_distance, 0.0) AS hash_distance,
                COALESCE(e.ssim_score, 0.0) AS ssim_score,
                v.kol_sec_uid,
                COALESCE(NULLIF(k.nickname, ''), v.author_name, '') AS author_name,
                COALESCE(v.desc, '') AS raw_desc,
                COALESCE(v.score, 0.0) AS scout_score,
                COALESCE(v.digg_count, 0) AS raw_digg_count,
                COALESCE(v.collect_count, 0) AS raw_collect_count,
                COALESCE(v.share_count, 0) AS raw_share_count,
                COALESCE(pp.caption, '') AS planned_caption,
                COALESCE(pp.hashtags, '') AS planned_hashtags,
                COALESCE(pp.caption_style, '') AS caption_style,
                COALESCE(pp.sound_query, '') AS sound_query,
                COALESCE(pp.cover_sec, -1.0) AS cover_sec,
                COALESCE(pp.schedule_at, 0) AS schedule_at,
                COALESCE(pp.priority, 0) AS priority
            FROM edited_videos e
            LEFT JOIN videos v ON e.raw_aweme_id = v.aweme_id
            LEFT JOIN kols k ON v.kol_sec_uid = k.sec_uid
            LEFT JOIN pending_posts pp ON e.id = pp.edited_video_id
            WHERE e.status = 'EDITED'
              AND e.edited_path != ''
              AND NOT EXISTS (
                  SELECT 1 FROM published_videos p
                  WHERE p.edited_video_id = e.id
                    AND p.status IN ('POSTED', 'SCHEDULED')
              )
            ORDER BY COALESCE(pp.priority, 0) DESC, COALESCE(v.score, 0.0) DESC, e.id ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def resolve_edited_video(self, target: str) -> dict[str, Any] | None:
        """Resolve an EDITED row by edited_video_id, raw_aweme_id, or filename."""
        cleaned = target.strip()
        if not cleaned:
            return None
        if cleaned.isdigit():
            row = self.conn.execute(
                """
                SELECT * FROM edited_videos
                WHERE status = 'EDITED' AND (id = ? OR raw_aweme_id = ?)
                ORDER BY id DESC LIMIT 1
                """,
                (int(cleaned), cleaned),
            ).fetchone()
            if row:
                return dict(row)
        fname = Path(cleaned).name
        if fname or cleaned:
            row = self.conn.execute(
                """
                SELECT * FROM edited_videos
                WHERE status = 'EDITED'
                  AND (raw_aweme_id = ? OR edited_path = ? OR edited_path LIKE ? OR edited_path LIKE ?)
                ORDER BY id DESC LIMIT 1
                """,
                (cleaned, cleaned, f"%/{fname}", f"%\\{fname}"),
            ).fetchone()
            if row:
                return dict(row)
        return None

    def set_pending_post(
        self,
        edited_video_id: int,
        *,
        caption: str | None = None,
        hashtags: str | None = None,
        caption_style: str | None = None,
        sound_query: str | None = None,
        cover_sec: float | None = None,
        schedule_at: int | None = None,
        priority: int | None = None,
        source: str = "openclaw",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        ts = now_ts if now_ts is not None else int(time.time())
        existing = self.conn.execute(
            "SELECT * FROM pending_posts WHERE edited_video_id = ?",
            (edited_video_id,),
        ).fetchone()
        cur = dict(existing) if existing else {}

        eff_caption = cur.get("caption", "") if caption is None else caption.strip()
        eff_tags = cur.get("hashtags", "") if hashtags is None else hashtags.strip()
        eff_style = cur.get("caption_style", "") if caption_style is None else caption_style.strip()
        eff_sound = cur.get("sound_query", "") if sound_query is None else sound_query.strip()
        eff_cover = float(cur.get("cover_sec", -1.0) if cover_sec is None else cover_sec)
        eff_sched = int(cur.get("schedule_at", 0) if schedule_at is None else schedule_at)
        eff_prio = int(cur.get("priority", 0) if priority is None else priority)

        self.conn.execute(
            """
            INSERT INTO pending_posts (
                edited_video_id, caption, hashtags, caption_style,
                sound_query, cover_sec, schedule_at, priority, source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(edited_video_id) DO UPDATE SET
                caption = excluded.caption,
                hashtags = excluded.hashtags,
                caption_style = excluded.caption_style,
                sound_query = excluded.sound_query,
                cover_sec = excluded.cover_sec,
                schedule_at = excluded.schedule_at,
                priority = excluded.priority,
                source = excluded.source,
                updated_at = excluded.updated_at
            """,
            (
                edited_video_id,
                eff_caption,
                eff_tags,
                eff_style,
                eff_sound,
                eff_cover,
                eff_sched,
                eff_prio,
                source,
                ts,
            ),
        )
        self.conn.commit()
        return {
            "edited_video_id": edited_video_id,
            "caption": eff_caption,
            "hashtags": eff_tags,
            "caption_style": eff_style,
            "sound_query": eff_sound,
            "cover_sec": eff_cover,
            "schedule_at": eff_sched,
            "priority": eff_prio,
            "source": source,
        }

    def clear_pending_post(self, edited_video_id: int) -> None:
        self.conn.execute(
            "DELETE FROM pending_posts WHERE edited_video_id = ?",
            (edited_video_id,),
        )
        self.conn.commit()

    def get_cadence_state(self, now_ts: int | None = None) -> dict[str, Any]:
        """Return last post timestamp and today's post count for anti-spam cadence checks."""
        ts = now_ts if now_ts is not None else int(time.time())
        last_row = self.conn.execute(
            """
            SELECT MAX(posted_at) AS last_ts FROM published_videos
            WHERE status IN ('POSTED', 'SCHEDULED') AND posted_at > 0
            """
        ).fetchone()
        last_posted_at = int(last_row["last_ts"] or 0) if last_row else 0

        day_start = int(
            datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        )
        today_row = self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM published_videos
            WHERE status IN ('POSTED', 'SCHEDULED') AND created_at >= ?
            """,
            (day_start,),
        ).fetchone()
        posts_today = int(today_row["cnt"] or 0) if today_row else 0
        hours_since_last = ((ts - last_posted_at) / 3600.0) if last_posted_at > 0 else None
        return {
            "last_posted_at": last_posted_at,
            "hours_since_last": round(hours_since_last, 2) if hours_since_last is not None else None,
            "posts_today": posts_today,
        }

    def record_published_video(
        self,
        *,
        edited_video_id: int,
        raw_aweme_id: str,
        kol_sec_uid: str,
        preset_id: str,
        duration_sec: float,
        edited_path: str,
        published_path: str,
        tiktok_video_id: str = "",
        tiktok_url: str = "",
        caption: str = "",
        hashtags: str = "",
        caption_style: str = "",
        sound_query: str = "",
        sound_title: str = "",
        cover_sec: float = -1.0,
        publish_mode: str = "post",
        scheduled_for: int = 0,
        status: str = PublishStatus.POSTED,
        error_message: str = "",
        now_ts: int | None = None,
    ) -> PublishedVideoRecord:
        ts = now_ts if now_ts is not None else int(time.time())
        posted_at = ts if status in (PublishStatus.POSTED, PublishStatus.SCHEDULED) else 0
        ref_ts = scheduled_for if (status == PublishStatus.SCHEDULED and scheduled_for > 0) else posted_at
        posted_hour = datetime.fromtimestamp(ref_ts).hour if ref_ts > 0 else -1
        posted_weekday = datetime.fromtimestamp(ref_ts).weekday() if ref_ts > 0 else -1

        cur = self.conn.execute(
            """
            INSERT INTO published_videos (
                edited_video_id, raw_aweme_id, kol_sec_uid, preset_id, duration_sec,
                edited_path, published_path, tiktok_video_id, tiktok_url,
                caption, hashtags, caption_style, sound_query, sound_title, cover_sec,
                publish_mode, scheduled_for, posted_hour, posted_weekday, status, error_message,
                posted_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                edited_video_id,
                raw_aweme_id,
                kol_sec_uid,
                preset_id,
                round(duration_sec, 2),
                edited_path,
                published_path,
                tiktok_video_id,
                tiktok_url,
                caption,
                hashtags,
                caption_style,
                sound_query,
                sound_title,
                cover_sec,
                publish_mode,
                scheduled_for,
                posted_hour,
                posted_weekday,
                status,
                error_message,
                posted_at,
                ts,
                ts,
            ),
        )
        pid = int(cur.lastrowid or 0)
        self.conn.commit()
        row = self.conn.execute(
            "SELECT * FROM published_videos WHERE id = ?", (pid,)
        ).fetchone()
        assert row is not None
        return _row_to_published(row)

    def start_publish_run(self, mode: str, *, now_ts: int | None = None) -> int:
        ts = now_ts if now_ts is not None else int(time.time())
        cur = self.conn.execute(
            "INSERT INTO publish_runs (mode, started_at) VALUES (?, ?)",
            (mode, ts),
        )
        self.conn.commit()
        return int(cur.lastrowid or 0)

    def finish_publish_run(
        self,
        run_id: int,
        *,
        posts_attempted: int = 0,
        posts_succeeded: int = 0,
        posts_failed: int = 0,
        error_message: str = "",
        now_ts: int | None = None,
    ) -> None:
        ts = now_ts if now_ts is not None else int(time.time())
        self.conn.execute(
            """
            UPDATE publish_runs
            SET posts_attempted = ?,
                posts_succeeded = ?,
                posts_failed = ?,
                error_message = ?,
                finished_at = ?
            WHERE id = ?
            """,
            (posts_attempted, posts_succeeded, posts_failed, error_message, ts, run_id),
        )
        self.conn.commit()

    def get_health_summary(self, now_ts: int | None = None) -> dict[str, Any]:
        status_rows = self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM published_videos GROUP BY status"
        ).fetchall()
        by_status = {str(r["status"]): int(r["cnt"]) for r in status_rows}
        pending_cnt = self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM edited_videos e
            WHERE e.status = 'EDITED' AND e.edited_path != ''
              AND NOT EXISTS (
                  SELECT 1 FROM published_videos p
                  WHERE p.edited_video_id = e.id AND p.status IN ('POSTED', 'SCHEDULED')
              )
            """
        ).fetchone()
        return {
            "published_by_status": by_status,
            "pending_count": int(pending_cnt["cnt"] or 0) if pending_cnt else 0,
            "cadence": self.get_cadence_state(now_ts=now_ts),
        }

    def list_published_videos(
        self,
        *,
        limit: int = 100,
        pending_feedback_only: bool = False,
    ) -> list[PublishedVideoRecord]:
        """List successfully posted/scheduled videos ordered newest first."""
        where_extra = "AND feedback_applied = 0" if pending_feedback_only else ""
        rows = self.conn.execute(
            f"""
            SELECT * FROM published_videos
            WHERE status IN ('POSTED', 'SCHEDULED') {where_extra}
            ORDER BY posted_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [_row_to_published(r) for r in rows]

    def _match_published_row(self, metrics: ScrapedPostMetrics) -> tuple[sqlite3.Row | None, str]:
        if metrics.tiktok_video_id.strip():
            row = self.conn.execute(
                """
                SELECT * FROM published_videos
                WHERE tiktok_video_id = ? AND status IN ('POSTED', 'SCHEDULED')
                ORDER BY id DESC LIMIT 1
                """,
                (metrics.tiktok_video_id.strip(),),
            ).fetchone()
            if row is not None:
                return row, "tiktok_video_id"

        if metrics.tiktok_url.strip():
            row = self.conn.execute(
                """
                SELECT * FROM published_videos
                WHERE tiktok_url = ? AND status IN ('POSTED', 'SCHEDULED')
                ORDER BY id DESC LIMIT 1
                """,
                (metrics.tiktok_url.strip(),),
            ).fetchone()
            if row is not None:
                return row, "tiktok_url"

        target_cap = _normalize_caption_key(metrics.caption)
        if target_cap:
            candidates = self.conn.execute(
                """
                SELECT * FROM published_videos
                WHERE status IN ('POSTED', 'SCHEDULED')
                ORDER BY posted_at DESC, id DESC
                LIMIT 100
                """
            ).fetchall()
            for r in candidates:
                stored_cap = _normalize_caption_key(str(r["caption"] or ""))
                if not stored_cap:
                    continue
                if stored_cap == target_cap or target_cap.startswith(stored_cap[:28]) or stored_cap in target_cap:
                    return r, "caption_match"
        return None, ""

    def update_published_metrics(
        self,
        metrics: ScrapedPostMetrics,
        *,
        now_ts: int | None = None,
    ) -> dict[str, Any] | None:
        """Persist latest scraped TikTok Studio metrics + snapshot for one published post."""
        ts = now_ts if now_ts is not None else int(time.time())
        row, matched_by = self._match_published_row(metrics)
        if row is None:
            return None

        pid = int(row["id"])
        views = max(int(row["views"] or 0), int(metrics.views or 0))
        likes = max(int(row["likes"] or 0), int(metrics.likes or 0))
        comments = max(int(row["comments"] or 0), int(metrics.comments or 0))
        shares = max(int(row["shares"] or 0), int(metrics.shares or 0))

        like_rate = round(likes / views, 4) if views > 0 else 0.0
        comment_rate = round(comments / views, 4) if views > 0 else 0.0
        share_rate = round(shares / views, 4) if views > 0 else 0.0

        posted_at = int(row["posted_at"] or 0)
        views_early_3h = int(row["views_early_3h"] or 0)
        if posted_at > 0 and 0 <= (ts - posted_at) <= 4 * 3600:
            views_early_3h = max(views_early_3h, views)

        tiktok_video_id = str(row["tiktok_video_id"] or "") or metrics.tiktok_video_id.strip()
        tiktok_url = str(row["tiktok_url"] or "") or metrics.tiktok_url.strip()
        sound_title = str(row["sound_title"] or "") or metrics.sound_title.strip()
        eligibility = metrics.eligibility_status.strip() or str(row["eligibility_status"] or "")
        avg_watch = (
            float(metrics.avg_watch_sec)
            if metrics.avg_watch_sec > 0
            else float(row["avg_watch_sec"] or 0.0)
        )
        full_watch = (
            float(metrics.full_watch_pct)
            if metrics.full_watch_pct > 0
            else float(row["full_watch_pct"] or 0.0)
        )
        fyp_pct = float(metrics.fyp_pct) if metrics.fyp_pct > 0 else float(row["fyp_pct"] or 0.0)
        search_pct = (
            float(metrics.search_pct)
            if metrics.search_pct > 0
            else float(row["search_pct"] or 0.0)
        )

        self.conn.execute(
            """
            UPDATE published_videos
            SET tiktok_video_id = ?,
                tiktok_url = ?,
                sound_title = ?,
                views = ?,
                likes = ?,
                comments = ?,
                shares = ?,
                avg_watch_sec = ?,
                full_watch_pct = ?,
                fyp_pct = ?,
                search_pct = ?,
                eligibility_status = ?,
                views_early_3h = ?,
                like_rate = ?,
                comment_rate = ?,
                share_rate = ?,
                last_checked_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                tiktok_video_id,
                tiktok_url,
                sound_title,
                views,
                likes,
                comments,
                shares,
                round(avg_watch, 2),
                round(full_watch, 2),
                round(fyp_pct, 2),
                round(search_pct, 2),
                eligibility,
                views_early_3h,
                like_rate,
                comment_rate,
                share_rate,
                ts,
                ts,
                pid,
            ),
        )
        self.conn.execute(
            """
            INSERT INTO video_metrics_snapshots (
                published_video_id, views, likes, comments, shares, captured_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (pid, views, likes, comments, shares, ts),
        )
        self.conn.commit()
        return {
            "published_id": pid,
            "matched_by": matched_by,
            "tiktok_video_id": tiktok_video_id,
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "avg_watch_sec": round(avg_watch, 2),
            "full_watch_pct": round(full_watch, 2),
            "fyp_pct": round(fyp_pct, 2),
            "eligibility_status": eligibility,
            "views_early_3h": views_early_3h,
            "like_rate": like_rate,
            "comment_rate": comment_rate,
            "share_rate": share_rate,
        }

    def get_metrics_rows_for_feedback(
        self,
        min_hours_before_eval: int,
        *,
        now_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch unevaluated published posts that are mature enough OR flagged ineligible."""
        ts = now_ts if now_ts is not None else int(time.time())
        min_posted_cutoff = ts - max(0, min_hours_before_eval) * 3600
        rows = self.conn.execute(
            """
            SELECT
                p.*,
                COALESCE(e.hash_distance, 0.0) AS hash_distance,
                COALESCE(e.ssim_score, 0.0) AS ssim_score,
                COALESCE(e.applied_tricks, '') AS applied_tricks,
                COALESCE(k.source, '') AS kol_source,
                COALESCE(NULLIF(k.nickname, ''), v.author_name, '') AS kol_nickname
            FROM published_videos p
            LEFT JOIN edited_videos e ON p.edited_video_id = e.id
            LEFT JOIN kols k ON p.kol_sec_uid = k.sec_uid
            LEFT JOIN videos v ON p.raw_aweme_id = v.aweme_id
            WHERE p.status IN ('POSTED', 'SCHEDULED')
              AND p.feedback_applied = 0
              AND p.posted_at > 0
              AND (
                  p.posted_at <= ?
                  OR TRIM(COALESCE(p.eligibility_status, '')) != ''
              )
            ORDER BY p.posted_at ASC, p.id ASC
            """,
            (min_posted_cutoff,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["discovery_keyword"] = _extract_keyword_from_source(str(d.get("kol_source") or ""))
            out.append(d)
        return out

    def _upsert_variant_delta(
        self,
        variant_type: str,
        variant_key: str,
        *,
        delta: float,
        rejected: bool,
        ts: int,
    ) -> None:
        if not variant_key or (delta == 0.0 and not rejected):
            return
        existing = self.conn.execute(
            """
            SELECT weight, reject_count FROM editor_variants
            WHERE variant_type = ? AND variant_key = ?
            """,
            (variant_type, variant_key),
        ).fetchone()
        if existing is None:
            init_weight = max(0.1, min(5.0, 1.0 + delta))
            self.conn.execute(
                """
                INSERT INTO editor_variants (
                    variant_type, variant_key, uses_count, reject_count, weight, last_used_at
                ) VALUES (?, ?, 1, ?, ?, ?)
                """,
                (variant_type, variant_key, 1 if rejected else 0, round(init_weight, 4), ts),
            )
        else:
            new_weight = max(0.1, min(5.0, float(existing["weight"]) + delta))
            new_reject = int(existing["reject_count"]) + (1 if rejected else 0)
            self.conn.execute(
                """
                UPDATE editor_variants
                SET weight = ?,
                    reject_count = ?,
                    last_used_at = ?
                WHERE variant_type = ? AND variant_key = ?
                """,
                (round(new_weight, 4), new_reject, ts, variant_type, variant_key),
            )

    def apply_video_feedback(
        self,
        published_id: int,
        *,
        kol_sec_uid: str,
        preset_id: str,
        kol_delta: float,
        preset_delta: float,
        applied_tricks: str = "",
        keyword: str = "",
        keyword_points_delta: float = 0.0,
        preset_rejected: bool = False,
        now_ts: int | None = None,
    ) -> None:
        """Apply closed-loop reward/penalty to `kols`, `editor_variants` (preset + tricks), and `keyword_runs`."""
        ts = now_ts if now_ts is not None else int(time.time())
        self.conn.execute(
            """
            UPDATE published_videos
            SET feedback_applied = 1,
                updated_at = ?
            WHERE id = ?
            """,
            (ts, published_id),
        )
        if kol_sec_uid and kol_delta != 0.0:
            self.conn.execute(
                """
                UPDATE kols
                SET trust_score = MAX(0.0, MIN(100.0, trust_score + ?)),
                    updated_at = ?
                WHERE sec_uid = ?
                """,
                (kol_delta, ts, kol_sec_uid),
            )
        self._upsert_variant_delta(
            "preset", preset_id, delta=preset_delta, rejected=preset_rejected, ts=ts
        )
        trick_delta = round(preset_delta * 0.6, 4)
        for tid in [t.strip() for t in str(applied_tricks or "").split(",") if t.strip()]:
            self._upsert_variant_delta(
                "trick", tid, delta=trick_delta, rejected=preset_rejected, ts=ts
            )
        if keyword and keyword_points_delta != 0.0:
            self.conn.execute(
                """
                UPDATE keyword_runs
                SET quality_points = MAX(0.0, quality_points + ?)
                WHERE keyword = ?
                """,
                (keyword_points_delta, keyword),
            )
        self.conn.commit()

    def get_published_analytics_rows(self, limit: int = 200) -> list[dict[str, Any]]:
        """Fetch published videos enriched with Agent 1 & Agent 2 levers for trending analysis."""
        rows = self.conn.execute(
            """
            SELECT
                p.*,
                COALESCE(e.hash_distance, 0.0) AS hash_distance,
                COALESCE(e.ssim_score, 0.0) AS ssim_score,
                COALESCE(e.applied_tricks, '') AS applied_tricks,
                COALESCE(k.source, '') AS kol_source,
                COALESCE(NULLIF(k.nickname, ''), v.author_name, '') AS kol_nickname
            FROM published_videos p
            LEFT JOIN edited_videos e ON p.edited_video_id = e.id
            LEFT JOIN kols k ON p.kol_sec_uid = k.sec_uid
            LEFT JOIN videos v ON p.raw_aweme_id = v.aweme_id
            WHERE p.status IN ('POSTED', 'SCHEDULED')
            ORDER BY p.posted_at DESC, p.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["discovery_keyword"] = _extract_keyword_from_source(str(d.get("kol_source") or ""))
            out.append(d)
        return out

    def upsert_vn_hashtags(
        self,
        items: list[dict[str, Any]],
        *,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Insert or accumulate scraped Vietnam fashion hashtags."""
        ts = now_ts if now_ts is not None else int(time.time())
        inserted = 0
        updated = 0
        for item in items:
            tag = normalize_vn_hashtag(str(item.get("tag") or ""))
            if not tag:
                continue
            tier = str(item.get("tier") or "wave")
            source = str(item.get("source") or "tiktok_search")
            seed_query = str(item.get("seed_query") or "")
            seen_cnt = max(1, int(item.get("seen_count") or 1))
            sample_videos = max(0, int(item.get("sample_videos") or 0))
            sample_likes = max(0, int(item.get("total_sample_likes") or 0))

            existing = self.conn.execute(
                "SELECT uses_count, quality_points, status FROM vn_trending_hashtags WHERE tag = ?",
                (tag,),
            ).fetchone()
            if existing is None:
                self.conn.execute(
                    """
                    INSERT INTO vn_trending_hashtags (
                        tag, tier, source, seed_query, seen_count,
                        sample_videos, total_sample_likes, status,
                        last_seen_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                    """,
                    (tag, tier, source, seed_query, seen_cnt, sample_videos, sample_likes, ts, ts, ts),
                )
                inserted += 1
            else:
                keep_removed = (
                    str(existing["status"]) == "REMOVED"
                    and int(existing["uses_count"]) >= 3
                    and float(existing["quality_points"]) <= -2.0
                )
                new_status = "REMOVED" if keep_removed else "ACTIVE"
                self.conn.execute(
                    """
                    UPDATE vn_trending_hashtags
                    SET tier = ?,
                        source = CASE WHEN source = 'creative_center' THEN source ELSE ? END,
                        seed_query = CASE WHEN ? != '' THEN ? ELSE seed_query END,
                        seen_count = seen_count + ?,
                        sample_videos = sample_videos + ?,
                        total_sample_likes = total_sample_likes + ?,
                        status = ?,
                        last_seen_at = ?,
                        updated_at = ?
                    WHERE tag = ?
                    """,
                    (
                        tier,
                        source,
                        seed_query,
                        seed_query,
                        seen_cnt,
                        sample_videos,
                        sample_likes,
                        new_status,
                        ts,
                        ts,
                        tag,
                    ),
                )
                updated += 1
        self.conn.commit()
        return {"inserted": inserted, "updated": updated, "total": inserted + updated}

    def list_vn_hashtags(
        self,
        *,
        tier: str | None = None,
        status: str = "ACTIVE",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """List stored Vietnam hashtags ordered by proven channel points & freshness."""
        where_parts = ["status = ?"]
        params: list[Any] = [status]
        if tier:
            where_parts.append("tier = ?")
            params.append(tier)
        where_sql = " AND ".join(where_parts)
        rows = self.conn.execute(
            f"""
            SELECT * FROM vn_trending_hashtags
            WHERE {where_sql}
            ORDER BY quality_points DESC, seen_count DESC, total_sample_likes DESC, last_seen_at DESC
            LIMIT ?
            """,
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_vn_hashtag_feedback(
        self,
        hashtags_str: str,
        *,
        points_delta: float,
        views: int,
        bad_uses_threshold: int = 3,
        now_ts: int | None = None,
    ) -> list[str]:
        """Update VN hashtag quality after post evaluation and auto-prune weak wave tags."""
        ts = now_ts if now_ts is not None else int(time.time())
        tags = [
            normalize_vn_hashtag(t)
            for t in str(hashtags_str or "").replace(",", " ").split()
            if normalize_vn_hashtag(t)
        ]
        removed: list[str] = []
        for tag in dict.fromkeys(tags):
            row = self.conn.execute(
                "SELECT tier, uses_count, quality_points, status FROM vn_trending_hashtags WHERE tag = ?",
                (tag,),
            ).fetchone()
            if row is None:
                continue
            new_uses = int(row["uses_count"]) + 1
            new_points = round(float(row["quality_points"]) + points_delta, 3)
            new_status = str(row["status"])
            if (
                str(row["tier"]) == "wave"
                and new_uses >= max(1, bad_uses_threshold)
                and new_points <= -2.0
            ):
                new_status = "REMOVED"
                removed.append(tag)
            self.conn.execute(
                """
                UPDATE vn_trending_hashtags
                SET uses_count = ?,
                    total_views = total_views + ?,
                    quality_points = ?,
                    status = ?,
                    updated_at = ?
                WHERE tag = ?
                """,
                (new_uses, max(0, int(views)), new_points, new_status, ts, tag),
            )
        if tags:
            self.conn.commit()
        return removed

    def get_viet_trung_bridge_sources(
        self,
        *,
        limit_vn: int = 12,
        limit_douyin: int = 12,
    ) -> dict[str, Any]:
        """Combine Agent 3 VN wave hashtags with Agent 1 active Douyin keywords & TRUSTED tags."""
        vn_wave = self.list_vn_hashtags(tier="wave", status="ACTIVE", limit=limit_vn)
        vn_core = self.list_vn_hashtags(tier="core", status="ACTIVE", limit=10)

        kw_rows = self.conn.execute(
            """
            SELECT keyword, status, search_count, total_new_kols, quality_points, ban_count
            FROM keyword_runs
            WHERE status != 'INACTIVE'
            ORDER BY quality_points DESC, total_new_kols DESC, search_count ASC
            LIMIT ?
            """,
            (limit_douyin,),
        ).fetchall()
        active_douyin_keywords = [dict(r) for r in kw_rows]
        active_kw_lower = {str(r["keyword"]).lower() for r in active_douyin_keywords}

        # Mine top Douyin #hashtags exclusively from TRUSTED KOLs' DOWNLOADED videos
        trusted_descs = self.conn.execute(
            """
            SELECT v.desc, v.score
            FROM videos v
            JOIN kols k ON v.kol_sec_uid = k.sec_uid
            WHERE k.status = 'TRUSTED' AND v.status = 'DOWNLOADED' AND v.score >= 40.0
            ORDER BY v.score DESC
            LIMIT 80
            """
        ).fetchall()
        douyin_counts: dict[str, int] = {}
        for r in trusted_descs:
            for match in _DOUYIN_HASHTAG_RE.findall(str(r["desc"] or "")):
                tok = match.strip()
                if len(tok) >= 2 and tok.lower() not in active_kw_lower:
                    douyin_counts[tok] = douyin_counts.get(tok, 0) + 1
        top_douyin_tags = [
            {"hashtag": k, "video_count": cnt}
            for k, cnt in sorted(douyin_counts.items(), key=lambda x: x[1], reverse=True)[:limit_douyin]
        ]
        return {
            "vn_wave_hashtags": vn_wave,
            "vn_core_hashtags": vn_core,
            "douyin_active_keywords": active_douyin_keywords,
            "douyin_trusted_hashtags": top_douyin_tags,
        }
