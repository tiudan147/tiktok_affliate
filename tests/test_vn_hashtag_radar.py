"""Tests for Agent 3 VN Hashtag Radar, 5-6 hashtag mix, auto-pruning & Viet-Trung bridge."""

from __future__ import annotations

import json
from pathlib import Path

from src.agent1_scout.models import KolStatus, VideoMetadata, VideoStatus
from src.agent1_scout.repository import ScoutRepository
from src.agent3_publisher import cli
from src.agent3_publisher.config import (
    FeedbackConfig,
    HashtagRadarConfig,
    PublisherConfig,
    PublisherWorkflowConfig,
)
from src.agent3_publisher.models import PublishStatus
from src.agent3_publisher.pipeline import PublisherPipeline
from src.agent3_publisher.repository import PublisherRepository
from src.agent3_publisher.tiktok_browser import TikTokCaptchaError
from src.agent3_publisher.vn_hashtag_radar import (
    build_hashtag_mix,
    extract_hashtags_from_captions,
    filter_vn_hashtag_candidates,
)
from src.agent4_director.strategist import evaluate_published_feedback
from src.common.db import get_connection


class _FakeRadarClient:
    def __init__(self, *, captcha_search: bool = False, cc_blocked: bool = False) -> None:
        self.captcha_search = captcha_search
        self.cc_blocked = cc_blocked

    def upload_video(self, *a, **kw):  # pragma: no cover - not invoked here
        raise AssertionError("upload_video not expected")

    def scrape_vn_trending_hashtags(
        self,
        seed_queries: list[str],
        *,
        use_creative_center: bool = True,
        max_queries: int = 3,
    ) -> dict:
        if self.captcha_search:
            raise TikTokCaptchaError("CAPTCHA during VN search")
        captions = [
            {
                "text": "Váy trễ vai tiểu thư #thoitrangnu #vaytrevai #fyp #xuhuong #myphamchinhhang",
                "likes": 1200,
            },
            {
                "text": "Set đi biển tôn dáng #damdibien #vaytrevai #outfit",
                "likes": 950,
            },
        ]
        cands = extract_hashtags_from_captions(captions, seed_query=seed_queries[0], source="tiktok_search")
        return {
            "queries_scanned": seed_queries[:max_queries],
            "candidates": cands,
            "creative_center_captcha_blocked": self.cc_blocked,
        }


def test_filter_and_mix_5_to_6_hashtags() -> None:
    cfg = HashtagRadarConfig()
    raw = extract_hashtags_from_captions(
        [
            {"text": "#thoitrangnu #vaytrevai #fyp #xuhuong #myphamhan #1234 #御姐穿搭", "likes": 800},
            {"text": "#damdibien #vaytrevai #phoidoxinh", "likes": 1500},
        ],
        seed_query="váy body",
    )
    filtered = filter_vn_hashtag_candidates(raw, cfg)
    tags = {item["tag"]: item["tier"] for item in filtered}

    assert "fyp" not in tags
    assert "xuhuong" not in tags
    assert "myphamhan" not in tags
    assert tags["thoitrangnu"] == "core"
    assert tags["phoidoxinh"] == "core"
    assert tags["vaytrevai"] == "wave"
    assert tags["damdibien"] == "wave"

    mix = build_hashtag_mix(
        filtered,
        cfg,
        douyin_tags=["vaythuanthiet", "vayombody"],
    )
    assert len(mix["hashtags"]) == 6
    assert len(mix["core"]) == 2
    assert mix["vn_wave"] == ["vaytrevai", "damdibien"]
    assert mix["douyin_wave"] == ["vaythuanthiet", "vayombody"]


