"""Preset rotation & Vietnamese Hook selection for Agent 2."""

from __future__ import annotations

import random
import textwrap
from typing import Any

from src.agent2_editor.config import TransformConfig
from src.agent2_editor.models import EditPreset
from src.agent2_editor.tricks import select_trick_combo

_STYLE_FAMILIES: list[dict[str, Any]] = [
    {
        "id": "clean_top",
        "hook_position": "top",
        "hook_style": "dark_pill",
        "brightness_bias": 0.01,
        "contrast_bias": 0.03,
        "saturation_bias": 0.03,
    },
    {
        "id": "warm_top",
        "hook_position": "top",
        "hook_style": "warm_box",
        "brightness_bias": 0.02,
        "contrast_bias": 0.04,
        "saturation_bias": 0.06,
    },
    {
        "id": "crisp_bottom",
        "hook_position": "bottom",
        "hook_style": "clean_outline",
        "brightness_bias": 0.0,
        "contrast_bias": 0.05,
        "saturation_bias": 0.04,
    },
    {
        "id": "vivid_top",
        "hook_position": "top",
        "hook_style": "clean_outline",
        "brightness_bias": 0.015,
        "contrast_bias": 0.05,
        "saturation_bias": 0.07,
    },
    {
        "id": "cool_bottom",
        "hook_position": "bottom",
        "hook_style": "dark_pill",
        "brightness_bias": -0.01,
        "contrast_bias": 0.04,
        "saturation_bias": 0.02,
    },
    {
        "id": "soft_bottom",
        "hook_position": "bottom",
        "hook_style": "warm_box",
        "brightness_bias": 0.015,
        "contrast_bias": 0.025,
        "saturation_bias": 0.05,
    },
]


def wrap_hook_lines(text: str, max_chars_per_line: int = 22) -> str:
    """Wrap Vietnamese hook cleanly to <= 2 centered lines."""
    clean = " ".join(text.strip().split())
    if not clean:
        return ""
    lines = textwrap.wrap(clean, width=max(12, max_chars_per_line))
    if len(lines) <= 2:
        return "\n".join(lines)
    return "\n".join([lines[0], " ".join(lines[1:])[: max_chars_per_line + 6]])


def choose_hook_text(
    templates: list[str],
    variant_stats: dict[str, dict[str, Any]],
    *,
    custom_hook: str | None = None,
    recent_hooks: list[str] | None = None,
    rng: random.Random | None = None,
) -> tuple[str, str]:
    """Select custom OpenClaw hook first, or rotate weighted templates avoiding immediate repeats."""
    if custom_hook and custom_hook.strip():
        return " ".join(custom_hook.strip().split()), "openclaw"
    if not templates:
        return "", "none"

    recent = set((recent_hooks or [])[:2])
    candidates = [t for t in templates if t not in recent] or list(templates)
    r = rng or random.Random()

    scored: list[tuple[float, str]] = []
    for tpl in candidates:
        st = variant_stats.get(tpl) or {}
        weight = max(0.1, float(st.get("weight", 1.0)))
        uses = int(st.get("uses_count", 0))
        eff_score = (weight / (1.0 + 0.25 * uses)) * r.uniform(0.85, 1.15)
        scored.append((eff_score, tpl))
    scored.sort(key=lambda x: -x[0])
    return scored[0][1], "template"


