"""Integration tests for ScoutPipeline using a fake Douyin extractor and mock HTTP."""

from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from src.agent1_scout.browser_extractor import CaptchaRequiredError
from src.agent1_scout.kol_manager import KolManager
from src.agent1_scout.models import KolStatus, VideoCandidate, VideoMetadata
from src.agent1_scout.pipeline import ScoutPipeline
from src.agent1_scout.repository import ScoutRepository
from src.agent1_scout.scorer import score_fashion_video
from src.common.config import (
    KolLifecycleConfig,
    ScoutConfig,
    ScoringConfig,
    VideoFilterConfig,
    list_keywords,
    load_scout_config,
    set_config_value,
    update_keyword,
)
from src.common.db import get_connection


class FakeExtractor:
    def __init__(self) -> None:
        self.kol_calls = 0
        self.session_entries = 0
        self._in_session = False
        self.fail_for: dict[str, Exception] = {}

    @contextmanager
    def session(self):
        if self._in_session:
            yield self
            return
        self._in_session = True
        self.session_entries += 1
        try:
            yield self
        finally:
            self._in_session = False

    def extract_video(self, raw_input: str):
        meta = VideoMetadata(
            aweme_id="555001",
            desc="Áo khoác dáng dài #穿搭",
            author_name="SeedKOL",
            author_sec_uid="sec_seed_1",
            duration_ms=20000,
            width=1080,
            height=1920,
            digg_count=2500,
            collect_count=600,
            share_count=120,
            play_urls=["https://cdn.example.com/555001.mp4"],
            create_time=1_700_000_000,
            source_url=raw_input,
        )
        return meta, {}, "FakeUA"

    def extract_kol_posts(
        self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5
    ):
        self.kol_calls += 1
        for key, exc in self.fail_for.items():
            if key in raw_input:
                raise exc
        if "sec_chic" not in raw_input:
            uid = raw_input.rsplit("/", 1)[-1]
            return (
                uid,
                f"KOL_{uid}",
                f"https://www.douyin.com/user/{uid}",
                [
                    VideoCandidate(
                        VideoMetadata(
                            aweme_id=f"{uid}_v1",
                            desc="Outfit dạo phố",
                            author_name=f"KOL_{uid}",
                            author_sec_uid=uid,
                            duration_ms=20000,
                            width=1080,
                            height=1920,
                            digg_count=2000,
                            collect_count=400,
                            share_count=80,
                            play_urls=[f"https://cdn.example.com/{uid}_v1.mp4"],
                            create_time=1_700_000_000,
                        )
                    )
                ],
                {},
                "FakeUA",
            )

        posts = [
            VideoCandidate(
                VideoMetadata(
                    aweme_id="7001",
                    desc="Outfit công sở #穿搭 #ootd",
                    author_name="ChicGirl",
                    author_sec_uid="sec_chic",
                    duration_ms=25000,
                    width=1080,
                    height=1920,
                    digg_count=5000,
                    collect_count=1500,
                    share_count=300,
                    play_urls=["https://cdn.example.com/7001.mp4"],
                    create_time=1_700_000_000,
                )
            ),
            VideoCandidate(
                VideoMetadata(
                    aweme_id="7002",
                    desc="Outfit dạo phố #穿搭",
                    author_name="ChicGirl",
                    author_sec_uid="sec_chic",
                    duration_ms=18000,
                    width=1080,
                    height=1920,
                    digg_count=1200,
                    collect_count=300,
                    share_count=60,
                    play_urls=["https://cdn.example.com/7002.mp4"],
                    create_time=1_699_990_000,
                )
            ),
            # Should be rejected (slideshow)
            VideoCandidate(
                VideoMetadata(
                    aweme_id="7003",
                    desc="Album ảnh #穿搭",
                    author_name="ChicGirl",
                    author_sec_uid="sec_chic",
                    duration_ms=15000,
                    width=1080,
                    height=1920,
                    digg_count=9000,
                    collect_count=2000,
                    play_urls=["https://cdn.example.com/7003.mp4"],
                    create_time=1_699_980_000,
                ),
                is_slideshow=True,
            ),
        ]
        return "sec_chic", "ChicGirl", "https://www.douyin.com/user/sec_chic", posts, {}, "FakeUA"

    def search_fashion_posts(self, keyword: str, max_videos: int = 20):
        items = [
            VideoCandidate(
                VideoMetadata(
                    aweme_id="8001",
                    desc=f"{keyword} mùa đông #穿搭",
                    author_name="NewFashionKOL",
                    author_sec_uid="sec_new_kol",
                    duration_ms=22000,
                    width=1080,
                    height=1920,
                    digg_count=4000,
                    collect_count=900,
                    share_count=150,
                    play_urls=["https://cdn.example.com/8001.mp4"],
                    create_time=1_700_000_000,
                )
            ),
            VideoCandidate(
                VideoMetadata(
                    aweme_id="8002",
                    desc="Quảng cáo bán sỉ 批发",
                    author_name="SpamShop",
                    author_sec_uid="sec_spam",
                    duration_ms=22000,
                    width=1080,
                    height=1920,
                    digg_count=4000,
                    collect_count=900,
                    play_urls=["https://cdn.example.com/8002.mp4"],
                    create_time=1_700_000_000,
                )
            ),
        ]
        return items, {}, "FakeUA"


def _patch_httpx(monkeypatch):
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"0" * 512

    def _handler(req: httpx.Request) -> httpx.Response:
        # Differentiate bytes by URL path unless testing intentional duplicates
        suffix = req.url.path.encode("utf-8")
        return httpx.Response(200, content=fake_mp4 + suffix)

    transport = httpx.MockTransport(_handler)
    orig_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda *args, **kwargs: orig_client(*args, **{**kwargs, "transport": transport}),
    )


