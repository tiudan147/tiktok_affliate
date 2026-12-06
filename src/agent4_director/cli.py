"""CLI entrypoint for Agent 4 (System Director & Analytics Brain)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from typing import Any

from src.agent3_publisher.repository import PublisherRepository
from src.agent3_publisher.tiktok_browser import TikTokBrowserClient, TikTokCaptchaError
from src.agent4_director.config import (
    DEFAULT_DIRECTOR_CONFIG_PATH,
    load_director_config,
    set_director_config_value,
)
from src.agent4_director.journal import (
    add_journal_note,
    build_daily_journal,
    summarize_multi_day_journal,
    write_daily_journal_markdown,
)
from src.agent4_director.pipeline import DirectorPipeline
from src.common.db import get_connection


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _print_director_report(res: dict[str, Any]) -> None:
    sync = res["sync"]
    fb = res["feedback"]
    inv = res["inventory"]
    ins = res["insights"]
    dirs = res["directives"]
    bridge = res["viet_trung_bridge"]

    print("")
    print("=== BẢN TIN TỔNG CHỈ HUY (AGENT 4) ===")
    print(f"Nhận định chung  : {dirs['headline']}")
    print("")

    print("1. Toàn cảnh kho từ Agent 1 -> Agent 2 -> Agent 3:")
    print(
        f"   - Kho Douyin (1_raw)       : {inv['raw_mp4_count']} file (chờ Agent 2 dựng: {inv['pending_edit_count']})"
    )
    print(
        f"   - Kho đã dựng (2_edited)   : {inv['edited_mp4_count']} file (chờ Agent 3 đăng: {inv['pending_publish_count']})"
    )
    print(
        f"   - Kho đã đăng (3_published): {inv['published_mp4_count']} file | Tag sóng VN đang bật: {inv['vn_wave_tags_count']}"
    )

    print("\n2. Số liệu kênh TikTok & Chấm điểm phản hồi:")
    if sync["enabled"]:
        print(
            f"   - Quét TikTok Studio: đọc {sync['scraped_count']} bài -> khớp {sync['matched_count']} bài trong kho"
        )
        if sync.get("possible_dom_drift"):
            print(
                "   - [CẢNH BÁO] DB đã có bài đăng nhưng TikTok Studio trả về 0 dòng — có thể TikTok vừa đổi giao diện HTML!"
            )
        for idx, m in enumerate(sync.get("updated_metrics") or [], 1):
            flag = f" | CẢNH BÁO: {m['eligibility_status']}" if m.get("eligibility_status") else ""
            print(
                f"     {idx}. Bài #{m['published_id']} | xem: {m['views']} | tim: {m['likes']} | "
                f"còm: {m['comments']} | chia sẻ: {m['shares']} | xem TB: {m['avg_watch_sec']}s | "
                f"xem hết: {m['full_watch_pct']}% | FYP: {m['fyp_pct']}%{flag}"
            )
    else:
        print("   - Chế độ offline (--no-sync): phân tích trực tiếp dữ liệu đã lưu trong DB.")

    if fb["evaluated_count"] > 0:
        print(
            f"   - Vừa chấm điểm {fb['evaluated_count']} bài đủ điều kiện "
            f"(bùng {fb['viral_count']} | ổn {fb['healthy_count']} | "
            f"yếu {fb['underperforming_count']} | cảnh báo {fb['flagged_count']})"
        )
        for it in fb.get("updated") or []:
            print(
                f"     -> Bài #{it['published_id']} [{it['outcome']}]: "
                f"preset '{it['preset_id']}' ({it['preset_delta']:+.2f}), "
                f"KOL ({it['kol_delta']:+.1f} điểm)"
            )
        if fb.get("removed_vn_hashtags"):
            print("     -> Đã tự loại hashtag sóng VN kém hiệu quả: " + ", ".join(f"#{t}" for t in fb["removed_vn_hashtags"]))

    print("\n3. Thống kê hiệu quả trên TikTok:")
    if int(ins.get("total_posts") or 0) == 0:
        print("   - Chưa có dữ liệu bài đã đăng nào trên kênh.")
    else:
        print(
            f"   - Tổng quan  : {ins['total_posts']} bài | {ins['total_views']} lượt xem | "
            f"TB xem {ins['avg_watch_sec']:.1f}s | xem hết {ins['avg_full_watch_pct']:.1f}%"
        )
        if ins.get("by_hour"):
            print("   - Giờ tốt    : " + ", ".join(f"{h['key']} (TB {h['avg_views']:.0f})" for h in ins["by_hour"][:3]))
        if ins.get("by_duration_bucket"):
            print("   - Thời lượng : " + ", ".join(f"{d['key']} (TB {d['avg_views']:.0f})" for d in ins["by_duration_bucket"][:3]))
        if ins.get("by_hashtag"):
            print("   - Hashtag    : " + ", ".join(f"#{t['key']} ({t['avg_views']:.0f})" for t in ins["by_hashtag"][:5]))

    wave_tags = bridge.get("vn_wave_hashtags") or []
    if wave_tags:
        print("   - Sóng VN mới: " + ", ".join(f"#{w['tag']}" for w in wave_tags[:6]))

    print("\n4. CHỈ THỊ ĐIỀU HƯỚNG SANG CÁC AGENT:")
    for label, key in (
        ("-> Agent 1 (Săn nguồn Douyin)", "agent1_scout"),
        ("-> Agent 2 (Dựng video)      ", "agent2_editor"),
        ("-> Agent 3 (Đăng bài TikTok) ", "agent3_publisher"),
        ("-> Agent 4 (Radar Hashtag VN)", "agent4_director"),
    ):
        items = dirs.get(key) or []
        if not items:
            continue
        print(f"   {label.strip()}:")
        for it in items:
            print(f"     • {it['summary']}")

    if res.get("applied_actions"):
        print("\n5. Đã tự thực thi các điều chỉnh an toàn:")
        for act in res["applied_actions"]:
            print(f"   - {act['agent']}: {act['action']} ({act['target']})")

    journal = res.get("daily_journal") or {}
    if journal:
        print(f"\n6. NHẬT KÝ VẬN HÀNH HÔM NAY ({journal.get('date', '')}):")
        print(f"   - {journal.get('headline', '')}")
        for idx, it in enumerate(journal.get("issues") or [], 1):
            print(f"   - Vấn đề {idx}: {it['problem']}")
            print(f"     -> Lý do : {it['why']}")
        if res.get("journal_path"):
            print(f"   - Đã lưu file nhật ký: {res['journal_path']}")
    print("")


def _print_journal_summary(payload: dict[str, Any]) -> None:
    print("")
    if "daily_journals" in payload:
        t = payload["totals"]
        print(f"=== TỔNG KẾT NHẬT KÝ {payload['days']} NGÀY GẦN NHẤT ===")
        print(
            f"   - Phễu thực tế: Douyin tải {t.get('agent1_downloaded', 0)}/{t.get('agent1_seen', 0)} clip "
            f"(loại {t.get('agent1_rejected', 0)}) -> Dựng đạt {t.get('agent2_edited', 0)} "
            f"(rớt QC {t.get('agent2_qc_failed', 0)}) -> Đăng đạt {t.get('agent3_succeeded', 0)}/{t.get('agent3_attempted', 0)} "
            f"(thất bại {t.get('agent3_failed', 0)})"
        )
        print(
            f"   - Tín hiệu TikTok: {t.get('agent4_flagged_today', 0)} lượt bị đánh cờ hạn chế/AI | "
            f"{t.get('agent4_mature_flops_today', 0)} lượt qua 24h vẫn ít view"
        )
        priorities = payload.get("code_update_priorities") or []
        print("\n   CÁC VẤN ĐỀ LẶP LẠI & GỢI Ý UPDATE CODE TIẾP THEO:")
        if not priorities:
            print("   - Hệ thống vận hành trơn tru, chưa có lỗi hay điểm nghẽn nổi bật cần vá.")
        for idx, p in enumerate(priorities, 1):
            print(f"   {idx}. [{p['days_hit']} ngày | {p['total_occurrences']} lần] {p['sample_problem']}")
            print(f"      -> Nguyên nhân  : {p['why']}")
            print(f"      -> Cần sửa code : {p['code_hint']}")
    else:
        print(f"=== NHẬT KÝ NGÀY {payload.get('date', '')} ===")
        print(f"   - {payload.get('headline', '')}")
        for idx, it in enumerate(payload.get("issues") or [], 1):
            print(f"   {idx}. {it['problem']}")
            print(f"      -> Lý do       : {it['why']}")
            print(f"      -> Hướng sửa   : {it['code_hint']}")
    print("")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent4-director",
        description="Agent 4: Tổng chỉ huy kéo dữ liệu TikTok Studio, chấm điểm và định hướng cho Agent 1, 2, 3.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_DIRECTOR_CONFIG_PATH,
        help="Đường dẫn tới director.yaml",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser(
        "run",
        help="Kéo số liệu TikTok Studio -> chấm điểm Agent 1/2/3 -> xuất chỉ thị điều hướng chung.",
    )
    p_run.add_argument("--no-sync", action="store_true", help="Chỉ phân tích trên DB hiện có, không mở Chrome")
    p_run.add_argument("--no-analytics", action="store_true", help="Chỉ quét bảng bài đăng, bỏ qua trang chi tiết từng video")
    p_run.add_argument("--apply", action="store_true", help="Tự động thực thi luôn các chỉ thị an toàn (như tạm dừng KOL flop)")
    p_run.add_argument("--max-posts", type=int, default=None)
    p_run.add_argument("--headless", action="store_true")
    p_run.add_argument("--json", action="store_true")

    p_tags = sub.add_parser(
        "discover-tags",
        help="Săn hashtag thời trang tiềm năng tại Việt Nam (TikTok Search + Creative Center).",
    )
    p_tags.add_argument("--query", action="append", default=None, help="Từ khóa tìm kiếm cụ thể (lặp lại để thêm nhiều từ)")
    p_tags.add_argument("--max-queries", type=int, default=None)
    p_tags.add_argument("--no-creative-center", action="store_true", help="Bỏ qua TikTok Creative Center")
    p_tags.add_argument("--headless", action="store_true")
    p_tags.add_argument("--json", action="store_true")

    p_journal = sub.add_parser(
        "journal",
        help="Xem nhật ký sự cố/nguyên nhân theo ngày hoặc tổng hợp nhiều ngày để lên kế hoạch update code.",
    )
    p_journal.add_argument("--days", type=int, default=14, help="Số ngày tổng hợp gần nhất (mặc định 14 ngày)")
    p_journal.add_argument("--date", default=None, help="Xem riêng một ngày YYYY-MM-DD")
    p_journal.add_argument("--note", default=None, help="Ghi thêm nhận xét thực chiến vào nhật ký ngày")
    p_journal.add_argument("--area", default="general", help="Khu vực ghi chú: general, agent1, agent2, agent3, agent4")
    p_journal.add_argument("--json", action="store_true")

    p_cfg = sub.add_parser("config", help="Xem hoặc sửa cấu hình director.yaml.")
    cfg_sub = p_cfg.add_subparsers(dest="cfg_action", required=True)
    p_cfg_show = cfg_sub.add_parser("show")
    p_cfg_show.add_argument("--json", action="store_true")
    p_cfg_set = cfg_sub.add_parser("set")
    p_cfg_set.add_argument("key", help="Ví dụ: strategy.auto_apply_safe_actions, feedback.viral_views_threshold")
    p_cfg_set.add_argument("value")
    p_cfg_set.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_director_config(args.config)

    if args.command == "config":
        if args.cfg_action == "show":
            payload = {
                "feedback": asdict(cfg.feedback),
                "strategy": asdict(cfg.strategy),
                "paths": {k: str(v) for k, v in asdict(cfg.paths).items()},
            }
            if args.json:
                _print_json(payload)
            else:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.cfg_action == "set":
            key, val = set_director_config_value(args.config, args.key, args.value)
            if args.json:
                _print_json({"updated": True, "key": key, "value": val})
            else:
                print(f"Đã cập nhật {key} = {val}")
            return 0

    conn = get_connection(cfg.paths.db_path)
    try:
        repo = PublisherRepository(conn)
        need_chrome = (args.command == "run" and not args.no_sync) or args.command == "discover-tags"
        client = (
            TikTokBrowserClient(
                profile_dir=cfg.paths.profile_dir,
                headless=getattr(args, "headless", False),
            )
            if need_chrome
            else None
        )
        pipeline = DirectorPipeline(cfg, repo, client)

        if args.command == "run":
            try:
                res = pipeline.run_cycle(
                    sync_tiktok=not args.no_sync,
                    apply_directives=True if args.apply else None,
                    max_posts=args.max_posts,
                    fetch_video_analytics=False if args.no_analytics else None,
                )
            except TikTokCaptchaError as exc:
                if args.json:
                    _print_json({"error": "captcha_required", "message": str(exc)})
                else:
                    print(
                        f"[DỪNG] {exc} — hãy chạy 'python -m src.agent3_publisher.cli auth' để xác minh.",
                        file=sys.stderr,
                    )
                return 2

            if args.json:
                _print_json(res)
            else:
                _print_director_report(res)
            return 0

        if args.command == "discover-tags":
            try:
                res = pipeline.discover_vn_tags(
                    seed_queries=args.query,
                    max_queries=args.max_queries,
                    use_creative_center=False if args.no_creative_center else None,
                )
            except TikTokCaptchaError as exc:
                if args.json:
                    _print_json({"error": "captcha_required", "message": str(exc)})
                else:
                    print(
                        f"[DỪNG] {exc} — hãy chạy 'python -m src.agent3_publisher.cli auth' để xác minh.",
                        file=sys.stderr,
                    )
                return 2

            if args.json:
                _print_json(res)
            else:
                print("")
                print(
                    f"[XONG] Agent 4 đã quét {len(res['queries_scanned'])} từ khóa VN -> "
                    f"giữ {res['filtered_count']} hashtag hợp lệ (mới {res['stored']['inserted']}, "
                    f"cập nhật {res['stored']['updated']})."
                )
                if res.get("creative_center_captcha_blocked"):
                    print("  [CẢNH BÁO] Creative Center đang hỏi xác minh người thật nên đã tự dừng đọc mục này.")
                top_wave = res.get("top_wave_tags") or []
                if top_wave:
                    print("  Hashtag sóng VN : " + ", ".join(f"#{w['tag']}" for w in top_wave[:8]))
                mix_preview = res.get("default_mix_preview", {}).get("hashtags") or []
                if mix_preview:
                    print("  Gợi ý phối sẵn  : " + ", ".join(f"#{t}" for t in mix_preview))
                print("")
            return 0

        if args.command == "journal":
            if args.note:
                added = add_journal_note(
                    conn,
                    args.note,
                    area=args.area,
                    journal_date=args.date,
                )
                day_entry = build_daily_journal(conn, cfg, target_date=added["journal_date"])
                j_path = write_daily_journal_markdown(day_entry, cfg.paths.journals_dir)
                out = {"saved_note": added, "daily_journal": day_entry, "journal_path": str(j_path)}
                if args.json:
                    _print_json(out)
                else:
                    print(f"\n[ĐÃ LƯU] Ghi chú ngày {added['journal_date']} -> {j_path}\n")
                return 0

            if args.date:
                day_entry = build_daily_journal(conn, cfg, target_date=args.date)
                j_path = write_daily_journal_markdown(day_entry, cfg.paths.journals_dir)
                day_entry["journal_path"] = str(j_path)
                if args.json:
                    _print_json(day_entry)
                else:
                    _print_journal_summary(day_entry)
                return 0

            summary = summarize_multi_day_journal(conn, cfg, days=args.days)
            if args.json:
                _print_json(summary)
            else:
                _print_journal_summary(summary)
            return 0
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
