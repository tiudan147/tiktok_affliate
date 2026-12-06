"""CLI entrypoint for Agent 1 (Douyin Fashion Scout)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
import sys
from pathlib import Path
import time

from src.agent1_scout.browser_extractor import (
    DEFAULT_PROFILE_DIR,
    CaptchaRequiredError,
    DouyinBrowserExtractor,
)
from src.agent1_scout.kol_manager import KolManager
from src.agent1_scout.models import KolStatus
from src.agent1_scout.pipeline import ScoutPipeline
from src.agent1_scout.repository import ScoutRepository
from src.common.config import (
    DEFAULT_CONFIG_PATH,
    list_keywords,
    load_scout_config,
    set_config_value,
    update_keyword,
)
from src.common.db import get_connection

_KOL_STATUS_LABELS = {
    "TRUSTED": "Uy tín",
    "TRIAL": "Thử nghiệm",
    "DOWNGRADED": "Giảm ưu tiên",
    "PAUSED": "Tạm dừng",
    "INACTIVE": "Đã loại",
}

_CRED_LABELS = {
    "HIGH": "Cao",
    "MEDIUM": "Vừa",
    "LOW": "Thấp",
}

_RUN_MODE_LABELS = {
    "kol_scan": "Quét kênh KOL",
    "search_discover": "Săn KOL mới",
    "single_download": "Tải video lẻ",
}

_REJECT_LABELS = {
    "low_likes": "ít tim",
    "low_collects": "ít lượt lưu",
    "too_short": "quá ngắn",
    "too_long": "quá dài",
    "not_vertical": "khung ngang",
    "low_resolution": "độ phân giải thấp",
    "slideshow_not_video": "album ảnh",
    "sponsored_ad": "quảng cáo",
    "low_score": "điểm thấp",
    "duplicate_sha256": "trùng file",
    "no_fashion_keyword": "không đúng ngách",
    "off_niche_video": "lạc chủ đề",
    "reject_keyword": "từ khóa loại",
    "chinese_text_overlay": "dính chữ Trung",
}


def _fmt_count(n: int) -> str:
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def _fmt_reject_summary(reject_summary: dict[str, int]) -> str:
    if not reject_summary:
        return ""
    parts = [
        f"{_REJECT_LABELS.get(k, k)}: {v}"
        for k, v in sorted(reject_summary.items(), key=lambda x: -x[1])
    ]
    return ", ".join(parts)


def _fmt_res(width: int, height: int) -> str:
    if not width or not height:
        return "-"
    short_side = min(width, height)
    return f"{short_side}p"


def _short_kol_id(sec_uid: str) -> str:
    return f"...{sec_uid[-6:]}" if sec_uid else "-"


def _print_video_table(rows: list[dict], *, show_date: bool = False, show_size: bool = False) -> None:
    if show_date:
        print("  STT  Tên file            Mã kênh     Ngày tải      Thời lượng   Nét     Tim     Lưu     Share   Điểm")
        print("  ---  ------------------  ---------   -----------   ----------   -----   -----   -----   -----   ----")
    elif show_size:
        print("  STT  Tên file            Mã kênh     Thời lượng   Nét     Dung lượng   Tim     Lưu     Share   Điểm")
        print("  ---  ------------------  ---------   ----------   -----   ----------   -----   -----   -----   ----")
    else:
        print("  STT  Tên file            Mã kênh     Thời lượng   Nét     Tim     Lưu     Share   Điểm")
        print("  ---  ------------------  ---------   ----------   -----   -----   -----   -----   ----")

    for idx, r in enumerate(rows, 1):
        fname = r["filename"]
        kol_id = r.get("kol_id", "-")
        dur_str = f"{r['duration_s']:.0f}s"
        res_str = _fmt_res(r.get("width", 0), r.get("height", 0))
        likes_str = _fmt_count(r["likes"])
        saves_str = _fmt_count(r["saves"])
        shares_str = _fmt_count(r.get("shares", 0))
        score_str = f"{r['score']:.0f}"
        if show_date:
            print(
                f"  {idx:>2}   {fname:<18}  {kol_id:<9}   {r['date']:<11}   "
                f"{dur_str:<10}   {res_str:<5}   {likes_str:<5}   {saves_str:<5}   {shares_str:<5}   {score_str}"
            )
        elif show_size:
            size_mb = f"{r.get('size_bytes', 0) / (1024 * 1024):.1f} MB"
            print(
                f"  {idx:>2}   {fname:<18}  {kol_id:<9}   {dur_str:<10}   {res_str:<5}   {size_mb:<10}   "
                f"{likes_str:<5}   {saves_str:<5}   {shares_str:<5}   {score_str}"
            )
        else:
            print(
                f"  {idx:>2}   {fname:<18}  {kol_id:<9}   {dur_str:<10}   {res_str:<5}   "
                f"{likes_str:<5}   {saves_str:<5}   {shares_str:<5}   {score_str}"
            )


def _fmt_age_vi(ts: int, now_ts: int) -> str:
    if not ts or ts <= 0:
        return "chưa"
    diff = max(0, now_ts - ts)
    if diff < 3600:
        return "vừa xong"
    if diff < 86400:
        return f"{diff // 3600} giờ"
    return f"{diff // 86400} ngày"


def _print_keyword_and_kol_tables(
    kw_stats: list[dict],
    kol_stats: list[dict],
    suggestions: list[dict] | None = None,
) -> None:
    now_ts = int(time.time())
    active_kws = [row for row in kw_stats if row.get("active_in_config", True)]
    kw_index = {row["keyword"]: f"Từ khóa #{i}" for i, row in enumerate(active_kws, 1)}

    if active_kws:
        print("")
        print("Hiệu quả Từ khóa săn KOL:")
        print("  Từ khóa      Lần tìm   Video xem   Số kênh   Uy tín   Đã loại   Video đạt   Video bỏ   Gần nhất")
        print("  -----------  -------   ---------   -------   ------   -------   ---------   --------   --------")
        for idx, row in enumerate(active_kws, 1):
            lbl = f"Từ khóa #{idx}"
            last_str = _fmt_age_vi(int(row.get("last_searched_at") or 0), now_ts)
            print(
                f"  {lbl:<11}  {row['search_count']:<7}   {row.get('total_videos_seen', 0):<9}   "
                f"{row['total_kols']:<7}   {row['trusted_kols']:<6}   {row['inactive_kols']:<7}   "
                f"{row['total_accepted']:<9}   {row['total_rejected']:<8}   {last_str}"
            )

    if kol_stats:
        print("")
        print("Hiệu quả Kênh KOL:")
        print("  Mã kênh     Trạng thái     Uy tín đầu   Video đạt   Video bỏ   Điểm   Bài mới    Nguồn")
        print("  ---------   ------------   ----------   ---------   --------   ----   --------   -----------")
        for k in kol_stats:
            st_lbl = _KOL_STATUS_LABELS.get(k["status"], k["status"])
            cred_lbl = _CRED_LABELS.get(str(k.get("credibility_tier") or ""), "-")
            src = k["source"] or "-"
            if src.startswith("search:"):
                src = kw_index.get(src[7:], "Tìm kiếm cũ")
            elif src == "manual":
                src = "Thêm tay"
            elif src == "video_seed":
                src = "Từ video lẻ"
            post_age = _fmt_age_vi(int(k.get("last_video_time") or 0), now_ts)
            print(
                f"  {_short_kol_id(k['sec_uid']):<9}   {st_lbl:<12}   {cred_lbl:<10}   "
                f"{k['accepted_count']:<9}   {k['rejected_count']:<8}   "
                f"{k['trust_score']:<4.0f}   {post_age:<8}   {src}"
            )

    if suggestions:
        print("")
        print("Gợi ý từ khóa mới (từ #hashtag video điểm cao):")
        for idx, item in enumerate(suggestions[:5], 1):
            print(
                f"  {idx}. #{item['hashtag']:<14}  "
                f"({item['video_count']} video | {item['distinct_kols']} kênh | "
                f"{_fmt_count(item['max_likes'])} tim cao nhất | điểm TB {item['avg_score']:.0f})"
            )


def _add_common_browser_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Chay Chrome an khong hien cua so (mac dinh: hien Chrome)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=25.0,
        help="Thoi gian cho toi da (giay) khi mo trang Douyin",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Duong dan file cau hinh YAML",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Xuat ket qua dang JSON ra stdout",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent1-scout",
        description="Agent 1: Tim kiem KOL & video Douyin theo ngach, loc video va tai khong watermark.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 0. run
    run_p = sub.add_parser("run", help="Chay tu dong tron goi: chan KOL -> don cu -> san moi -> quet & tai video.")
    run_p.add_argument("--limit-kols", type=int, default=5, help="So KOL quet toi da moi luot")
    run_p.add_argument("--max-downloads", type=int, default=None, help="So video tai toi da moi luot")
    run_p.add_argument("--respect-cooldown", action="store_true", help="Bo qua cac kenh moi quet trong thoi gian nghi")
    run_p.add_argument("--force-discover", action="store_true", help="Ep san them KOL moi ngay trong luot nay")
    run_p.add_argument("--dry-run", action="store_true", help="Chi loc thu, chua tai file MP4")
    _add_common_browser_flags(run_p)

    # 1. auth
    auth_p = sub.add_parser("auth", help="Mo Chrome dang nhap Douyin 1 lan de giu phien.")
    auth_p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)

    # 2. ban
    ban_p = sub.add_parser(
        "ban",
        help="Chan vinh vien 1 KOL bang ID video, file .mp4, ten kenh hoac sec_uid.",
    )
    ban_p.add_argument("target", help="ID video, file .mp4, ten kenh KOL hoac sec_uid")
    ban_p.add_argument("--reason", default="manual_ban", help="Ly do chan KOL")
    ban_p.add_argument(
        "--keep-files",
        action="store_true",
        help="Giu lai file da tai trong data/1_raw (mac dinh xoa sach)",
    )
    ban_p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    ban_p.add_argument("--json", action="store_true")

    # 3. clean-off-niche
    clean_p = sub.add_parser(
        "clean-off-niche",
        help="Ra soat va xoa video/KOL cu trong kho khong con dat theo bo loc/dinh huong moi.",
    )
    clean_p.add_argument("--dry-run", action="store_true", help="Chi kiem tra thu, chua xoa file")
    clean_p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    clean_p.add_argument("--json", action="store_true")

    # 4. download
    dl = sub.add_parser("download", help="Tai 1 video Douyin tu URL hoac doan share text.")
    dl.add_argument("url", help="Link Douyin (v.douyin.com/... hoac douyin.com/video/...)")
    dl.add_argument("--out", type=Path, default=None, help="Thu muc luu video (mac dinh theo config)")
    dl.add_argument("--force", action="store_true", help="Tai lai ngay ca khi da co")
    dl.add_argument("--no-track-kol", action="store_true", help="Khong tu dong luu tac gia vao danh sach KOL")
    _add_common_browser_flags(dl)

    # 5. kol
    kol_p = sub.add_parser("kol", help="Quan ly danh sach KOL dang theo doi.")
    kol_sub = kol_p.add_subparsers(dest="kol_action", required=True)

    kol_add = kol_sub.add_parser("add", help="Them 1 KOL tu link profile, link video hoac sec_uid.")
    kol_add.add_argument("target", help="Link profile Douyin, link video hoac sec_uid")
    kol_add.add_argument("--trusted", action="store_true", help="Dat thang trang thai uy tin")
    _add_common_browser_flags(kol_add)

    kol_list = kol_sub.add_parser("list", help="Xem danh sach KOL dang theo doi.")
    kol_list.add_argument(
        "--status",
        choices=[s.value for s in KolStatus],
        default=None,
        help="Loc theo trang thai KOL",
    )
    kol_list.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kol_list.add_argument("--json", action="store_true")

    kol_rm = kol_sub.add_parser("remove", help="Loai bo KOL (mac dinh ngung theo doi).")
    kol_rm.add_argument("sec_uid", help="sec_uid cua KOL")
    kol_rm.add_argument("--hard", action="store_true", help="Xoa vinh vien khoi SQLite")
    kol_rm.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kol_rm.add_argument("--json", action="store_true")

    kol_prune = kol_sub.add_parser("prune", help="Tu dong ha hang / loai cac KOL lau khong hoat dong.")
    kol_prune.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kol_prune.add_argument("--json", action="store_true")

    kol_pause = kol_sub.add_parser(
        "pause",
        help="Tam dung 1 KOL (theo ten, sec_uid, aweme_id hoac file .mp4) ma khong ban hay xoa file.",
    )
    kol_pause.add_argument("target", help="Ten kenh, sec_uid, aweme_id hoac ten file .mp4")
    kol_pause.add_argument("--days", type=int, default=7, help="So ngay tam dung (0 = den khi bat lai)")
    kol_pause.add_argument("--reason", default="manual_pause", help="Ly do tam dung")
    kol_pause.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kol_pause.add_argument("--json", action="store_true")

    kol_resume = kol_sub.add_parser("resume", help="Bat lai 1 KOL dang tam dung.")
    kol_resume.add_argument("target", help="Ten kenh, sec_uid, aweme_id hoac ten file .mp4")
    kol_resume.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kol_resume.add_argument("--json", action="store_true")

    # 6. scan
    scan_p = sub.add_parser("scan", help="Quet KOL den han, loc video dung ngach va tai Top ngon nhat.")
    scan_p.add_argument("--limit-kols", type=int, default=5, help="So KOL quet toi da moi luot")
    scan_p.add_argument("--max-downloads", type=int, default=None, help="So video tai toi da moi luot")
    scan_p.add_argument("--ignore-cooldown", action="store_true", help="Quet ngay ca khi chua het thoi gian nghi")
    scan_p.add_argument("--dry-run", action="store_true", help="Chi loc thu, chua tai file MP4")
    _add_common_browser_flags(scan_p)

    # 7. discover
    disc_p = sub.add_parser("discover", help="San KOL tiem nang moi tu tu khoa ngach.")
    disc_p.add_argument("--keyword", action="append", default=None, help="Tu khoa tim kiem")
    disc_p.add_argument("--max-per-keyword", type=int, default=20)
    _add_common_browser_flags(disc_p)

    # 8. keyword
    kw_p = sub.add_parser("keyword", help="Quan ly va thong ke hieu qua tu khoa san KOL.")
    kw_sub = kw_p.add_subparsers(dest="kw_action", required=True)

    kw_list = kw_sub.add_parser("list", help="Xem danh sach tu khoa dang cau hinh.")
    kw_list.add_argument("--group", choices=["discovery", "niche", "boost", "reject"], default=None)
    kw_list.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kw_list.add_argument("--json", action="store_true")

    kw_add = kw_sub.add_parser("add", help="Them tu khoa moi vao cau hinh.")
    kw_add.add_argument("group", choices=["discovery", "niche", "boost", "reject"])
    kw_add.add_argument("word", help="Tu khoa can them")
    kw_add.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kw_add.add_argument("--json", action="store_true")

    kw_rm = kw_sub.add_parser("remove", help="Xoa tu khoa khoi cau hinh.")
    kw_rm.add_argument("group", choices=["discovery", "niche", "boost", "reject"])
    kw_rm.add_argument("word", help="Tu khoa can xoa")
    kw_rm.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kw_rm.add_argument("--json", action="store_true")

    kw_stats = kw_sub.add_parser("stats", help="Thong ke hieu qua KOL theo tung tu khoa.")
    kw_stats.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    kw_stats.add_argument("--json", action="store_true")

    # 9. config
    cfg_p = sub.add_parser("config", help="Xem hoac chinh sua nhanh thong so loc/cham diem.")
    cfg_sub = cfg_p.add_subparsers(dest="cfg_action", required=True)

    cfg_show = cfg_sub.add_parser("show", help="Hien thi cau hinh hien tai.")
    cfg_show.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    cfg_show.add_argument("--json", action="store_true")

    cfg_set = cfg_sub.add_parser("set", help="Cap nhat 1 thong so (vd: scoring.max_downloads_per_run 3).")
    cfg_set.add_argument("key", help="Ten khoa dang section.key")
    cfg_set.add_argument("value", help="Gia tri moi")
    cfg_set.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    cfg_set.add_argument("--json", action="store_true")

    return parser


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_scout_config(args.config)

    if args.command == "auth":
        extractor = DouyinBrowserExtractor(headless=False)
        extractor.open_auth_session()
        print("Đã lưu phiên đăng nhập vào data/browser_profile.")
        return 0

    if args.command == "keyword" and args.kw_action in ("list", "add", "remove"):
        if args.kw_action == "list":
            data = list_keywords(args.config)
            if args.group:
                data = {args.group: data[args.group]}
            if args.json:
                _print_json(data)
            else:
                group_names = {
                    "discovery": "Tìm KOL mới",
                    "niche": "Nhận diện ngách trên tường KOL",
                    "boost": "Ưu tiên cộng điểm",
                    "reject": "Từ khóa loại bỏ",
                }
                for grp, words in data.items():
                    print(f"- {group_names.get(grp, grp)} ({len(words)}): {', '.join(words) or '(trống)'}")
            return 0

        changed, updated = update_keyword(
            args.config, args.group, args.word, action=args.kw_action
        )
        if args.json:
            _print_json(
                {
                    "group": args.group,
                    "word": args.word,
                    "action": args.kw_action,
                    "changed": changed,
                    "keywords": updated,
                }
            )
        else:
            msg = "Đã cập nhật" if changed else "Không có thay đổi"
            print(f"{msg}: {', '.join(updated)}")
        return 0

    if args.command == "config":
        if args.cfg_action == "show":
            data = asdict(cfg)
            data["db_path"] = str(cfg.db_path)
            data["raw_dir"] = str(cfg.raw_dir)
            data["reject_kol_dir"] = str(cfg.reject_kol_dir)
            _print_json(data)
            return 0

        if args.cfg_action == "set":
            key, val = set_config_value(args.config, args.key, args.value)
            if args.json:
                _print_json({"key": key, "value": val})
            else:
                print(f"Đã cập nhật: {key} = {val!r}")
            return 0

    conn = get_connection(cfg.db_path)
    repo = ScoutRepository(conn)

    try:
        if args.command == "kol" and args.kol_action == "list":
            statuses = [args.status] if args.status else None
            kols = repo.list_kols(statuses)
            if args.json:
                _print_json([k.to_dict() for k in kols])
            elif not kols:
                print("Chưa có kênh KOL nào trong danh sách.")
            else:
                for idx, k in enumerate(kols, 1):
                    label = _KOL_STATUS_LABELS.get(k.status, k.status)
                    print(
                        f"  {idx}. [{label:<11}] Điểm {k.trust_score:4.0f} | "
                        f"Đạt {k.accepted_count}, Loại {k.rejected_count} | "
                        f"Mã kênh: ...{k.sec_uid[-10:]}"
                    )
            return 0

        if args.command == "kol" and args.kol_action == "remove":
            ok = (
                repo.delete_kol(args.sec_uid)
                if args.hard
                else repo.set_kol_status(args.sec_uid, KolStatus.INACTIVE, note="manual_remove")
            )
            if args.json:
                _print_json({"sec_uid": args.sec_uid, "removed": ok, "hard": args.hard})
            else:
                print("Đã loại bỏ KOL." if ok else "Không tìm thấy KOL.")
            return 0 if ok else 1

        if args.command == "kol" and args.kol_action == "prune":
            res = KolManager(repo, cfg.kol_lifecycle).prune_stale_kols()
            if args.json:
                _print_json(res)
            else:
                print(f"Đã dọn kênh KOL cũ: giảm ưu tiên {res['downgraded']}, loại {res['pruned']}.")
            return 0

        if args.command == "keyword" and args.kw_action == "stats":
            stats = repo.get_keyword_stats(cfg.discovery_keywords)
            if args.json:
                _print_json(stats)
            elif not stats:
                print("Chưa có thống kê từ khóa.")
            else:
                for idx, row in enumerate(stats, 1):
                    print(
                        f"  {idx}. \"{row['keyword']}\": tìm {row['search_count']} lần | "
                        f"{row['total_kols']} kênh ({row['trusted_kols']} uy tín, {row['inactive_kols']} loại) | "
                        f"{row['total_accepted']} video đạt, {row['total_rejected']} bỏ"
                    )
            return 0

        extractor = DouyinBrowserExtractor(
            headless=getattr(args, "headless", False),
            timeout_seconds=getattr(args, "timeout", 25.0),
        )
        pipeline = ScoutPipeline(cfg, repo, extractor, config_path=args.config)

        if args.command == "kol" and args.kol_action == "pause":
            res = pipeline.pause_kol(args.target, days=args.days, reason=args.reason)
            if args.json:
                _print_json(res)
            else:
                dur_txt = f"{args.days} ngày" if args.days > 0 else "đến khi bật lại"
                print(f"Đã tạm dừng kênh {res['nickname'] or res['sec_uid']} ({dur_txt}).")
            return 0

        if args.command == "kol" and args.kol_action == "resume":
            res = pipeline.resume_kol(args.target)
            if args.json:
                _print_json(res)
            else:
                print(
                    f"Đã bật lại kênh {res['nickname'] or res['sec_uid']}."
                    if res["resumed"]
                    else f"Kênh {res['nickname'] or res['sec_uid']} hiện không ở trạng thái tạm dừng."
                )
            return 0

        if args.command == "ban":
            res = pipeline.ban_kol(
                args.target,
                reason=args.reason,
                clean_raw=not args.keep_files,
            )
            if args.json:
                _print_json(res)
            else:
                print(
                    f"Đã chặn vĩnh viễn kênh: {res['nickname'] or res['sec_uid']} "
                    f"(đã xóa {len(res['removed_files'])} video của kênh này khỏi data\\1_raw\\)"
                )
            return 0

        if args.command == "clean-off-niche":
            res = pipeline.clean_off_niche(dry_run=args.dry_run)
            if args.json:
                _print_json(res)
            else:
                prefix = "[NHÁP]" if args.dry_run else "[XONG]"
                print(
                    f"{prefix} Đã rà {res['videos_audited']} video trong kho -> "
                    f"gỡ {res['videos_removed_count']} video lệch hướng, "
                    f"loại {res['kols_removed_count']} kênh không đạt "
                    f"(còn {res['remaining_raw_count']} video)."
                )
            return 0

        if args.command == "run":
            res = pipeline.run_auto(
                limit_kols=args.limit_kols,
                max_downloads=args.max_downloads,
                ignore_cooldown=not args.respect_cooldown,
                dry_run=args.dry_run,
                force_discover=args.force_discover,
            )
            summary = repo.get_health_summary(limit_runs=1)
            kw_stats = repo.get_keyword_stats(cfg.discovery_keywords)
            kol_stats = summary.get("kol_stats") or []
            raw_total = (
                sum(1 for p in cfg.raw_dir.glob("*.mp4") if p.is_file())
                if cfg.raw_dir.exists()
                else 0
            )
            reject_pending = (
                sum(
                    1
                    for p in cfg.reject_kol_dir.iterdir()
                    if p.is_file() and p.name != ".gitkeep"
                )
                if cfg.reject_kol_dir.exists()
                else 0
            )

            if args.json:
                res["keyword_stats"] = kw_stats
                res["kol_stats"] = kol_stats
                res["health_snapshot"] = {
                    "kols_by_status": summary["kols_by_status"],
                    "videos_by_status": summary["videos_by_status"],
                    "raw_mp4_count": raw_total,
                    "reject_folder_pending": reject_pending,
                }
                res["active_config"] = {
                    "niche": cfg.niche,
                    "direction": cfg.direction,
                    "discovery_keywords": cfg.discovery_keywords,
                    "require_fashion_keyword": cfg.video_filter.require_fashion_keyword,
                    "reject_chinese_text": cfg.video_filter.reject_chinese_text,
                    "niche_keywords": cfg.video_filter.niche_keywords,
                    "boost_keywords": cfg.video_filter.boost_keywords,
                    "reject_keywords": cfg.video_filter.reject_keywords,
                    "min_digg_count": cfg.video_filter.min_digg_count,
                    "min_collect_count": cfg.video_filter.min_collect_count,
                    "min_video_score": cfg.scoring.min_video_score,
                    "metadata_pool_target": cfg.scoring.metadata_pool_target,
                    "min_distinct_kols_in_pool": cfg.scoring.min_distinct_kols_in_pool,
                    "min_downloads_per_run": cfg.scoring.min_downloads_per_run,
                    "max_downloads_per_run": cfg.scoring.max_downloads_per_run,
                    "max_diversity_per_kol": cfg.scoring.max_diversity_per_kol,
                    "max_active_kols": cfg.kol_lifecycle.max_active_kols,
                    "min_discovery_keywords": cfg.kol_lifecycle.min_discovery_keywords,
                    "require_empty_edited_before_scout": cfg.require_empty_edited_before_scout,
                    "scoring": asdict(cfg.scoring),
                    "kol_lifecycle": asdict(cfg.kol_lifecycle),
                }
                res["weekly_audit"] = repo.get_weekly_audit()
                _print_json(res)
                return 0

            rej = res["reject_folder"]
            prune = res["prune"]
            scan = res["scan"]
            disc = res["discover"]
            print("")
            if res.get("skipped_reason") == "edited_queue_not_empty":
                print(
                    f"[CHỜ] Kho 2_edited vẫn còn {res.get('edited_remaining_count', 0)} video chưa đăng — "
                    "phải đăng hết video đã chỉnh sửa trước khi cào thêm bên Douyin."
                )
            elif scan["kols_checked"] == 0 and res["active_kols_count"] > 0 and scan.get("next_due_in_sec", 0) > 0:
                mins = max(1, scan["next_due_in_sec"] // 60)
                hrs, rem_m = divmod(mins, 60)
                wait_txt = f"{hrs} giờ {rem_m} phút" if hrs else f"{rem_m} phút"
                print(f"[CHỜ] Các kênh đều mới quét gần đây (tự quét lại sau {wait_txt} nữa).")
            elif scan["downloaded"]:
                pool_cnt = int(scan.get("metadata_pool_count") or 0)
                pool_note = f" từ {pool_cnt} video sạch đã lọc" if pool_cnt > 0 else ""
                top_fill = int(scan.get("top_fill_count") or 0)
                fill_note = (
                    f" — trong đó mở rộng lấy bù {top_fill} video sạch điểm cao nhất cho đủ chỉ tiêu"
                    if top_fill > 0
                    else ""
                )
                print(
                    f"[XONG] Đã chọn tải {scan['videos_downloaded']} video tốt nhất{pool_note} vào data\\1_raw\\ "
                    f"(tổng đang có {raw_total} video{fill_note})"
                )
                print("")
                table_rows = [
                    {
                        "filename": Path(item["video_path"]).name,
                        "kol_id": _short_kol_id(item["metadata"].get("author_sec_uid") or ""),
                        "duration_s": (item["metadata"].get("duration_ms") or 0) / 1000.0,
                        "width": item["metadata"].get("width", 0),
                        "height": item["metadata"].get("height", 0),
                        "size_bytes": item.get("size_bytes", 0),
                        "likes": item["metadata"].get("digg_count", 0),
                        "saves": item["metadata"].get("collect_count", 0),
                        "shares": item["metadata"].get("share_count", 0),
                        "score": item["score"],
                    }
                    for item in scan["downloaded"]
                ]
                _print_video_table(table_rows, show_size=True)
            else:
                print(f"[XONG] Đã kiểm tra {scan['kols_checked']} kênh, chưa có video mới nào đạt chuẩn.")

            print("")
            already = scan.get("videos_already_seen", 0)
            new_seen = max(0, scan["videos_seen"] - already)
            reasons_vi = _fmt_reject_summary(scan["reject_summary"])
            rej_detail = f" ({reasons_vi})" if reasons_vi else ""
            print(
                f"  Quét kênh    : {scan['kols_checked']} kênh | gặp {scan['videos_seen']} video "
                f"({already} video cũ đã biết, {new_seen} video mới -> tải {scan['videos_downloaded']}, bỏ {scan['videos_rejected']}{rej_detail})"
            )

            promoted = sum(
                1
                for u in scan["kol_updates"]
                if u["old_status"] != "TRUSTED" and u["new_status"] == "TRUSTED"
            )
            pruned_run = sum(
                1
                for u in scan["kol_updates"]
                if u["old_status"] != "INACTIVE" and u["new_status"] == "INACTIVE"
            )
            if promoted or pruned_run or prune["pruned"] or rej["banned_kols"] or res.get("capacity_pruned"):
                changes: list[str] = []
                if promoted:
                    changes.append(f"{promoted} kênh lên Uy tín")
                total_pruned = pruned_run + prune["pruned"] + int(res.get("capacity_pruned") or 0)
                if total_pruned:
                    changes.append(f"{total_pruned} kênh bị loại")
                if rej["banned_kols"]:
                    changes.append(f"{len(rej['banned_kols'])} kênh bị chặn từ 0_reject_kol")
                print(f"  Cập nhật kênh: {', '.join(changes)}")

            active_kws_now = [row["keyword"] for row in kw_stats if row.get("active_in_config", True)]
            if disc is not None:
                searched_kws = list(
                    dict.fromkeys(
                        f"Từ khóa #{active_kws_now.index(kw) + 1}" if kw in active_kws_now else "Từ khóa vừa xóa"
                        for kw in disc.get("keywords", [])
                    )
                )
                kw_label = ", ".join(searched_kws) if searched_kws else "-"
                print(
                    f"  Săn kênh mới : {kw_label} | xem {disc['videos_seen']} video -> thêm {disc['new_kols_added']} kênh mới"
                )
            kw_eval = res.get("keyword_evaluation") or {}
            if kw_eval.get("removed"):
                print(
                    f"  Lọc từ khóa  : đã xóa {len(kw_eval['removed'])} từ khóa kém hiệu quả khỏi danh sách"
                )
            if scan["errors"]:
                print(f"  Lưu ý        : gặp lỗi kết nối ở {len(scan['errors'])} kênh (đã bỏ qua để chạy tiếp)")

            kol_counts = summary["kols_by_status"]
            paused_cnt = kol_counts.get("PAUSED", 0)
            paused_txt = f", {paused_cnt} tạm dừng" if paused_cnt else ""
            print(
                f"  Kho kênh     : {res['active_kols_count']} kênh đang theo dõi "
                f"({kol_counts.get('TRUSTED', 0)} uy tín, {kol_counts.get('TRIAL', 0)} thử nghiệm"
                f"{paused_txt}, {kol_counts.get('INACTIVE', 0)} đã loại)"
            )
            _print_keyword_and_kol_tables(
                kw_stats,
                kol_stats,
                suggestions=res.get("keyword_suggestions"),
            )
            print("")
            return 0

        if args.command == "download":
            res = pipeline.download_single(
                args.url,
                output_dir=args.out,
                force=args.force,
                track_kol=not args.no_track_kol,
            )
            if args.json:
                _print_json(res)
            else:
                status = "Đã có sẵn" if res["skipped_existing"] else "Tải thành công"
                size_mb = res["size_bytes"] / (1024 * 1024)
                meta = res["metadata"]
                print(f"[{status}] Điểm {res['score']:.0f} | Kênh: {meta['author_name'] or 'Không rõ'}")
                print(f"  Kích thước: {size_mb:.1f} MB | {meta['width']}x{meta['height']}")
                print(f"  File: {res['video_path']}")
            return 0

        if args.command == "kol" and args.kol_action == "add":
            record, action = pipeline.add_kol(args.target, trusted=args.trusted)
            if args.json:
                _print_json({"action": action, "kol": record.to_dict()})
            else:
                label = _KOL_STATUS_LABELS.get(record.status, record.status)
                print(f"Đã thêm/cập nhật kênh: {record.nickname or record.sec_uid} ({label})")
            return 0

        if args.command == "scan":
            res = pipeline.scan_kols(
                limit_kols=args.limit_kols,
                max_downloads=args.max_downloads,
                ignore_cooldown=args.ignore_cooldown,
                dry_run=args.dry_run,
            )
            if args.json:
                _print_json(res)
            else:
                if res["kols_checked"] == 0 and res.get("next_due_in_sec", 0) > 0:
                    mins = max(1, res["next_due_in_sec"] // 60)
                    hrs, rem_m = divmod(mins, 60)
                    wait_txt = f"{hrs} giờ {rem_m} phút" if hrs else f"{rem_m} phút"
                    print(f"Các kênh đều mới quét gần đây (còn {wait_txt} nữa). Thêm --ignore-cooldown để quét ngay.")
                else:
                    print(
                        f"Quét {res['kols_checked']} kênh: xem {res['videos_seen']} video -> "
                        f"tải {res['videos_downloaded']}, bỏ {res['videos_rejected']}"
                    )
                reasons_vi = _fmt_reject_summary(res["reject_summary"])
                if reasons_vi:
                    print(f"Lý do bỏ qua: {reasons_vi}")
            return 0

        if args.command == "discover":
            res = pipeline.discover_kols(
                keywords=args.keyword,
                max_per_keyword=args.max_per_keyword,
            )
            if args.json:
                _print_json(res)
            else:
                print(
                    f"Săn KOL mới: xem {res['videos_seen']} video -> "
                    f"thêm {res['new_kols_added']} kênh mới"
                )
            return 0

    except CaptchaRequiredError as exc:
        print(f"[CẦN XÁC MINH] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[LỖI] {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
