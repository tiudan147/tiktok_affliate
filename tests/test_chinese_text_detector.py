"""Tests for the modular Chinese on-screen text detector and Agent 1 KOL penalty."""

from contextlib import contextmanager
from pathlib import Path

from src.agent1_scout.chinese_text_detector import (
    ChineseTextCheckResult,
    ChineseTextDetector,
    decide_chinese_text_detected,
    evaluate_ocr_frame_detections,
    extract_cjk_chars,
)
from src.agent1_scout.models import KolStatus, VideoCandidate, VideoMetadata, VideoStatus
from src.agent1_scout.pipeline import ScoutPipeline
from src.agent1_scout.repository import ScoutRepository
from src.common.config import (
    KolLifecycleConfig,
    ScoutConfig,
    ScoringConfig,
    VideoFilterConfig,
)
from src.common.db import get_connection


class _MockTextDetector:
    """Deterministic frame OCR stub keyed by aweme_id or filename substring."""

    def __init__(self, polluted_tokens: set[str]) -> None:
        self.polluted_tokens = polluted_tokens
        self.calls: list[Path] = []

    def inspect_video(self, video_path: Path) -> ChineseTextCheckResult:
        self.calls.append(video_path)
        name = video_path.name
        if any(tok in name for tok in self.polluted_tokens) or name in self.polluted_tokens:
            return ChineseTextCheckResult(
                has_chinese_text=True,
                sampled_frames=5,
                frames_with_text=3,
                total_cjk_chars=12,
                max_frame_cjk_chars=4,
                sample_texts=["显瘦穿搭推荐"],
            )
        return ChineseTextCheckResult(
            has_chinese_text=False,
            sampled_frames=5,
            frames_with_text=0,
            total_cjk_chars=0,
            max_frame_cjk_chars=0,
        )


class _KolPoolFakeExtractor:
    def __init__(self, posts_by_uid: dict[str, list[VideoCandidate]]) -> None:
        self.posts_by_uid = posts_by_uid

    @contextmanager
    def session(self):
        yield self

    def extract_video(self, raw_input: str):
        raise NotImplementedError

    def extract_kol_posts(self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5):
        uid = raw_input.rsplit("/", 1)[-1]
        return (
            uid,
            f"KOL_{uid}",
            f"https://www.douyin.com/user/{uid}",
            self.posts_by_uid.get(uid, []),
            {},
            "FakeUA",
        )

    def search_fashion_posts(self, keyword: str, max_videos: int = 20):
        return [], {}, "FakeUA"


def test_cjk_extraction_and_frame_decision_thresholds() -> None:
    assert extract_cjk_chars("显瘦穿搭 #ootd 123!") == "显瘦穿搭"
    cjk_count, snippets = evaluate_ocr_frame_detections(
        [("SALE 50%", 0.99), ("一", 0.95), ("修身连衣裙", 0.88), ("模糊噪声", 0.30)],
        min_confidence=0.55,
    )
    assert cjk_count == 6
    assert snippets == ["一", "修身连衣裙"]

    # Single tiny false positive across frames must NOT trigger
    detected_tiny, *_ = decide_chinese_text_detected([1, 0, 2, 0, 0], min_chars_per_frame=3, min_frames=2)
    assert not detected_tiny

    # Repeated captions across >=2 frames trigger
    detected_multi, frames_with, total, max_c = decide_chinese_text_detected(
        [0, 4, 3, 0, 0], min_chars_per_frame=3, min_frames=2
    )
    assert detected_multi
    assert (frames_with, total, max_c) == (2, 7, 4)

    # Strong title card burst in 1 frame (>=6 chars) triggers
    detected_burst, *_ = decide_chinese_text_detected([0, 7, 0, 0, 0], min_chars_per_frame=3, min_frames=2)
    assert detected_burst


def test_detector_uses_injected_ocr_engine_and_handles_missing_file(tmp_path: Path) -> None:
    detector = ChineseTextDetector(sample_frames=3, min_chars=3, min_frames=2)
    missing = detector.inspect_video(tmp_path / "does_not_exist.mp4")
    assert not missing.has_chinese_text
    assert missing.error == "file_not_found"


