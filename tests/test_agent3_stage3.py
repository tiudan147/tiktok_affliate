"""Tests for Agent 3 cleanup, Agent 1 queue gate, and clean Agent 3/4 separation."""

from __future__ import annotations

from pathlib import Path
import sqlite3

from src.agent1_scout.models import VideoMetadata, VideoStatus
from src.agent1_scout.pipeline import ScoutPipeline
from src.agent1_scout.repository import ScoutRepository
from src.agent2_editor.models import EditStatus, QcReport
from src.agent2_editor.repository import EditorRepository
from src.agent3_publisher.config import (
    PublishSettings,
    PublisherConfig,
    PublisherWorkflowConfig,
)
from src.agent3_publisher.models import PublishStatus, UploadOutcome
from src.agent3_publisher.pipeline import PublisherPipeline
from src.agent3_publisher.repository import PublisherRepository
from src.common.config import ScoutConfig
from src.common.db import get_connection


def _seed_post_ready_video(
    conn: sqlite3.Connection,
    raw_dir: Path,
    edited_dir: Path,
    aweme_id: str,
    fname: str,
    *,
    preset_id: str = "preset_warm_a",
    keyword: str = "御姐穿搭",
    duration_sec: float = 10.5,
    hash_distance: float = 11.5,
) -> tuple[int, Path, Path]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    edited_dir.mkdir(parents=True, exist_ok=True)
    raw_path = raw_dir / fname
    edited_path = edited_dir / fname
    raw_path.write_bytes(b"raw_mp4_" + aweme_id.encode("utf-8"))
    edited_path.write_bytes(b"edited_mp4_" + aweme_id.encode("utf-8"))

    scout_repo = ScoutRepository(conn)
    scout_repo.upsert_kol(
        f"sec_{aweme_id}",
        nickname=f"KOL_{aweme_id}",
        source=f"discovery:{keyword}",
    )
    conn.execute("UPDATE kols SET trust_score = 60.0 WHERE sec_uid = ?", (f"sec_{aweme_id}",))
    conn.commit()
    scout_repo.record_keyword_search(keyword, videos_seen=10, new_kols_added=1, now_ts=1_700_000_000)
    scout_repo.record_video(
        VideoMetadata(
            aweme_id=aweme_id,
            desc="Váy body tôn dáng #ootd #thoitrang",
            author_name=f"KOL_{aweme_id}",
            author_sec_uid=f"sec_{aweme_id}",
            duration_ms=int(duration_sec * 1000),
            width=1080,
            height=1920,
            digg_count=2400,
            collect_count=380,
            share_count=120,
        ),
        status=VideoStatus.DOWNLOADED,
        score=82.0,
        local_path=str(raw_path),
        sha256=f"raw_sha_{aweme_id}",
    )

    ed_repo = EditorRepository(conn)
    rec = ed_repo.record_edited_video(
        raw_aweme_id=aweme_id,
        raw_path=str(raw_path),
        raw_sha256=f"raw_sha_{aweme_id}",
        edited_path=str(edited_path),
        edited_sha256=f"edit_sha_{aweme_id}",
        status=EditStatus.EDITED,
        preset_id=preset_id,
        hook_text="",
        audio_mode="mute",
        qc=QcReport(
            passed=True,
            duration_sec=duration_sec,
            width=1080,
            height=1920,
            mean_hash_distance=hash_distance,
            mean_ssim=0.68,
        ),
    )
    return rec.id, raw_path, edited_path


class _Stage3FakeClient:
    def __init__(
        self,
        *,
        scraped_metrics: list[ScrapedPostMetrics] | None = None,
        captcha_on_sync: bool = False,
    ) -> None:
        self.scraped_metrics = scraped_metrics or []
        self.captcha_on_sync = captcha_on_sync
        self.uploads: list[str] = []

    def upload_video(
        self,
        video_path: Path,
        *,
        caption: str,
        hashtags: list[str] | None = None,
        sound_mode: str = "auto",
        sound_query: str = "",
        publish_mode: str = "post",
    ) -> UploadOutcome:
        self.uploads.append(video_path.name)
        idx = len(self.uploads)
        return UploadOutcome(
            success=True,
            status=PublishStatus.POSTED,
            tiktok_video_id=f"749000{idx}",
            tiktok_url=f"https://www.tiktok.com/@channel/video/749000{idx}",
            sound_title=sound_query or "Nhac trend test",
        )

    def sync_channel_metrics(
        self,
        *,
        max_posts: int = 20,
        fetch_video_analytics: bool = True,
    ) -> list[ScrapedPostMetrics]:
        if self.captcha_on_sync:
            raise TikTokCaptchaError("CAPTCHA blocked sync!")
        return list(self.scraped_metrics)[:max_posts]


