"""CLI entrypoint for Agent 2 (Video Anti-Reup Editor & QC)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from src.agent2_editor.config import (
    DEFAULT_EDITOR_CONFIG_PATH,
    load_editor_config,
    set_editor_config_value,
)
from src.agent2_editor.ffmpeg_ops import find_ffmpeg_binaries
from src.agent2_editor.pipeline import EditorPipeline
from src.agent2_editor.repository import EditorRepository
from src.agent2_editor.tricks import list_trick_catalog
from src.common.db import get_connection


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _print_edited_table(items: list[dict]) -> None:
    if not items:
        return
    has_hooks = any(str(it.get("hook_text") or "").strip() for it in items)
    last_col = "Câu Hook" if has_hooks else "Kiểu biến đổi"
    headers = ["STT", "File xuất", "Thời lượng", "Cỡ", "Lệch ảnh", "Độ nét", last_col]
    rows = []
    for idx, it in enumerate(items, 1):
        qc = it.get("qc") or {}
        dur = f"{float(qc.get('duration_sec') or 0):.1f}s"
        w = int(qc.get("width") or 0)
        h = int(qc.get("height") or 0)
        res = f"{min(w, h)}p" if w and h else "-"
        diff = f"{float(qc.get('mean_hash_distance') or 0):.1f}"
        sharp_val = qc.get("sharpness_ratio")
        clarity_pct = (
            min(100, round(float(sharp_val) * 100))
            if sharp_val is not None
            else round(float(qc.get("mean_ssim") or 0) * 100)
        )
        last_val = str(it.get("hook_text") or "") if has_hooks else (
            ",".join(it.get("applied_tricks") or []) or str(it.get("preset_id") or "-")
        )
        if len(last_val) > 38:
            last_val = last_val[:35] + "..."
        rows.append([str(idx), Path(str(it["edited_path"])).name, dur, res, diff, f"{clarity_pct}%", last_val])

    widths = [max(len(headers[c]), *(len(r[c]) for r in rows)) for c in range(len(headers))]
    fmt = "  " + " | ".join(f"{{:<{w}}}" for w in widths)
    sep = "  " + "-+-".join("-" * w for w in widths)
    print(fmt.format(*headers))
    print(sep)
    for r in rows:
        print(fmt.format(*r))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent2-editor",
        description="Agent 2: Chỉnh sửa video chống quét reup & kiểm định chất lượng.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_EDITOR_CONFIG_PATH,
        help="Đường dẫn tới editor.yaml",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Dựng toàn bộ video mới trong kho 1_raw sang 2_edited.")
    p_run.add_argument("--limit", type=int, default=None)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--json", action="store_true")

    p_pend = sub.add_parser("pending", help="Xem các video gốc đang chờ edit.")
    p_pend.add_argument("--limit", type=int, default=20)
    p_pend.add_argument("--json", action="store_true")

    p_hook = sub.add_parser("set-hook", help="Gán câu Hook tiếng Việt riêng cho 1 video.")
    p_hook.add_argument("target", help="aweme_id hoặc tên file trong data\\1_raw\\")
    p_hook.add_argument("hook_text", help="Câu Hook tiếng Việt hiển thị 3s đầu")
    p_hook.add_argument("--source", default="openclaw")
    p_hook.add_argument("--json", action="store_true")

    p_tricks = sub.add_parser("tricks", help="Xem danh sách toàn bộ trick edit chống AI/reup và trọng số hiệu quả.")
    p_tricks.add_argument("--json", action="store_true")

    p_set_tricks = sub.add_parser(
        "set-tricks",
        help="Gán tổ hợp trick tùy chọn riêng cho 1 video (hoặc 'auto' để quay về tự xoay vòng).",
    )
    p_set_tricks.add_argument("target", help="aweme_id hoặc tên file trong data\\1_raw\\")
    p_set_tricks.add_argument("tricks", help="Danh sách trick cách nhau bởi dấu phẩy, ví dụ: hflip,asym_crop,crisp_sharpen,strip_sei")
    p_set_tricks.add_argument("--source", default="openclaw")
    p_set_tricks.add_argument("--json", action="store_true")

    p_rej = sub.add_parser("reject", help="Loại video đã edit xấu để tránh lặp lại kiểu đó.")
    p_rej.add_argument("target", help="ID bản ghi, tên file ở 2_edited hoặc aweme_id gốc")
    p_rej.add_argument("--reason", default="manual_reject")
    p_rej.add_argument("--json", action="store_true")

    p_cfg = sub.add_parser("config", help="Xem hoặc sửa cấu hình editor.yaml.")
    cfg_sub = p_cfg.add_subparsers(dest="cfg_action", required=True)
    p_cfg_show = cfg_sub.add_parser("show")
    p_cfg_show.add_argument("--json", action="store_true")
    p_cfg_set = cfg_sub.add_parser("set")
    p_cfg_set.add_argument("key", help="Ví dụ: qc.min_hash_distance, transform.audio_mode")
    p_cfg_set.add_argument("value")
    p_cfg_set.add_argument("--json", action="store_true")

    p_chk = sub.add_parser("check", help="Kiểm tra ffmpeg/ffprobe sẵn sàng chưa.")
    p_chk.add_argument("--json", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_editor_config(args.config)

    if args.command == "config":
        if args.cfg_action == "show":
            payload = {
                "transform": asdict(cfg.transform),
                "hook": asdict(cfg.hook),
                "qc": asdict(cfg.qc),
                "workflow": {
                    **asdict(cfg.workflow),
                    "db_path": str(cfg.workflow.db_path),
                    "raw_dir": str(cfg.workflow.raw_dir),
                    "edited_dir": str(cfg.workflow.edited_dir),
                    "reject_edited_dir": str(cfg.workflow.reject_edited_dir),
                    "fonts_dir": str(cfg.workflow.fonts_dir),
                },
            }
            if args.json:
                _print_json(payload)
            else:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.cfg_action == "set":
            key, val = set_editor_config_value(args.config, args.key, args.value)
            if args.json:
                _print_json({"updated": True, "key": key, "value": val})
            else:
                print(f"Đã cập nhật {key} = {val}")
            return 0

    if args.command == "check":
        ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
        payload = {
            "ffmpeg_ready": bool(ffmpeg_bin),
            "ffprobe_ready": bool(ffprobe_bin),
            "ffmpeg_path": ffmpeg_bin or "",
            "ffprobe_path": ffprobe_bin or "",
        }
        if args.json:
            _print_json(payload)
        else:
            print(f"ffmpeg : {ffmpeg_bin or 'CHƯA CÀI'}")
            print(f"ffprobe: {ffprobe_bin or 'CHƯA CÀI'}")
        return 0 if ffmpeg_bin else 1

    conn = get_connection(cfg.workflow.db_path)
    try:
        repo = EditorRepository(conn)
        pipeline = EditorPipeline(cfg, repo, config_path=args.config)

        if args.command == "pending":
            rows = repo.list_pending_raw_videos(limit=args.limit)
            if args.json:
                _print_json({"pending_count": len(rows), "videos": rows})
            else:
                print(f"Hiện có {len(rows)} video gốc đang chờ dựng:")
                for idx, r in enumerate(rows, 1):
                    hook = f" [Hook riêng: {r['custom_hook']}]" if r.get("custom_hook") else ""
                    tr = f" [Trick: {r['custom_tricks']}]" if r.get("custom_tricks") else ""
                    print(f"  {idx}. {Path(str(r['local_path'])).name} | điểm {float(r['score']):.0f}{hook}{tr}")
            return 0

        if args.command == "tricks":
            catalog = list_trick_catalog()
            stats = repo.get_variant_stats("trick")
            enriched = [
                {
                    **item,
                    "enabled_globally": item["id"] in cfg.transform.available_tricks,
                    "always_on": item["id"] in cfg.transform.always_on_tricks,
                    "stats": stats.get(item["id"], {"uses_count": 0, "reject_count": 0, "weight": 1.0}),
                }
                for item in catalog
            ]
            if args.json:
                _print_json(
                    {
                        "always_on_tricks": cfg.transform.always_on_tricks,
                        "available_tricks": cfg.transform.available_tricks,
                        "combo_optional_count": cfg.transform.combo_optional_count,
                        "tricks": enriched,
                    }
                )
            else:
                print(f"\nKho Trick Agent 2 ({len(enriched)} trick | mặc định luôn bật: {', '.join(cfg.transform.always_on_tricks)}):")
                for item in enriched:
                    flag = " [LUÔN BẬT]" if item["always_on"] else (" [TỰ CHỌN]" if item["enabled_globally"] else " [TẮT]")
                    print(f"  - {item['id']:<16} ({item['group']}){flag} -> {item['description']}")
                print("")
            return 0

        if args.command == "set-tricks":
            res = pipeline.set_tricks(args.target, args.tricks, source=args.source)
            if args.json:
                _print_json(res)
            else:
                if res.get("mode") == "auto":
                    print(f"Đã đưa video {res['aweme_id']} về chế độ tự xoay tổ hợp trick.")
                else:
                    print(f"Đã gán tổ hợp trick cho video {res['aweme_id']}: {', '.join(res['tricks'])}")
            return 0

        if args.command == "set-hook":
            res = pipeline.set_hook(args.target, args.hook_text, source=args.source)
            if args.json:
                _print_json(res)
            else:
                print(f"Đã gắn câu Hook cho video {res['aweme_id']}: \"{res['hook_text']}\"")
            return 0

        if args.command == "reject":
            res = pipeline.reject_edited(args.target, reason=args.reason)
            if args.json:
                _print_json(res)
            else:
                print(f"Đã loại bản dựng #{res['edited_id']} (preset: {res['preset_id']}).")
            return 0

        if args.command == "run":
            res = pipeline.run_batch(limit=args.limit, dry_run=args.dry_run)
            summary = repo.get_health_summary()
            edited_dir = cfg.workflow.edited_dir
            edited_total = (
                sum(1 for p in edited_dir.glob("*.mp4") if p.is_file())
                if edited_dir.exists()
                else 0
            )
            if args.json:
                res["health_snapshot"] = {**summary, "edited_mp4_count": edited_total}
                res["active_config"] = {
                    "transform": asdict(cfg.transform),
                    "hook": asdict(cfg.hook),
                    "qc": asdict(cfg.qc),
                }
                _print_json(res)
                return 0

            print("")
            if args.dry_run:
                plan = res["dry_run_plan"]
                print(f"[NHÁP] Dự kiến dựng {len(plan)} video từ data\\1_raw\\:")
                for idx, it in enumerate(plan, 1):
                    fname = Path(str(it["raw_path"])).name
                    tricks_txt = ",".join(it.get("applied_tricks") or [])
                    print(f"  {idx}. {fname} | {it['preset_id']} | combo: {tricks_txt}")
            elif res["edited"]:
                print(
                    f"[XONG] Đã dựng sạch {res['edited_count']} video vào data\\2_edited\\ "
                    f"(tổng đang có {edited_total} video)"
                )
                print("")
                _print_edited_table(res["edited"])
            elif res["pending_count"] == 0:
                print("[XONG] Hiện chưa có video mới nào ở data\\1_raw\\ cần dựng.")
            else:
                print(
                    f"[CẢNH BÁO] Quét {res['pending_count']} video chờ nhưng chưa có video nào đạt kiểm định."
                )

            rej = res["reject_folder"]
            if rej["processed_count"]:
                print(f"\n  Phản hồi loại : đã xử lý {rej['processed_count']} video từ 0_reject_edited (đã trừ điểm kiểu dựng đó)")
            if res["qc_failed_count"] or res["failed_count"]:
                print(
                    f"  Kiểm định     : đạt {res['edited_count']}, rớt kiểm định {res['qc_failed_count']}, lỗi {res['failed_count']}"
                )
            print(
                f"  Kho thành phẩm: {edited_total} video sạch trong 2_edited | còn {summary['pending_count']} video chờ"
            )
            print("")
            return 0
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
