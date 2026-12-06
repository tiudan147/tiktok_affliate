"""Composable Anti-Reup & Quality Trick catalog and weighted combo selector for Agent 2."""

from __future__ import annotations

import random
from typing import Any

from src.agent2_editor.config import TransformConfig

TRICK_CATALOG: dict[str, dict[str, str]] = {
    "trim_edges": {
        "group": "temporal",
        "description": "Cắt gọt 0.15-0.35s đầu và cuối để loại bỏ khung nhận diện mở/kết gốc.",
    },
    "hflip": {
        "group": "spatial",
        "description": "Lật gương ngang (trái <-> phải) phá mạnh dấu vân tay bố cục và hash gốc.",
    },
    "asym_crop": {
        "group": "spatial",
        "description": "Phóng và cắt lệch tâm ngẫu nhiên (5-9%) bỏ rìa viền & logo góc.",
    },
    "micro_tilt": {
        "group": "spatial",
        "description": "Nghiêng khung hình siêu nhẹ (±0.6-1.3 độ) để đổi góc pixel.",
    },
    "breathing_zoom": {
        "group": "spatial",
        "description": "Zoom chuyển động nhẹ theo thời gian (sin) để từng khung hình không khớp tĩnh.",
    },
    "speed_shift": {
        "group": "temporal",
        "description": "Đổi tốc độ mượt (1.03x-1.08x) làm lệch vị trí keyframe và tổng thời lượng.",
    },
    "fps_resample": {
        "group": "temporal",
        "description": "Chuẩn hóa lại nhịp khung hình (30fps) phá cấu trúc GOP/PTS gốc của Douyin.",
    },
    "color_eq": {
        "group": "color",
        "description": "Chỉnh sáng, tương phản, bão hòa và gamma nhẹ tạo sắc thái tự nhiên.",
    },
    "color_balance": {
        "group": "color",
        "description": "Dịch nhẹ tông nhiệt màu (hue + cân bằng đỏ/xanh) phá chữ ký màu.",
    },
    "crisp_sharpen": {
        "group": "quality",
        "description": "Tăng độ sắc nét chi tiết tóc/vải (unsharp) để tránh báo chất lượng thấp và mịn giả AI.",
    },
    "micro_grain": {
        "group": "color",
        "description": "Phủ hạt cảm biến siêu mịn phá vân tay pixel mà vẫn giữ sạch da.",
    },
    "subtle_frame": {
        "group": "frame",
        "description": "Đóng khung nền mờ siêu mỏng (~2.5% rìa) đổi hoàn toàn cấu trúc khung dọc.",
    },
    "micro_fade": {
        "group": "temporal",
        "description": "Làm mượt 0.12s đầu/cuối tránh giật khung hình khi chuyển cảnh.",
    },
    "strip_sei": {
        "group": "hygiene",
        "description": "Lột sạch metadata container và H.264 SEI user_data (nơi chứa dấu vân tay AI/Douyin).",
    },
    "vignette": {
        "group": "color",
        "description": "Tối nhẹ 4 góc khung hình (tắt mặc định để tránh làm tối video).",
    },
}

_BOOST_PRIORITY_TRICKS = (
    "hflip",
    "asym_crop",
    "breathing_zoom",
    "fps_resample",
    "color_balance",
    "crisp_sharpen",
    "subtle_frame",
    "strip_sei",
)


def list_trick_catalog() -> list[dict[str, str]]:
    """Return full trick metadata list for CLI/OpenClaw inspection."""
    return [
        {"id": tid, **meta}
        for tid, meta in TRICK_CATALOG.items()
    ]


def parse_tricks_spec(raw: str | list[str]) -> list[str]:
    """Parse comma/space-separated trick IDs and validate against TRICK_CATALOG."""
    tokens = (
        [str(x).strip().lower() for x in raw]
        if isinstance(raw, list)
        else [p.strip().lower() for p in str(raw or "").replace(",", " ").split()]
    )
    cleaned: list[str] = []
    unknown: list[str] = []
    for tok in tokens:
        if not tok:
            continue
        if tok not in TRICK_CATALOG:
            unknown.append(tok)
        elif tok not in cleaned:
            cleaned.append(tok)
    if unknown:
        valid_ids = ", ".join(TRICK_CATALOG.keys())
        raise ValueError(f"Trick không hợp lệ: {', '.join(unknown)}. Chọn trong: {valid_ids}")
    return cleaned


def select_trick_combo(
    cfg: TransformConfig,
    trick_stats: dict[str, dict[str, Any]] | None = None,
    *,
    custom_tricks: list[str] | str | None = None,
    recent_combos: list[str] | None = None,
    boost_intensity: bool = False,
    rng: random.Random | None = None,
) -> list[str]:
    """Select an explicit OpenClaw combo or a weighted rotated combination of tricks."""
    if custom_tricks:
        parsed = parse_tricks_spec(custom_tricks)
        if boost_intensity:
            for extra in _BOOST_PRIORITY_TRICKS:
                if extra not in parsed:
                    parsed.append(extra)
        return parsed

    r = rng or random.Random()
    stats = trick_stats or {}
    available = [t for t in cfg.available_tricks if t in TRICK_CATALOG] or list(TRICK_CATALOG.keys())
    always_on = [t for t in cfg.always_on_tricks if t in TRICK_CATALOG]
    if boost_intensity:
        for req in ("hflip", "breathing_zoom", "subtle_frame", "color_balance", "fps_resample", "strip_sei"):
            if req in TRICK_CATALOG and req not in always_on:
                always_on.append(req)

    chosen: list[str] = list(dict.fromkeys(always_on))
    optional_pool = [t for t in available if t not in chosen]

    last_combo_set: set[str] = set()
    if recent_combos:
        last_combo_set = {t.strip() for t in str(recent_combos[0]).replace(",", " ").split() if t.strip()}

    scored: list[tuple[float, str]] = []
    for tid in optional_pool:
        st = stats.get(tid) or {}
        weight = max(0.1, float(st.get("weight", 1.0)))
        uses = int(st.get("uses_count", 0))
        repeat_pen = 0.72 if tid in last_combo_set else 1.0
        eff = (weight / (1.0 + 0.15 * uses)) * repeat_pen * r.uniform(0.75, 1.25)
        scored.append((eff, tid))
    scored.sort(key=lambda x: -x[0])

    extra_needed = max(0, int(cfg.combo_optional_count) + (2 if boost_intensity else 0))
    for _, tid in scored[:extra_needed]:
        if tid not in chosen:
            chosen.append(tid)
    return chosen