def test_discover_vn_tags_bridge_and_wave_pruning(tmp_path: Path) -> None:
    db_path = tmp_path / "scout.db"
    conn = get_connection(db_path)

    # Seed Agent 1 keyword & TRUSTED KOL with Chinese hashtags
    scout_repo = ScoutRepository(conn)
    scout_repo.upsert_kol("sec_t1", nickname="TrustedModel", status=KolStatus.TRUSTED, source="discovery:御姐穿搭")
    scout_repo.record_keyword_search("御姐穿搭", videos_seen=12, new_kols_added=2, now_ts=1_700_000_000)
    scout_repo.record_video(
        VideoMetadata(
            aweme_id="aw_t1",
            desc="纯欲连衣裙显瘦 #纯欲穿搭 #显瘦",
            author_name="TrustedModel",
            author_sec_uid="sec_t1",
            duration_ms=11000,
            width=1080,
            height=1920,
            digg_count=3000,
            collect_count=500,
        ),
        status=VideoStatus.DOWNLOADED,
        score=88.0,
        local_path=str(tmp_path / "raw" / "a.mp4"),
        sha256="sha_t1",
    )

    cfg = PublisherConfig(
        feedback=FeedbackConfig(min_hours_before_eval=24, viral_views_threshold=1000, low_view_cap=200),
        workflow=PublisherWorkflowConfig(
            db_path=db_path,
            edited_dir=tmp_path / "2_edited",
            published_dir=tmp_path / "3_published",
            profile_dir=tmp_path / "profile",
        ),
        hashtag_radar=HashtagRadarConfig(bad_hashtag_uses_threshold=3),
    )
    repo = PublisherRepository(conn)
    pipe = PublisherPipeline(cfg, repo, _FakeRadarClient())

    disc = pipe.discover_vn_tags(now_ts=1_700_000_100)
    assert disc["filtered_count"] == 4
    assert any(w["tag"] == "vaytrevai" for w in disc["top_wave_tags"])

    bridge = disc["viet_trung_bridge"]
    assert bridge["douyin_active_keywords"][0]["keyword"] == "御姐穿搭"
    assert any(t["hashtag"] == "纯欲穿搭" for t in bridge["douyin_trusted_hashtags"])
    assert repo.get_viet_trung_bridge_sources()["vn_wave_hashtags"]

    # Repeatedly losing VN wave tag (>=3 uses with muted/low views -> points <= -2.0) auto-prunes
    repo.upsert_vn_hashtags(
        [{"tag": "badwavetag", "tier": "wave", "source": "tiktok_search", "seen_count": 1}],
        now_ts=1_700_000_100,
    )
    for idx in range(3):
        repo.record_published_video(
            edited_video_id=100 + idx,
            raw_aweme_id="aw_t1",
            kol_sec_uid="sec_t1",
            preset_id="warm",
            duration_sec=10.0,
            edited_path=f"e{idx}.mp4",
            published_path=f"p{idx}.mp4",
            hashtags="thoitrangnu badwavetag",
            status=PublishStatus.POSTED,
            now_ts=1_700_000_000,
        )
    conn.execute("UPDATE published_videos SET views = 15, eligibility_status = 'muted'")
    conn.commit()

    fb = evaluate_published_feedback(repo, cfg.feedback, bad_hashtag_uses_threshold=3, now_ts=1_700_100_000)
    assert "badwavetag" in fb["removed_vn_hashtags"]
    bad_row = conn.execute("SELECT status FROM vn_trending_hashtags WHERE tag = 'badwavetag'").fetchone()
    core_row = conn.execute("SELECT status FROM vn_trending_hashtags WHERE tag = 'thoitrangnu'").fetchone()
    assert bad_row["status"] == "REMOVED"
    assert core_row["status"] == "ACTIVE"
    conn.close()


def test_cli_discover_tags_json_and_captcha_exit_2(tmp_path: Path, capsys, monkeypatch) -> None:
    cfg_path = tmp_path / "publisher.yaml"
    db_path = tmp_path / "scout.db"
    cfg_path.write_text(
        f"workflow:\n  db_path: {db_path}\n  edited_dir: {tmp_path / '2_edited'}\n  published_dir: {tmp_path / '3_published'}\n  profile_dir: {tmp_path / 'profile'}\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(cli, "TikTokBrowserClient", lambda *a, **kw: _FakeRadarClient())
    rc = cli.main(["--config", str(cfg_path), "discover-tags", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["filtered_count"] == 4
    assert "viet_trung_bridge" in payload

    monkeypatch.setattr(cli, "TikTokBrowserClient", lambda *a, **kw: _FakeRadarClient(captcha_search=True))
    rc_cap = cli.main(["--config", str(cfg_path), "discover-tags", "--json"])
    assert rc_cap == 2
    cap_out = json.loads(capsys.readouterr().out)
    assert cap_out["error"] == "captcha_required"
