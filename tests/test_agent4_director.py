"""Tests for Agent 4 (System Director): metrics sync, feedback scoring, directives & --apply."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from src.agent1_scout.models import VideoMetadata, VideoStatus
from src.agent1_scout.repository import ScoutRepository
from src.agent2_editor.models import EditStatus, QcReport
from src.agent2_editor.repository import EditorRepository
from src.agent3_publisher.models import PublishStatus, ScrapedPostMetrics
from src.agent3_publisher.repository import PublisherRepository
from src.agent3_publisher.tiktok_browser import (
    TikTokCaptchaError,
    parse_channel_metrics_rows,
    parse_compact_count,
    parse_metric_float,
)
from src.agent4_director import cli as director_cli
from src.agent4_director.config import (
    DirectorConfig,
    DirectorFeedbackConfig,
    DirectorPathsConfig,
    StrategyConfig,
)
from src.agent4_director.pipeline import DirectorPipeline
from src.common.db import get_connection


def _seed_kol_and_published(
    conn: sqlite3.Connection,
    *,
    aweme_id: str,
    kol_uid: str,
    preset_id: str,
    keyword: str,
    duration_sec: float,
    tiktok_video_id: str,
    hashtags: str,
    posted_at: int,
    views: int = 0,
    eligibility: str = "",
) -> int:
    scout_repo = ScoutRepository(conn)
    scout_repo.upsert_kol(kol_uid, nickname=f"KOL_{kol_uid}", source=f"discovery:{keyword}")
    conn.execute("UPDATE kols SET trust_score = 60.0 WHERE sec_uid = ?", (kol_uid,))
    conn.commit()
    scout_repo.record_keyword_search(keyword, videos_seen=10, new_kols_added=1, now_ts=posted_at)
    scout_repo.record_video(
        VideoMetadata(
            aweme_id=aweme_id,
            desc="Váy body tôn dáng #纯欲穿搭",
            author_name=f"KOL_{kol_uid}",
            author_sec_uid=kol_uid,
            duration_ms=int(duration_sec * 1000),
            width=1080,
            height=1920,
            digg_count=2000,
            collect_count=300,
        ),
        status=VideoStatus.DOWNLOADED,
        score=80.0,
        local_path=f"1_raw/{aweme_id}.mp4",
        sha256=f"sha_{aweme_id}",
    )
    ed_repo = EditorRepository(conn)
    ed = ed_repo.record_edited_video(
        raw_aweme_id=aweme_id,
        raw_path=f"1_raw/{aweme_id}.mp4",
        raw_sha256=f"sha_{aweme_id}",
        edited_path=f"2_edited/{aweme_id}.mp4",
        edited_sha256=f"ed_sha_{aweme_id}",
        status=EditStatus.EDITED,
        preset_id=preset_id,
        hook_text="",
        audio_mode="mute",
        qc=QcReport(passed=True, duration_sec=duration_sec, width=1080, height=1920, mean_hash_distance=11.0, mean_ssim=0.65),
    )
    pub_repo = PublisherRepository(conn)
    rec = pub_repo.record_published_video(
        edited_video_id=ed.id,
        raw_aweme_id=aweme_id,
        kol_sec_uid=kol_uid,
        preset_id=preset_id,
        duration_sec=duration_sec,
        edited_path=f"2_edited/{aweme_id}.mp4",
        published_path=f"3_published/{aweme_id}.mp4",
        tiktok_video_id=tiktok_video_id,
        caption=f"Cap {aweme_id}",
        hashtags=hashtags,
        sound_title="Nhac test",
        status=PublishStatus.POSTED,
        now_ts=posted_at,
    )
    if views > 0 or eligibility:
        conn.execute(
            "UPDATE published_videos SET views = ?, eligibility_status = ? WHERE id = ?",
            (views, eligibility, rec.id),
        )
        conn.commit()
    return rec.id


def test_agent4_sync_feedback_directives_and_auto_pause_apply(tmp_path: Path) -> None:
    assert parse_compact_count("1.2K") == 1200
    assert parse_metric_float("34.5%") == 34.5
    parsed = parse_channel_metrics_rows(
        [
            {
                "tiktok_url": "https://www.tiktok.com/@u/video/7490001",
                "caption": "Test #ootd",
                "views": "2.1K",
                "likes": "150",
                "comments": "8",
                "shares": "42",
                "avg_watch_sec": "9.8s",
                "full_watch_pct": "36%",
                "fyp_pct": "70%",
            }
        ]
    )
    assert parsed[0].views == 2100

    db_path = tmp_path / "scout.db"
    conn = get_connection(db_path)
    t_post = 1_700_000_000

    # Winner KOL post + Chronic flop KOL (2 muted/low posts)
    _seed_kol_and_published(
        conn,
        aweme_id="aw_win",
        kol_uid="kol_win",
        preset_id="preset_win",
        keyword="御姐穿搭",
        duration_sec=10.0,
        tiktok_video_id="7490001",
        hashtags="thoitrangnu songdouyin",
        posted_at=t_post,
    )
    _seed_kol_and_published(
        conn,
        aweme_id="aw_flop_1",
        kol_uid="kol_flop",
        preset_id="preset_bad",
        keyword="甜辣穿搭",
        duration_sec=26.0,
        tiktok_video_id="7490002",
        hashtags="thoitrangnu",
        posted_at=t_post,
    )
    _seed_kol_and_published(
        conn,
        aweme_id="aw_flop_2",
        kol_uid="kol_flop",
        preset_id="preset_bad",
        keyword="甜辣穿搭",
        duration_sec=26.0,
        tiktok_video_id="7490003",
        hashtags="thoitrangnu",
        posted_at=t_post,
    )

    class _FakeMetricsClient:
        def sync_channel_metrics(self, **kw):
            return [
                ScrapedPostMetrics(
                    tiktok_video_id="7490001",
                    views=1850,
                    likes=150,
                    comments=10,
                    shares=45,
                    avg_watch_sec=9.5,
                    full_watch_pct=36.0,
                    fyp_pct=72.0,
                ),
                ScrapedPostMetrics(
                    tiktok_video_id="7490002",
                    views=30,
                    eligibility_status="muted",
                ),
                ScrapedPostMetrics(
                    tiktok_video_id="7490003",
                    views=40,
                    eligibility_status="unoriginal",
                ),
            ]

    cfg = DirectorConfig(
        feedback=DirectorFeedbackConfig(min_hours_before_eval=24, viral_views_threshold=1000, low_view_cap=200),
        strategy=StrategyConfig(min_posts_for_strategy=3, chronic_flop_min_posts=2, auto_apply_safe_actions=True),
        paths=DirectorPathsConfig(
            db_path=db_path,
            profile_dir=tmp_path / "profile",
            scout_config_path=tmp_path / "scout.yaml",
            editor_config_path=tmp_path / "editor.yaml",
            publisher_config_path=tmp_path / "publisher.yaml",
            raw_dir=tmp_path / "1_raw",
            edited_dir=tmp_path / "2_edited",
            published_dir=tmp_path / "3_published",
            journals_dir=tmp_path / "journals",
        ),
    )
    repo = PublisherRepository(conn)
    director = DirectorPipeline(cfg, repo, _FakeMetricsClient())

    # Cycle 1 at +25h evaluates all 3 posts, updates DB rewards/penalties, issues directives & auto-pauses kol_flop!
    res = director.run_cycle(now_ts=t_post + 25 * 3600)
    assert res["sync"]["matched_count"] == 3
    assert res["feedback"]["viral_count"] == 1
    assert res["feedback"]["flagged_count"] == 2
    assert res["insights"]["total_views"] == 1920

    codes_a1 = {d["code"] for d in res["directives"]["agent1_scout"]}
    codes_a2 = {d["code"] for d in res["directives"]["agent2_editor"]}
    assert "pause_flop_kol" in codes_a1
    assert "ban_ai_source_kol" in codes_a1
    assert "review_flagged_preset" in codes_a2
    assert res["sync"]["possible_dom_drift"] is False

    # Verify possible_dom_drift alert when sync returns 0 items despite published posts in DB
    class _EmptyDomClient:
        def sync_channel_metrics(self, **kw):
            return []

    drift_res = DirectorPipeline(cfg, repo, _EmptyDomClient()).run_cycle(now_ts=t_post + 26 * 3600)
    assert drift_res["sync"]["possible_dom_drift"] is True

    kol_flop = conn.execute("SELECT status, trust_score FROM kols WHERE sec_uid = 'kol_flop'").fetchone()
    kol_win = conn.execute("SELECT trust_score FROM kols WHERE sec_uid = 'kol_win'").fetchone()
    assert kol_flop["status"] == "PAUSED"
    assert float(kol_flop["trust_score"]) == 48.0  # 60 - 6*2
    assert float(kol_win["trust_score"]) == 65.0  # 60 + 5
    conn.close()


def test_agent4_cli_no_sync_and_captcha_exit_2(tmp_path: Path, capsys, monkeypatch) -> None:
    cfg_path = tmp_path / "director.yaml"
    db_path = tmp_path / "scout.db"
    cfg_path.write_text(
        (
            "paths:\n"
            f"  db_path: {db_path}\n"
            f"  profile_dir: {tmp_path / 'profile'}\n"
            f"  scout_config_path: {tmp_path / 'scout.yaml'}\n"
            f"  editor_config_path: {tmp_path / 'editor.yaml'}\n"
            f"  publisher_config_path: {tmp_path / 'publisher.yaml'}\n"
            f"  raw_dir: {tmp_path / '1_raw'}\n"
            f"  edited_dir: {tmp_path / '2_edited'}\n"
            f"  published_dir: {tmp_path / '3_published'}\n"
            f"  journals_dir: {tmp_path / 'journals'}\n"
        ),
        encoding="utf-8",
    )
    conn = get_connection(db_path)
    PublisherRepository(conn).record_published_video(
        edited_video_id=1,
        raw_aweme_id="aw1",
        kol_sec_uid="sec1",
        preset_id="warm",
        duration_sec=11.0,
        edited_path="a.mp4",
        published_path="b.mp4",
        tiktok_video_id="7499999",
        caption="Offline report",
        hashtags="thoitrangnu",
        status=PublishStatus.POSTED,
        now_ts=1_700_000_000,
    )
    conn.close()

    rc_off = director_cli.main(["--config", str(cfg_path), "run", "--no-sync", "--json"])
    assert rc_off == 0
    off_out = json.loads(capsys.readouterr().out)
    assert off_out["sync"]["enabled"] is False
    assert off_out["insights"]["total_posts"] == 1
    assert "directives" in off_out

    class _CaptchaClient:
        def __init__(self, *a, **kw) -> None:
            pass

        def sync_channel_metrics(self, **kw):
            raise TikTokCaptchaError("CAPTCHA during director sync")

    monkeypatch.setattr(director_cli, "TikTokBrowserClient", _CaptchaClient)
    rc_cap = director_cli.main(["--config", str(cfg_path), "run", "--json"])
    assert rc_cap == 2
    cap_out = json.loads(capsys.readouterr().out)
    assert cap_out["error"] == "captcha_required"


def test_agent4_vi_ineligible_flag_and_zero_view_duration_guard(tmp_path: Path) -> None:
    """Verify Vietnamese restriction flags trigger flop penalty and zero-view posts don't emit false duration directives."""
    from src.agent3_publisher.config import PublisherConfig
    from src.agent4_director.strategist import (
        build_trending_insights,
        evaluate_published_feedback,
        generate_system_directives,
        inspect_system_inventory,
    )
    from src.common.config import ScoutConfig

    conn = get_connection(tmp_path / "scout.db")
    t0 = 1_700_000_000
    for idx in range(3):
        _seed_kol_and_published(
            conn,
            aweme_id=f"aw_vi_{idx}",
            kol_uid="kol_vi",
            preset_id="soft_bottom",
            keyword="k1",
            duration_sec=8.0,
            tiktok_video_id=f"77000{idx}",
            hashtags="thoitrangnu",
            posted_at=t0 - 1200,
            views=0,
            eligibility="Nội dung không phải là nguyên tác, có chất lượng thấp" if idx == 0 else "",
        )
    repo = PublisherRepository(conn)
    cfg = DirectorConfig(
        paths=DirectorPathsConfig(
            db_path=tmp_path / "scout.db",
            profile_dir=tmp_path / "p",
            scout_config_path=tmp_path / "s.yaml",
            editor_config_path=tmp_path / "e.yaml",
            publisher_config_path=tmp_path / "u.yaml",
            raw_dir=tmp_path / "1",
            edited_dir=tmp_path / "2",
            published_dir=tmp_path / "3",
        ),
        feedback=DirectorFeedbackConfig(min_hours_before_eval=24, low_view_cap=200),
    )
    fb = evaluate_published_feedback(repo, cfg.feedback, now_ts=t0)
    assert fb["evaluated_count"] == 1
    assert fb["flagged_count"] == 1
    assert fb["viral_count"] == 0

    rows = repo.get_published_analytics_rows(limit=200)
    insights = build_trending_insights(rows)
    inventory = inspect_system_inventory(conn, cfg)
    directives = generate_system_directives(
        inventory=inventory,
        insights=insights,
        bridge={"vn_wave_hashtags": [], "douyin_trusted_hashtags": []},
        published_rows=rows,
        director_cfg=cfg,
        scout_cfg=ScoutConfig(),
        publisher_cfg=PublisherConfig(),
        now_ts=t0,
    )
    assert all(d["code"] != "tighten_duration_to_short_sweet_spot" for d in directives["agent1_scout"])
    assert all(d["code"] != "pause_flop_kol" for d in directives["agent1_scout"])
    assert all(d["code"] != "prefer_best_posting_hour" for d in directives["agent3_publisher"])
    assert any(
        d["code"] == "refresh_vn_hashtag_radar" and "agent4_director.cli discover-tags" in d["command"]
        for d in directives["agent4_director"]
    )
    conn.close()