def test_published_videos_migration_adds_stage3_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    raw_conn = sqlite3.connect(db_path)
    raw_conn.executescript(
        """
        CREATE TABLE kols (
            sec_uid TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'TRIAL',
            last_checked_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE keyword_runs (keyword TEXT PRIMARY KEY);
        CREATE TABLE published_videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            edited_video_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'POSTED',
            created_at INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    raw_conn.commit()
    raw_conn.close()

    conn = get_connection(db_path)
    cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(published_videos)").fetchall()}
    conn.close()
    for expected in (
        "posted_weekday",
        "avg_watch_sec",
        "full_watch_pct",
        "fyp_pct",
        "search_pct",
        "eligibility_status",
        "views_early_3h",
        "like_rate",
        "comment_rate",
        "share_rate",
    ):
        assert expected in cols


def test_publish_cleans_raw_and_edited_both_modes(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "scout.db")
    raw_dir = tmp_path / "1_raw"
    edited_dir = tmp_path / "2_edited"
    published_dir = tmp_path / "3_published"
    _, raw1, edit1 = _seed_post_ready_video(conn, raw_dir, edited_dir, "aw_1", "06122026_01.mp4")
    _, raw2, edit2 = _seed_post_ready_video(conn, raw_dir, edited_dir, "aw_2", "06122026_02.mp4")

    # Mode 1: archive edited -> 3_published AND delete raw
    cfg_archive = PublisherConfig(
        publish=PublishSettings(max_posts_per_run=1),
        workflow=PublisherWorkflowConfig(
            db_path=tmp_path / "scout.db",
            edited_dir=edited_dir,
            published_dir=published_dir,
            profile_dir=tmp_path / "profile",
            delete_raw_after_publish=True,
            archive_to_published_dir=True,
        ),
    )
    pipe = PublisherPipeline(cfg_archive, PublisherRepository(conn), _Stage3FakeClient())
    res1 = pipe.run_publish(target="aw_1", ignore_cadence=True, now_ts=1_700_010_000)
    assert res1["posted_count"] == 1
    assert res1["posted"][0]["deleted_raw"] is True
    assert res1["posted"][0]["deleted_edited"] is True
    assert not raw1.exists()
    assert not edit1.exists()
    assert (published_dir / "06122026_01.mp4").is_file()

    # Mode 2: delete both raw & edited directly (archive_to_published_dir=False)
    cfg_unlink = PublisherConfig(
        publish=PublishSettings(max_posts_per_run=1),
        workflow=PublisherWorkflowConfig(
            db_path=tmp_path / "scout.db",
            edited_dir=edited_dir,
            published_dir=published_dir,
            profile_dir=tmp_path / "profile",
            delete_raw_after_publish=True,
            archive_to_published_dir=False,
        ),
    )
    pipe2 = PublisherPipeline(cfg_unlink, PublisherRepository(conn), _Stage3FakeClient())
    res2 = pipe2.run_publish(target="aw_2", ignore_cadence=True, now_ts=1_700_020_000)
    assert res2["posted_count"] == 1
    assert not raw2.exists()
    assert not edit2.exists()
    assert not (published_dir / "06122026_02.mp4").exists()
    conn.close()


def test_agent1_skips_douyin_until_edited_dir_empty(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "scout.db")
    raw_dir = tmp_path / "1_raw"
    edited_dir = tmp_path / "2_edited"
    reject_dir = tmp_path / "0_reject_kol"
    raw_dir.mkdir()
    edited_dir.mkdir()
    reject_dir.mkdir()
    pending_edit = edited_dir / "06122026_01.mp4"
    pending_edit.write_bytes(b"waiting_to_post")

    class _FailIfBrowserCalled:
        def search_fashion_posts(self, *a, **kw):  # pragma: no cover - must not run
            raise AssertionError("Douyin browser search must be skipped while 2_edited is non-empty")

        def fetch_user_profile_and_posts(self, *a, **kw):  # pragma: no cover - must not run
            raise AssertionError("Douyin KOL scan must be skipped while 2_edited is non-empty")

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=raw_dir,
        reject_kol_dir=reject_dir,
        edited_dir=edited_dir,
        require_empty_edited_before_scout=True,
    )
    repo = ScoutRepository(conn)
    pipeline = ScoutPipeline(cfg, repo, _FailIfBrowserCalled())

    res_blocked = pipeline.run_auto(now_ts=1_700_000_000)
    assert res_blocked["skipped_reason"] == "edited_queue_not_empty"
    assert res_blocked["edited_remaining_count"] == 1
    assert res_blocked["scan"]["kols_checked"] == 0

    # Once 2_edited is drained, Douyin scout is allowed to proceed normally
    pending_edit.unlink()
    cfg.discovery_keywords = []  # no keywords & no active KOLs -> exits cleanly without hitting fake browser
    res_ready = pipeline.run_auto(now_ts=1_700_000_100)
    assert res_ready.get("skipped_reason", "") == ""
    conn.close()


def test_agent3_run_publish_does_not_scrape_channel_metrics(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "scout.db")
    raw_dir = tmp_path / "1_raw"
    edited_dir = tmp_path / "2_edited"
    _seed_post_ready_video(conn, raw_dir, edited_dir, "aw_only_post", "06122026_03.mp4")

    class _UploadOnlyClient(_Stage3FakeClient):
        def sync_channel_metrics(self, *a, **kw):  # pragma: no cover - Agent 4 owns metrics sync now
            raise AssertionError("Agent 3 must not sync metrics; Agent 4 owns sync")

    cfg = PublisherConfig(
        publish=PublishSettings(max_posts_per_run=1),
        workflow=PublisherWorkflowConfig(
            db_path=tmp_path / "scout.db",
            edited_dir=edited_dir,
            published_dir=tmp_path / "3_published",
            profile_dir=tmp_path / "profile",
        ),
    )
    pipe = PublisherPipeline(cfg, PublisherRepository(conn), _UploadOnlyClient())
    res = pipe.run_publish(target="aw_only_post", ignore_cadence=True, now_ts=1_700_000_000)
    assert res["posted_count"] == 1
    assert "sync" not in res
    conn.close()