def test_real_rapidocr_distinguishes_chinese_caption_video_from_clean_video(tmp_path: Path) -> None:
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    def _write_mp4(path: Path, with_chinese: bool) -> None:
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(path), fourcc, 10.0, (540, 960))
        font = None
        for fpath in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/simhei.ttf"):
            if Path(fpath).is_file():
                font = ImageFont.truetype(fpath, 44)
                break
        if font is None and with_chinese:
            writer.release()
            import pytest

            pytest.skip("No Windows CJK system font available for synthetic OCR MP4 test.")

        try:
            for i in range(20):
                img = Image.new("RGB", (540, 960), (40 + i * 3, 60, 90))
                draw = ImageDraw.Draw(img)
                draw.rectangle([140, 260, 400, 740], fill=(200, 140, 120))
                if with_chinese and font is not None:
                    draw.rectangle([40, 90, 500, 180], fill=(0, 0, 0))
                    draw.text((65, 110), "显瘦连衣裙穿搭推荐", font=font, fill=(255, 255, 255))
                bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
                writer.write(bgr)
        finally:
            writer.release()

    clean_mp4 = tmp_path / "clean.mp4"
    text_mp4 = tmp_path / "chinese_text.mp4"
    _write_mp4(clean_mp4, with_chinese=False)
    _write_mp4(text_mp4, with_chinese=True)

    detector = ChineseTextDetector(sample_frames=4, min_chars=3, min_frames=2)
    res_clean = detector.inspect_video(clean_mp4)
    res_text = detector.inspect_video(text_mp4)

    assert not res_clean.has_chinese_text
    assert res_clean.sampled_frames >= 3
    assert res_text.has_chinese_text
    assert res_text.frames_with_text >= 2
    assert res_text.total_cjk_chars >= 6


def test_chinese_text_filter_deletes_polluted_file_penalizes_kol_and_falls_back(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "src.agent1_scout.pipeline.download_video_assets",
        lambda metadata, output_dir, **kw: _fake_download_to(output_dir, metadata),
    )

    conn = get_connection(tmp_path / "db" / "scout.db")
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_text_bad", nickname="TextKOL", status=KolStatus.TRUSTED)
    repo.upsert_kol("sec_clean", nickname="CleanKOL", status=KolStatus.TRIAL)
    repo.update_kol_metrics(
        "sec_text_bad",
        status=KolStatus.TRUSTED,
        trust_score=50.0,
        accepted_count=4,
        rejected_count=0,
        consecutive_bad_runs=0,
        last_video_time=1_700_000_000,
        last_checked_at=0,
    )

    posts = {
        "sec_text_bad": [
            VideoCandidate(
                VideoMetadata(
                    aweme_id="vid_text_1",
                    desc="修身连衣裙 #穿搭",
                    author_name="TextKOL",
                    author_sec_uid="sec_text_bad",
                    duration_ms=15000,
                    width=1080,
                    height=1920,
                    digg_count=5000,
                    collect_count=900,
                    play_urls=["https://cdn.example.com/vid_text_1.mp4"],
                    create_time=1_700_000_500,
                )
            )
        ],
        "sec_clean": [
            VideoCandidate(
                VideoMetadata(
                    aweme_id="vid_clean_1",
                    desc="纯欲穿搭显瘦",
                    author_name="CleanKOL",
                    author_sec_uid="sec_clean",
                    duration_ms=15000,
                    width=1080,
                    height=1920,
                    digg_count=1500,
                    collect_count=300,
                    play_urls=["https://cdn.example.com/vid_clean_1.mp4"],
                    create_time=1_700_000_500,
                )
            )
        ],
    }

    cfg = ScoutConfig(
        video_filter=VideoFilterConfig(
            niche_keywords=["穿搭", "连衣裙"],
            boost_keywords=["修身", "纯欲"],
            reject_chinese_text=True,
        ),
        scoring=ScoringConfig(
            metadata_pool_target=1,
            min_distinct_kols_in_pool=1,
            min_downloads_per_run=1,
            max_downloads_per_run=1,
        ),
        kol_lifecycle=KolLifecycleConfig(
            chinese_text_trust_penalty=14.0,
            consecutive_bad_runs_to_downgrade=3,
        ),
        discovery_keywords=[],
        raw_dir=tmp_path / "1_raw",
        reject_kol_dir=tmp_path / "0_reject_kol",
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )

    # First downloaded file (highest score -> vid_text_1) triggers Chinese text rejection
    detector = _MockTextDetector(polluted_tokens={"vid_text_1"})
    pipeline = ScoutPipeline(cfg, repo, _KolPoolFakeExtractor(posts), text_detector=detector)
    out = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=1_700_001_000)

    scan = out["scan"]
    assert scan["reject_summary"].get("chinese_text_overlay") == 1
    assert scan["videos_downloaded"] == 1
    assert scan["downloaded"][0]["aweme_id"] == "vid_clean_1"

    # Polluted file was deleted from disk and recorded REJECTED in DB
    assert not (cfg.raw_dir / "vid_text_1.mp4").exists()
    assert (cfg.raw_dir / "vid_clean_1.mp4").exists()
    row_bad = conn.execute("SELECT status, reject_reason FROM videos WHERE aweme_id = 'vid_text_1'").fetchone()
    assert row_bad["status"] == VideoStatus.REJECTED
    assert row_bad["reject_reason"].startswith("chinese_text_overlay")

    # KOL trust dropped by penalty and downgraded when trust_score fell below 45
    kol_bad_after = repo.get_kol("sec_text_bad")
    assert kol_bad_after is not None
    assert kol_bad_after.trust_score < 50.0
    assert kol_bad_after.rejected_count >= 1
    assert kol_bad_after.status == KolStatus.DOWNGRADED


