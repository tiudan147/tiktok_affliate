"""Tests for Agent 4 Daily Work Journal & 14-Day Root-Cause Rollup."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from src.agent1_scout.models import VideoMetadata, VideoStatus
from src.agent1_scout.repository import ScoutRepository
from src.agent2_editor.models import EditStatus, QcReport
from src.agent2_editor.repository import EditorRepository
from src.agent3_publisher.models import PublishStatus
from src.agent3_publisher.repository import PublisherRepository
from src.agent4_director import cli as director_cli
from src.agent4_director.config import (
    DirectorConfig,
    DirectorFeedbackConfig,
    DirectorPathsConfig,
)
from src.agent4_director.journal import (
    add_journal_note,
    build_daily_journal,
    summarize_multi_day_journal,
    write_daily_journal_markdown,
)
from src.agent4_director.pipeline import DirectorPipeline
from src.common.db import get_connection


def test_daily_journal_detects_issues_explains_why_and_rolls_up_14_days(tmp_path: Path) -> None:
    db_path = tmp_path / "scout.db"
    journals_dir = tmp_path / "journals"
    conn = get_connection(db_path)

    # Fixed local timestamp: 2026-12-06 14:00:00
    t_day = int(datetime(2026, 12, 6, 14, 0, 0).timestamp())
    t_prev_day = t_day - 86400

    # Day 0: Agent 1 error (CAPTCHA), 4 OCR rejections, Agent 2 QC failure, Agent 3 publish error, Agent 4 flagged post
    conn.execute(
        """
        INSERT INTO scout_runs (mode, kols_checked, videos_seen, videos_downloaded, videos_rejected, error_message, started_at, finished_at)
        VALUES ('auto', 2, 10, 1, 4, 'Douyin yêu cầu CAPTCHA', ?, ?)
        """,
        (t_day - 300, t_day - 240),
    )
    scout_repo = ScoutRepository(conn)
    for i in range(4):
        scout_repo.record_video(
            VideoMetadata(
                aweme_id=f"aw_ocr_{i}",
                desc="Váy body",
                author_name="KOL Test",
                author_sec_uid="sec_ocr",
                duration_ms=10000,
                width=1080,
                height=1920,
            ),
            status=VideoStatus.REJECTED,
            reject_reason="chinese_text",
            now_ts=t_day - 200,
        )

    conn.execute(
        """
        INSERT INTO edit_runs (mode, videos_pending, videos_edited, videos_qc_failed, videos_failed, error_message, started_at, finished_at)
        VALUES ('batch', 2, 1, 1, 0, '', ?, ?)
        """,
        (t_day - 180, t_day - 150),
    )
    ed_repo = EditorRepository(conn)
    ed_ok = ed_repo.record_edited_video(
        raw_aweme_id="aw_ok",
        raw_path="1_raw/ok.mp4",
        raw_sha256="s1",
        edited_path="2_edited/ok.mp4",
        edited_sha256="e1",
        status=EditStatus.EDITED,
        preset_id="soft_bottom",
        applied_tricks="trim_edges,crisp_sharpen,strip_sei",
        hook_text="",
        audio_mode="mute",
        qc=QcReport(passed=True, duration_sec=8.0, width=1080, height=1920, mean_hash_distance=8.5, mean_ssim=0.80),
        now_ts=t_day - 140,
    )
    ed_repo.record_edited_video(
        raw_aweme_id="aw_qc",
        raw_path="1_raw/qc.mp4",
        raw_sha256="s2",
        edited_path="",
        edited_sha256="",
        status=EditStatus.FAILED,
        preset_id="warm_top",
        hook_text="",
        audio_mode="mute",
        qc=QcReport(passed=False),
        reject_reason="low_hash_distance",
        now_ts=t_day - 130,
    )

    conn.execute(
        """
        INSERT INTO publish_runs (mode, posts_attempted, posts_succeeded, posts_failed, error_message, started_at, finished_at)
        VALUES ('publish', 2, 1, 1, 'Không bấm được nút chọn nhạc', ?, ?)
        """,
        (t_day - 120, t_day - 60),
    )

    pub_repo = PublisherRepository(conn)
    pub = pub_repo.record_published_video(
        edited_video_id=ed_ok.id,
        raw_aweme_id="aw_ok",
        kol_sec_uid="sec_ocr",
        preset_id="soft_bottom",
        duration_sec=8.0,
        edited_path="2_edited/ok.mp4",
        published_path="3_published/ok.mp4",
        tiktok_video_id="7799001",
        caption="Test",
        hashtags="thoitrangnu",
        status=PublishStatus.POSTED,
        now_ts=t_day - 50,
    )
    conn.execute(
        "UPDATE published_videos SET eligibility_status = 'Nội dung không phải là nguyên tác', last_checked_at = ? WHERE id = ?",
        (t_day - 10, pub.id),
    )
    # Previous day had a CAPTCHA too -> tests multi-day recurrence ranking
    conn.execute(
        """
        INSERT INTO scout_runs (mode, kols_checked, videos_seen, videos_downloaded, videos_rejected, error_message, started_at, finished_at)
        VALUES ('auto', 1, 5, 0, 0, 'Douyin yêu cầu CAPTCHA', ?, ?)
        """,
        (t_prev_day, t_prev_day + 30),
    )
    conn.commit()

    add_journal_note(
        conn,
        "Nút âm thanh thỉnh thoảng load chậm trên mạng VPS",
        area="agent3",
        journal_date="2026-12-06",
        now_ts=t_day,
    )

    cfg = DirectorConfig(
        feedback=DirectorFeedbackConfig(min_hours_before_eval=24, low_view_cap=200),
        paths=DirectorPathsConfig(
            db_path=db_path,
            profile_dir=tmp_path / "profile",
            scout_config_path=tmp_path / "scout.yaml",
            editor_config_path=tmp_path / "editor.yaml",
            publisher_config_path=tmp_path / "publisher.yaml",
            raw_dir=tmp_path / "1_raw",
            edited_dir=tmp_path / "2_edited",
            published_dir=tmp_path / "3_published",
            journals_dir=journals_dir,
        ),
    )
    journal = build_daily_journal(
        conn,
        cfg,
        target_date="2026-12-06",
        sync_summary={"possible_dom_drift": True},
        now_ts=t_day,
    )
    codes = {it["code"] for it in journal["issues"]}
    assert "tiktok_studio_dom_drift" in codes
    assert "agent1_runtime_error" in codes
    assert "agent3_runtime_error" in codes
    assert "tiktok_eligibility_flagged" in codes
    assert "agent1_reject_chinese_text" in codes
    assert "agent2_qc_or_reject" in codes
    assert all(it["why"] and it["code_hint"] for it in journal["issues"])
    assert len(journal["notes"]) == 1

    md_path = write_daily_journal_markdown(journal, journals_dir)
    md_text = md_path.read_text(encoding="utf-8")
    assert "Tại sao xảy ra:" in md_text
    assert "CAPTCHA" in md_text
    assert "Nút âm thanh thỉnh thoảng load chậm" in md_text

    rollup = summarize_multi_day_journal(conn, cfg, days=14, now_ts=t_day)
    assert rollup["active_days_count"] == 2
    captcha_prio = next(p for p in rollup["code_update_priorities"] if p["code"] == "agent1_runtime_error")
    assert captcha_prio["days_hit"] == 2
    assert captcha_prio["total_occurrences"] == 2
    conn.close()


def test_agent4_run_writes_journal_and_cli_journal_command(tmp_path: Path, capsys) -> None:
    cfg_path = tmp_path / "director.yaml"
    db_path = tmp_path / "scout.db"
    journals_dir = tmp_path / "journals"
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
            f"  journals_dir: {journals_dir}\n"
        ),
        encoding="utf-8",
    )

    rc_note = director_cli.main(
        ["--config", str(cfg_path), "journal", "--note", "Kiểm tra note", "--area", "agent2", "--json"]
    )
    assert rc_note == 0
    note_out = json.loads(capsys.readouterr().out)
    assert Path(note_out["journal_path"]).is_file()

    rc_run = director_cli.main(["--config", str(cfg_path), "run", "--no-sync", "--json"])
    assert rc_run == 0
    run_out = json.loads(capsys.readouterr().out)
    assert "daily_journal" in run_out
    assert Path(run_out["journal_path"]).is_file()

    rc_sum = director_cli.main(["--config", str(cfg_path), "journal", "--days", "14", "--json"])
    assert rc_sum == 0
    sum_out = json.loads(capsys.readouterr().out)
    assert sum_out["days"] == 14
    assert len(sum_out["notes"]) == 1