def select_transform_preset(
    cfg: TransformConfig,
    variant_stats: dict[str, dict[str, Any]],
    *,
    trick_stats: dict[str, dict[str, Any]] | None = None,
    custom_tricks: list[str] | str | None = None,
    recent_presets: list[str] | None = None,
    recent_combos: list[str] | None = None,
    boost_intensity: bool = False,
    rng: random.Random | None = None,
) -> EditPreset:
    """Build a varied per-video EditPreset + composable trick combo."""
    r = rng or random.Random()
    recent = set((recent_presets or [])[:2])
    pool = [f for f in _STYLE_FAMILIES if f["id"] not in recent] or list(_STYLE_FAMILIES)

    scored: list[tuple[float, dict[str, Any]]] = []
    for fam in pool:
        st = variant_stats.get(fam["id"]) or {}
        weight = max(0.1, float(st.get("weight", 1.0)))
        uses = int(st.get("uses_count", 0))
        eff = (weight / (1.0 + 0.2 * uses)) * r.uniform(0.8, 1.2)
        scored.append((eff, fam))
    scored.sort(key=lambda x: -x[0])
    fam = scored[0][1]

    trim_start = round(r.uniform(cfg.trim_start_min_sec, max(cfg.trim_start_min_sec, cfg.trim_start_max_sec)), 2)
    trim_end = round(r.uniform(cfg.trim_end_min_sec, max(cfg.trim_end_min_sec, cfg.trim_end_max_sec)), 2)

    speed_lo = cfg.speed_min
    speed_hi = max(speed_lo, cfg.speed_max)
    zoom_lo = cfg.zoom_min_pct
    zoom_hi = max(zoom_lo, cfg.zoom_max_pct)
    grain = max(0, int(cfg.grain_strength))
    hook_pos = fam["hook_position"]

    if boost_intensity:
        speed = round(min(1.12, speed_hi + 0.02), 3)
        zoom_pct = round(min(11.0, zoom_hi + 2.5), 2)
        crop_offset_x = round(r.choice([-0.18, 0.18]), 2)
        crop_offset_y = round(r.choice([-0.12, 0.12]), 2)
        tilt_deg = round(r.choice([-1.2, 1.2]), 2)
        contrast = round(min(1.14, cfg.contrast_max + 0.04), 3)
        saturation = round(min(1.15, cfg.saturation_max + 0.04), 3)
        brightness = round(fam["brightness_bias"] + 0.02, 3)
        gamma = round(r.choice([0.95, 1.06]), 3)
        hue_deg = round(r.choice([-4.5, 4.5]), 2)
        grain = max(grain + 2, 4)
        hook_pos = "bottom" if hook_pos == "top" else "top"
    else:
        speed = round(r.uniform(speed_lo, speed_hi), 3)
        zoom_pct = round(max(5.5, r.uniform(zoom_lo, zoom_hi)), 2)
        crop_offset_x = round(r.uniform(-0.14, 0.14), 2)
        crop_offset_y = round(r.uniform(-0.10, 0.10), 2)
        tilt_deg = round(r.choice([-1.0, 1.0]) * r.uniform(0.55, 0.95), 2)
        b_jit = abs(cfg.brightness_jitter)
        brightness = round(
            max(-0.08, min(0.08, fam["brightness_bias"] + r.uniform(-b_jit, b_jit))),
            3,
        )
        contrast = round(
            min(1.14, r.uniform(cfg.contrast_min, max(cfg.contrast_min, cfg.contrast_max)) + fam["contrast_bias"] * 0.3),
            3,
        )
        saturation = round(
            min(1.15, r.uniform(cfg.saturation_min, max(cfg.saturation_min, cfg.saturation_max)) + fam["saturation_bias"] * 0.3),
            3,
        )
        gamma = round(r.uniform(0.97, 1.04), 3)
        hue_deg = round(r.uniform(-3.0, 3.0), 2)

    combo = select_trick_combo(
        cfg,
        trick_stats,
        custom_tricks=custom_tricks,
        recent_combos=recent_combos,
        boost_intensity=boost_intensity,
        rng=r,
    )

    return EditPreset(
        preset_id=fam["id"] + ("_boost" if boost_intensity else ""),
        trim_start_sec=trim_start,
        trim_end_sec=trim_end,
        speed=speed,
        zoom_pct=zoom_pct,
        crop_offset_x=crop_offset_x,
        crop_offset_y=crop_offset_y,
        tilt_deg=tilt_deg,
        brightness=brightness,
        contrast=contrast,
        saturation=saturation,
        gamma=gamma,
        hue_deg=hue_deg,
        grain_strength=grain,
        use_vignette=("vignette" in combo) or cfg.enable_vignette,
        hook_position=hook_pos,
        hook_style=fam["hook_style"],
        applied_tricks=combo,
    )
