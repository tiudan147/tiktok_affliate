"""Stage 2 tests for Agent 3 repository, trending levers, cadence guards, and publishing."""

import json
from pathlib import Path

from src.agent1_scout.models import VideoMetadata, VideoStatus
from src.agent1_scout.repository import ScoutRepository
from src.agent2_editor.models import EditStatus, QcReport
from src.agent2_editor.repository import EditorRepository
from src.agent3_publisher import cli
from src.agent3_publisher.config import (
    PublishSettings,
    PublisherConfig,
    PublisherWorkflowConfig,
)
from src.agent3_publisher.models import PublishStatus, UploadOutcome
from src.agent3_publisher.pipeline import PublisherPipeline
from src.agent3_publisher.repository import PublisherRepository
from src.agent3_publisher.tiktok_browser import TikTokCaptchaError
from src.common.db import get_connection


def _seed_edited_video(conn, edited_dir: Path, aweme_id: str, fname: str, score: float = 75.0) -> tuple[int, Path]:
    edited_dir.mkdir(parents=True, exist_ok=True)
    p = edited_dir / fname
    p.write_bytes(b"edited_mp4_" + aweme_id.encode("utf-8"))

    scout_repo = ScoutRepository(conn)
    scout_repo.upsert_kol(f"sec_{aweme_id}", nickname=f"KOL_{aweme_id}")
    scout_repo.record_video(
        VideoMetadata(
            aweme_id=aweme_id,
            desc="Váy body tôn dáng #穿搭",
            author_name=f"KOL_{aweme_id}",
            author_sec_uid=f"sec_{aweme_id}",
            duration_ms=11000,
            width=1080,
            height=1920,
            digg_count=2500,
            collect_count=400,
        ),
        status=VideoStatus.DOWNLOADED,
        score=score,
        local_path=f"data/1_raw/{fname}",
        sha256=f"raw_sha_{aweme_id}",
    )

    ed_repo = EditorRepository(conn)
    rec = ed_repo.record_edited_video(
        raw_aweme_id=aweme_id,
        raw_path=f"data/1_raw/{fname}",
        raw_sha256=f"raw_sha_{aweme_id}",
        edited_path=str(p),
        edited_sha256=f"edit_sha_{aweme_id}",
        status=EditStatus.EDITED,
        preset_id="warm_top",
        hook_text="",
        audio_mode="mute",
        qc=QcReport(passed=True, duration_sec=10.5, width=1080, height=1920, mean_hash_distance=11.0, mean_ssim=0.65),
    )
    return rec.id, p


class _FakeTikTokClient:
    def __init__(self, *, fail: bool = False, captcha: bool = False) -> None:
        self.fail = fail
        self.captcha = captcha
        self.calls: list[dict] = []

    def upload_video(self, video_path: Path, **kwargs) -> UploadOutcome:
        if self.captcha:
            raise TikTokCaptchaError("Captcha hit on publish")
        self.calls.append({"video_path": video_path, **kwargs})
        if self.fail:
            return UploadOutcome(success=False, status=PublishStatus.FAILED, error_message="upload timeout")
        return UploadOutcome(
            success=True,
            status=PublishStatus.POSTED,
            tiktok_url="https://www.tiktok.com/tiktokstudio/content",
            sound_title="Sunrise - Official Sound Studio",
        )