def test_pipeline_scan_discover_and_dedup(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)
    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(reject_keywords=["批发"]),
        scoring=ScoringConfig(min_video_score=30.0, metadata_pool_target=0, min_downloads_per_run=0, max_downloads_per_run=5, max_downloads_per_kol=1),
        kol_lifecycle=KolLifecycleConfig(trial_promote_min_accepted=2),
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    extractor = FakeExtractor()
    pipeline = ScoutPipeline(cfg, repo, extractor)

    # 1. Single download auto-seeds KOL as TRIAL
    dl = pipeline.download_single("https://www.douyin.com/video/555001")
    assert dl["kol_seed_status"] == "created"
    assert repo.get_kol("sec_seed_1") is not None

    # 2. Discover adds NewFashionKOL (filters out SpamShop)
    disc = pipeline.discover_kols(keywords=["女装穿搭"], now_ts=1_700_050_000)
    assert disc["new_kols_added"] == 1
    assert repo.get_kol("sec_new_kol").status == KolStatus.TRIAL
    assert repo.get_kol("sec_spam") is None

    # 3. Add ChicGirl and scan -> downloads top 1 (7001), rejects 7003, promotes TRIAL -> TRUSTED (2 passing)
    kol, _ = pipeline.add_kol("https://www.douyin.com/user/sec_chic")
    assert kol.status == KolStatus.TRIAL

    scan1 = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)
    assert scan1["videos_downloaded"] >= 1
    assert repo.has_video("7001")
    assert repo.has_video("7003")
    assert repo.get_kol("sec_chic").status == KolStatus.TRUSTED

    # 4. Second scan skips 7001 and picks up remaining passing video 7002
    scan2 = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_060_000)
    assert scan2["videos_downloaded"] == 1
    assert repo.has_video("7002")

    # 5. Third scan sees all videos already recorded and downloads 0
    scan3 = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_070_000)
    assert scan3["videos_downloaded"] == 0

    conn.close()


def test_pipeline_reuses_session_and_isolates_kol_errors(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)
    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_bad", nickname="BrokenKOL", status=KolStatus.TRUSTED)
    repo.upsert_kol("sec_chic", nickname="ChicGirl", status=KolStatus.TRUSTED)

    extractor = FakeExtractor()
    extractor.fail_for["sec_bad"] = TimeoutError("network timeout")
    pipeline = ScoutPipeline(cfg, repo, extractor)

    res = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)
    assert extractor.session_entries == 1
    assert len(res["errors"]) == 1
    assert res["errors"][0]["sec_uid"] == "sec_bad"
    assert res["kols_checked"] == 1
    assert res["videos_downloaded"] >= 1
    assert res["reject_summary"].get("slideshow_not_video") == 1

    # CaptchaRequiredError must abort the whole batch immediately
    extractor.fail_for["sec_chic"] = CaptchaRequiredError("captcha gate")
    with pytest.raises(CaptchaRequiredError):
        pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_060_000)

    conn.close()


def test_keyword_config_crud_and_stats(tmp_path: Path):
    cfg_path = tmp_path / "fashion.yaml"
    changed, items = update_keyword(cfg_path, "discovery", "法式穿搭", action="add")
    assert changed is True
    assert "法式穿搭" in items

    # Adding duplicate (case-insensitive) should be a no-op
    changed_dup, _ = update_keyword(cfg_path, "boost", "OOTD", action="add")
    assert changed_dup is True
    changed_dup2, _ = update_keyword(cfg_path, "boost", "ootd", action="add")
    assert changed_dup2 is False

    removed, after = update_keyword(cfg_path, "discovery", "法式穿搭", action="remove")
    assert removed is True
    assert "法式穿搭" not in after
    assert "boost" in list_keywords(cfg_path)

    conn = get_connection(tmp_path / "scout.db")
    repo = ScoutRepository(conn)
    repo.upsert_kol("k1", status=KolStatus.TRUSTED, source="search:女装穿搭")
    repo.upsert_kol("k2", status=KolStatus.INACTIVE, source="search:女装穿搭")
    repo.record_keyword_search("女装穿搭", now_ts=1_700_000_000)
    repo.record_keyword_search("显瘦穿搭", now_ts=1_700_000_000)
    stats = repo.get_keyword_stats(["女装穿搭", "显瘦穿搭", "日常穿搭"])
    assert len(stats) == 3
    by_kw = {s["keyword"]: s for s in stats}
    assert by_kw["女装穿搭"]["total_kols"] == 2
    assert by_kw["女装穿搭"]["trusted_kols"] == 1
    assert by_kw["女装穿搭"]["search_count"] == 1
    assert by_kw["显瘦穿搭"]["total_kols"] == 0
    assert by_kw["显瘦穿搭"]["search_count"] == 1
    assert by_kw["日常穿搭"]["search_count"] == 0
    conn.close()


def test_sha256_dedup_and_config_set_and_add_kol_from_video(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)
    cfg_path = tmp_path / "fashion.yaml"
    key, val = set_config_value(cfg_path, "scoring.max_downloads_per_run", "3")
    assert key == "scoring.max_downloads_per_run" and val == 3
    assert load_scout_config(cfg_path).scoring.max_downloads_per_run == 3

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    pipeline = ScoutPipeline(cfg, repo, FakeExtractor())

    # Add KOL via a video URL resolves author_sec_uid automatically
    kol, action = pipeline.add_kol("https://www.douyin.com/video/555001", trusted=True)
    assert action == "created"
    assert kol.sec_uid == "sec_seed_1"
    assert kol.status == KolStatus.TRUSTED

    # Downloading a second aweme_id with identical video bytes triggers sha256 dedup
    first = pipeline.download_single("https://www.douyin.com/video/555001")
    assert Path(first["video_path"]).exists()

    class SecondSameBytesExtractor(FakeExtractor):
        def extract_video(self, raw_input: str):
            meta, cookies, ua = super().extract_video(raw_input)
            meta.aweme_id = "555002"
            # Keep the exact same CDN path so downloaded bytes have identical sha256
            meta.play_urls = ["https://cdn.example.com/555001.mp4"]
            return meta, cookies, ua

    pipeline2 = ScoutPipeline(cfg, repo, SecondSameBytesExtractor())
    second = pipeline2.download_single("https://www.douyin.com/video/555002")
    assert second["duplicate_of"] == "555001"
    assert not Path(second["video_path"]).exists()

    conn.close()


def test_run_auto_orchestrates_prune_discover_and_scan_in_one_session(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)
    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(reject_keywords=["批发"]),
        scoring=ScoringConfig(min_video_score=30.0, metadata_pool_target=0, min_downloads_per_run=0, max_downloads_per_run=5, max_downloads_per_kol=1),
        discovery_keywords=["女装穿搭", "ootd穿搭"],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    extractor = FakeExtractor()
    pipeline = ScoutPipeline(cfg, repo, extractor)

    # Normal run (`ignore_cooldown=True`) continuously discovers 1 rotated keyword + scans
    res1 = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)
    assert extractor.session_entries == 1
    assert res1["auto_discovered"] is True
    assert res1["discover"]["keywords"] == ["女装穿搭"]
    assert res1["discover"]["new_kols_added"] == 1
    assert res1["scan"]["videos_downloaded"] == 1

    # Immediate second normal run rotates to the next untried keyword ("ootd穿搭")
    res2 = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_100)
    assert res2["auto_discovered"] is True
    assert res2["discover"]["keywords"] == ["ootd穿搭"]

    # When ignore_cooldown=False (--respect-cooldown), immediate repeat skips discovery
    res3 = pipeline.run_auto(limit_kols=5, ignore_cooldown=False, now_ts=1_700_050_200)
    assert res3["auto_discovered"] is False

    conn.close()


