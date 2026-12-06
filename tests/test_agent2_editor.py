"""Unit & real-FFmpeg integration tests for Agent 2 (Video Editor & QC)."""

from pathlib import Path
import subprocess

import pytest

from src.agent1_scout.models import VideoMetadata, VideoStatus
from src.agent1_scout.repository import ScoutRepository
from src.agent2_editor.config import (
    EditorConfig,
    HookConfig,
    QcConfig,
    TransformConfig,
    WorkflowConfig,
    load_editor_config,
    set_editor_config_value,
)
from src.agent2_editor.ffmpeg_ops import find_ffmpeg_binaries
from src.agent2_editor.hook_engine import choose_hook_text, select_transform_preset, wrap_hook_lines
from src.agent2_editor.models import EditStatus, QcReport
from src.agent2_editor.pipeline import EditorPipeline
from src.agent2_editor.repository import EditorRepository
from src.common.db import get_connection


def _seed_raw_video(repo_scout: ScoutRepository, raw_dir: Path, aweme_id: str, fname: str, payload: bytes = b"raw_mp4") -> Path:
    raw_dir.mkdir(parents=True, exist_ok=True)
    p = raw_dir / fname
    p.write_bytes(payload)
    meta = VideoMetadata(
        aweme_id=aweme_id,
        desc="修身连衣裙 #穿搭",
        author_name="KOL1",
        author_sec_uid="sec_1",
        duration_ms=12000,
        width=720,
        height=1280,
        digg_count=2000,
        collect_count=300,
        create_time=1_700_000_000,
    )
    repo_scout.record_video(
        meta,
        status=VideoStatus.DOWNLOADED,
        score=72.0,
        local_path=str(p),
        sha256=f"sha_{aweme_id}",
        now_ts=1_700_000_100,
    )
    return p


def test_hook_wrapping_rotation_and_config_crud(tmp_path: Path) -> None:
    wrapped = wrap_hook_lines("Phối đồ chuẩn dáng cực kỳ tôn eo cho mùa hè", max_chars_per_line=20)
    assert "\n" in wrapped

    chosen, src = choose_hook_text(["Hook A", "Hook B"], {}, custom_hook="  Set này mặc cực sang  ")
    assert chosen == "Set này mặc cực sang"
    assert src == "openclaw"

    chosen_tpl, src_tpl = choose_hook_text(["Hook A", "Hook B"], {}, recent_hooks=["Hook A"])
    assert chosen_tpl == "Hook B"
    assert src_tpl == "template"

    cfg_path = tmp_path / "editor.yaml"
    key, val = set_editor_config_value(cfg_path, "transform.audio_mode", "mute")
    assert (key, val) == ("transform.audio_mode", "mute")
    loaded = load_editor_config(cfg_path)
    assert loaded.transform.audio_mode == "mute"