def test_stage2_pending_set_post_publish_moves_file_and_enforces_cadence(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "db" / "scout.db")
    edited_dir = tmp_path / "2_edited"
    published_dir = tmp_path / "3_published"
    eid1, p1 = _seed_edited_video(conn, edited_dir, "aw_1", "06122026_01.mp4", score=70.0)
    eid2, p2 = _seed_edited_video(conn, edited_dir, "aw_2", "06122026_02.mp4", score=85.0)

    cfg = PublisherConfig(
        publish=PublishSettings(max_posts_per_run=1, min_hours_between_posts=4.0, daily_post_cap=2),
        workflow=PublisherWorkflowConfig(
            db_path=tmp_path / "db" / "scout.db",
            edited_dir=edited_dir,
            published_dir=published_dir,
            profile_dir=tmp_path / "tiktok_profile",
        ),
    )
    repo = PublisherRepository(conn)
    client = _FakeTikTokClient()
    pipeline = PublisherPipeline(cfg, repo, client)

    # OpenClaw configures Trending levers & bumps priority on aw_1
    pipeline.set_post(
        "06122026_01.mp4",
        caption="Set váy này đi tiệc hay đi hẹn hò hợp hơn mấy bà?",
        hashtags="thoitrangnu,vaybody,ootd",
        caption_style="question_engagement",
        sound_query="chill",
        priority=10,
    )

    pending = repo.list_pending_edited_videos()
    assert len(pending) == 2
    # Priority bump put eid1 first despite aw_2 having higher scout score
    assert pending[0]["edited_video_id"] == eid1
    assert pending[0]["sound_query"] == "chill"

    ts0 = 1_700_000_000
    res1 = pipeline.run_publish(now_ts=ts0)
    assert res1["posted_count"] == 1
    assert res1["posted"][0]["edited_video_id"] == eid1
    assert res1["posted"][0]["sound_title"] == "Sunrise - Official Sound Studio"
    assert not p1.exists()
    assert (published_dir / "06122026_01.mp4").is_file()
    assert client.calls[0]["hashtags"] == ["thoitrangnu", "vaybody", "ootd"]

    # Immediate second run respects 4h cooldown unless ignore_cadence=True
    res_cool = pipeline.run_publish(now_ts=ts0 + 3600)
    assert res_cool["skipped_reason"] == "cadence_cooldown"
    assert res_cool["posted_count"] == 0
    assert p2.exists()

    # After 5h, second video posts cleanly -> daily cap (2) now reached
    res2 = pipeline.run_publish(now_ts=ts0 + 5 * 3600)
    assert res2["posted_count"] == 1
    assert (published_dir / "06122026_02.mp4").is_file()

    res_cap = pipeline.run_publish(now_ts=ts0 + 10 * 3600)
    assert res_cap["skipped_reason"] == "daily_post_cap_reached"


def test_stage2_failure_keeps_file_in_edited_and_cli_handles_captcha(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    conn = get_connection(tmp_path / "db" / "scout.db")
    edited_dir = tmp_path / "2_edited"
    published_dir = tmp_path / "3_published"
    _, p1 = _seed_edited_video(conn, edited_dir, "aw_fail", "06122026_09.mp4")

    cfg = PublisherConfig(
        workflow=PublisherWorkflowConfig(
            db_path=tmp_path / "db" / "scout.db",
            edited_dir=edited_dir,
            published_dir=published_dir,
            profile_dir=tmp_path / "tiktok_profile",
        )
    )
    repo = PublisherRepository(conn)
    pipeline = PublisherPipeline(cfg, repo, _FakeTikTokClient(fail=True))
    res = pipeline.run_publish(now_ts=1_700_000_000)
    assert res["posted_count"] == 0
    assert res["failed_count"] == 1
    assert p1.is_file()  # failed upload must NOT move or delete edited MP4

    cfg_path = tmp_path / "publisher.yaml"
    cfg_path.write_text(
        f"workflow:\n  db_path: {tmp_path / 'db' / 'scout.db'}\n  edited_dir: {edited_dir}\n  published_dir: {published_dir}\n  profile_dir: {tmp_path / 'tiktok_profile'}\n",
        encoding="utf-8",
    )

    class _CaptchaClient:
        def __init__(self, **_kw):
            pass

        def upload_video(self, *_a, **_kw):
            raise TikTokCaptchaError("Captcha during upload")

    monkeypatch.setattr(cli, "TikTokBrowserClient", _CaptchaClient)
    rc = cli.main(["--config", str(cfg_path), "run", "--ignore-cadence", "--json"])
    assert rc == 2
    assert json.loads(capsys.readouterr().out)["error"] == "captcha_required"