def test_keyword_lifecycle_pruning_floor_and_hashtag_suggestions(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)
    cfg_path = tmp_path / "fashion.yaml"
    for kw in ["女装穿搭", "ootd穿搭", "bad_kw_1", "bad_kw_2"]:
        update_keyword(cfg_path, "discovery", kw, action="add")

    cfg = load_scout_config(cfg_path)
    cfg.db_path = tmp_path / "scout.db"
    cfg.raw_dir = tmp_path / "raw"
    cfg.kol_lifecycle.min_discovery_keywords = 3
    cfg.kol_lifecycle.keyword_min_searches = 3
    cfg.kol_lifecycle.keyword_max_consecutive_empty = 3
    cfg.request_delay_min_sec = 0.0
    cfg.request_delay_max_sec = 0.0

    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)

    # Good keyword has TRUSTED KOL + downloaded videos with fresh #hashtags
    repo.upsert_kol("k_good", status=KolStatus.TRUSTED, source="search:女装穿搭")
    repo.update_kol_metrics(
        "k_good",
        status=KolStatus.TRUSTED,
        trust_score=90.0,
        accepted_count=4,
        rejected_count=0,
        consecutive_bad_runs=0,
        last_video_time=1_700_000_000,
        last_checked_at=1_700_000_100,
    )
    for vid_id in ("901", "902", "903"):
        repo.record_video(
            _meta_with_desc(vid_id, "k_good", "Autumn look #通勤穿搭 #法式穿搭"),
            status="DOWNLOADED",
            score=75.0,
            local_path=str(tmp_path / f"{vid_id}.mp4"),
        )

    # Hashtags from INACTIVE junk KOL or unpromoted TRIAL KOL must NOT be suggested
    repo.upsert_kol("k_junk", status=KolStatus.INACTIVE, source="search:ootd穿搭")
    repo.upsert_kol("k_trial", status=KolStatus.TRIAL, source="search:ootd穿搭")
    repo.record_video(
        _meta_with_desc("904", "k_junk", "Trash video #垃圾标签 #水印"),
        status="DOWNLOADED",
        score=95.0,
        local_path=str(tmp_path / "904.mp4"),
    )
    repo.record_video(
        _meta_with_desc("905", "k_trial", "Unverified trial #试用标签"),
        status="DOWNLOADED",
        score=90.0,
        local_path=str(tmp_path / "905.mp4"),
    )

    # Mark both bad keywords with 3 empty runs (no KOLs produced) -> min floor 3 allows deleting only 1!
    for kw in ("bad_kw_1", "bad_kw_2"):
        for step in range(3):
            repo.record_keyword_search(kw, videos_seen=15, new_kols_added=0, now_ts=1_700_000_000 + step)

    mgr = KolManager(repo, cfg.kol_lifecycle)
    eval_res = mgr.evaluate_keywords(cfg_path, cfg.discovery_keywords)
    assert len(eval_res["removed"]) == 1
    remaining = list_keywords(cfg_path)["discovery"]
    assert len(remaining) == 3  # Strictly preserves min_discovery_keywords floor

    suggestions = repo.get_hashtag_suggestions(remaining, cfg.video_filter.reject_keywords)
    suggested_tags = [s["hashtag"] for s in suggestions]
    assert "通勤穿搭" in suggested_tags
    assert "法式穿搭" in suggested_tags
    assert "垃圾标签" not in suggested_tags
    assert "试用标签" not in suggested_tags
    assert "女装穿搭" not in suggested_tags

    conn.close()


def test_trusted_higher_quota_stricter_trial_and_clean_off_niche(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class MultiVideoExtractor(FakeExtractor):
        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            if uid == "sec_trusted":
                posts = [
                    VideoCandidate(_meta_with_desc(f"t_{i}", uid, "Sexy dress #辣妹穿搭 #包臀裙"))
                    for i in range(4)
                ]
                return uid, "TrustedHot", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"
            posts = [
                VideoCandidate(_meta_with_desc(f"n_{i}", uid, "Old wool coat #毛衣"))
                for i in range(2)
            ]
            return uid, "TrialCoats", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            boost_keywords=["辣妹穿搭", "包臀裙", "毛衣"],
        ),
        scoring=ScoringConfig(
            min_video_score=30.0,
            max_downloads_per_run=10,
            max_downloads_per_kol=2,
            max_downloads_per_trusted_kol=4,
        ),
        kol_lifecycle=KolLifecycleConfig(
            trial_promote_min_accepted=3,
            trusted_bypass_engagement=True,
        ),
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_trusted", nickname="TrustedHot", status=KolStatus.TRUSTED)
    repo.upsert_kol("sec_trial", nickname="TrialCoats", status=KolStatus.TRIAL)
    pipeline = ScoutPipeline(cfg, repo, MultiVideoExtractor())

    scan = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)
    # TRUSTED downloads all 4 videos; TRIAL downloads 2 but is NOT yet promoted (needs 3)
    assert scan["videos_downloaded"] == 6
    assert repo.get_kol("sec_trusted").accepted_count == 4
    assert repo.get_kol("sec_trial").status == KolStatus.TRIAL

    # Tighten direction: remove "毛衣" from boost_keywords and add to reject_keywords -> clean_off_niche purges sec_trial
    cfg.video_filter.boost_keywords = ["辣妹穿搭", "包臀裙"]
    cfg.video_filter.reject_keywords = ["毛衣"]
    cleaned = pipeline.clean_off_niche()
    assert cleaned["videos_removed_count"] == 2
    assert cleaned["kols_removed_count"] == 1
    assert cleaned["removed_kols"][0]["sec_uid"] == "sec_trial"
    assert repo.get_kol("sec_trial").status == KolStatus.INACTIVE
    assert repo.get_kol("sec_trusted").status == KolStatus.TRUSTED
    assert cleaned["remaining_raw_count"] == 4
    conn.close()


