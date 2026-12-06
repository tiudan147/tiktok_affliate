"""CLI entrypoint for Agent 3 (TikTok Publisher & Feedback Loop)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from src.agent3_publisher.config import (
    DEFAULT_PUBLISHER_CONFIG_PATH,
    load_publisher_config,
    set_publisher_config_value,
)
from src.agent3_publisher.pipeline import PublisherPipeline
from src.agent3_publisher.repository import PublisherRepository
from src.agent3_publisher.tiktok_browser import (
    TIKTOK_UPLOAD_URL,
    TikTokBrowserClient,
    TikTokCaptchaError,
)
from src.common.db import get_connection


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _print_posted_table(items: list[dict]) -> None:
    if not items:
        return
    headers = ["STT", "File đã đăng", "Âm thanh", "Giờ đăng", "Caption"]
    rows = []
    for idx, it in enumerate(items, 1):
        fname = Path(str(it.get("published_path") or "")).name or "-"
        sound = str(it.get("sound_title") or "Âm thanh gốc/câm")
        if len(sound) > 26:
            sound = sound[:23] + "..."
        hr = int(it.get("posted_hour", -1))
        hr_txt = f"{hr:02d}h" if hr >= 0 else "-"
        cap = str(it.get("caption") or "")
        if len(cap) > 36:
            cap = cap[:33] + "..."
        rows.append([str(idx), fname, sound, hr_txt, cap])

    widths = [max(len(headers[c]), *(len(r[c]) for r in rows)) for c in range(len(headers))]
    fmt = "  " + " | ".join(f"{{:<{w}}}" for w in widths)
    sep = "  " + "-+-".join("-" * w for w in widths)
    print(fmt.format(*headers))
    print(sep)
    for r in rows:
        print(fmt.format(*r))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent3-publisher",
        description="Agent 3: Săn hashtag Việt Nam & đăng video lên TikTok.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_PUBLISHER_CONFIG_PATH,
        help="Đường dẫn tới publisher.yaml",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_auth = sub.add_parser("auth", help="Mở Chrome đăng nhập tài khoản TikTok một lần.")
    p_auth.add_argument("--url", default=TIKTOK_UPLOAD_URL)
    p_auth.add_argument("--json", action="store_true")

    p_probe = sub.add_parser(
        "probe-ui",
        help="Kiểm tra nhanh giao diện TikTok Studio Web (đã đăng nhập, nút Sound, Post, Schedule).",
    )
    p_probe.add_argument("--url", default=TIKTOK_UPLOAD_URL)
    p_probe.add_argument("--sample-file", type=Path, default=None, help="Nạp thử 1 file MP4 để soi các nút sau upload (không bấm Đăng)")
    p_probe.add_argument("--headless", action="store_true")
    p_probe.add_argument("--json", action="store_true")

    p_pend = sub.add_parser("pending", help="Xem danh sách video sạch ở 2_edited đang chờ đăng.")
    p_pend.add_argument("--limit", type=int, default=20)
    p_pend.add_argument("--json", action="store_true")

    p_set = sub.add_parser("set-post", help="Gán caption, hashtag, nhạc & ưu tiên đăng cho 1 video.")
    p_set.add_argument("target", help="ID bản ghi edit, aweme_id hoặc tên file ở data\\2_edited\\")
    p_set.add_argument("--caption", default=None)
    p_set.add_argument("--hashtags", default=None, help="Cách nhau bởi dấu phẩy hoặc khoảng trắng")
    p_set.add_argument("--caption-style", default=None)
    p_set.add_argument("--sound-query", default=None)
    p_set.add_argument("--cover-sec", type=float, default=None)
    p_set.add_argument(
        "--schedule-at",
        type=int,
        default=None,
        help="Mốc giờ dự kiến lưu DB (trình duyệt hiện bấm Đăng ngay khi chạy run; OpenClaw tự canh tới giờ mới gọi run)",
    )
    p_set.add_argument("--priority", type=int, default=None)
    p_set.add_argument("--source", default="openclaw")
    p_set.add_argument("--json", action="store_true")

    p_run = sub.add_parser("run", help="Đăng bài đến lượt từ 2_edited lên TikTok và dọn 1_raw + 2_edited.")
    p_run.add_argument("--target", default=None, help="Chỉ định đăng đúng 1 file/ID cụ thể")
    p_run.add_argument("--limit", type=int, default=None)
    p_run.add_argument("--ignore-cadence", action="store_true", help="Bỏ qua khoảng giãn cách khi test thủ công")
    p_run.add_argument("--dry-run", action="store_true")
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

    p_cfg = sub.add_parser("config", help="Xem hoặc sửa cấu hình publisher.yaml.")
    cfg_sub = p_cfg.add_subparsers(dest="cfg_action", required=True)
    p_cfg_show = cfg_sub.add_parser("show")
    p_cfg_show.add_argument("--json", action="store_true")
    p_cfg_set = cfg_sub.add_parser("set")
    p_cfg_set.add_argument("key", help="Ví dụ: publish.max_posts_per_run, publish.min_hours_between_posts")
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
    cfg = load_publisher_config(args.config)

    if args.command == "config":
        if args.cfg_action == "show":
            payload = {
                "publish": asdict(cfg.publish),
                "workflow": {
                    "db_path": str(cfg.workflow.db_path),
                    "edited_dir": str(cfg.workflow.edited_dir),
                    "published_dir": str(cfg.workflow.published_dir),
                    "profile_dir": str(cfg.workflow.profile_dir),
                    "delete_raw_after_publish": cfg.workflow.delete_raw_after_publish,
                    "archive_to_published_dir": cfg.workflow.archive_to_published_dir,
                },
                "hashtag_radar": asdict(cfg.hashtag_radar),
            }
            if args.json:
                _print_json(payload)
            else:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.cfg_action == "set":
            key, val = set_publisher_config_value(args.config, args.key, args.value)
            if args.json:
                _print_json({"updated": True, "key": key, "value": val})
            else:
                print(f"Đã cập nhật {key} = {val}")
            return 0

    client = TikTokBrowserClient(
        profile_dir=cfg.workflow.profile_dir,
        headless=getattr(args, "headless", False),
    )

    if args.command == "auth":
        client.open_auth_session(start_url=args.url)
        payload = {"authenticated": True, "profile_dir": str(cfg.workflow.profile_dir)}
        if args.json:
            _print_json(payload)
        else:
            print(f"Đã lưu phiên đăng nhập TikTok tại {cfg.workflow.profile_dir}.")
        return 0

    if args.command == "probe-ui":
        try:
            res = client.probe_upload_ui(
                upload_url=args.url,
                sample_file=args.sample_file,
            )
        except TikTokCaptchaError as exc:
            if args.json:
                _print_json({"error": "captcha_required", "message": str(exc)})
            else:
                print(f"[DỪNG] {exc}", file=sys.stderr)
            return 2

        if args.json:
            _print_json(res.to_dict())
        else:
            print("")
            print(f"Trang hiện tại   : {res.url}")
            print(f"Đăng nhập        : {'ĐÃ ĐĂNG NHẬP' if res.logged_in else 'CHƯA ĐĂNG NHẬP'}")
            print(f"Ô chọn file      : {'Có' if res.has_file_input else 'Chưa thấy'}")
            print(f"Ô nhập caption   : {'Có' if res.has_caption_box else 'Chưa thấy'}")
            print(f"Nút chọn nhạc    : {'Có' if res.has_sound_button else 'Chưa thấy'}")
            print(f"Nút hẹn giờ      : {'Có' if res.has_schedule_toggle else 'Chưa thấy'}")
            print(f"Nút Đăng bài     : {'Có' if res.has_post_button else 'Chưa thấy'}")
            print(f"Ghi chú          : {res.notes}")
            print("")
        return 0 if res.logged_in else 1

    conn = get_connection(cfg.workflow.db_path)
    try:
        repo = PublisherRepository(conn)
        pipeline = PublisherPipeline(cfg, repo, client, config_path=args.config)

        if args.command == "pending":
            rows = repo.list_pending_edited_videos(limit=args.limit)
            if args.json:
                _print_json({"pending_count": len(rows), "videos": rows})
            else:
                print("")
                print(f"Hiện có {len(rows)} video sạch ở data\\2_edited\\ đang chờ đăng:")
                for idx, r in enumerate(rows, 1):
                    fname = Path(str(r["edited_path"])).name
                    dur = f"{float(r['duration_sec']):.1f}s"
                    cap_flag = (
                        f"đã gán caption: \"{str(r['planned_caption'])[:34]}...\""
                        if r.get("planned_caption")
                        else "chưa gán caption riêng (sẽ dùng mặc định)"
                    )
                    tag_flag = f"#{r['planned_hashtags'].replace(',', ' #')}" if r.get("planned_hashtags") else "theo bộ phối tự động"
                    print(
                        f"  {idx}. {fname} | {dur} | kênh: {r.get('author_name') or '-'} | "
                        f"kiểu edit: {r.get('preset_id') or '-'} | điểm nguồn: {float(r.get('scout_score') or 0):.0f}"
                    )
                    print(f"     -> Mô tả: {cap_flag} | Tag: {tag_flag}")
                print("")
            return 0

        if args.command == "set-post":
            res = pipeline.set_post(
                args.target,
                caption=args.caption,
                hashtags=args.hashtags,
                caption_style=args.caption_style,
                sound_query=args.sound_query,
                cover_sec=args.cover_sec,
                schedule_at=args.schedule_at,
                priority=args.priority,
                source=args.source,
            )
            if args.json:
                _print_json(res)
            else:
                print(f"Đã lưu chuẩn bị bài đăng cho video #{res['edited_video_id']}.")
            return 0

        if args.command == "run":
            try:
                res = pipeline.run_publish(
                    target=args.target,
                    limit=args.limit,
                    ignore_cadence=args.ignore_cadence,
                    dry_run=args.dry_run,
                )
            except TikTokCaptchaError as exc:
                if args.json:
                    _print_json({"error": "captcha_required", "message": str(exc)})
                else:
                    print(f"[DỪNG] {exc} — hãy chạy lệnh auth để xác minh.", file=sys.stderr)
                return 2

            summary = repo.get_health_summary()
            pub_total = (
                sum(1 for p in cfg.workflow.published_dir.glob("*.mp4") if p.is_file())
                if cfg.workflow.published_dir.exists()
                else 0
            )
            if args.json:
                res["health_snapshot"] = {**summary, "published_mp4_count": pub_total}
                res["active_config"] = {
                    "publish": asdict(cfg.publish),
                    "hashtag_radar": asdict(cfg.hashtag_radar),
                }
                _print_json(res)
                return 0 if res["failed_count"] == 0 else 1

            print("")
            if args.dry_run:
                plan = res["dry_run_plan"]
                print(f"[NHÁP - CHƯA ĐĂNG THẬT] Dự kiến đăng {len(plan)} video lên TikTok:")
                for idx, item in enumerate(plan, 1):
                    fname = Path(str(item.get("edited_path") or "")).name
                    tags_txt = " ".join(f"#{t}" for t in (item.get("hashtags") or []))
                    print(f"  {idx}. File      : {fname} ({float(item.get('duration_sec') or 0):.1f}s | {item.get('publish_mode')})")
                    print(f"     Caption   : {item.get('caption')}")
                    print(f"     Hashtag   : {tags_txt}")
                    print(f"     Âm thanh  : {item.get('sound_mode')} {('(' + item['sound_query'] + ')') if item.get('sound_query') else '(tự chọn trên TikTok Studio)'}")
            elif res.get("skipped_reason") == "daily_post_cap_reached":
                print(
                    f"[CHỜ] Hôm nay đã đăng {res['cadence']['posts_today']}/{cfg.publish.daily_post_cap} bài (đạt mức tối đa trong ngày)."
                )
            elif res.get("skipped_reason") == "cadence_cooldown":
                print(
                    f"[CHỜ] Bài trước mới đăng gần đây (chờ thêm {res['wait_hours_remaining']:.1f} giờ nữa hoặc thêm --ignore-cadence)."
                )
            elif res["posted"]:
                print(f"[XONG] Đã đăng thành công {res['posted_count']} video lên TikTok:")
                print("")
                _print_posted_table(res["posted"])
                for it in res["posted"]:
                    fname = Path(str(it.get("published_path") or "")).name or "-"
                    tags_txt = " ".join(f"#{t}" for t in str(it.get("hashtags") or "").split() if t)
                    print(f"\n  Chi tiết ({fname}):")
                    print(f"    - Caption  : {it.get('caption')}")
                    print(f"    - Hashtag  : {tags_txt or '-'}")
                    print(f"    - Âm thanh : {it.get('sound_title') or 'Âm thanh gốc/câm'}")
                    print(f"    - Dọn file : {'Đã xóa bên 1_raw' if it.get('deleted_raw') else 'Không thấy file bên 1_raw'} | {'Đã rút khỏi 2_edited' if it.get('deleted_edited') else 'Vẫn ở 2_edited'}")
                    if it.get("tiktok_url"):
                        print(f"    - Link     : {it.get('tiktok_url')}")
            elif res["failed"]:
                print(f"[LỖI] Đăng thất bại {res['failed_count']} video: {res['failed'][0]['error']}")
            else:
                print("[XONG] Hiện chưa có video mới nào ở data\\2_edited\\ cần đăng.")

            print(
                f"\n  Kho TikTok    : {pub_total} video đã lưu ở 3_published | "
                f"còn {summary['pending_count']} video chờ ở 2_edited"
            )
            print("")
            return 0 if res["failed_count"] == 0 else 1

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
                    print(f"[DỪNG] {exc} — hãy chạy lệnh auth để xác minh.", file=sys.stderr)
                return 2

            if args.json:
                _print_json(res)
            else:
                print("")
                print(
                    f"[XONG] Quét {len(res['queries_scanned'])} từ khóa VN -> "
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
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