def test_pipeline_batch_qc_retry_and_reject_folder_feedback(tmp_path: Path) -> None:
    conn = get_connection(tmp_path / "db" / "scout.db")
    scout_repo = ScoutRepository(conn)
    editor_repo = EditorRepository(conn)

    raw_dir = tmp_path / "1_raw"
    edited_dir = tmp_path / "2_edited"
    rej_dir = tmp_path / "0_reject_edited"
    _seed_raw_video(scout_repo, raw_dir, "aw_101", "06122026_01.mp4", b"raw_101")
    _seed_raw_video(scout_repo, raw_dir, "aw_102", "06122026_02.mp4", b"raw_102")

    cfg = EditorConfig(
        hook=HookConfig(enabled=True),
        workflow=WorkflowConfig(
            max_videos_per_run=5,
            keep_raw_after_edit=True,
            db_path=tmp_path / "db" / "scout.db",
            raw_dir=raw_dir,
            edited_dir=edited_dir,
            reject_edited_dir=rej_dir,
            fonts_dir=tmp_path / "fonts",
        )
    )

    render_calls: list[tuple[str, str]] = []

    def _fake_render(ffmpeg_bin, ffprobe_bin, in_p, out_p, preset, hook_text, t_cfg, h_cfg, fonts_dir):
        render_calls.append((in_p.name, preset.preset_id))
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(f"edited:{in_p.name}:{preset.preset_id}".encode("utf-8"))
        return {"duration_sec": 11.2, "width": 1080, "height": 1920, "has_audio": True, "metadata_clean": True}

    qc_attempt = {"aw_101": 0}

    def _fake_qc(raw_p, edit_p, qc_cfg, *, ffprobe_bin=None):
        if raw_p.name == "06122026_01.mp4" and qc_attempt["aw_101"] == 0:
            qc_attempt["aw_101"] += 1
            return QcReport(
                passed=False,
                sampled_frames=5,
                mean_hash_distance=1.0,
                mean_ssim=0.92,
                metadata_clean=True,
                width=1080,
                height=1920,
                duration_sec=11.2,
                reasons=["low_hash_distance (1.0 < 2.5)"],
            )
        return QcReport(
            passed=True,
            sampled_frames=5,
            mean_hash_distance=6.4,
            min_frame_hash_distance=4.0,
            mean_ssim=0.81,
            metadata_clean=True,
            width=1080,
            height=1920,
            duration_sec=11.2,
            has_audio=True,
        )

    pipeline = EditorPipeline(
        cfg,
        editor_repo,
        render_fn=_fake_render,
        qc_fn=_fake_qc,
        binary_finder=lambda: ("ffmpeg", "ffprobe"),
    )
    pipeline.set_hook("aw_101", "Set váy đen cực tôn eo")

    res = pipeline.run_batch(now_ts=1_700_002_000)
    assert res["edited_count"] == 2
    assert res["qc_failed_count"] == 0
    # Edited filenames stay 1:1 with raw filenames even after QC retry
    assert Path(res["edited"][0]["edited_path"]).name == "06122026_01.mp4"
    assert Path(res["edited"][1]["edited_path"]).name == "06122026_02.mp4"
    # aw_101 triggered 1 retry with _boost preset after low_hash_distance
    assert any(pid.endswith("_boost") for fname, pid in render_calls if fname == "06122026_01.mp4")
    # OpenClaw custom hook was consumed on aw_101 and cleared from pending_hooks
    assert res["edited"][0]["hook_text"] == "Set váy đen cực tôn eo"
    assert res["edited"][0]["hook_source"] == "openclaw"
    assert editor_repo.get_pending_hook("aw_101") is None
    # Pending list is now empty
    assert editor_repo.list_pending_raw_videos() == []

    # Simulate user dropping edited file #1 into 0_reject_edited/
    bad_file = Path(res["edited"][0]["edited_path"])
    bad_preset = res["edited"][0]["preset_id"]
    rej_dir.mkdir(parents=True, exist_ok=True)
    drop_target = rej_dir / bad_file.name
    drop_target.write_bytes(bad_file.read_bytes())

    res2 = pipeline.run_batch(now_ts=1_700_003_000)
    assert res2["reject_folder"]["processed_count"] == 1
    assert not drop_target.exists()
    # Variant penalty recorded on rejected preset and hook; raw video re-rendered cleanly with a new preset at same 1:1 path
    p_stats = editor_repo.get_variant_stats("preset")
    assert p_stats[bad_preset]["reject_count"] == 1
    assert p_stats[bad_preset]["weight"] < 1.0
    assert res2["edited_count"] == 1
    assert Path(res2["edited"][0]["edited_path"]).name == "06122026_01.mp4"
    assert res2["edited"][0]["preset_id"] != bad_preset


def test_real_ffmpeg_end_to_end_render_strips_metadata_and_passes_qc(tmp_path: Path) -> None:
    ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("ffmpeg/ffprobe not installed")

    conn = get_connection(tmp_path / "db" / "scout.db")
    scout_repo = ScoutRepository(conn)
    editor_repo = EditorRepository(conn)

    raw_dir = tmp_path / "1_raw"
    edited_dir = tmp_path / "2_edited"
    rej_dir = tmp_path / "0_reject_edited"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_mp4 = raw_dir / "06122026_01.mp4"

    # Create a real 7-second 720x1280 vertical test MP4 with synthetic audio + dirty Douyin metadata tag
    subprocess.run(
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
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=7",
            "-metadata",
            "comment=douyin_bytedance_origin_12345",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(raw_mp4),
        ],
        check=True,
    )

    scout_repo.record_video(
        VideoMetadata(
            aweme_id="999001",
            desc="修身连衣裙 #穿搭",
            author_name="RealTestKOL",
            author_sec_uid="sec_real",
            duration_ms=7000,
            width=720,
            height=1280,
            digg_count=2000,
            collect_count=300,
            create_time=1_700_000_000,
        ),
        status=VideoStatus.DOWNLOADED,
        score=80.0,
        local_path=str(raw_mp4),
        sha256="real_sha_1",
        now_ts=1_700_000_100,
    )

    cfg = EditorConfig(
        transform=TransformConfig(video_preset="ultrafast", video_crf=23),
        hook=HookConfig(enabled=True, duration_sec=3.0),
        qc=QcConfig(enabled=True, sample_frames=4, min_hash_distance=1.5, min_ssim=0.35),
        workflow=WorkflowConfig(
            max_videos_per_run=5,
            keep_raw_after_edit=True,
            db_path=tmp_path / "db" / "scout.db",
            raw_dir=raw_dir,
            edited_dir=edited_dir,
            reject_edited_dir=rej_dir,
            fonts_dir=tmp_path / "fonts",
        ),
    )

    pipeline = EditorPipeline(cfg, editor_repo)
    pipeline.set_hook("999001", "Form dáng ôm gọn nhìn cực sang")
    out = pipeline.run_batch(now_ts=1_700_002_000)

    assert out["edited_count"] == 1, f"QC/Failed details: {out['qc_failed']} {out['failed']}"
    item = out["edited"][0]
    qc = item["qc"]
    assert qc["metadata_clean"] is True
    assert qc["leaked_tags"] == []
    assert qc["width"] == 1080
    assert qc["height"] == 1920
    assert qc["mean_hash_distance"] >= 1.5
    assert Path(item["edited_path"]).is_file()
