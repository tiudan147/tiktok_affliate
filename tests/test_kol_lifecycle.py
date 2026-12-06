"""Unit tests for video filters, fashion scorer, and KOL lifecycle curation."""

from pathlib import Path

from src.agent1_scout.filters import evaluate_hard_filters
from src.agent1_scout.kol_manager import KolManager
from src.agent1_scout.models import KolStatus, VideoCandidate, VideoMetadata
from src.agent1_scout.repository import ScoutRepository
from src.agent1_scout.scorer import score_fashion_video
from src.common.config import KolLifecycleConfig, VideoFilterConfig
from src.common.db import get_connection


def _sample_meta(**overrides) -> VideoMetadata:
    base = dict(
        aweme_id="1001",
        desc="Phối đồ công sở #穿搭 #ootd",
        author_name="KolStyle",
        author_sec_uid="sec_kol_1",
        duration_ms=22000,
        width=1080,
        height=1920,
        digg_count=3000,
        comment_count=120,
        collect_count=800,
        share_count=200,
        play_urls=["https://cdn.example.com/v.mp4"],
        create_time=1_700_000_000,
    )
    base.update(overrides)
    return VideoMetadata(**base)


def test_hard_filters_reject_slideshow_ads_horizontal_and_keywords():
    cfg = VideoFilterConfig(reject_keywords=["批发", "清仓"])

    assert evaluate_hard_filters(VideoCandidate(_sample_meta()), cfg).passed is True

    res_slide = evaluate_hard_filters(VideoCandidate(_sample_meta(), is_slideshow=True), cfg)
    assert not res_slide.passed and res_slide.reason == "slideshow_not_video"

    res_ad = evaluate_hard_filters(VideoCandidate(_sample_meta(), is_ads=True), cfg)
    assert not res_ad.passed and res_ad.reason == "sponsored_ad"

    res_horiz = evaluate_hard_filters(
        VideoCandidate(_sample_meta(width=1920, height=1080)), cfg
    )
    assert not res_horiz.passed and "not_vertical" in res_horiz.reason

    res_kw = evaluate_hard_filters(
        VideoCandidate(_sample_meta(desc="女装批发 10元")), cfg
    )
    assert res_kw.passed is False and res_kw.reason == "reject_keyword:批发"

    cfg_strict = VideoFilterConfig(
        require_fashion_keyword=True,
        boost_keywords=["穿搭", "ootd"],
        reject_keywords=["黄金"],
    )
    res_no_fashion = evaluate_hard_filters(
        VideoCandidate(_sample_meta(desc="Khoe vàng hôm nay #金价")), cfg_strict
    )
    assert not res_no_fashion.passed and res_no_fashion.reason == "no_fashion_keyword"


def test_trial_kol_with_mostly_rejected_videos_is_pruned(tmp_path: Path):
    conn = get_connection(tmp_path / "scout.db")
    repo = ScoutRepository(conn)
    mgr = KolManager(repo, KolLifecycleConfig(trial_promote_min_accepted=2))
    kol, _ = mgr.register_candidate("sec_junk", nickname="JunkKOL", now_ts=1_700_000_000)
    assert kol is not None

    # 1 lucky video + 10 rejected videos -> cannot stay TRIAL, must be pruned
    updated = mgr.evaluate_after_scan(
        kol, accepted_in_run=1, rejected_in_run=10, latest_video_time=1_700_000_000, now_ts=1_700_000_100
    )
    assert updated.status == KolStatus.INACTIVE

    # 2 accepted + 8 rejected -> cannot be promoted to TRUSTED
    kol2, _ = mgr.register_candidate("sec_noisy", nickname="NoisyKOL", now_ts=1_700_000_000)
    assert kol2 is not None
    updated2 = mgr.evaluate_after_scan(
        kol2, accepted_in_run=2, rejected_in_run=8, latest_video_time=1_700_000_000, now_ts=1_700_000_100
    )
    assert updated2.status != KolStatus.TRUSTED
    conn.close()


def test_fashion_scorer_rewards_saves_freshness_and_hd():
    cfg = VideoFilterConfig(boost_keywords=["穿搭", "ootd", "显瘦"])
    now_ts = 1_700_086_400

    high_intent = _sample_meta(
        digg_count=2000, collect_count=1200, share_count=300, create_time=now_ts - 3600
    )
    low_intent_old = _sample_meta(
        desc="video",
        digg_count=2000,
        collect_count=50,
        share_count=10,
        width=720,
        height=1280,
        create_time=now_ts - 60 * 86400,
    )

    assert score_fashion_video(high_intent, cfg, now_ts=now_ts) > score_fashion_video(
        low_intent_old, cfg, now_ts=now_ts
    )


