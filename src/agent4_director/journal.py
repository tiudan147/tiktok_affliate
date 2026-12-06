"""Daily operational journal and 14-day root-cause rollup for Agent 4."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
import time
from typing import Any

from src.agent4_director.config import DirectorConfig
from src.agent4_director.strategist import is_flagged_ineligible


def _local_date_bounds(target_date: str | None, now_ts: int) -> tuple[str, int, int]:
    """Return `(YYYY-MM-DD, start_ts, end_ts)` for local calendar date."""
    if target_date:
        dt = datetime.strptime(target_date.strip(), "%Y-%m-%d")
    else:
        now_dt = datetime.fromtimestamp(now_ts)
        dt = datetime(now_dt.year, now_dt.month, now_dt.day)
    start_ts = int(dt.timestamp())
    end_ts = int((dt + timedelta(days=1)).timestamp())
    return dt.strftime("%Y-%m-%d"), start_ts, end_ts


def _classify_runtime_error_why(err: str, agent_label: str) -> tuple[str, str, str]:
    """Classify raw exception/error strings into human cause + next code hint."""
    low = str(err or "").lower()
    if any(k in low for k in ("captcha", "xác minh", "verify")):
        return (
            f"Gặp kiểm tra CAPTCHA ở {agent_label}",
            "Trình duyệt mở tần suất dày hoặc phiên cookie đang giảm độ tin cậy nên nền tảng bật màn hình xác minh người thật.",
            "Nếu lặp nhiều ngày, giãn lịch chạy và giảm số lần mở trình duyệt trong ngày.",
        )
    if any(k in low for k in ("login", "đăng nhập", "cookie", "session")):
        return (
            f"Hết phiên đăng nhập ở {agent_label}",
            "Phiên cookie Chrome đã hết hạn hoặc bị đăng xuất khiến Python không truy cập được trang quản lý.",
            "Chạy lại lệnh auth để gia hạn cookie; kiểm tra giữ bền profile trình duyệt.",
        )
    if any(k in low for k in ("timeout", "element", "selector", "không tìm thấy", "upload", "sound", "nút")):
        return (
            f"Lỗi thao tác giao diện / mạng ở {agent_label}",
            "Trang web tải chậm hoặc cấu trúc nút bấm/ô nhập trên TikTok/Douyin vừa thay đổi nên thao tác tự động bị hụt.",
            "Cập nhật lại bộ chọn phần tử HTML (selector) hoặc tăng thời gian chờ ở đúng bước bị kẹt.",
        )
    return (
        f"Lỗi vận hành ở {agent_label}",
        f"Hệ thống ghi nhận lỗi khi chạy: {err[:160]}",
        "Kiểm tra lại thông báo lỗi cụ thể trong nhật ký để vá xử lý ngoại lệ ở code.",
    )


def _explain_reject_reason(reason: str) -> tuple[str, str]:
    """Explain Douyin video rejection code in plain Vietnamese."""
    r = str(reason or "").lower()
    if "chinese" in r or "ocr" in r or "cjk" in r:
        return (
            "clip gốc có chữ/sticker tiếng Trung dính cứng trên khung hình (bộ lọc OCR tự loại để tránh mất đề xuất VN)",
            "Nếu tỷ lệ rớt quá cao (>40%), cân nhắc code thêm bước làm mờ/che phụ đề tiếng Trung bên Agent 2 thay vì bỏ hết.",
        )
    if "keyword" in r or "off_niche" in r or "niche" in r or "ban" in r:
        return (
            "mô tả chứa từ cấm hoặc nội dung lệch định hướng thời trang nữ hiện tại",
            "Rà lại từ khóa săn discovery quá rộng để thay bằng từ khóa sát ngách hơn.",
        )
    if "duration" in r or "short" in r or "long" in r:
        return (
            "thời lượng clip quá ngắn hoặc quá dài so với ngưỡng lọc hiện tại",
            "Xem lại min/max_duration_sec trong scout.yaml xem có đang đặt quá khắt khe không.",
        )
    if "res" in r or "width" in r or "height" in r or "horizontal" in r or "slideshow" in r:
        return (
            "video bị quay ngang, độ phân giải thấp hoặc là ảnh trượt (không phải video dọc HD)",
            "Giữ nguyên bộ lọc cứng; nếu một kênh KOL hay đăng dạng này thì để cơ chế tự hạ hạng/loại.",
        )
    if "score" in r:
        return (
            "điểm tương tác/lưu/độ mới chưa vượt ngưỡng điểm tối thiểu",
            "Nếu kho thiếu nguồn kéo dài nhiều ngày, hạ nhẹ min_video_score trong scout.yaml.",
        )
    return (
        f"không đạt điều kiện lọc đầu vào ({reason or 'khác'})",
        "Theo dõi thêm vài ngày; nếu chiếm tỷ lệ cao thì nới hoặc đổi tiêu chí lọc tương ứng.",
    )


def add_journal_note(
    conn: sqlite3.Connection,
    note: str,
    *,
    area: str = "general",
    journal_date: str | None = None,
    source: str = "openclaw",
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Persist a qualitative operational note for a calendar date."""
    ts = now_ts if now_ts is not None else int(time.time())
    date_str, _, _ = _local_date_bounds(journal_date, ts)
    clean_note = str(note or "").strip()
    if not clean_note:
        raise ValueError("Nội dung ghi chú không được để trống.")
    clean_area = str(area or "general").strip().lower() or "general"
    conn.execute(
        """
        INSERT INTO director_journal_notes (journal_date, area, note, source, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (date_str, clean_area, clean_note, str(source or "openclaw"), ts),
    )
    conn.commit()
    return {
        "journal_date": date_str,
        "area": clean_area,
        "note": clean_note,
        "source": source,
        "created_at": ts,
    }


def list_journal_notes(
    conn: sqlite3.Connection,
    *,
    journal_date: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    if journal_date:
        rows = conn.execute(
            """
            SELECT id, journal_date, area, note, source, created_at
            FROM director_journal_notes
            WHERE journal_date = ?
            ORDER BY created_at ASC, id ASC
            LIMIT ?
            """,
            (journal_date, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id, journal_date, area, note, source, created_at
            FROM director_journal_notes
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def build_daily_journal(
    conn: sqlite3.Connection,
    cfg: DirectorConfig,
    *,
    target_date: str | None = None,
    sync_summary: dict[str, Any] | None = None,
    inventory: dict[str, Any] | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Compile daily metrics, problems, and root-cause explanations across Agent 1..4."""
    ts = now_ts if now_ts is not None else int(time.time())
    date_str, start_ts, end_ts = _local_date_bounds(target_date, ts)

    # 1. Agent 1 (Scout) activity & errors
    s_runs = conn.execute(
        """
        SELECT videos_seen, videos_downloaded, videos_rejected, error_message
        FROM scout_runs
        WHERE started_at >= ? AND started_at < ?
        """,
        (start_ts, end_ts),
    ).fetchall()
    s_seen = sum(int(r["videos_seen"] or 0) for r in s_runs)
    s_down = sum(int(r["videos_downloaded"] or 0) for r in s_runs)
    s_rej = sum(int(r["videos_rejected"] or 0) for r in s_runs)
    s_errors = [str(r["error_message"]).strip() for r in s_runs if str(r["error_message"] or "").strip()]

    v_rej_rows = conn.execute(
        """
        SELECT status, reject_reason
        FROM videos
        WHERE updated_at >= ? AND updated_at < ?
          AND status IN ('REJECTED', 'BANNED')
        """,
        (start_ts, end_ts),
    ).fetchall()
    rej_counts: Counter[str] = Counter(
        str(r["reject_reason"] or r["status"] or "unknown") for r in v_rej_rows
    )

    # 2. Agent 2 (Editor) activity & errors
    e_runs = conn.execute(
        """
        SELECT videos_edited, videos_qc_failed, videos_failed, error_message
        FROM edit_runs
        WHERE started_at >= ? AND started_at < ?
        """,
        (start_ts, end_ts),
    ).fetchall()
    e_ok = sum(int(r["videos_edited"] or 0) for r in e_runs)
    e_qc_fail = sum(int(r["videos_qc_failed"] or 0) for r in e_runs)
    e_fail = sum(int(r["videos_failed"] or 0) for r in e_runs)
    e_errors = [str(r["error_message"]).strip() for r in e_runs if str(r["error_message"] or "").strip()]

    ed_rej_rows = conn.execute(
        """
        SELECT status, reject_reason
        FROM edited_videos
        WHERE updated_at >= ? AND updated_at < ?
          AND (status = 'REJECTED' OR qc_passed = 0)
        """,
        (start_ts, end_ts),
    ).fetchall()
    ed_rej_counts: Counter[str] = Counter(
        str(r["reject_reason"] or r["status"] or "qc_failed") for r in ed_rej_rows
    )

    # 3. Agent 3 (Publisher) activity & errors
    p_runs = conn.execute(
        """
        SELECT posts_attempted, posts_succeeded, posts_failed, error_message
        FROM publish_runs
        WHERE started_at >= ? AND started_at < ?
        """,
        (start_ts, end_ts),
    ).fetchall()
    p_att = sum(int(r["posts_attempted"] or 0) for r in p_runs)
    p_ok = sum(int(r["posts_succeeded"] or 0) for r in p_runs)
    p_fail = sum(int(r["posts_failed"] or 0) for r in p_runs)
    p_errors = [str(r["error_message"]).strip() for r in p_runs if str(r["error_message"] or "").strip()]

    # 4. Agent 4 (Channel health: flags & mature flops updated today)
    flagged_today_rows = conn.execute(
        """
        SELECT p.id, p.tiktok_video_id, p.preset_id, p.eligibility_status,
               p.views, p.posted_at, COALESCE(e.applied_tricks, '') AS applied_tricks,
               COALESCE(e.hash_distance, 0.0) AS hash_distance,
               COALESCE(e.ssim_score, 0.0) AS ssim_score,
               COALESCE(k.nickname, p.kol_sec_uid) AS kol_nickname
        FROM published_videos p
        LEFT JOIN edited_videos e ON e.id = p.edited_video_id
        LEFT JOIN kols k ON k.sec_uid = p.kol_sec_uid
        WHERE p.eligibility_status != ''
          AND (p.last_checked_at >= ? AND p.last_checked_at < ?
               OR p.updated_at >= ? AND p.updated_at < ?)
        """,
        (start_ts, end_ts, start_ts, end_ts),
    ).fetchall()

    min_age_sec = max(1, int(cfg.feedback.min_hours_before_eval)) * 3600
    mature_flop_rows = conn.execute(
        """
        SELECT p.id, p.views, p.avg_watch_sec, p.full_watch_pct, p.fyp_pct,
               p.duration_sec, COALESCE(k.nickname, p.kol_sec_uid) AS kol_nickname
        FROM published_videos p
        LEFT JOIN kols k ON k.sec_uid = p.kol_sec_uid
        WHERE p.status = 'POSTED'
          AND p.posted_at > 0
          AND (? - p.posted_at) >= ?
          AND p.views < ?
          AND p.eligibility_status = ''
          AND (p.last_checked_at >= ? AND p.last_checked_at < ?)
        """,
        (ts, min_age_sec, cfg.feedback.low_view_cap, start_ts, end_ts),
    ).fetchall()

    # Build plain Vietnamese root-cause issues list
    issues: list[dict[str, Any]] = []

    if sync_summary and sync_summary.get("possible_dom_drift"):
        issues.append(
            {
                "code": "tiktok_studio_dom_drift",
                "severity": "high",
                "area": "agent4",
                "problem": "Agent 4 vào TikTok Studio không đọc được bài đăng nào dù kênh đã có bài.",
                "why": "TikTok Studio khả năng cao vừa đổi cấu trúc HTML/thẻ chứa bài viết hoặc trang tải chưa kịp xong.",
                "code_hint": "Cập nhật lại bộ đọc DOM trang Quản lý nội dung trong tiktok_browser.py.",
                "occurrences": 1,
            }
        )

    for label, err_list, area in (
        ("Agent 1 (Săn Douyin)", s_errors, "agent1"),
        ("Agent 2 (Dựng FFmpeg)", e_errors, "agent2"),
        ("Agent 3 (Đăng TikTok)", p_errors, "agent3"),
    ):
        if not err_list:
            continue
        for err_msg, cnt in Counter(err_list).items():
            title, why, hint = _classify_runtime_error_why(err_msg, label)
            issues.append(
                {
                    "code": f"{area}_runtime_error",
                    "severity": "high",
                    "area": area,
                    "problem": f"{title} ({cnt} lần trong ngày).",
                    "why": why,
                    "code_hint": hint,
                    "occurrences": cnt,
                }
            )

    if p_fail > 0 and not p_errors:
        issues.append(
            {
                "code": "agent3_publish_failed",
                "severity": "high",
                "area": "agent3",
                "problem": f"Agent 3 đăng thất bại {p_fail}/{p_att} bài trong ngày.",
                "why": "Trình duyệt có thể bị kẹt ở bước tải file, kiểm duyệt bản quyền nhạc hoặc nút Đăng không bấm được.",
                "code_hint": "Kiểm tra lại bước chờ nút Đăng / chọn nhạc trong upload_video().",
                "occurrences": p_fail,
            }
        )

    real_flags = [
        dict(r)
        for r in flagged_today_rows
        if is_flagged_ineligible(str(r["eligibility_status"] or ""))
    ]
    if real_flags:
        details = []
        low_hash_cnt = 0
        for fl in real_flags[:3]:
            hd = float(fl.get("hash_distance") or 0.0)
            if hd < 12.0:
                low_hash_cnt += 1
            details.append(
                f"bài #{fl['id']} (KOL {fl['kol_nickname']}, khác hình {hd:.1f}, trạng thái: {fl['eligibility_status']})"
            )
        why_msg = (
            "Độ khác biệt khung hình vẫn còn thấp (<12) nên hệ thống quét trùng của TikTok nhận ra."
            if low_hash_cnt > 0
            else "Dù đã biến tấu khung hình, bản gốc từ kênh nguồn có thể đã dùng filter làm mịn/AI nặng hoặc dính âm thanh/chữ ẩn khiến TikTok gắn cờ."
        )
        issues.append(
            {
                "code": "tiktok_eligibility_flagged",
                "severity": "high",
                "area": "agent2",
                "problem": f"Có {len(real_flags)} bài bị TikTok đánh cờ hạn chế/AI trong ngày: " + "; ".join(details) + ".",
                "why": why_msg,
                "code_hint": "Tăng lực tổ hợp trick phá bố cục hoặc cấm nguồn KOL nếu cùng một kênh dính cờ từ 2 bài trở lên.",
                "occurrences": len(real_flags),
            }
        )

    if rej_counts:
        top_reason, top_cnt = rej_counts.most_common(1)[0]
        total_rej_rows = sum(rej_counts.values())
        reason_why, code_hint = _explain_reject_reason(top_reason)
        if total_rej_rows >= 3 or s_down == 0:
            issues.append(
                {
                    "code": f"agent1_reject_{top_reason}",
                    "severity": "medium" if s_down == 0 and s_seen > 0 else "low",
                    "area": "agent1",
                    "problem": f"Agent 1 loại {total_rej_rows} video trong ngày (nhiều nhất là lý do '{top_reason}': {top_cnt} clip).",
                    "why": f"Nguyên nhân chính do {reason_why}.",
                    "code_hint": code_hint,
                    "occurrences": total_rej_rows,
                }
            )

    if e_qc_fail > 0 or e_fail > 0 or ed_rej_counts:
        top_ed_reason = ed_rej_counts.most_common(1)[0][0] if ed_rej_counts else "qc_failed"
        why_ed = (
            "Video sau xử lý chưa đủ khác bản gốc (lệch hash thấp) nên bộ kiểm định tự chặn trước khi đăng."
            if "hash" in top_ed_reason.lower()
            else (
                "Hiệu ứng màu/nhiễu hoặc viền làm độ sắc nét giảm quá ngưỡng SSIM cho phép."
                if "ssim" in top_ed_reason.lower()
                else "Video dựng xong bị từ chối hoặc lỗi FFmpeg khi xử lý luồng gốc."
            )
        )
        issues.append(
            {
                "code": "agent2_qc_or_reject",
                "severity": "medium",
                "area": "agent2",
                "problem": f"Agent 2 có {e_qc_fail + e_fail + len(ed_rej_rows)} lượt rớt kiểm định/bị loại trong ngày.",
                "why": why_ed,
                "code_hint": "Kiểm tra lại combo trick mặc định trong editor.yaml (tắt vignette, giữ nét crisp_sharpen).",
                "occurrences": e_qc_fail + e_fail + sum(ed_rej_counts.values()),
            }
        )

    if mature_flop_rows:
        sample = dict(mature_flop_rows[0])
        avg_w = sum(float(r["avg_watch_sec"] or 0.0) for r in mature_flop_rows) / len(mature_flop_rows)
        avg_fyp = sum(float(r["fyp_pct"] or 0.0) for r in mature_flop_rows) / len(mature_flop_rows)
        why_flop = (
            f"Thời gian xem trung bình thấp ({avg_w:.1f}s) và tỷ lệ vào Dành cho bạn chỉ {avg_fyp:.0f}%, chứng tỏ 2–3 giây đầu chưa giữ được người xem."
            if avg_w > 0 or avg_fyp > 0
            else "Sau hơn 24h nhưng lượt xem vẫn dưới ngưỡng; cần rà lại tệp giờ đăng, hashtag hoặc độ cuốn 3 giây đầu của nguồn KOL."
        )
        issues.append(
            {
                "code": "mature_posts_low_views",
                "severity": "medium",
                "area": "agent4",
                "problem": f"Có {len(mature_flop_rows)} bài đã qua 24h nhưng vẫn dưới {cfg.feedback.low_view_cap} view (ví dụ bài #{sample['id']} của KOL {sample['kol_nickname']}: {sample['views']} view).",
                "why": why_flop,
                "code_hint": "Nếu tình trạng lặp nhiều tuần: bổ sung hook mở đầu 3s hoặc lọc lại nhóm KOL/hashtag có giữ chân cao.",
                "occurrences": len(mature_flop_rows),
            }
        )

    if inventory is not None:
        raw_cnt = int(inventory.get("raw_mp4_count") or 0)
        ed_cnt = int(inventory.get("edited_mp4_count") or 0)
        if ed_cnt > 0 and len(p_runs) == 0 and len(s_runs) == 0 and len(e_runs) == 0:
            issues.append(
                {
                    "code": "pending_edited_idle",
                    "severity": "low",
                    "area": "pipeline",
                    "problem": f"Kho đã dựng còn {ed_cnt} video nhưng cả ngày chưa chạy phiên đăng nào.",
                    "why": "Lịch OpenClaw chưa tới phiên đăng hoặc phiên chạy trước bị ngắt giữa chừng.",
                    "code_hint": "Kiểm tra cron OpenClaw cho Agent 3 đúng khung giờ vàng.",
                    "occurrences": 1,
                }
            )
        elif raw_cnt == 0 and ed_cnt == 0 and len(s_runs) == 0 and not issues:
            issues.append(
                {
                    "code": "empty_pipeline_waiting_scout",
                    "severity": "low",
                    "area": "agent1",
                    "problem": "Cả kho gốc (1_raw) và kho dựng (2_edited) đều đang trống, hôm nay Agent 1 chưa săn lô mới.",
                    "why": "Vừa xả hết hàng chờ đăng trong ngày nên hệ thống đang chờ chu kỳ kế tiếp của Agent 1 nạp nguồn mới.",
                    "code_hint": "Đảm bảo lịch OpenClaw kiểm Agent 4 rồi gọi Agent 1 ngay khi 2_edited trống.",
                    "occurrences": 1,
                }
            )

    notes = list_journal_notes(conn, journal_date=date_str, limit=30)
    high_cnt = sum(1 for it in issues if it["severity"] == "high")
    med_cnt = sum(1 for it in issues if it["severity"] == "medium")

    if high_cnt > 0:
        headline = f"Ngày {date_str}: phát hiện {high_cnt} vấn đề cần xử lý ngay ({len(issues)} ghi nhận)."
    elif med_cnt > 0:
        headline = f"Ngày {date_str}: vận hành tạm ổn, có {med_cnt} điểm cần lưu ý tối ưu ({len(issues)} ghi nhận)."
    else:
        headline = f"Ngày {date_str}: hệ thống chạy êm, không ghi nhận lỗi kỹ thuật hay cảnh báo vi phạm."

    return {
        "date": date_str,
        "headline": headline,
        "activity": {
            "agent1_runs": len(s_runs),
            "agent1_seen": s_seen,
            "agent1_downloaded": s_down,
            "agent1_rejected": max(s_rej, len(v_rej_rows)),
            "agent1_reject_reasons": dict(rej_counts),
            "agent2_runs": len(e_runs),
            "agent2_edited": e_ok,
            "agent2_qc_failed": e_qc_fail,
            "agent2_failed": e_fail,
            "agent3_runs": len(p_runs),
            "agent3_attempted": p_att,
            "agent3_succeeded": p_ok,
            "agent3_failed": p_fail,
            "agent4_flagged_today": len(real_flags),
            "agent4_mature_flops_today": len(mature_flop_rows),
        },
        "issues": issues,
        "notes": notes,
    }


def write_daily_journal_markdown(
    journal: dict[str, Any],
    journals_dir: Path,
) -> Path:
    """Write human-readable daily journal markdown to `data/journals/YYYY-MM-DD.md`."""
    journals_dir.mkdir(parents=True, exist_ok=True)
    out_path = journals_dir / f"{journal['date']}.md"
    act = journal["activity"]
    lines: list[str] = [
        f"# Nhật ký vận hành hệ thống — {journal['date']}",
        "",
        f"> **Tóm tắt ngày:** {journal['headline']}",
        "",
        "## 1. Số liệu hoạt động trong ngày (4 chặng)",
        f"- **Agent 1 (Săn Douyin):** {act['agent1_runs']} lượt chạy | xem {act['agent1_seen']} | tải sạch {act['agent1_downloaded']} | loại {act['agent1_rejected']}",
        f"- **Agent 2 (Dựng FFmpeg):** {act['agent2_runs']} lượt chạy | dựng đạt {act['agent2_edited']} | rớt QC {act['agent2_qc_failed']} | lỗi {act['agent2_failed']}",
        f"- **Agent 3 (Đăng TikTok):** {act['agent3_runs']} lượt chạy | đăng thành công {act['agent3_succeeded']}/{act['agent3_attempted']} | thất bại {act['agent3_failed']}",
        f"- **Agent 4 (Kênh TikTok):** cảnh báo cờ hạn chế/AI hôm nay: {act['agent4_flagged_today']} | bài qua 24h ít view: {act['agent4_mature_flops_today']}",
        "",
        "## 2. Vấn đề xảy ra & Giải thích nguyên nhân",
    ]

    issues = journal.get("issues") or []
    if not issues:
        lines.append("- Không có sự cố hay điểm tắc nghẽn đáng kể nào trong ngày.")
    else:
        sev_label = {"high": "Cần xử lý ngay", "medium": "Cần lưu ý", "low": "Ghi nhận nhẹ"}
        for idx, it in enumerate(issues, 1):
            lines.extend(
                [
                    f"### {idx}. [{sev_label.get(it['severity'], 'Lưu ý')}] {it['problem']}",
                    f"- **Tại sao xảy ra:** {it['why']}",
                    f"- **Hướng chỉnh / việc cần update code (nếu lặp lại):** {it['code_hint']}",
                    "",
                ]
            )

    notes = journal.get("notes") or []
    lines.append("## 3. Ghi chú thực chiến bổ sung (OpenClaw / Chủ dự án)")
    if not notes:
        lines.append("- Chưa có ghi chú thêm trong ngày.")
    else:
        for n in notes:
            lines.append(f"- **[{n['area']}]** {n['note']}")

    out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return out_path


def summarize_multi_day_journal(
    conn: sqlite3.Connection,
    cfg: DirectorConfig,
    *,
    days: int = 14,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Aggregate N-day journals and rank recurring problems to guide the next code update."""
    ts = now_ts if now_ts is not None else int(time.time())
    eff_days = max(1, min(60, int(days)))
    today_dt = datetime.fromtimestamp(ts)

    daily_entries: list[dict[str, Any]] = []
    code_rollup: dict[str, dict[str, Any]] = {}
    totals: defaultdict[str, int] = defaultdict(int)

    for offset in range(eff_days):
        d_str = (today_dt - timedelta(days=offset)).strftime("%Y-%m-%d")
        entry = build_daily_journal(conn, cfg, target_date=d_str, now_ts=ts)
        act = entry["activity"]
        has_activity = any(
            act[k] > 0
            for k in (
                "agent1_runs",
                "agent2_runs",
                "agent3_runs",
                "agent1_downloaded",
                "agent2_edited",
                "agent3_succeeded",
                "agent4_flagged_today",
                "agent4_mature_flops_today",
            )
        ) or bool(entry["notes"]) or any(it["severity"] == "high" for it in entry["issues"])
        if has_activity or offset == 0:
            daily_entries.append(entry)

        for k in (
            "agent1_runs",
            "agent1_seen",
            "agent1_downloaded",
            "agent1_rejected",
            "agent2_runs",
            "agent2_edited",
            "agent2_qc_failed",
            "agent2_failed",
            "agent3_runs",
            "agent3_attempted",
            "agent3_succeeded",
            "agent3_failed",
            "agent4_flagged_today",
            "agent4_mature_flops_today",
        ):
            totals[k] += int(act[k])

        for it in entry["issues"]:
            code = it["code"]
            bucket = code_rollup.setdefault(
                code,
                {
                    "code": code,
                    "severity": it["severity"],
                    "area": it["area"],
                    "days_hit": 0,
                    "total_occurrences": 0,
                    "sample_problem": it["problem"],
                    "why": it["why"],
                    "code_hint": it["code_hint"],
                },
            )
            bucket["days_hit"] += 1
            bucket["total_occurrences"] += int(it.get("occurrences") or 1)
            if it["severity"] == "high":
                bucket["severity"] = "high"

    sev_rank = {"high": 3, "medium": 2, "low": 1}
    priorities = sorted(
        code_rollup.values(),
        key=lambda x: (sev_rank.get(x["severity"], 0), x["days_hit"], x["total_occurrences"]),
        reverse=True,
    )

    notes_window = conn.execute(
        """
        SELECT id, journal_date, area, note, source, created_at
        FROM director_journal_notes
        WHERE created_at >= ?
        ORDER BY created_at DESC
        LIMIT 50
        """,
        (ts - eff_days * 86400,),
    ).fetchall()

    return {
        "days": eff_days,
        "active_days_count": len(daily_entries),
        "totals": dict(totals),
        "code_update_priorities": priorities,
        "notes": [dict(r) for r in notes_window],
        "daily_journals": daily_entries,
    }