def test_penalty_reward_gap_and_inactive_trial_download_guard(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class MixedTrialExtractor(FakeExtractor):
        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            # 1 passing video + 7 slideshows -> collapses to INACTIVE immediately -> must NOT download to 1_raw
            posts = [VideoCandidate(_meta_with_desc("t_pass", uid, "Dress #辣妹穿搭"))] + [
                VideoCandidate(_meta_with_desc(f"t_bad_{i}", uid, "Dress #辣妹穿搭"), is_slideshow=True)
                for i in range(7)
            ]
            return uid, "BadTrialKOL", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            boost_keywords=["穿搭", "辣妹穿搭", "御姐穿搭"],
        ),
        scoring=ScoringConfig(min_video_score=30.0, max_downloads_per_run=5),
        discovery_keywords=["bad_kw", "clean_kw"],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)

    # 1. Collapsing TRIAL KOL must NOT leak accidental passing video into data/1_raw
    repo.upsert_kol("sec_fail_trial", nickname="BadTrialKOL", status=KolStatus.TRIAL, source="search:bad_kw")
    pipeline = ScoutPipeline(cfg, repo, MixedTrialExtractor())
    scan = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)
    assert scan["videos_downloaded"] == 0
    assert repo.get_kol("sec_fail_trial").status == KolStatus.INACTIVE

    # 2. Symmetric Penalty + Reward on ban_kol
    repo.upsert_kol("sec_clean_trusted", nickname="CleanStar", status=KolStatus.TRUSTED, source="search:clean_kw")
    repo.upsert_kol("sec_bad_manual", nickname="FakeModel", status=KolStatus.TRUSTED, source="search:bad_kw")
    repo.record_video(
        _meta_with_desc("888001", "sec_bad_manual", "Bad face #穿搭 #辣妹穿搭"),
        status="DOWNLOADED",
        score=70.0,
        local_path=str(tmp_path / "raw" / "bad1.mp4"),
    )
    (tmp_path / "raw").mkdir(parents=True, exist_ok=True)
    (tmp_path / "raw" / "bad1.mp4").write_bytes(b"fake")

    before_clean_score = repo.get_kol("sec_clean_trusted").trust_score
    ban_res = pipeline.ban_kol("888001", reason="no_face")
    after_clean_score = repo.get_kol("sec_clean_trusted").trust_score

    # Offending KOL penalized to 0, clean TRUSTED KOL rewarded +3
    assert repo.get_kol("sec_bad_manual").status == KolStatus.INACTIVE
    assert repo.get_kol("sec_bad_manual").trust_score == 0.0
    assert after_clean_score == before_clean_score + 3.0
    assert ban_res["feedback_applied"]["rewarded_clean_kols"] >= 1

    # Source keyword penalized, clean active keyword rewarded
    kw_stats = {r["keyword"]: r for r in repo.get_keyword_stats(cfg.discovery_keywords)}
    assert kw_stats["bad_kw"]["ban_count"] == 1
    assert kw_stats["bad_kw"]["quality_points"] < 0
    assert kw_stats["clean_kw"]["quality_points"] > 0

    # Boost keywords on hated video lost weight vs clean untouched boost keyword -> widens score gap
    weights = repo.get_boost_keyword_weights()
    assert weights["穿搭"] < 1.0
    assert weights["辣妹穿搭"] < 1.0
    assert (
        score_fashion_video(_meta_with_desc("m1", "c", "Clean #御姐穿搭"), cfg.video_filter, keyword_weights=weights)
        > score_fashion_video(_meta_with_desc("m2", "c", "Penalized #辣妹穿搭"), cfg.video_filter, keyword_weights=weights)
    )
    conn.close()


def _meta_with_desc(aweme_id: str, kol_sec_uid: str, desc: str) -> VideoMetadata:
    return VideoMetadata(
        aweme_id=aweme_id,
        desc=desc,
        author_name="GoodKOL",
        author_sec_uid=kol_sec_uid,
        duration_ms=18000,
        width=1080,
        height=1920,
        digg_count=3000,
        collect_count=500,
        share_count=100,
        play_urls=[f"https://cdn.example.com/{aweme_id}.mp4"],
        create_time=1_700_000_000,
    )


def test_ban_kol_and_reject_folder_workflow(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)
    reject_dir = tmp_path / "0_reject_kol"
    reject_dir.mkdir()
    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        reject_kol_dir=reject_dir,
        video_filter=VideoFilterConfig(reject_keywords=["批发"], boost_keywords=["穿搭"]),
        scoring=ScoringConfig(min_video_score=30.0, max_downloads_per_run=5, max_downloads_per_kol=2),
        discovery_keywords=["女装穿搭"],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    pipeline = ScoutPipeline(cfg, repo, FakeExtractor())

    # Download a video -> seeds KOL sec_seed_1
    dl = pipeline.download_single("https://www.douyin.com/video/555001")
    raw_file = Path(dl["video_path"])
    assert raw_file.exists()

    # 1. User drags video into 0_reject_kol/ -> run_auto bans KOL and cleans folder
    dropped = reject_dir / raw_file.name
    raw_file.replace(dropped)

    res = pipeline.run_auto(limit_kols=5, now_ts=1_700_050_000)
    assert len(res["reject_folder"]["banned_kols"]) == 1
    banned_entry = res["reject_folder"]["banned_kols"][0]
    assert banned_entry["sec_uid"] == "sec_seed_1"
    assert banned_entry["kol_source"] == "video_seed"
    assert banned_entry["trigger_video"]["aweme_id"] == "555001"
    assert banned_entry["trigger_video"]["matched_boost_keywords"] == ["穿搭"]
    assert not dropped.exists()
    assert repo.get_kol("sec_seed_1").status == KolStatus.INACTIVE

    # 2. Direct ban by file path or nickname (used by OpenClaw) also cleans raw files and exposes trigger forensics
    dl2 = pipeline.download_single("https://www.douyin.com/video/555001", track_kol=False, force=True)
    raw_file2 = Path(dl2["video_path"])
    assert raw_file2.exists()
    ban_by_file = pipeline.ban_kol(str(raw_file2), reason="openclaw_off_niche")
    assert ban_by_file["sec_uid"] == "sec_seed_1"
    assert ban_by_file["trigger_video"]["aweme_id"] == "555001"
    assert len(ban_by_file["removed_videos"]) == 1
    assert not raw_file2.exists()

    # Ban sec_new_kol by its updated nickname
    new_kol = repo.get_kol("sec_new_kol")
    assert new_kol is not None
    ban_res = pipeline.ban_kol(new_kol.nickname, reason="openclaw_off_niche")
    assert ban_res["banned"] is True
    assert repo.get_kol("sec_new_kol").status == KolStatus.INACTIVE

    summary = repo.get_health_summary(limit_runs=3)
    assert summary["kols_by_status"].get(KolStatus.INACTIVE, 0) >= 2
    assert len(summary["recent_runs"]) >= 1

    conn.close()


