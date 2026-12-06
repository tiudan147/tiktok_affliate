"""End-to-end orchestration pipeline for Agent 3 (TikTok Publisher)."""

from __future__ import annotations

from pathlib import Path
import shutil
import time
from typing import Any, Protocol

from src.agent3_publisher.config import PublisherConfig
from src.agent3_publisher.models import PublishStatus, UploadOutcome
from src.agent3_publisher.repository import PublisherRepository
from src.agent3_publisher.tiktok_browser import TikTokCaptchaError
from src.agent3_publisher.vn_hashtag_radar import (
    build_hashtag_mix,
    run_vn_hashtag_discovery,
)


class TikTokClientProtocol(Protocol):
    def upload_video(
        self,
        video_path: Path,
        *,
        caption: str,
        hashtags: list[str] | None = None,
        sound_mode: str = "auto",
        sound_query: str = "",
        publish_mode: str = "post",
    ) -> UploadOutcome: ...

    def scrape_vn_trending_hashtags(
        self,
        seed_queries: list[str],
        *,
        use_creative_center: bool = True,
        max_queries: int = 3,
    ) -> dict[str, Any]: ...


def _parse_hashtags(raw_tags: str, fallback: list[str]) -> list[str]:
    if not raw_tags.strip():
        return list(fallback)
    cleaned: list[str] = []
    for part in raw_tags.replace(",", " ").split():
        tag = part.strip().lstrip("#")
        if tag and tag not in cleaned:
            cleaned.append(tag)
    return cleaned or list(fallback)