def test_agent4_cli_discover_tags_and_captcha_exit_2(tmp_path: Path, capsys, monkeypatch) -> None:
    """Verify Agent 4 owns VN hashtag radar CLI `discover-tags --json` and handles CAPTCHA exit code 2."""
    cfg_path = tmp_path / "director.yaml"
    db_path = tmp_path / "scout.db"
    pub_cfg_path = tmp_path / "publisher.yaml"
    pub_cfg_path.write_text(
        (
            "hashtag_radar:\n"
            "  seed_queries: [\"phối đồ nữ\"]\n"
            "  core_hashtags: [\"thoitrangnu\", \"outfit\"]\n"
            "  max_queries_per_scan: 1\n"
        ),
        encoding="utf-8",
    )
    cfg_path.write_text(
        (
            "paths:\n"
            f"  db_path: {db_path}\n"
            f"  profile_dir: {tmp_path / 'profile'}\n"
            f"  scout_config_path: {tmp_path / 'scout.yaml'}\n"
            f"  editor_config_path: {tmp_path / 'editor.yaml'}\n"
            f"  publisher_config_path: {pub_cfg_path}\n"
            f"  raw_dir: {tmp_path / '1_raw'}\n"
            f"  edited_dir: {tmp_path / '2_edited'}\n"
            f"  published_dir: {tmp_path / '3_published'}\n"
            f"  journals_dir: {tmp_path / 'journals'}\n"
        ),
        encoding="utf-8",
    )

    class _FakeTagsClient:
        def __init__(self, *a, **kw) -> None:
            pass

        def scrape_vn_trending_hashtags(self, queries, *, use_creative_center=True, max_queries=3):
            return {
                "queries_scanned": list(queries)[:max_queries],
                "creative_center_captcha_blocked": False,
                "candidates": [
                    {"tag": "vaytrevai", "source": "tiktok_search", "seed_query": queries[0], "sample_likes": 500},
                    {"tag": "fyp", "source": "tiktok_search", "seed_query": queries[0], "sample_likes": 9000},
                ],
            }

    monkeypatch.setattr(director_cli, "TikTokBrowserClient", _FakeTagsClient)
    rc = director_cli.main(["--config", str(cfg_path), "discover-tags", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["filtered_count"] == 1
    assert out["stored"]["inserted"] == 1
    assert any(w["tag"] == "vaytrevai" for w in out["top_wave_tags"])

    class _CaptchaTagsClient:
        def __init__(self, *a, **kw) -> None:
            pass

        def scrape_vn_trending_hashtags(self, *a, **kw):
            raise TikTokCaptchaError("CAPTCHA during VN hashtag discovery")

    monkeypatch.setattr(director_cli, "TikTokBrowserClient", _CaptchaTagsClient)
    rc_cap = director_cli.main(["--config", str(cfg_path), "discover-tags", "--json"])
    assert rc_cap == 2
    cap_out = json.loads(capsys.readouterr().out)
    assert cap_out["error"] == "captcha_required"