def test_weekly_audit_and_run_json_llm_payload(tmp_path: Path, monkeypatch, capsys):
    import json
    from src.agent1_scout import cli as scout_cli

    _patch_httpx(monkeypatch)
    cfg_path = tmp_path / "fashion.yaml"
    cfg_path.write_text(
        "niche: fashion\ndirection: Sexy women fashion\ndiscovery_keywords:\n  - 纯欲穿搭\n",
        encoding="utf-8",
    )
    key, new_dir = set_config_value(cfg_path, "direction", "Thoitrang nu ton dang")
    assert key == "direction" and new_dir == "Thoitrang nu ton dang"
    assert load_scout_config(cfg_path).direction == "Thoitrang nu ton dang"

    test_cfg = ScoutConfig(
        niche="fashion",
        direction="Thoitrang nu ton dang",
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        reject_kol_dir=tmp_path / "reject",
        video_filter=VideoFilterConfig(reject_keywords=["批发"], boost_keywords=["穿搭", "ootd"]),
        scoring=ScoringConfig(min_video_score=30.0, max_downloads_per_run=5, max_downloads_per_kol=2),
        discovery_keywords=["纯欲穿搭"],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(test_cfg.db_path)
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_chic", nickname="ChicGirl", status=KolStatus.TRUSTED, source="search:纯欲穿搭")
    conn.close()

    monkeypatch.setattr(scout_cli, "load_scout_config", lambda _p=None: test_cfg)
    monkeypatch.setattr(scout_cli, "DouyinBrowserExtractor", lambda **kw: FakeExtractor())

    rc = scout_cli.main(["run", "--json", "--config", str(cfg_path)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)

    assert "top_rejected_samples" in payload["scan"]
    assert any(s["aweme_id"] == "7003" for s in payload["scan"]["top_rejected_samples"])
    assert payload["health_snapshot"]["raw_mp4_count"] == payload["scan"]["videos_downloaded"]
    assert payload["active_config"]["discovery_keywords"] == ["纯欲穿搭"]
    assert payload["active_config"]["direction"] == "Thoitrang nu ton dang"
    assert payload["weekly_audit"]["window_days"] == 7
    assert payload["weekly_audit"]["runs_total"] >= 1
    assert payload["weekly_audit"]["videos_downloaded"] >= 1


def test_trusted_low_like_respect_and_high_credibility_newcomer_protection(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class CredibilityExtractor(FakeExtractor):
        def __init__(self) -> None:
            super().__init__()
            self.last_profile_meta: dict[str, int] = {}

        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            if uid == "sec_trusted_quiet":
                self.last_profile_meta = {"follower_count": 80_000}
                posts = [
                    # Fresh low-like video without boost keyword + 1 slideshow (no reject_keyword!)
                    VideoCandidate(
                        VideoMetadata(
                            aweme_id="tq_1",
                            desc="Váy mới hôm nay",
                            author_name="QuietStar",
                            author_sec_uid=uid,
                            duration_ms=16000,
                            width=1080,
                            height=1920,
                            digg_count=25,
                            collect_count=2,
                            share_count=0,
                            play_urls=["https://cdn.example.com/tq_1.mp4"],
                            create_time=1_700_049_000,
                        )
                    ),
                    VideoCandidate(_meta_with_desc("tq_slide", uid, "Album #穿搭"), is_slideshow=True),
                ]
                return uid, "QuietStar", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

            if uid == "sec_high_newcomer":
                self.last_profile_meta = {"follower_count": 55_000}
                # 3 passing videos + 8 newer low-like real vertical videos (0 reject_keywords)
                # Under naive collapsed_quality (3 passing vs 8 rejected -> 3*5 < 8? 15>=8 yes, wait 3 vs 16 -> collapsed),
                # Make 3 passing + 16 recent low-like real videos -> old rule would have killed & blocked downloads!
                passing_posts = [
                    VideoCandidate(_meta_with_desc(f"hn_ok_{i}", uid, "Lookbook #辣妹穿搭"))
                    for i in range(3)
                ]
                low_like_recent = [
                    VideoCandidate(
                        VideoMetadata(
                            aweme_id=f"hn_low_{i}",
                            desc="New clip #辣妹穿搭",
                            author_name="RisingStar",
                            author_sec_uid=uid,
                            duration_ms=15000,
                            width=1080,
                            height=1920,
                            digg_count=150,
                            collect_count=15,
                            share_count=5,
                            play_urls=[f"https://cdn.example.com/hn_low_{i}.mp4"],
                            create_time=1_700_049_000,
                        )
                    )
                    for i in range(16)
                ]
                return uid, "RisingStar", f"https://www.douyin.com/user/{uid}", passing_posts + low_like_recent, {}, "FakeUA"

            self.last_profile_meta = {"follower_count": 100}
            return super().extract_kol_posts(raw_input, max_videos=max_videos, fallback_detail_limit=fallback_detail_limit)

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            boost_keywords=["辣妹穿搭", "穿搭"],
            reject_keywords=["不露脸", "ai换脸"],
            min_digg_count=200,
            min_collect_count=25,
        ),
        scoring=ScoringConfig(
            min_video_score=35.0,
            max_downloads_per_run=10,
            max_downloads_per_kol=2,
            max_downloads_per_trusted_kol=4,
        ),
        kol_lifecycle=KolLifecycleConfig(
            trial_promote_min_accepted=3,
            trusted_bypass_engagement=True,
        ),
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_trusted_quiet", nickname="QuietStar", status=KolStatus.TRUSTED)
    repo.upsert_kol("sec_high_newcomer", nickname="RisingStar", status=KolStatus.TRIAL)

    pipeline = ScoutPipeline(cfg, repo, CredibilityExtractor())
    scan = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)

    # Trusted KOL's fresh low-like video (25 likes, no boost keyword) MUST download and keep TRUSTED status
    assert repo.has_video("tq_1")
    quiet_kol = repo.get_kol("sec_trusted_quiet")
    assert quiet_kol.status == KolStatus.TRUSTED
    assert quiet_kol.consecutive_bad_runs == 0

    # High-credibility newcomer unlocks +1 trial quota (3 downloads instead of 2),
    # avoids collapsed_quality despite 16 newer low-like posts, and earns TRUSTED in 1 scan!
    assert scan["videos_downloaded"] == 4  # 1 from sec_trusted_quiet + 3 from sec_high_newcomer
    newcomer = repo.get_kol("sec_high_newcomer")
    assert newcomer.credibility_tier == "HIGH"
    assert newcomer.follower_count == 55_000
    assert newcomer.accepted_count == 3
    assert newcomer.status == KolStatus.TRUSTED
    conn.close()


def test_openclaw_custom_weight_and_penalty_overrides(tmp_path: Path):
    cfg_path = tmp_path / "scout.yaml"
    cfg_path.write_text("niche: fashion\ndirection: test\n", encoding="utf-8")

    # OpenClaw directly tunes scoring & credibility penalty knobs via `config set`
    set_config_value(cfg_path, "scoring.weight_keyword", "45.0")
    set_config_value(cfg_path, "scoring.keyword_hit_points", "15.0")
    set_config_value(cfg_path, "scoring.weight_engagement", "15.0")
    set_config_value(cfg_path, "kol_lifecycle.credibility_reject_penalty", "30.0")
    set_config_value(cfg_path, "kol_lifecycle.credibility_max_reject_hits", "1")
    cfg = load_scout_config(cfg_path)
    assert cfg.scoring.weight_keyword == 45.0
    assert cfg.scoring.weight_engagement == 15.0
    assert cfg.kol_lifecycle.credibility_reject_penalty == 30.0
    assert cfg.kol_lifecycle.credibility_max_reject_hits == 1

    # Higher keyword weight rewards deep niche hits over generic high-like videos
    v_niche = _meta_with_desc("n1", "k", "Style #纯欲穿搭 #御姐穿搭 #辣妹穿搭")
    v_niche.digg_count = 300
    v_niche.collect_count = 40
    v_viral_generic = _meta_with_desc("v1", "k", "Normal video")
    v_viral_generic.digg_count = 50_000
    v_viral_generic.collect_count = 8_000
    vf = VideoFilterConfig(boost_keywords=["纯欲穿搭", "御姐穿搭", "辣妹穿搭"], reject_keywords=["不露脸"])
    assert score_fashion_video(v_niche, vf, scoring_cfg=cfg.scoring) > score_fashion_video(
        v_viral_generic, vf, scoring_cfg=cfg.scoring
    )

    # Stricter penalty + max_reject_hits=1 drops a 1-hit off-niche KOL to LOW immediately
    mgr = KolManager(ScoutRepository(get_connection(tmp_path / "db.sqlite")), cfg.kol_lifecycle)
    one_bad_wall = [
        VideoCandidate(_meta_with_desc(f"ok_{i}", "k", "Clean #纯欲穿搭")) for i in range(5)
    ] + [VideoCandidate(_meta_with_desc("bad_0", "k", "Che mặt #不露脸"))]
    assert mgr.assess_initial_credibility(one_bad_wall, vf).tier == "LOW"


def test_run_auto_guarantees_minimum_5_best_videos_without_junk(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class ScarceExtractor(FakeExtractor):
        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            # KOL wall has:
            # - 1 strictly passing high-score video (9000)
            # - 4 clean low-like vertical HD videos (still 0 reject_keywords)
            # - 1 off-niche reject_keyword video (must NEVER be downloaded even for top-fill!)
            posts = [
                VideoCandidate(_meta_with_desc(f"{uid}_pass", uid, "Chic look #纯欲穿搭")),
            ] + [
                VideoCandidate(
                    VideoMetadata(
                        aweme_id=f"{uid}_clean_{i}",
                        desc="Clip mới chưa kịp lên tim #纯欲穿搭",
                        author_name=f"KOL_{uid}",
                        author_sec_uid=uid,
                        duration_ms=16000,
                        width=1080,
                        height=1920,
                        digg_count=80 + i * 20,
                        collect_count=10 + i * 2,
                        share_count=5,
                        play_urls=[f"https://cdn.example.com/{uid}_clean_{i}.mp4"],
                        create_time=1_700_049_000,
                    )
                )
                for i in range(4)
            ] + [
                VideoCandidate(_meta_with_desc(f"{uid}_bad", uid, "Không mặt #不露脸")),
            ]
            return uid, f"KOL_{uid}", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

        def search_fashion_posts(self, keyword: str, max_videos: int = 20):
            return [
                VideoCandidate(_meta_with_desc(f"s_{keyword}", "sec_search_only", f"{keyword} #纯欲穿搭")),
            ], {}, "FakeUA"

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            boost_keywords=["纯欲穿搭"],
            reject_keywords=["不露脸"],
            min_digg_count=200,
            min_collect_count=25,
        ),
        scoring=ScoringConfig(
            min_video_score=35.0,
            min_downloads_per_run=5,
            max_downloads_per_run=8,
            max_downloads_per_kol=2,
        ),
        discovery_keywords=["纯欲穿搭"],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_a", nickname="KOL_A", status=KolStatus.TRIAL)
    pipeline = ScoutPipeline(cfg, repo, ScarceExtractor())

    res = pipeline.run_auto(limit_kols=2, ignore_cooldown=True, now_ts=1_700_050_000)
    assert res["scan"]["videos_downloaded"] == 5
    assert res["scan"]["top_fill_count"] >= 1
    downloaded_ids = {d["aweme_id"] for d in res["scan"]["downloaded"]}
    # Off-niche reject_keyword videos must never be picked even when filling to 5
    assert all("bad" not in aid for aid in downloaded_ids)
    assert sum(1 for p in (tmp_path / "raw").glob("*.mp4")) == 5
    conn.close()


def test_wall_scan_skips_boost_gate_keeps_reject_keywords_and_protects_medium_trial(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class WallExtractor(FakeExtractor):
        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            if uid == "sec_trusted_bad":
                bad_posts = [
                    VideoCandidate(_meta_with_desc(f"tb_{i}", uid, "Che mặt #不露脸"))
                    for i in range(4)
                ]
                return uid, "BadTrusted", f"https://www.douyin.com/user/{uid}", bad_posts, {}, "FakeUA"

            posts = [
                # Fashion clip matching wall niche_keywords (`穿搭`) without narrow boost_keywords -> MUST PASS
                VideoCandidate(
                    VideoMetadata(
                        aweme_id="w_noboot",
                        desc="#日常穿搭分享 #温柔风穿搭",
                        author_name="RealFashionKOL",
                        author_sec_uid=uid,
                        duration_ms=16000,
                        width=1080,
                        height=1920,
                        digg_count=2000,
                        collect_count=450,
                        share_count=60,
                        play_urls=["https://cdn.example.com/w_noboot.mp4"],
                        create_time=1_700_049_000,
                    )
                ),
                # Random off-topic vlog (`#草稿箱` — no niche keyword, no boost keyword) -> MUST FAIL as off_niche_video
                VideoCandidate(_meta_with_desc("w_offtopic", uid, "好久不见 #草稿箱")),
                # Video with forbidden keyword -> MUST STILL be rejected strictly!
                VideoCandidate(_meta_with_desc("w_banned", uid, "Test #高智感 #纯欲穿搭")),
            ] + [
                # 6 low-like recent fashion posts (keeps niche ratio >= 1/3 and tier=MEDIUM)
                VideoCandidate(
                    VideoMetadata(
                        aweme_id=f"w_low_{i}",
                        desc="New #穿搭 clip",
                        author_name="RealFashionKOL",
                        author_sec_uid=uid,
                        duration_ms=15000,
                        width=1080,
                        height=1920,
                        digg_count=80,
                        collect_count=10,
                        play_urls=[f"https://cdn.example.com/w_low_{i}.mp4"],
                        create_time=1_700_048_000,
                    )
                )
                for i in range(6)
            ]
            return uid, "RealFashionKOL", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            niche_keywords=["穿搭", "ootd", "裙"],
            boost_keywords=["纯欲穿搭", "御姐穿搭"],
            reject_keywords=["高智感", "不露脸"],
            min_digg_count=200,
            min_collect_count=25,
        ),
        scoring=ScoringConfig(min_video_score=35.0, min_downloads_per_run=0, max_downloads_per_run=5),
        kol_lifecycle=KolLifecycleConfig(credibility_max_reject_hits=3),
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_real", nickname="RealFashionKOL", status=KolStatus.TRIAL)
    repo.upsert_kol("sec_trusted_bad", nickname="BadTrusted", status=KolStatus.TRUSTED)
    pipeline = ScoutPipeline(cfg, repo, WallExtractor())

    scan = pipeline.scan_kols(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)
    # Wall niche_keywords clip downloads cleanly; off-topic `#草稿箱` vlog is blocked as off_niche_video
    assert repo.has_downloaded("w_noboot")
    assert not repo.has_downloaded("w_offtopic")
    assert scan["reject_summary"].get("off_niche_video") == 1
    # reject_keyword videos are STILL strictly blocked
    assert not repo.has_downloaded("w_banned")
    assert scan["reject_summary"].get("reject_keyword", 0) >= 1
    # Clean Trial KOL stays active
    kol = repo.get_kol("sec_real")
    assert kol.status == KolStatus.TRIAL
    assert kol.accepted_count == 1
    # Untrustworthy off-niche TRUSTED KOL is permanently INACTIVE immediately (never downgraded to recover)
    bad_trusted = repo.get_kol("sec_trusted_bad")
    assert bad_trusted.status == KolStatus.INACTIVE
    assert mgr_ignored_action(repo, cfg, "sec_trusted_bad") == "ignored_inactive"
    conn.close()


def mgr_ignored_action(repo: ScoutRepository, cfg: ScoutConfig, sec_uid: str) -> str:
    _, action = KolManager(repo, cfg.kol_lifecycle).register_candidate(sec_uid)
    return action


def test_two_phase_metadata_pool_and_global_top_down_diversity_method_a(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class TwoKolPoolExtractor(FakeExtractor):
        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            if uid == "sec_kol_a":
                # Scanned first, moderate scores (~55)
                posts = [
                    VideoCandidate(
                        VideoMetadata(
                            aweme_id=f"a_{i}",
                            desc="Nice outfit #穿搭",
                            author_name="KolA",
                            author_sec_uid=uid,
                            duration_ms=18000,
                            width=720,
                            height=1280,
                            digg_count=400 + i * 20,
                            collect_count=60 + i * 5,
                            play_urls=[f"https://cdn.example.com/a_{i}.mp4"],
                            create_time=1_700_000_000,
                        )
                    )
                    for i in range(3)
                ]
                return uid, "KolA", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

            # Scanned second, much higher engagement & HD -> higher global scores (~80+)
            posts = [
                VideoCandidate(
                    VideoMetadata(
                        aweme_id=f"b_{i}",
                        desc="Hot look #穿搭 #纯欲穿搭",
                        author_name="KolB",
                        author_sec_uid=uid,
                        duration_ms=20000,
                        width=1080,
                        height=1920,
                        digg_count=15_000 - i * 1000,
                        collect_count=4_000 - i * 200,
                        share_count=500,
                        play_urls=[f"https://cdn.example.com/b_{i}.mp4"],
                        create_time=1_700_049_000,
                    )
                )
                for i in range(4)
            ]
            return uid, "KolB", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            niche_keywords=["穿搭"],
            boost_keywords=["穿搭", "纯欲穿搭"],
        ),
        scoring=ScoringConfig(
            min_video_score=35.0,
            metadata_pool_target=30,
            min_downloads_per_run=5,
            max_downloads_per_run=5,
            max_downloads_per_kol=2,
            max_downloads_per_trusted_kol=2,
        ),
        discovery_keywords=[],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    # Give KolA older last_checked_at so it's scanned BEFORE KolB
    repo.upsert_kol("sec_kol_a", nickname="KolA", status=KolStatus.TRUSTED)
    repo.upsert_kol("sec_kol_b", nickname="KolB", status=KolStatus.TRUSTED)
    conn.execute("UPDATE kols SET last_checked_at = 100 WHERE sec_uid = 'sec_kol_a'")
    conn.execute("UPDATE kols SET last_checked_at = 200 WHERE sec_uid = 'sec_kol_b'")
    conn.commit()

    pipeline = ScoutPipeline(cfg, repo, TwoKolPoolExtractor())
    res = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)

    # Phase 1 vetted all 7 clean metadata across both KOLs without greedy downloading KolA first
    assert res["scan"]["metadata_pool_count"] == 7
    assert res["scan"]["metadata_pool_target"] == 30
    assert len(res["scan"]["metadata_pool_top"]) == 7

    # Phase 2 picked Method A (diversity per KOL first, then highest remaining score up to 5):
    # First downloaded file must be KolB's highest-scoring b_0 (even though KolA was scanned earlier!)
    dl_ids = [d["aweme_id"] for d in res["scan"]["downloaded"]]
    assert dl_ids[0] == "b_0"
    assert res["scan"]["videos_downloaded"] == 5
    # KolB capped at 2 in Pass 1 + KolA gets 2 in Pass 1 -> Pass 2 fills remaining 1 slot with KolB's b_2!
    assert sum(1 for x in dl_ids if x.startswith("b_")) == 3
    assert sum(1 for x in dl_ids if x.startswith("a_")) == 2
    conn.close()