class PublisherPipeline:
    """Publishes clean edited videos to TikTok with OpenClaw trending levers & cadence control."""

    def __init__(
        self,
        cfg: PublisherConfig,
        repo: PublisherRepository,
        client: TikTokClientProtocol,
        *,
        config_path: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.repo = repo
        self.client = client
        self.config_path = config_path

    def set_post(
        self,
        target: str,
        *,
        caption: str | None = None,
        hashtags: str | None = None,
        caption_style: str | None = None,
        sound_query: str | None = None,
        cover_sec: float | None = None,
        schedule_at: int | None = None,
        priority: int | None = None,
        source: str = "openclaw",
    ) -> dict[str, Any]:
        row = self.repo.resolve_edited_video(target)
        if row is None:
            raise ValueError(f"Khong tim thay video da edit tu '{target}'.")
        return self.repo.set_pending_post(
            int(row["id"]),
            caption=caption,
            hashtags=hashtags,
            caption_style=caption_style,
            sound_query=sound_query,
            cover_sec=cover_sec,
            schedule_at=schedule_at,
            priority=priority,
            source=source,
        )

    def _move_to_published(self, edited_path: Path) -> Path:
        pub_dir = self.cfg.workflow.published_dir
        pub_dir.mkdir(parents=True, exist_ok=True)
        dest = pub_dir / edited_path.name
        if dest.exists():
            dest = pub_dir / f"{edited_path.stem}_{int(time.time())}{edited_path.suffix}"
        shutil.move(str(edited_path), str(dest))
        return dest

    def _cleanup_posted_source_files(
        self,
        row: dict[str, Any],
        edited_path: Path,
    ) -> tuple[str, bool, bool]:
        """Remove posted video from `2_edited` (archive or unlink) and delete `1_raw` source."""
        dest_str = ""
        if self.cfg.workflow.archive_to_published_dir:
            dest_str = str(self._move_to_published(edited_path))
        elif edited_path.is_file():
            edited_path.unlink(missing_ok=True)

        deleted_raw = False
        if self.cfg.workflow.delete_raw_after_publish:
            candidates: list[str] = []
            for key in ("raw_path", "raw_local_path"):
                val = str(row.get(key) or "").strip()
                if val and val not in candidates:
                    candidates.append(val)
            for cand in candidates:
                rp = Path(cand)
                if rp.is_file():
                    rp.unlink(missing_ok=True)
                    deleted_raw = True
        return dest_str, not edited_path.exists(), deleted_raw

    def suggest_hashtag_mix(
        self, douyin_tags: list[str] | None = None
    ) -> dict[str, Any]:
        """Build 5-6 hashtag mix: 2 core + 2 VN wave + 1-2 localized Douyin tags."""
        active = self.repo.list_vn_hashtags(status="ACTIVE", limit=40)
        return build_hashtag_mix(
            active,
            self.cfg.hashtag_radar,
            douyin_tags=douyin_tags,
        )

    def discover_vn_tags(
        self,
        *,
        seed_queries: list[str] | None = None,
        max_queries: int | None = None,
        use_creative_center: bool | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Backward-compatible wrapper delegating VN hashtag radar discovery to shared helper."""
        return run_vn_hashtag_discovery(
            self.repo,
            self.cfg.hashtag_radar,
            self.client,
            seed_queries=seed_queries,
            max_queries=max_queries,
            use_creative_center=use_creative_center,
            now_ts=now_ts,
        )

    def run_publish(
        self,
        *,
        target: str | None = None,
        limit: int | None = None,
        ignore_cadence: bool = False,
        dry_run: bool = False,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        ts = now_ts if now_ts is not None else int(time.time())
        cadence = self.repo.get_cadence_state(now_ts=ts)

        if not ignore_cadence and not dry_run:
            if cadence["posts_today"] >= self.cfg.publish.daily_post_cap:
                return {
                    "skipped_reason": "daily_post_cap_reached",
                    "cadence": cadence,
                    "daily_post_cap": self.cfg.publish.daily_post_cap,
                    "posted_count": 0,
                    "failed_count": 0,
                    "posted": [],
                    "failed": [],
                    "dry_run_plan": [],
                }
            hrs = cadence["hours_since_last"]
            if hrs is not None and hrs < self.cfg.publish.min_hours_between_posts:
                wait_hrs = round(self.cfg.publish.min_hours_between_posts - hrs, 2)
                return {
                    "skipped_reason": "cadence_cooldown",
                    "wait_hours_remaining": wait_hrs,
                    "cadence": cadence,
                    "posted_count": 0,
                    "failed_count": 0,
                    "posted": [],
                    "failed": [],
                    "dry_run_plan": [],
                }

        eff_limit = max(1, int(limit if limit is not None else self.cfg.publish.max_posts_per_run))
        if not ignore_cadence:
            remaining_today = max(0, self.cfg.publish.daily_post_cap - cadence["posts_today"])
            eff_limit = min(eff_limit, remaining_today) if remaining_today > 0 else 0

        pending_rows = self.repo.list_pending_edited_videos(limit=50)
        eligible: list[dict[str, Any]] = []
        for row in pending_rows:
            ep = Path(str(row.get("edited_path") or ""))
            if not ep.is_file():
                continue
            if target:
                t_clean = target.strip()
                if (
                    str(row["edited_video_id"]) != t_clean
                    and str(row["raw_aweme_id"]) != t_clean
                    and ep.name != Path(t_clean).name
                ):
                    continue
            eligible.append(row)
            if len(eligible) >= eff_limit:
                break

        run_id = 0 if dry_run else self.repo.start_publish_run("publish", now_ts=ts)
        posted_items: list[dict[str, Any]] = []
        failed_items: list[dict[str, Any]] = []
        dry_run_plan: list[dict[str, Any]] = []

        try:
            for row in eligible:
                eid = int(row["edited_video_id"])
                edited_path = Path(str(row["edited_path"]))
                caption = (
                    str(row.get("planned_caption") or "").strip()
                    or str(row.get("hook_text") or "").strip()
                    or "Gợi ý phối đồ cực tôn dáng hôm nay"
                )
                fallback_tags = (
                    self.suggest_hashtag_mix()["hashtags"]
                    if self.repo.list_vn_hashtags(tier="wave", status="ACTIVE", limit=1)
                    else self.cfg.publish.default_hashtags
                )
                hashtags = _parse_hashtags(
                    str(row.get("planned_hashtags") or ""),
                    fallback_tags,
                )
                caption_style = str(row.get("caption_style") or "default")
                sound_query = str(row.get("sound_query") or "")
                cover_sec = float(row.get("cover_sec") or -1.0)
                schedule_at = int(row.get("schedule_at") or 0)
                eff_mode = "schedule" if schedule_at > ts else self.cfg.publish.mode

                if dry_run:
                    dry_run_plan.append(
                        {
                            "edited_video_id": eid,
                            "edited_path": str(edited_path),
                            "raw_aweme_id": row["raw_aweme_id"],
                            "duration_sec": row["duration_sec"],
                            "preset_id": row["preset_id"],
                            "caption": caption,
                            "hashtags": hashtags,
                            "caption_style": caption_style,
                            "sound_query": sound_query,
                            "sound_mode": self.cfg.publish.sound_mode,
                            "publish_mode": eff_mode,
                        }
                    )
                    continue

                outcome = self.client.upload_video(
                    edited_path,
                    caption=caption,
                    hashtags=hashtags,
                    sound_mode=self.cfg.publish.sound_mode,
                    sound_query=sound_query,
                    publish_mode=eff_mode,
                )

                if outcome.success:
                    dest_str, deleted_edited, deleted_raw = self._cleanup_posted_source_files(
                        row, edited_path
                    )
                    rec = self.repo.record_published_video(
                        edited_video_id=eid,
                        raw_aweme_id=str(row["raw_aweme_id"]),
                        kol_sec_uid=str(row.get("kol_sec_uid") or ""),
                        preset_id=str(row.get("preset_id") or ""),
                        duration_sec=float(row.get("duration_sec") or 0.0),
                        edited_path=str(edited_path),
                        published_path=dest_str,
                        tiktok_video_id=outcome.tiktok_video_id,
                        tiktok_url=outcome.tiktok_url,
                        caption=caption,
                        hashtags=" ".join(hashtags),
                        caption_style=caption_style,
                        sound_query=sound_query,
                        sound_title=outcome.sound_title,
                        cover_sec=cover_sec,
                        publish_mode=eff_mode,
                        scheduled_for=schedule_at,
                        status=outcome.status,
                        now_ts=ts,
                    )
                    self.repo.clear_pending_post(eid)
                    posted_items.append(
                        {
                            "published_id": rec.id,
                            "edited_video_id": eid,
                            "published_path": dest_str,
                            "deleted_edited": deleted_edited,
                            "deleted_raw": deleted_raw,
                            "tiktok_url": rec.tiktok_url,
                            "sound_title": rec.sound_title,
                            "caption": rec.caption,
                            "hashtags": rec.hashtags,
                            "posted_hour": rec.posted_hour,
                            "status": rec.status,
                        }
                    )
                else:
                    rec = self.repo.record_published_video(
                        edited_video_id=eid,
                        raw_aweme_id=str(row["raw_aweme_id"]),
                        kol_sec_uid=str(row.get("kol_sec_uid") or ""),
                        preset_id=str(row.get("preset_id") or ""),
                        duration_sec=float(row.get("duration_sec") or 0.0),
                        edited_path=str(edited_path),
                        published_path="",
                        caption=caption,
                        hashtags=" ".join(hashtags),
                        caption_style=caption_style,
                        sound_query=sound_query,
                        sound_title=outcome.sound_title,
                        publish_mode=eff_mode,
                        status=PublishStatus.FAILED,
                        error_message=outcome.error_message,
                        now_ts=ts,
                    )
                    failed_items.append(
                        {
                            "published_id": rec.id,
                            "edited_video_id": eid,
                            "edited_path": str(edited_path),
                            "error": outcome.error_message,
                        }
                    )

            if run_id:
                self.repo.finish_publish_run(
                    run_id,
                    posts_attempted=len(eligible),
                    posts_succeeded=len(posted_items),
                    posts_failed=len(failed_items),
                    now_ts=ts,
                )

            return {
                "run_id": run_id,
                "dry_run": dry_run,
                "skipped_reason": "",
                "cadence": self.repo.get_cadence_state(now_ts=ts),
                "pending_before": len(pending_rows),
                "posted_count": len(posted_items),
                "failed_count": len(failed_items),
                "posted": posted_items,
                "failed": failed_items,
                "dry_run_plan": dry_run_plan,
            }
        except TikTokCaptchaError as exc:
            if run_id:
                self.repo.finish_publish_run(
                    run_id,
                    posts_attempted=len(eligible),
                    posts_succeeded=len(posted_items),
                    posts_failed=len(failed_items) + 1,
                    error_message=f"captcha_required:{exc}",
                    now_ts=ts,
                )
            raise
        except Exception as exc:
            if run_id:
                self.repo.finish_publish_run(
                    run_id,
                    posts_attempted=len(eligible),
                    posts_succeeded=len(posted_items),
                    posts_failed=len(failed_items) + 1,
                    error_message=str(exc),
                    now_ts=ts,
                )
            raise
