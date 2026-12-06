"""FFmpeg & FFprobe wrappers for anti-reup video transformations."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

from src.agent2_editor.config import HookConfig, TransformConfig
from src.agent2_editor.hook_engine import wrap_hook_lines
from src.agent2_editor.models import EditPreset

_LEAKED_TAG_PATTERNS = (
    "douyin",
    "bytedance",
    "ies",
    "aweme",
    "tiktok",
    "com.apple",
    "com.android",
    "bili",
    "kuaishou",
)

_WINDOWS_FALLBACK_FONTS = (
    Path("C:/Windows/Fonts/arialbd.ttf"),
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/tahoma.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
)


def find_ffmpeg_binaries() -> tuple[str | None, str | None]:
    """Locate `ffmpeg` and `ffprobe` on PATH or WinGet / standard Windows install dirs."""
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if ffmpeg and ffprobe:
        return ffmpeg, ffprobe

    search_roots: list[Path] = []
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        search_roots.append(Path(local_app) / "Microsoft" / "WinGet" / "Packages")
        search_roots.append(Path(local_app) / "Microsoft" / "WinGet" / "Links")
    search_roots.extend([Path("C:/ffmpeg/bin"), Path("C:/Program Files/ffmpeg/bin")])

    for root in search_roots:
        if not root.exists():
            continue
        if not ffmpeg:
            direct = root / "ffmpeg.exe"
            if direct.is_file():
                ffmpeg = str(direct)
            else:
                hits = list(root.rglob("ffmpeg.exe"))
                if hits:
                    ffmpeg = str(hits[0])
        if not ffprobe:
            direct_p = root / "ffprobe.exe"
            if direct_p.is_file():
                ffprobe = str(direct_p)
            else:
                hits_p = list(root.rglob("ffprobe.exe"))
                if hits_p:
                    ffprobe = str(hits_p[0])
        if ffmpeg and ffprobe:
            break

    return ffmpeg, ffprobe


def resolve_vietnamese_font(cfg_font_path: str, fonts_dir: Path) -> Path | None:
    """Resolve a TTF/OTF font supporting Vietnamese diacritics."""
    if cfg_font_path:
        p = Path(cfg_font_path)
        if p.is_file():
            return p
    if fonts_dir.exists():
        for ext in ("*.ttf", "*.otf"):
            found = sorted(fonts_dir.glob(ext))
            if found:
                return found[0]
    for sys_font in _WINDOWS_FALLBACK_FONTS:
        if sys_font.is_file():
            return sys_font
    return None


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape Windows path (`C:\\a\\b` -> `C\\:/a/b`) for FFmpeg filter options."""
    posix = path.resolve().as_posix()
    if len(posix) >= 2 and posix[1] == ":":
        return f"{posix[0]}\\:{posix[2:]}"
    return posix