def test_multi_kol_diversity_and_pause_resume_lifecycle(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class FourTrustedExtractor(FakeExtractor):
        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            # First KOL has 6 high-score videos, others have 4 each -> without max_diversity_per_kol,
            # first KOL would eat 5/8 slots leaving little room for others.
            count = 6 if uid == "sec_1" else 4
            boost = 4000 if uid == "sec_1" else 1000
            posts = [
                VideoCandidate(
                    VideoMetadata(
                        aweme_id=f"{uid}_v{i}",
                        desc="Fashion #穿搭 #纯欲穿搭",
                        author_name=f"Name_{uid}",
                        author_sec_uid=uid,
                        duration_ms=18000,
                        width=1080,
                        height=1920,
                        digg_count=boost + 500 - i * 50,
                        collect_count=800 - i * 20,
                        share_count=100,
                        play_urls=[f"https://cdn.example.com/{uid}_v{i}.mp4"],
                        create_time=1_700_049_000,
                    )
                )
                for i in range(count)
            ]
            return uid, f"Name_{uid}", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            niche_keywords=["穿搭"],
            boost_keywords=["穿搭", "纯欲穿搭"],
        ),
        scoring=ScoringConfig(
            min_video_score=35.0,
            metadata_pool_target=10,
            min_distinct_kols_in_pool=4,
            min_downloads_per_run=5,
            max_downloads_per_run=8,
            max_diversity_per_kol=2,
            max_downloads_per_kol=2,
            max_downloads_per_trusted_kol=5,
        ),
        discovery_keywords=[],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    for idx in range(1, 5):
        uid = f"sec_{idx}"
        repo.upsert_kol(uid, nickname=f"Name_{uid}", status=KolStatus.TRUSTED, source="search:穿搭")
        repo.set_kol_status(uid, KolStatus.TRUSTED, trust_score=95.0)
        conn.execute("UPDATE kols SET last_checked_at = ? WHERE sec_uid = ?", (idx * 100, uid))
    conn.commit()

    pipeline = ScoutPipeline(cfg, repo, FourTrustedExtractor())
    now_ts = 1_700_050_000

    # 1. Batch of 8 spreads strictly 2 videos per KOL across all 4 KOLs (even though sec_1 allows 5 TRUSTED!)
    res1 = pipeline.run_auto(limit_kols=2, ignore_cooldown=True, now_ts=now_ts)
    assert res1["scan"]["videos_downloaded"] == 8
    per_kol_counts = {}
    for d in res1["scan"]["downloaded"]:
        uid = d["metadata"]["author_sec_uid"]
        per_kol_counts[uid] = per_kol_counts.get(uid, 0) + 1
    assert len(per_kol_counts) == 4
    assert all(c == 2 for c in per_kol_counts.values())

    # 2. Pause Name_sec_1 for 7 days -> must NOT delete raw files or penalize keywords!
    raw_before = len(list((tmp_path / "raw").glob("*.mp4")))
    pause_res = pipeline.pause_kol("Name_sec_1", days=7, reason="tam chan mat", now_ts=now_ts)
    assert pause_res["paused"] is True
    assert repo.get_kol("sec_1").status == KolStatus.PAUSED
    assert len(list((tmp_path / "raw").glob("*.mp4"))) == raw_before
    kw_stats = {r["keyword"]: r for r in repo.get_keyword_stats(["穿搭"])}
    assert kw_stats["穿搭"]["ban_count"] == 0

    # 3. Re-register while PAUSED returns ignored_paused; next run skips sec_1 completely
    _, reg_action = KolManager(repo, cfg.kol_lifecycle).register_candidate("sec_1")
    assert reg_action == "ignored_paused"
    res2 = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=now_ts + 3600)
    dl_uids_2 = {d["metadata"]["author_sec_uid"] for d in res2["scan"]["downloaded"]}
    assert "sec_1" not in dl_uids_2

    # 4. After 8 days, auto-unpause restores sec_1 cleanly back to TRUSTED
    res3 = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=now_ts + 8 * 86400)
    assert any(u["sec_uid"] == "sec_1" for u in res3["unpaused_kols"])
    assert repo.get_kol("sec_1").status == KolStatus.TRUSTED

    # 5. Indefinite pause (--days 0) stays paused until manual resume
    pipeline.pause_kol("sec_2", days=0, reason="nghi dai han", now_ts=now_ts + 8 * 86400)
    assert repo.get_kol("sec_2").status == KolStatus.PAUSED
    assert repo.unpause_expired_kols(now_ts=now_ts + 40 * 86400) == []
    assert repo.get_kol("sec_2").status == KolStatus.PAUSED
    resume_res = pipeline.resume_kol("sec_2", now_ts=now_ts + 40 * 86400)
    assert resume_res["resumed"] is True
    assert repo.get_kol("sec_2").status == KolStatus.TRUSTED
    conn.close()


