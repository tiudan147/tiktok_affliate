"""Unit tests for Douyin extractor parsing and MP4 stream downloader."""

from datetime import datetime
from pathlib import Path

import httpx
import pytest

from src.agent1_scout.browser_extractor import (
    extract_douyin_url,
    parse_aweme_detail,
)
from src.agent1_scout.downloader import (
    _is_valid_mp4_header,
    build_video_filename,
    download_video_assets,
)
from src.agent1_scout.models import VideoMetadata


def test_extract_douyin_url_from_share_text():
    share = "6.82 复制打开抖音，看看【穿搭日记】的作品 https://v.douyin.com/iRNBho6U/ 复制此链接"
    assert extract_douyin_url(share) == "https://v.douyin.com/iRNBho6U/"


def test_parse_aweme_detail_prefers_highest_h264_and_strips_playwm():
    payload = {
        "aweme_id": "741234567890",
        "desc": "OOTD mùa thu #穿搭",
        "author": {"nickname": "FashionKOL", "sec_uid": "MS4wLjAB_test"},
        "statistics": {
            "digg_count": 12000,
            "comment_count": 300,
            "collect_count": 4500,
            "share_count": 800,
        },
        "video": {
            "duration": 18500,
            "width": 1080,
            "height": 1920,
            "origin_cover": {"url_list": ["https://cdn.example.com/cover.jpg"]},
            "bit_rate": [
                {
                    "bit_rate": 2500000,
                    "is_h265": 1,
                    "play_addr": {"url_list": ["https://cdn.example.com/h265.mp4"]},
                },
                {
                    "bit_rate": 1800000,
                    "is_h265": 0,
                    "play_addr": {"url_list": ["https://cdn.example.com/playwm/h264_hi.mp4"]},
                },
                {
                    "bit_rate": 900000,
                    "is_h265": 0,
                    "play_addr": {"url_list": ["https://cdn.example.com/h264_lo.mp4"]},
                },
            ],
        },
    }

    meta = parse_aweme_detail(payload, source_url="https://www.douyin.com/video/741234567890")
    assert meta.aweme_id == "741234567890"
    assert meta.author_name == "FashionKOL"
    assert meta.collect_count == 4500
    assert meta.width == 1080
    assert meta.height == 1920
    assert meta.play_urls[0] == "https://cdn.example.com/play/h264_hi.mp4"
    assert meta.cover_url == "https://cdn.example.com/cover.jpg"


def test_parse_aweme_detail_skips_dash_split_urls_when_muxed_available():
    payload = {
        "aweme_id": "741234567891",
        "video": {
            "bit_rate": [
                {
                    "bit_rate": 3000000,
                    "is_h265": 0,
                    "play_addr": {
                        "url_list": [
                            "https://cdn.example.com/media-video-avc1/stream.mp4",
                            "https://www.douyin.com/aweme/v1/play/dash/?video_id=123",
                        ]
                    },
                },
                {
                    "bit_rate": 1500000,
                    "is_h265": 0,
                    "play_addr": {
                        "url_list": ["https://cdn.example.com/tos-cn-ve-15/muxed.mp4"]
                    },
                },
            ]
        },
    }

    meta = parse_aweme_detail(payload)
    assert meta.play_urls == ["https://cdn.example.com/tos-cn-ve-15/muxed.mp4"]


def test_is_valid_mp4_header():
    assert _is_valid_mp4_header(b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00")
    assert not _is_valid_mp4_header(b"<html><body>403 Forbidden</body></html>")


def test_download_video_assets_falls_back_and_skips_existing(tmp_path: Path, monkeypatch):
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"0" * 1024

    def handler(request: httpx.Request) -> httpx.Response:
        if "broken" in str(request.url):
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, content=fake_mp4)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.Client

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", mock_client)

    meta = VideoMetadata(
        aweme_id="999999",
        author_name="Fashion:KOL/1",
        desc="Phối đồ công sở? #穿搭 #OOTD\nSiêu đẹp!",
        create_time=1757383427,
        play_urls=["https://broken.example.com/v.mp4", "https://ok.example.com/v.mp4"],
    )

    fixed_dt = datetime(2026, 12, 6, 9, 0, 0)
    first = download_video_assets(meta, tmp_path, now_dt=fixed_dt)
    assert not first.skipped_existing
    assert first.video_path.exists()
    assert first.video_path.name == "06122026_01.mp4"
    assert not (tmp_path / "999999.jpg").exists()
    assert first.size_bytes == len(fake_mp4)

    second = download_video_assets(meta, tmp_path, existing_path=first.video_path, now_dt=fixed_dt)
    assert second.skipped_existing
    assert second.video_path == first.video_path
    assert second.sha256 == first.sha256


def test_build_video_filename_increments_daily_sequence(tmp_path: Path):
    fixed_dt = datetime(2026, 12, 6, 9, 0, 0)
    assert build_video_filename(tmp_path, now_dt=fixed_dt) == "06122026_01.mp4"
    (tmp_path / "06122026_01.mp4").write_bytes(b"1")
    (tmp_path / "06122026_02.mp4").write_bytes(b"2")
    assert build_video_filename(tmp_path, now_dt=fixed_dt) == "06122026_03.mp4"
    assert build_video_filename(tmp_path, now_dt=fixed_dt, min_seq=5) == "06122026_05.mp4"