def test_disabling_reject_chinese_text_turns_detector_into_noop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        "src.agent1_scout.pipeline.download_video_assets",
        lambda metadata, output_dir, **kw: _fake_download_to(output_dir, metadata),
    )
    conn = get_connection(tmp_path / "db" / "scout.db")
    repo = ScoutRepository(conn)
    repo.upsert_kol("sec_kol", nickname="KOL", status=KolStatus.TRIAL)

    posts = {
        "sec_kol": [
            VideoCandidate(
                VideoMetadata(
                    aweme_id="vid_text_1",
                    desc="修身连衣裙 #穿搭",
                    author_name="KOL",
                    author_sec_uid="sec_kol",
                    duration_ms=15000,
                    width=1080,
                    height=1920,
                    digg_count=2000,
                    collect_count=400,
                    play_urls=["https://cdn.example.com/vid_text_1.mp4"],
                    create_time=1_700_000_500,
                )
            )
        ]
    }
    cfg = ScoutConfig(
        video_filter=VideoFilterConfig(
            niche_keywords=["穿搭", "连衣裙"],
            reject_chinese_text=False,
        ),
        scoring=ScoringConfig(
            metadata_pool_target=1,
            min_distinct_kols_in_pool=1,
            min_downloads_per_run=1,
            max_downloads_per_run=1,
        ),
        discovery_keywords=[],
        raw_dir=tmp_path / "1_raw",
        reject_kol_dir=tmp_path / "0_reject_kol",
        request_delay_min_sec=0.0,
        request_delay_max_sec=0.0,
    )
    detector = _MockTextDetector(polluted_tokens={"vid_text_1"})
    pipeline = ScoutPipeline(cfg, repo, _KolPoolFakeExtractor(posts), text_detector=detector)
    out = pipeline.run_auto(limit_kols=5, ignore_cooldown=True, now_ts=1_700_001_000)

    assert detector.calls == []
    assert out["scan"]["videos_downloaded"] == 1
    assert (cfg.raw_dir / "vid_text_1.mp4").exists()


def _fake_download_to(output_dir: Path, metadata: VideoMetadata):
    from src.agent1_scout.models import DownloadResult
    import hashlib

    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{metadata.aweme_id}.mp4"
    payload = b"\x00\x00\x00\x20ftypisom" + metadata.aweme_id.encode("utf-8")
    path.write_bytes(payload)
    return DownloadResult(
        aweme_id=metadata.aweme_id,
        video_path=path,
        size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        skipped_existing=False,
        metadata=metadata,
    )