def test_trend_engagement_outranks_trust_and_low_like_trusted_loses_to_viral_trial(tmp_path: Path, monkeypatch):
    _patch_httpx(monkeypatch)

    class TrendVsTrustExtractor(FakeExtractor):
        def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
            uid = raw_input.rsplit("/", 1)[-1]
            if uid == "sec_old_trusted":
                # Low engagement, NO keyword boost -> should NOT displace hot viral TRIAL videos when bypass=False
                posts = [
                    VideoCandidate(
                        VideoMetadata(
                            aweme_id="tr_low",
                            desc="Daily #穿搭",
                            author_name="OldTrusted",
                            author_sec_uid=uid,
                            duration_ms=16000,
                            width=1080,
                            height=1920,
                            digg_count=40,
                            collect_count=5,
                            play_urls=["https://cdn.example.com/tr_low.mp4"],
                            create_time=1_700_040_000,
                        )
                    )
                ]
                return uid, "OldTrusted", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

            # New TRIAL KOL with viral views & likes (no narrow boost keyword)
            posts = [
                VideoCandidate(
                    VideoMetadata(
                        aweme_id=f"tv_{i}",
                        desc="Hot trend #穿搭",
                        author_name="ViralTrial",
                        author_sec_uid=uid,
                        duration_ms=16000,
                        width=1080,
                        height=1920,
                        digg_count=25_000,
                        collect_count=5_000,
                        share_count=800,
                        play_count=200_000,
                        play_urls=[f"https://cdn.example.com/tv_{i}.mp4"],
                        create_time=1_700_049_500,
                    )
                )
                for i in range(2)
            ]
            return uid, "ViralTrial", f"https://www.douyin.com/user/{uid}", posts, {}, "FakeUA"

    cfg = ScoutConfig(
        db_path=tmp_path / "scout.db",
        raw_dir=tmp_path / "raw",
        video_filter=VideoFilterConfig(
            require_fashion_keyword=True,
            niche_keywords=["穿搭"],
            boost_keywords=["纯欲穿搭"],
            min_digg_count=200,
            min_collect_count=25,
        ),
        scoring=ScoringConfig(
            min_video_score=35.0,
            metadata_pool_target=10,
            min_distinct_kols_in_pool=1,
            min_downloads_per_run=1,
            max_downloads_per_run=2,
            max_diversity_per_kol=2,
        ),
        kol_lifecycle=KolLifecycleConfig(trusted_bypass_engagement=False),
        discovery_keywords=[],
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_old_trusted", nickname="OldTrusted", status=KolStatus.TRUSTED)
    repo.upsert_kol("sec_viral_trial", nickname="ViralTrial", status=KolStatus.TRIAL)
    pipeline = ScoutPipeline(cfg, repo, TrendVsTrustExtractor())

    res = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=1_700_050_000)
    dl_ids = [d["aweme_id"] for d in res["scan"]["downloaded"]]
    assert dl_ids == ["tv_0", "tv_1"]
    assert not repo.has_downloaded("tr_low")
    conn.close()
