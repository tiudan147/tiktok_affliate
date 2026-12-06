"""Single-command runner executing Agent 1 (Scout) followed by Agent 2 (Editor)."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import io
import json
import sys

from src.agent1_scout import cli as agent1_cli
from src.agent2_editor import cli as agent2_cli


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run-all",
        description="Chạy trọn gói Agent 1 (tìm & tải video sạch) rồi Agent 2 (edit chống reup).",
    )
    parser.add_argument("--respect-cooldown", action="store_true")
    parser.add_argument("--force-discover", action="store_true")
    parser.add_argument("--limit-kols", type=int, default=5)
    parser.add_argument("--max-downloads", type=int, default=None)
    parser.add_argument("--edit-limit", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    args = build_parser().parse_args(argv)

    a1_args: list[str] = ["run", "--limit-kols", str(args.limit_kols)]
    if args.respect_cooldown:
        a1_args.append("--respect-cooldown")
    if args.force_discover:
        a1_args.append("--force-discover")
    if args.max_downloads is not None:
        a1_args.extend(["--max-downloads", str(args.max_downloads)])
    if args.dry_run:
        a1_args.append("--dry-run")
    if args.headless:
        a1_args.append("--headless")

    a2_args: list[str] = ["run"]
    if args.edit_limit is not None:
        a2_args.extend(["--limit", str(args.edit_limit)])
    if args.dry_run:
        a2_args.append("--dry-run")

    if args.json:
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            rc1 = agent1_cli.main([*a1_args, "--json"])
        raw1 = buf1.getvalue().strip()
        try:
            data1 = json.loads(raw1) if raw1 else {}
        except json.JSONDecodeError:
            data1 = {"raw_output": raw1}

        if rc1 != 0:
            print(json.dumps({"agent1": data1, "agent2": None, "exit_code": rc1}, ensure_ascii=False, indent=2))
            return rc1

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = agent2_cli.main([*a2_args, "--json"])
        raw2 = buf2.getvalue().strip()
        try:
            data2 = json.loads(raw2) if raw2 else {}
        except json.JSONDecodeError:
            data2 = {"raw_output": raw2}

        print(json.dumps({"agent1": data1, "agent2": data2}, ensure_ascii=False, indent=2))
        return rc2

    print("=== BƯỚC 1/2: AGENT 1 (TÌM & TẢI VIDEO SẠCH) ===")
    rc1 = agent1_cli.main(a1_args)
    if rc1 != 0:
        print(f"\n[DỪNG] Agent 1 thoát với mã {rc1}, chưa chạy tiếp Agent 2.")
        return rc1

    print("\n=== BƯỚC 2/2: AGENT 2 (CHỈNH SỬA & KIỂM ĐỊNH) ===")
    return agent2_cli.main(a2_args)


if __name__ == "__main__":
    raise SystemExit(main())