def test_kol_lifecycle_promote_downgrade_recover_and_prune(tmp_path: Path):
    conn = get_connection(tmp_path / "scout.db")
    repo = ScoutRepository(conn)
    mgr = KolManager(
        repo,
        KolLifecycleConfig(
            trial_promote_min_accepted=2,
            trial_max_rejected=4,
            consecutive_bad_runs_to_downgrade=2,
            consecutive_bad_runs_to_prune=3,
            stale_days_to_downgrade=21,
            stale_days_to_prune=45,
        ),
    )

    now_ts = 1_700_000_000
    kol, action = mgr.register_candidate("sec_1", nickname="KOL A", now_ts=now_ts)
    assert action == "created"
    assert kol is not None and kol.status == KolStatus.TRIAL

    # 2 accepted videos promote TRIAL -> TRUSTED
    kol = mgr.evaluate_after_scan(
        kol, accepted_in_run=2, rejected_in_run=0, latest_video_time=now_ts, now_ts=now_ts + 100
    )
    assert kol.status == KolStatus.TRUSTED

    # 2 consecutive bad runs downgrade TRUSTED -> DOWNGRADED
    kol = mgr.evaluate_after_scan(
        kol, accepted_in_run=0, rejected_in_run=2, latest_video_time=now_ts, now_ts=now_ts + 200
    )
    assert kol.status == KolStatus.TRUSTED
    kol = mgr.evaluate_after_scan(
        kol, accepted_in_run=0, rejected_in_run=2, latest_video_time=now_ts, now_ts=now_ts + 300
    )
    assert kol.status == KolStatus.DOWNGRADED

    # Good run recovers DOWNGRADED -> TRUSTED
    kol = mgr.evaluate_after_scan(
        kol, accepted_in_run=1, rejected_in_run=0, latest_video_time=now_ts + 400, now_ts=now_ts + 400
    )
    assert kol.status == KolStatus.TRUSTED

    # Stale sweep > 45 days prunes to INACTIVE, and re-discovery ignores INACTIVE
    sweep = mgr.prune_stale_kols(now_ts=now_ts + 46 * 86400)
    assert sweep["pruned"] == 1

    ignored, res_action = mgr.register_candidate("sec_1", nickname="KOL A")
    assert res_action == "ignored_inactive"
    assert ignored is not None and ignored.status == KolStatus.INACTIVE

    conn.close()


def test_enforce_active_capacity_keeps_best_and_protects_unscanned_trial(tmp_path: Path):
    conn = get_connection(tmp_path / "scout.db")
    repo = ScoutRepository(conn)
    mgr = KolManager(repo, KolLifecycleConfig(max_active_kols=2))

    # 1 strong TRUSTED KOL, 1 weak evaluated DOWNGRADED KOL, 1 unscanned TRIAL KOL
    repo.upsert_kol("k_best", status=KolStatus.TRUSTED, note="good")
    repo.update_kol_metrics(
        "k_best",
        status=KolStatus.TRUSTED,
        trust_score=95.0,
        accepted_count=12,
        rejected_count=1,
        consecutive_bad_runs=0,
        last_video_time=1_700_000_000,
        last_checked_at=1_700_000_100,
    )
    repo.upsert_kol("k_weak", status=KolStatus.DOWNGRADED)
    repo.update_kol_metrics(
        "k_weak",
        status=KolStatus.DOWNGRADED,
        trust_score=35.0,
        accepted_count=0,
        rejected_count=6,
        consecutive_bad_runs=3,
        last_video_time=1_699_000_000,
        last_checked_at=1_700_000_100,
    )
    # Newcomer TRIAL with last_checked_at=0 must not be evicted before being scanned
    repo.upsert_kol("k_new", status=KolStatus.TRIAL)

    # Also verify get_due_kols scans untested k_new ahead of already-checked TRUSTED k_best
    due = repo.get_due_kols(limit=1, normal_cooldown_sec=0, downgraded_cooldown_sec=0)
    assert [k.sec_uid for k in due] == ["k_new"]

    pruned = mgr.enforce_active_capacity(2)
    assert pruned == 1
    assert repo.get_kol("k_weak").status == KolStatus.INACTIVE
    assert repo.get_kol("k_best").status == KolStatus.TRUSTED
    assert repo.get_kol("k_new").status == KolStatus.TRIAL
    conn.close()


def test_trusted_filter_bypass_and_initial_credibility_tiers(tmp_path: Path):
    cfg = VideoFilterConfig(
        require_fashion_keyword=True,
        boost_keywords=["纯欲穿搭", "御姐穿搭"],
        reject_keywords=["不露脸", "ai换脸"],
        min_digg_count=200,
        min_collect_count=25,
    )
    low_like_trusted = VideoCandidate(
        _sample_meta(
            aweme_id="t1",
            desc="Hôm nay mặc chiếc váy mới",
            digg_count=45,
            collect_count=6,
        )
    )
    assert evaluate_hard_filters(low_like_trusted, cfg, trusted_kol=False).passed is False
    assert evaluate_hard_filters(low_like_trusted, cfg, trusted_kol=True).passed is True

    # Trusted KOLs are still blocked if a video matches a reject_keyword
    off_niche_trusted = VideoCandidate(
        _sample_meta(aweme_id="t2", desc="Test app #ai换脸", digg_count=5000, collect_count=800)
    )
    assert evaluate_hard_filters(off_niche_trusted, cfg, trusted_kol=True).passed is False

    conn = get_connection(tmp_path / "scout.db")
    repo = ScoutRepository(conn)
    mgr = KolManager(repo, KolLifecycleConfig())

    now_ts = 1_700_086_400
    strong_wall = [
        VideoCandidate(
            _sample_meta(
                aweme_id=f"h{i}",
                desc="OOTD xinh #纯欲穿搭",
                digg_count=1800,
                collect_count=320,
                create_time=now_ts - 86400 * i,
            )
        )
        for i in range(6)
    ]
    high_report = mgr.assess_initial_credibility(
        strong_wall, cfg, follower_count=65_000, now_ts=now_ts
    )
    assert high_report.tier == "HIGH"
    assert high_report.score >= 65.0

    bad_wall = [
        VideoCandidate(
            _sample_meta(
                aweme_id=f"b{i}",
                desc="Clip che mặt #不露脸",
                digg_count=300,
                collect_count=40,
                create_time=now_ts - 86400 * i,
            )
        )
        for i in range(6)
    ]
    low_report = mgr.assess_initial_credibility(bad_wall, cfg, follower_count=1_200, now_ts=now_ts)
    assert low_report.tier == "LOW"
    assert low_report.niche_reject_count == 6
    conn.close()