def probe_video(ffprobe_bin: str | None, video_path: Path) -> dict[str, Any]:
    """Inspect duration, streams, and metadata tags via `ffprobe`."""
    if not ffprobe_bin or not video_path.exists():
        return {
            "duration_sec": 0.0,
            "width": 0,
            "height": 0,
            "has_audio": False,
            "metadata_clean": True,
            "leaked_tags": [],
        }

    cmd = [
        ffprobe_bin,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return {
            "duration_sec": 0.0,
            "width": 0,
            "height": 0,
            "has_audio": False,
            "metadata_clean": True,
            "leaked_tags": [],
        }

    data = json.loads(proc.stdout)
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    width = 0
    height = 0
    has_audio = False
    leaked: list[str] = []

    def _scan_tags(tags: dict[str, Any] | None) -> None:
        if not isinstance(tags, dict):
            return
        for k, v in tags.items():
            k_low = str(k).lower()
            v_low = str(v).lower()
            if k_low in ("major_brand", "minor_version", "compatible_brands", "language", "handler_name", "vendor_id"):
                continue
            if k_low == "encoder" and v_low.startswith("lavf"):
                continue
            combined = f"{k_low}={v_low}"
            if any(pat in combined for pat in _LEAKED_TAG_PATTERNS) or k_low in ("comment", "description", "title", "artist"):
                if str(v).strip():
                    leaked.append(f"{k}:{v}")

    _scan_tags(fmt.get("tags"))
    for st in streams:
        codec_type = st.get("codec_type")
        if codec_type == "video" and width == 0:
            width = int(st.get("width") or 0)
            height = int(st.get("height") or 0)
        elif codec_type == "audio":
            has_audio = True
        _scan_tags(st.get("tags"))

    return {
        "duration_sec": float(fmt.get("duration") or 0.0),
        "width": width,
        "height": height,
        "has_audio": has_audio,
        "metadata_clean": len(leaked) == 0,
        "leaked_tags": leaked,
    }


def _build_hook_drawtext(
    textfile_path: Path,
    font_path: Path | None,
    preset: EditPreset,
    hook_cfg: HookConfig,
) -> str:
    dur = max(1.0, float(hook_cfg.duration_sec))
    y_expr = "h*0.11" if preset.hook_position == "top" else "h*0.76"
    if preset.hook_style == "warm_box":
        box_cfg = "box=1:boxcolor=0x3B1D14@0.72:boxborderw=16:fontcolor=0xFFF6E9"
    elif preset.hook_style == "clean_outline":
        box_cfg = "box=0:borderw=4:bordercolor=black@0.88:fontcolor=white"
    else:
        box_cfg = "box=1:boxcolor=black@0.62:boxborderw=16:fontcolor=white"

    parts = [
        f"textfile='{_escape_ffmpeg_filter_path(textfile_path)}'",
        f"fontsize={max(24, int(hook_cfg.font_size))}",
        "x=(w-text_w)/2",
        f"y={y_expr}",
        "line_spacing=10",
        box_cfg,
        f"enable='between(t,0,{dur:.2f})'",
    ]
    if font_path is not None:
        parts.insert(0, f"fontfile='{_escape_ffmpeg_filter_path(font_path)}'")
    return "drawtext=" + ":".join(parts)


def build_ffmpeg_command(
    ffmpeg_bin: str,
    input_path: Path,
    output_path: Path,
    preset: EditPreset,
    transform_cfg: TransformConfig,
    hook_cfg: HookConfig,
    *,
    duration_sec: float,
    has_audio: bool,
    hook_textfile: Path | None = None,
    font_path: Path | None = None,
) -> list[str]:
    """Construct the FFmpeg command from composable trick sets + anti-reup transforms."""
    cmd: list[str] = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
    tricks = set(preset.applied_tricks) if preset.applied_tricks else {
        "trim_edges",
        "asym_crop",
        "micro_tilt",
        "speed_shift",
        "color_eq",
        "color_balance",
        "crisp_sharpen",
        "micro_grain",
        "strip_sei",
    }
    if preset.use_vignette:
        tricks.add("vignette")

    # 1. Temporal trim_edges
    trim_start = 0.0
    trim_dur: float | None = None
    if "trim_edges" in tricks and duration_sec > transform_cfg.min_keep_duration_sec + 0.5:
        spare = duration_sec - transform_cfg.min_keep_duration_sec
        trim_start = min(preset.trim_start_sec, spare * 0.5)
        trim_end = min(preset.trim_end_sec, max(0.0, spare - trim_start))
        kept = duration_sec - trim_start - trim_end
        if kept >= transform_cfg.min_keep_duration_sec:
            trim_dur = kept

    if trim_start > 0.0:
        cmd.extend(["-ss", f"{trim_start:.3f}"])
    cmd.extend(["-i", str(input_path)])
    if trim_dur is not None:
        cmd.extend(["-t", f"{trim_dur:.3f}"])

    target_w = max(720, int(transform_cfg.target_width))
    target_h = max(1280, int(transform_cfg.target_height))
    vf_steps: list[str] = []

    if "speed_shift" in tricks:
        vf_steps.append(f"setpts=PTS/{preset.speed:.4f}")
    if "fps_resample" in tricks:
        vf_steps.append(f"fps={max(24, int(transform_cfg.target_fps))}")
    if "hflip" in tricks:
        vf_steps.append("hflip")

    # Zoom must safely cover micro_tilt rotation + subtle pan room
    eff_zoom = max(6.0, preset.zoom_pct) if ("micro_tilt" in tricks or "breathing_zoom" in tricks) else max(0.0, preset.zoom_pct)
    if "asym_crop" not in tricks and "breathing_zoom" not in tricks and "micro_tilt" not in tricks:
        eff_zoom = 0.0
    zoom_factor = 1.0 + eff_zoom / 100.0
    crop_x_factor = 0.5 + max(-0.25, min(0.25, preset.crop_offset_x))
    crop_y_factor = 0.5 + max(-0.25, min(0.25, preset.crop_offset_y))

    if "micro_tilt" in tricks and abs(preset.tilt_deg) >= 0.1:
        rad = preset.tilt_deg * 3.14159265 / 180.0
        vf_steps.append(f"rotate={rad:.5f}:bilinear=1:fillcolor=black")

    if "breathing_zoom" in tricks and zoom_factor > 1.02:
        vf_steps.append(
            f"crop=iw/{zoom_factor:.4f}:ih/{zoom_factor:.4f}"
            f":'(iw-ow)*({crop_x_factor:.3f}+0.22*sin(2*PI*t/5))'"
            f":'(ih-oh)*({crop_y_factor:.3f}+0.22*cos(2*PI*t/6))'"
        )
    elif zoom_factor > 1.0:
        vf_steps.append(
            f"crop=iw/{zoom_factor:.4f}:ih/{zoom_factor:.4f}:(iw-ow)*{crop_x_factor:.3f}:(ih-oh)*{crop_y_factor:.3f}"
        )

    vf_steps.extend(
        [
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase",
            f"crop={target_w}:{target_h}",
            "setsar=1",
        ]
    )

    if "color_eq" in tricks:
        vf_steps.append(
            f"eq=brightness={preset.brightness:.4f}:contrast={preset.contrast:.4f}"
            f":saturation={preset.saturation:.4f}:gamma={preset.gamma:.4f}"
        )
    if "color_balance" in tricks:
        if abs(preset.hue_deg) >= 0.2:
            vf_steps.append(f"hue=h={preset.hue_deg:.2f}")
        warm_bias = 0.025 if preset.brightness >= 0 else -0.02
        vf_steps.append(f"colorbalance=rs={warm_bias:.3f}:gs=0.000:bs={-warm_bias:.3f}")
    if "crisp_sharpen" in tricks:
        vf_steps.append("unsharp=5:5:0.65:5:5:0.0")
    if "vignette" in tricks:
        vf_steps.append("vignette=angle=PI/7")
    if "micro_grain" in tricks and preset.grain_strength > 0:
        vf_steps.append(f"noise=alls={int(preset.grain_strength)}:allf=t+u")
    if "micro_fade" in tricks:
        vf_steps.append("fade=t=in:st=0:d=0.12")
    if hook_cfg.enabled and hook_textfile is not None:
        vf_steps.append(_build_hook_drawtext(hook_textfile, font_path, preset, hook_cfg))

    if "subtle_frame" in tricks:
        inner_w = max(720, (int(target_w * 0.95) // 2) * 2)
        inner_h = max(1280, (int(target_h * 0.95) // 2) * 2)
        chain = ",".join(vf_steps)
        filter_complex = (
            f"[0:v]{chain},split=2[bg_src][fg_src];"
            f"[bg_src]scale={target_w}:{target_h},gblur=sigma=18,eq=brightness=-0.06[bg];"
            f"[fg_src]scale={inner_w}:{inner_h}[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[vout]"
        )
        cmd.extend(["-filter_complex", filter_complex, "-map", "[vout]"])
    else:
        cmd.extend(["-vf", ",".join(vf_steps)])

    if transform_cfg.audio_mode == "mute" or not has_audio:
        cmd.append("-an")
    else:
        speed_clamped = max(0.5, min(2.0, preset.speed if "speed_shift" in tricks else 1.0))
        if "subtle_frame" in tricks:
            cmd.extend(["-map", "0:a?"])
        cmd.extend(
            [
                "-af",
                f"atempo={speed_clamped:.4f},loudnorm=I=-16:TP=-1.5:LRA=11",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
            ]
        )

    cmd.extend(
        [
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-c:v",
            "libx264",
            "-preset",
            transform_cfg.video_preset,
            "-crf",
            str(int(transform_cfg.video_crf)),
            "-pix_fmt",
            "yuv420p",
        ]
    )
    if "strip_sei" in tricks:
        cmd.extend(["-bsf:v", "filter_units=remove_types=6"])
    cmd.extend(["-movflags", "+faststart", str(output_path)])
    return cmd


def render_video(
    ffmpeg_bin: str,
    ffprobe_bin: str | None,
    input_path: Path,
    output_path: Path,
    preset: EditPreset,
    hook_text: str,
    transform_cfg: TransformConfig,
    hook_cfg: HookConfig,
    fonts_dir: Path,
) -> dict[str, Any]:
    """Render an edited MP4 cleanly into `output_path` and return probe summary."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    info = probe_video(ffprobe_bin, input_path)
    duration_sec = float(info["duration_sec"])
    has_audio = bool(info["has_audio"])

    wrapped_hook = wrap_hook_lines(hook_text, hook_cfg.max_chars_per_line) if hook_text else ""
    font_path = resolve_vietnamese_font(hook_cfg.font_path, fonts_dir)

    temp_hook_file: Path | None = None
    try:
        if hook_cfg.enabled and wrapped_hook:
            fd, tmp_name = tempfile.mkstemp(prefix="ag2_hook_", suffix=".txt")
            os.close(fd)
            temp_hook_file = Path(tmp_name)
            temp_hook_file.write_text(wrapped_hook, encoding="utf-8")

        cmd = build_ffmpeg_command(
            ffmpeg_bin,
            input_path,
            output_path,
            preset,
            transform_cfg,
            hook_cfg,
            duration_sec=duration_sec,
            has_audio=has_audio,
            hook_textfile=temp_hook_file,
            font_path=font_path,
        )
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not output_path.exists():
            err = proc.stderr.strip() or f"ffmpeg exited with code {proc.returncode}"
            raise RuntimeError(err)

        out_info = probe_video(ffprobe_bin, output_path)
        out_info["size_bytes"] = output_path.stat().st_size
        return out_info
    finally:
        if temp_hook_file is not None:
            temp_hook_file.unlink(missing_ok=True)
