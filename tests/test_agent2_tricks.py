"""Tests for Agent 2 composable trick arsenal, FFmpeg SEI stripping, CLI & Agent 4 trick attribution."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from src.agent1_scout.models import VideoMetadata, VideoStatus
from src.agent1_scout.repository import ScoutRepository
from src.agent2_editor import cli as editor_cli
from src.agent2_editor.config import (
    EditorConfig,
    HookConfig,
    QcConfig,
    TransformConfig,
    WorkflowConfig,
    set_editor_config_value,
)
from src.agent2_editor.ffmpeg_ops import build_ffmpeg_command, find_ffmpeg_binaries
from src.agent2_editor.models import EditPreset, EditStatus
from src.agent2_editor.pipeline import EditorPipeline
from src.agent2_editor.repository import EditorRepository
from src.agent2_editor.tricks import parse_tricks_spec, select_trick_combo
from src.agent3_publisher.models import PublishStatus
from src.agent3_publisher.repository import PublisherRepository
from src.agent4_director.strategist import build_trending_insights, evaluate_published_feedback
from src.agent4_director.config import DirectorFeedbackConfig
from src.common.db import get_connection


def test_trick_parsing_rotation_and_ffmpeg_filters(tmp_path: Path) -> None:
    parsed = parse_tricks_spec("hflip, asym_crop, breathing_zoom, crisp_sharpen, strip_sei")
    assert parsed == ["hflip", "asym_crop", "breathing_zoom", "crisp_sharpen", "strip_sei"]

    with pytest.raises(ValueError):
        parse_tricks_spec("nonexistent_trick")

    cfg = TransformConfig()
    combo1 = select_trick_combo(cfg, {}, custom_tricks=None)
    assert set(cfg.always_on_tricks).issubset(set(combo1))
    assert len(combo1) == len(cfg.always_on_tricks) + cfg.combo_optional_count

    boost_combo = select_trick_combo(cfg, {}, custom_tricks=None, boost_intensity=True)
    for must_have in ("hflip", "breathing_zoom", "subtle_frame", "fps_resample", "strip_sei"):
        assert must_have in boost_combo

    # Verify FFmpeg command constructs filter_complex + SEI bitstream filter cleanly
    preset = EditPreset(
        preset_id="vivid_top",
        applied_tricks=[
            "trim_edges",
            "hflip",
            "asym_crop",
            "breathing_zoom",
            "fps_resample",
            "crisp_sharpen",
            "color_balance",
            "subtle_frame",
            "strip_sei",
        ],
    )
    cmd = build_ffmpeg_command(
        "ffmpeg",
        tmp_path / "in.mp4",
        tmp_path / "out.mp4",
        preset,
        cfg,
        HookConfig(enabled=False),
        duration_sec=10.0,
        has_audio=True,
    )
    joined = " ".join(cmd)
    assert "-filter_complex" in cmd
    assert "hflip" in joined
    assert "fps=30" in joined
    assert "unsharp=5:5:0.65" in joined
    assert "colorbalance=" in joined
    assert "filter_units=remove_types=6" in joined
    assert "-an" in cmd  # mute audio default preserved


def test_real_ffmpeg_subtle_frame_hflip_strip_sei_passes_qc(tmp_path: Path) -> None:
    ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("ffmpeg/ffprobe not installed")

    raw_dir = tmp_path / "1_raw"
    edited_dir = tmp_path / "2_edited"
    raw_dir.mkdir()
    raw_mp4 = raw_dir / "06122026_77.mp4"

    # Generate clean asymmetric moving vertical test video (gradient + moving box so hash delta is meaningful)
    gen = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=720x1280:rate=30:duration=7",
            "-metadata",
            "comment=douyin_ai_tag",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(raw_mp4),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert gen.returncode == 0, gen.stderr

    conn = get_connection(tmp_path / "scout.db")
    scout_repo = ScoutRepository(conn)
    scout_repo.upsert_kol("sec_77", nickname="Model77")
    scout_repo.record_video(
        VideoMetadata(
            aweme_id="77001",
            desc="Váy body #ootd",
            author_name="Model77",
            author_sec_uid="sec_77",
            duration_ms=7000,
            width=720,
            height=1280,
            digg_count=2000,
            collect_count=300,
        ),
        status=VideoStatus.DOWNLOADED,
        score=85.0,
        local_path=str(raw_mp4),
        sha256="sha_77001",
    )

    cfg = EditorConfig(
        transform=TransformConfig(video_preset="ultrafast"),
        hook=HookConfig(enabled=False),
        qc=QcConfig(min_hash_distance=4.0),
        workflow=WorkflowConfig(
            db_path=tmp_path / "scout.db",
            raw_dir=raw_dir,
            edited_dir=edited_dir,
            reject_edited_dir=tmp_path / "0_reject",
        ),
    )
    pipe = EditorPipeline(cfg, EditorRepository(conn))
    pipe.set_tricks(
        "77001",
        "trim_edges,hflip,asym_crop,breathing_zoom,fps_resample,crisp_sharpen,color_balance,subtle_frame,strip_sei",
    )
    res = pipe.run_batch(limit=1, now_ts=1_700_000_000)

    assert res["edited_count"] == 1
    out_item = res["edited"][0]
    assert out_item["qc"]["passed"] is True
    assert out_item["qc"]["metadata_clean"] is True
    assert out_item["qc"]["mean_hash_distance"] >= 4.0
    assert "hflip" in out_item["applied_tricks"]
    assert "strip_sei" in out_item["applied_tricks"]

    row = conn.execute("SELECT applied_tricks FROM edited_videos WHERE id = ?", (out_item["edited_id"],)).fetchone()
    assert "subtle_frame" in str(row["applied_tricks"])
    conn.close()


def test_cli_tricks_set_tricks_config_list_and_agent4_by_trick(tmp_path: Path, capsys) -> None:
    cfg_path = tmp_path / "editor.yaml"
    db_path = tmp_path / "scout.db"
    cfg_path.write_text(
        f"workflow:\n  db_path: {db_path}\n  raw_dir: {tmp_path / '1_raw'}\n  edited_dir: {tmp_path / '2_edited'}\n",
        encoding="utf-8",
    )
    conn = get_connection(db_path)
    ScoutRepository(conn).upsert_kol("sec_1", nickname="M1")
    ScoutRepository(conn).record_video(
        VideoMetadata(aweme_id="991", desc="Váy", author_name="M1", author_sec_uid="sec_1", duration_ms=9000, width=720, height=1280, digg_count=500, collect_count=50),
        status=VideoStatus.DOWNLOADED,
        score=70.0,
        local_path=str(tmp_path / "1_raw" / "a.mp4"),
        sha256="sha991",
    )

    rc_set = editor_cli.main(["--config", str(cfg_path), "set-tricks", "991", "hflip,asym_crop,strip_sei", "--json"])
    assert rc_set == 0
    out_set = json.loads(capsys.readouterr().out)
    assert out_set["tricks"] == ["hflip", "asym_crop", "strip_sei"]

    rc_list = editor_cli.main(["--config", str(cfg_path), "tricks", "--json"])
    assert rc_list == 0
    out_list = json.loads(capsys.readouterr().out)
    assert len(out_list["tricks"]) >= 14

    key, val = set_editor_config_value(cfg_path, "transform.always_on_tricks", "trim_edges,hflip,strip_sei")
    assert val == ["trim_edges", "hflip", "strip_sei"]

    # Seed published row with applied_tricks and evaluate in Agent 4
    ed_rec = EditorRepository(conn).record_edited_video(
        raw_aweme_id="991",
        raw_path="a.mp4",
        raw_sha256="sha991",
        edited_path="b.mp4",
        edited_sha256="edsha991",
        status=EditStatus.EDITED,
        preset_id="warm_top",
        hook_text="",
        audio_mode="mute",
        applied_tricks="hflip,subtle_frame,strip_sei",
    )
    pub_repo = PublisherRepository(conn)
    rec = pub_repo.record_published_video(
        edited_video_id=ed_rec.id,
        raw_aweme_id="991",
        kol_sec_uid="sec_1",
        preset_id="warm_top",
        duration_sec=9.0,
        edited_path="b.mp4",
        published_path="c.mp4",
        status=PublishStatus.POSTED,
        now_ts=1_700_000_000,
    )
    conn.execute("UPDATE published_videos SET views = 1600, full_watch_pct = 38.0 WHERE id = ?", (rec.id,))
    conn.commit()

    evaluate_published_feedback(pub_repo, DirectorFeedbackConfig(min_hours_before_eval=24), now_ts=1_700_100_000)
    t_row = conn.execute("SELECT weight FROM editor_variants WHERE variant_type = 'trick' AND variant_key = 'hflip'").fetchone()
    assert float(t_row["weight"]) > 1.0

    ins = build_trending_insights(pub_repo.get_published_analytics_rows())
    trick_keys = {t["key"] for t in ins["by_trick"]}
    assert {"hflip", "subtle_frame", "strip_sei"}.issubset(trick_keys)
    conn.close()
