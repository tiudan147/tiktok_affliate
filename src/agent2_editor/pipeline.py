"""End-to-end orchestration pipeline for Agent 2 (Video Anti-Reup Editor & QC)."""

from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
import time
from typing import Any, Callable

from src.agent2_editor.config import EditorConfig
from src.agent2_editor.ffmpeg_ops import find_ffmpeg_binaries, render_video
from src.agent2_editor.hook_engine import choose_hook_text, select_transform_preset
from src.agent2_editor.models import EditStatus, QcReport
from src.agent2_editor.qc_evaluator import evaluate_edited_video
from src.agent2_editor.repository import EditorRepository
from src.agent2_editor.tricks import parse_tricks_spec

_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm"}


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


class EditorPipeline:
    """Processes raw Agent 1 videos into clean anti-reup TikTok outputs."""

    def __init__(
        self,
        cfg: EditorConfig,
        repo: EditorRepository,
        *,
        config_path: Path | None = None,
        render_fn: Callable[..., dict[str, Any]] | None = None,
        qc_fn: Callable[..., QcReport] | None = None,
        binary_finder: Callable[[], tuple[str | None, str | None]] | None = None,
    ) -> None:
        self.cfg = cfg
        self.repo = repo
        self.config_path = config_path
        self._render_fn = render_fn or render_video
        self._qc_fn = qc_fn or evaluate_edited_video
        self._binary_finder = binary_finder or find_ffmpeg_binaries

    def process_reject_edited_folder(self, *, now_ts: int | None = None) -> dict[str, Any]:
        """Consume videos dropped in `data/0_reject_edited/` and penalize their preset/hook."""
        ts = now_ts if now_ts is not None else int(time.time())
        rej_dir = self.cfg.workflow.reject_edited_dir
        rej_dir.mkdir(parents=True, exist_ok=True)

        processed: list[dict[str, Any]] = []
        unresolved: list[str] = []

        for path in sorted(rej_dir.iterdir()):
            if not path.is_file() or path.name == ".gitkeep":
                continue
            if path.suffix.lower() not in _VIDEO_EXTS:
                continue

            rec = self.repo.resolve_edited(path.name) or self.repo.resolve_edited(path.stem)
            if rec is None:
                unresolved.append(path.name)
                continue

            updated = self.repo.mark_edited_rejected(
                rec.id, reason="drop_folder_reject_edited", now_ts=ts
            )
            path.unlink(missing_ok=True)
            if rec.edited_path:
                Path(rec.edited_path).unlink(missing_ok=True)
            processed.append(
                {
                    "edited_id": rec.id,
                    "raw_aweme_id": rec.raw_aweme_id,
                    "filename": path.name,
                    "preset_id": rec.preset_id,
                    "hook_text": rec.hook_text,
                    "status": updated.status if updated else EditStatus.REJECTED_BY_USER,
                }
            )

        return {
            "processed_count": len(processed),
            "rejected_videos": processed,
            "unresolved_files": unresolved,
        }

    def reject_edited(
        self,
        target: str,
        *,
        reason: str = "manual_reject",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Reject an edited video by DB id, filename, or raw aweme_id and penalize its variant."""
        ts = now_ts if now_ts is not None else int(time.time())
        rec = self.repo.resolve_edited(target)
        if rec is None:
            raise ValueError(f"Khong tim thay video da edit tu '{target}'.")

        updated = self.repo.mark_edited_rejected(rec.id, reason=reason, now_ts=ts)
        removed_file = False
        if rec.edited_path:
            p = Path(rec.edited_path)
            if p.exists():
                p.unlink(missing_ok=True)
                removed_file = True
        return {
            "rejected": True,
            "edited_id": rec.id,
            "raw_aweme_id": rec.raw_aweme_id,
            "preset_id": rec.preset_id,
            "hook_text": rec.hook_text,
            "reason": reason,
            "removed_file": removed_file,
            "status": updated.status if updated else EditStatus.REJECTED_BY_USER,
        }

    def set_hook(self, target: str, hook_text: str, *, source: str = "openclaw") -> dict[str, Any]:
        aweme_id = self.repo.resolve_raw_aweme_id(target) or target.strip()
        if not aweme_id:
            raise ValueError(f"Khong tim thay video goc tu '{target}'.")
        return self.repo.set_pending_hook(aweme_id, hook_text, source=source)

    def set_tricks(
        self, target: str, tricks_spec: str, *, source: str = "openclaw"
    ) -> dict[str, Any]:
        """Assign an explicit trick combo (e.g. 'hflip,asym_crop,crisp_sharpen,strip_sei') or 'auto'."""
        aweme_id = self.repo.resolve_raw_aweme_id(target) or target.strip()
        if not aweme_id:
            raise ValueError(f"Khong tim thay video goc tu '{target}'.")
        cleaned_raw = tricks_spec.strip().lower()
        if cleaned_raw in ("", "auto", "reset", "clear"):
            self.repo.clear_pending_tricks(aweme_id)
            return {"aweme_id": aweme_id, "tricks": [], "mode": "auto"}
        validated = parse_tricks_spec(tricks_spec)
        res = self.repo.set_pending_tricks(aweme_id, ",".join(validated), source=source)
        res["mode"] = "custom"
        return res

    def _resolve_output_path(self, edited_dir: Path, raw_path: Path, aweme_id: str) -> Path:
        """Keep edited filename 1:1 matching `1_raw` stem unless claimed by another aweme_id."""
        candidate = edited_dir / f"{raw_path.stem}.mp4"
        conflict = self.repo.conn.execute(
            """
            SELECT raw_aweme_id FROM edited_videos
            WHERE status = 'EDITED'
              AND raw_aweme_id != ?
              AND (edited_path = ? OR edited_path LIKE ? OR edited_path LIKE ?)
            LIMIT 1
            """,
            (aweme_id, str(candidate), f"%/{candidate.name}", f"%\\{candidate.name}"),
        ).fetchone()
        if conflict is None:
            return candidate
        suffix = aweme_id[-4:] if aweme_id else str(int(time.time()) % 10000)
        return edited_dir / f"{raw_path.stem}_{suffix}.mp4"

    def _cleanup_old_raw(self, now_ts: int) -> int:
        days = int(self.cfg.workflow.raw_retention_days or 0)
        if days <= 0:
            return 0
        cutoff = now_ts - days * 86400
        rows = self.repo.conn.execute(
            """
            SELECT e.raw_path FROM edited_videos e
            WHERE e.status = 'EDITED' AND e.created_at <= ? AND e.raw_path != ''
            """,
            (cutoff,),
        ).fetchall()
        removed = 0
        for row in rows:
            p = Path(str(row["raw_path"]))
            if p.exists() and p.is_file():
                p.unlink(missing_ok=True)
                removed += 1
        return removed

    def run_batch(
        self,
        *,
        limit: int | None = None,
        dry_run: bool = False,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        """Process reject-folder feedback, transform pending raw videos, and verify Tier-1 QC."""
        ts = now_ts if now_ts is not None else int(time.time())
        reject_res = self.process_reject_edited_folder(now_ts=ts)

        eff_limit = max(
            1, int(limit if limit is not None else self.cfg.workflow.max_videos_per_run)
        )
        raw_candidates = self.repo.list_pending_raw_videos(limit=eff_limit * 2)
        pending: list[dict[str, Any]] = []
        missing_raw: list[str] = []
        for row in raw_candidates:
            lp = Path(str(row.get("local_path") or ""))
            if lp.is_file():
                pending.append(row)
                if len(pending) >= eff_limit:
                    break
            else:
                missing_raw.append(str(row.get("aweme_id") or ""))

        run_id = 0 if dry_run else self.repo.start_edit_run("batch", len(pending), now_ts=ts)
        edited_items: list[dict[str, Any]] = []
        qc_failed_items: list[dict[str, Any]] = []
        failed_items: list[dict[str, Any]] = []
        dry_run_plan: list[dict[str, Any]] = []

        try:
            ffmpeg_bin, ffprobe_bin = (None, None)
            if not dry_run and pending:
                ffmpeg_bin, ffprobe_bin = self._binary_finder()
                if not ffmpeg_bin:
                    raise RuntimeError(
                        "Chua tim thay ffmpeg tren may. Hay cai Gyan.FFmpeg hoac them vao PATH."
                    )

            edited_dir = self.cfg.workflow.edited_dir
            edited_dir.mkdir(parents=True, exist_ok=True)

            for row in pending:
                aweme_id = str(row["aweme_id"])
                raw_path = Path(str(row["local_path"]))
                raw_sha256 = str(row.get("sha256") or "") or _file_sha256(raw_path)

                recent_presets, recent_hooks = self.repo.list_recent_used(limit=3)
                recent_combos = self.repo.list_recent_trick_combos(limit=3)
                preset_stats = self.repo.get_variant_stats("preset")
                trick_stats = self.repo.get_variant_stats("trick")
                hook_stats = self.repo.get_variant_stats("hook")
                custom_hook = row.get("custom_hook") or self.repo.get_pending_hook(aweme_id)
                custom_tricks = row.get("custom_tricks") or self.repo.get_pending_tricks(aweme_id)

                if self.cfg.hook.enabled:
                    hook_text, hook_source = choose_hook_text(
                        self.cfg.hook.templates,
                        hook_stats,
                        custom_hook=custom_hook,
                        recent_hooks=recent_hooks,
                    )
                else:
                    hook_text, hook_source = "", "disabled"

                preset = select_transform_preset(
                    self.cfg.transform,
                    preset_stats,
                    trick_stats=trick_stats,
                    custom_tricks=custom_tricks,
                    recent_presets=recent_presets,
                    recent_combos=recent_combos,
                    boost_intensity=False,
                )

                if dry_run:
                    dry_run_plan.append(
                        {
                            "raw_aweme_id": aweme_id,
                            "raw_path": str(raw_path),
                            "preset_id": preset.preset_id,
                            "applied_tricks": list(preset.applied_tricks),
                            "hook_text": hook_text,
                            "hook_source": hook_source,
                            "speed": preset.speed,
                            "zoom_pct": preset.zoom_pct,
                        }
                    )
                    continue

                out_path = self._resolve_output_path(edited_dir, raw_path, aweme_id)

                try:
                    assert ffmpeg_bin is not None
                    self._render_fn(
                        ffmpeg_bin,
                        ffprobe_bin,
                        raw_path,
                        out_path,
                        preset,
                        hook_text,
                        self.cfg.transform,
                        self.cfg.hook,
                        self.cfg.workflow.fonts_dir,
                    )
                    qc_kwargs: dict[str, Any] = {"ffprobe_bin": ffprobe_bin}
                    if self._qc_fn is evaluate_edited_video:
                        qc_kwargs["hflipped"] = "hflip" in preset.applied_tricks
                    qc = self._qc_fn(
                        raw_path,
                        out_path,
                        self.cfg.qc,
                        **qc_kwargs,
                    )
                    if (
                        not qc.passed
                        and self.cfg.qc.retry_on_low_hash
                        and any(r.startswith("low_hash_distance") for r in qc.reasons)
                    ):
                        preset = select_transform_preset(
                            self.cfg.transform,
                            preset_stats,
                            trick_stats=trick_stats,
                            custom_tricks=custom_tricks,
                            recent_presets=recent_presets,
                            recent_combos=recent_combos,
                            boost_intensity=True,
                        )
                        self._render_fn(
                            ffmpeg_bin,
                            ffprobe_bin,
                            raw_path,
                            out_path,
                            preset,
                            hook_text,
                            self.cfg.transform,
                            self.cfg.hook,
                            self.cfg.workflow.fonts_dir,
                        )
                        qc_kwargs_retry: dict[str, Any] = {"ffprobe_bin": ffprobe_bin}
                        if self._qc_fn is evaluate_edited_video:
                            qc_kwargs_retry["hflipped"] = "hflip" in preset.applied_tricks
                        qc = self._qc_fn(
                            raw_path,
                            out_path,
                            self.cfg.qc,
                            **qc_kwargs_retry,
                        )

                    if not qc.passed:
                        out_path.unlink(missing_ok=True)
                        rec = self.repo.record_edited_video(
                            raw_aweme_id=aweme_id,
                            raw_path=str(raw_path),
                            raw_sha256=raw_sha256,
                            edited_path="",
                            edited_sha256="",
                            status=EditStatus.QC_FAILED,
                            preset_id=preset.preset_id,
                            hook_text=hook_text,
                            audio_mode=self.cfg.transform.audio_mode,
                            applied_tricks=",".join(preset.applied_tricks),
                            qc=qc,
                            reject_reason="; ".join(qc.reasons),
                            now_ts=ts,
                        )
                        qc_failed_items.append(
                            {
                                "edited_id": rec.id,
                                "raw_aweme_id": aweme_id,
                                "raw_path": str(raw_path),
                                "preset_id": preset.preset_id,
                                "applied_tricks": list(preset.applied_tricks),
                                "reasons": qc.reasons,
                                "qc": qc.to_dict(),
                            }
                        )
                        continue

                    out_sha256 = _file_sha256(out_path)
                    rec = self.repo.record_edited_video(
                        raw_aweme_id=aweme_id,
                        raw_path=str(raw_path),
                        raw_sha256=raw_sha256,
                        edited_path=str(out_path),
                        edited_sha256=out_sha256,
                        status=EditStatus.EDITED,
                        preset_id=preset.preset_id,
                        hook_text=hook_text,
                        audio_mode=self.cfg.transform.audio_mode,
                        applied_tricks=",".join(preset.applied_tricks),
                        qc=qc,
                        now_ts=ts,
                    )
                    self.repo.clear_pending_hook(aweme_id)
                    self.repo.clear_pending_tricks(aweme_id)
                    if not self.cfg.workflow.keep_raw_after_edit:
                        raw_path.unlink(missing_ok=True)

                    edited_items.append(
                        {
                            "edited_id": rec.id,
                            "raw_aweme_id": aweme_id,
                            "raw_path": str(raw_path),
                            "edited_path": str(out_path),
                            "size_bytes": out_path.stat().st_size if out_path.exists() else 0,
                            "preset_id": preset.preset_id,
                            "applied_tricks": list(preset.applied_tricks),
                            "hook_text": hook_text,
                            "hook_source": hook_source,
                            "audio_mode": self.cfg.transform.audio_mode,
                            "qc": qc.to_dict(),
                        }
                    )
                except Exception as exc:
                    out_path.unlink(missing_ok=True)
                    rec = self.repo.record_edited_video(
                        raw_aweme_id=aweme_id,
                        raw_path=str(raw_path),
                        raw_sha256=raw_sha256,
                        edited_path="",
                        edited_sha256="",
                        status=EditStatus.FAILED,
                        preset_id=preset.preset_id,
                        hook_text=hook_text,
                        audio_mode=self.cfg.transform.audio_mode,
                        reject_reason=str(exc),
                        now_ts=ts,
                    )
                    failed_items.append(
                        {
                            "edited_id": rec.id,
                            "raw_aweme_id": aweme_id,
                            "raw_path": str(raw_path),
                            "error": str(exc),
                        }
                    )

            raw_cleaned = 0 if dry_run else self._cleanup_old_raw(ts)
            if run_id:
                self.repo.finish_edit_run(
                    run_id,
                    videos_edited=len(edited_items),
                    videos_qc_failed=len(qc_failed_items),
                    videos_failed=len(failed_items),
                    now_ts=ts,
                )

            return {
                "run_id": run_id,
                "dry_run": dry_run,
                "reject_folder": reject_res,
                "pending_count": len(pending),
                "missing_raw_ids": missing_raw,
                "edited_count": len(edited_items),
                "qc_failed_count": len(qc_failed_items),
                "failed_count": len(failed_items),
                "raw_cleaned_count": raw_cleaned,
                "audio_mode": self.cfg.transform.audio_mode,
                "edited": edited_items,
                "qc_failed": qc_failed_items,
                "failed": failed_items,
                "dry_run_plan": dry_run_plan,
            }
        except Exception as exc:
            if run_id:
                self.repo.finish_edit_run(
                    run_id,
                    videos_edited=len(edited_items),
                    videos_qc_failed=len(qc_failed_items),
                    videos_failed=len(failed_items) + 1,
                    error_message=str(exc),
                    now_ts=ts,
                )
            raise
