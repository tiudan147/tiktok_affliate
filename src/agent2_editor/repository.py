"""SQLite persistence layer for Agent 2 (Video Editor & QC Feedback)."""

from __future__ import annotations

from pathlib import Path
import re
import sqlite3
import time
from typing import Any

from src.agent2_editor.models import EditStatus, EditedVideoRecord, QcReport

_DAILY_SEQ_RE = re.compile(r"(\d{8})_(\d{2,})(?:\.[^.]+)?$")


def _row_to_edited(row: sqlite3.Row) -> EditedVideoRecord:
    return EditedVideoRecord(
        id=int(row["id"]),
        raw_aweme_id=str(row["raw_aweme_id"]),
        raw_path=str(row["raw_path"]),
        raw_sha256=str(row["raw_sha256"]),
        edited_path=str(row["edited_path"]),
        edited_sha256=str(row["edited_sha256"]),
        status=str(row["status"]),
        preset_id=str(row["preset_id"]),
        hook_text=str(row["hook_text"]),
        audio_mode=str(row["audio_mode"]),
        duration_sec=float(row["duration_sec"]),
        width=int(row["width"]),
        height=int(row["height"]),
        hash_distance=float(row["hash_distance"]),
        ssim_score=float(row["ssim_score"]),
        metadata_clean=bool(row["metadata_clean"]),
        qc_passed=bool(row["qc_passed"]),
        reject_reason=str(row["reject_reason"]),
        created_at=int(row["created_at"]),
        updated_at=int(row["updated_at"]),
        applied_tricks=str(row["applied_tricks"]) if "applied_tricks" in row.keys() else "",
    )


class EditorRepository:
    """Data access for Agent 2 inside shared `data/db/scout.db`."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def list_pending_raw_videos(self, limit: int = 20) -> list[dict[str, Any]]:
        """List DOWNLOADED raw videos from Agent 1 not yet successfully EDITED."""
        rows = self.conn.execute(
            """
            SELECT
                v.aweme_id,
                v.kol_sec_uid,
                COALESCE(NULLIF(k.nickname, ''), v.author_name) AS author_name,
                v.desc,
                v.duration_ms,
                v.width,
                v.height,
                v.digg_count,
                v.collect_count,
                v.score,
                v.local_path,
                v.sha256,
                v.discovered_at,
                ph.hook_text AS custom_hook,
                pt.tricks AS custom_tricks
            FROM videos v
            LEFT JOIN kols k ON v.kol_sec_uid = k.sec_uid
            LEFT JOIN pending_hooks ph ON v.aweme_id = ph.aweme_id
            LEFT JOIN pending_tricks pt ON v.aweme_id = pt.aweme_id
            WHERE v.status = 'DOWNLOADED'
              AND v.local_path != ''
              AND NOT EXISTS (
                  SELECT 1 FROM edited_videos e
                  WHERE e.raw_aweme_id = v.aweme_id
                    AND e.status = 'EDITED'
              )
            ORDER BY v.score DESC, v.discovered_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def resolve_raw_aweme_id(self, target: str) -> str | None:
        cleaned = target.strip()
        if not cleaned:
            return None
        row = self.conn.execute(
            "SELECT aweme_id FROM videos WHERE aweme_id = ? LIMIT 1",
            (cleaned,),
        ).fetchone()
        if row:
            return str(row["aweme_id"])
        fname = Path(cleaned).name
        if fname:
            row = self.conn.execute(
                """
                SELECT aweme_id FROM videos
                WHERE local_path = ? OR local_path LIKE ? OR local_path LIKE ?
                LIMIT 1
                """,
                (cleaned, f"%/{fname}", f"%\\{fname}"),
            ).fetchone()
            if row:
                return str(row["aweme_id"])
        return None

    def set_pending_hook(
        self,
        aweme_id: str,
        hook_text: str,
        *,
        source: str = "openclaw",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        ts = now_ts if now_ts is not None else int(time.time())
        clean_hook = " ".join(hook_text.strip().split())
        if not clean_hook:
            raise ValueError("Hook text must not be empty.")
        self.conn.execute(
            """
            INSERT INTO pending_hooks (aweme_id, hook_text, source, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(aweme_id) DO UPDATE SET
                hook_text = excluded.hook_text,
                source = excluded.source,
                updated_at = excluded.updated_at
            """,
            (aweme_id, clean_hook, source, ts),
        )
        self.conn.commit()
        return {"aweme_id": aweme_id, "hook_text": clean_hook, "source": source}

    def get_pending_hook(self, aweme_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT hook_text FROM pending_hooks WHERE aweme_id = ?",
            (aweme_id,),
        ).fetchone()
        return str(row["hook_text"]) if row and row["hook_text"] else None

    def clear_pending_hook(self, aweme_id: str) -> None:
        self.conn.execute("DELETE FROM pending_hooks WHERE aweme_id = ?", (aweme_id,))
        self.conn.commit()

    def set_pending_tricks(
        self,
        aweme_id: str,
        tricks_csv: str,
        *,
        source: str = "openclaw",
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        ts = now_ts if now_ts is not None else int(time.time())
        clean = ",".join(t.strip() for t in tricks_csv.replace(" ", ",").split(",") if t.strip())
        if not clean:
            self.clear_pending_tricks(aweme_id)
            return {"aweme_id": aweme_id, "tricks": [], "source": source}
        self.conn.execute(
            """
            INSERT INTO pending_tricks (aweme_id, tricks, source, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(aweme_id) DO UPDATE SET
                tricks = excluded.tricks,
                source = excluded.source,
                updated_at = excluded.updated_at
            """,
            (aweme_id, clean, source, ts),
        )
        self.conn.commit()
        return {"aweme_id": aweme_id, "tricks": clean.split(","), "source": source}

    def get_pending_tricks(self, aweme_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT tricks FROM pending_tricks WHERE aweme_id = ?",
            (aweme_id,),
        ).fetchone()
        return str(row["tricks"]) if row and row["tricks"] else None

    def clear_pending_tricks(self, aweme_id: str) -> None:
        self.conn.execute("DELETE FROM pending_tricks WHERE aweme_id = ?", (aweme_id,))
        self.conn.commit()

    def get_next_daily_seq(self, date_prefix: str, edited_dir: Path | None = None) -> int:
        max_seq = 0
        rows = self.conn.execute(
            "SELECT edited_path FROM edited_videos WHERE edited_path LIKE ?",
            (f"%{date_prefix}_%",),
        ).fetchall()
        for row in rows:
            m = _DAILY_SEQ_RE.search(Path(str(row["edited_path"])).name)
            if m and m.group(1) == date_prefix:
                max_seq = max(max_seq, int(m.group(2)))
        if edited_dir is not None and edited_dir.exists():
            for p in edited_dir.glob(f"{date_prefix}_*.mp4"):
                m = _DAILY_SEQ_RE.search(p.name)
                if m and m.group(1) == date_prefix:
                    max_seq = max(max_seq, int(m.group(2)))
        return max_seq + 1

    def get_edited_by_sha256(self, sha256: str) -> EditedVideoRecord | None:
        if not sha256:
            return None
        row = self.conn.execute(
            "SELECT * FROM edited_videos WHERE edited_sha256 = ? AND status = 'EDITED' LIMIT 1",
            (sha256,),
        ).fetchone()
        return _row_to_edited(row) if row else None

    def resolve_edited(self, target: str) -> EditedVideoRecord | None:
        cleaned = target.strip()
        if not cleaned:
            return None
        if cleaned.isdigit():
            row = self.conn.execute(
                "SELECT * FROM edited_videos WHERE id = ? OR raw_aweme_id = ? ORDER BY id DESC LIMIT 1",
                (int(cleaned), cleaned),
            ).fetchone()
            if row:
                return _row_to_edited(row)
        fname = Path(cleaned).name
        if fname:
            row = self.conn.execute(
                """
                SELECT * FROM edited_videos
                WHERE edited_path = ? OR edited_path LIKE ? OR edited_path LIKE ?
                ORDER BY id DESC LIMIT 1
                """,
                (cleaned, f"%/{fname}", f"%\\{fname}"),
            ).fetchone()
            if row:
                return _row_to_edited(row)
        return None

    def record_edited_video(
        self,
        *,
        raw_aweme_id: str,
        raw_path: str,
        raw_sha256: str,
        edited_path: str,
        edited_sha256: str,
        status: str,
        preset_id: str,
        hook_text: str,
        audio_mode: str,
        applied_tricks: str = "",
        qc: QcReport | None = None,
        reject_reason: str = "",
        now_ts: int | None = None,
    ) -> EditedVideoRecord:
        ts = now_ts if now_ts is not None else int(time.time())
        cur = self.conn.execute(
            """
            INSERT INTO edited_videos (
                raw_aweme_id, raw_path, raw_sha256, edited_path, edited_sha256,
                status, preset_id, applied_tricks, hook_text, audio_mode,
                duration_sec, width, height, hash_distance, ssim_score,
                metadata_clean, qc_passed, reject_reason, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                raw_aweme_id,
                raw_path,
                raw_sha256,
                edited_path,
                edited_sha256,
                status,
                preset_id,
                applied_tricks,
                hook_text,
                audio_mode,
                round(qc.duration_sec, 2) if qc else 0.0,
                qc.width if qc else 0,
                qc.height if qc else 0,
                round(qc.mean_hash_distance, 2) if qc else 0.0,
                round(qc.mean_ssim, 4) if qc else 0.0,
                1 if (qc and qc.metadata_clean) else 0,
                1 if (qc and qc.passed) else 0,
                reject_reason,
                ts,
                ts,
            ),
        )
        edited_id = int(cur.lastrowid or 0)
        if status == EditStatus.EDITED:
            if preset_id:
                self._touch_variant("preset", preset_id, ts)
            if hook_text:
                self._touch_variant("hook", hook_text, ts)
            for tid in [t.strip() for t in applied_tricks.split(",") if t.strip()]:
                self._touch_variant("trick", tid, ts)
        self.conn.commit()
        row = self.conn.execute(
            "SELECT * FROM edited_videos WHERE id = ?", (edited_id,)
        ).fetchone()
        assert row is not None
        return _row_to_edited(row)

    def _touch_variant(self, variant_type: str, variant_key: str, ts: int) -> None:
        self.conn.execute(
            """
            INSERT INTO editor_variants (variant_type, variant_key, uses_count, last_used_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(variant_type, variant_key) DO UPDATE SET
                uses_count = uses_count + 1,
                last_used_at = excluded.last_used_at
            """,
            (variant_type, variant_key, ts),
        )

    def penalize_variant(
        self, variant_type: str, variant_key: str, *, penalty: float = 0.35, now_ts: int | None = None
    ) -> None:
        if not variant_key:
            return
        ts = now_ts if now_ts is not None else int(time.time())
        self.conn.execute(
            """
            INSERT INTO editor_variants (variant_type, variant_key, uses_count, reject_count, weight, last_used_at)
            VALUES (?, ?, 1, 1, ?, ?)
            ON CONFLICT(variant_type, variant_key) DO UPDATE SET
                reject_count = reject_count + 1,
                weight = MAX(0.1, ROUND(weight - ?, 3)),
                last_used_at = excluded.last_used_at
            """,
            (variant_type, variant_key, round(max(0.1, 1.0 - penalty), 3), ts, penalty),
        )
        self.conn.commit()

    def mark_edited_rejected(
        self, edited_id: int, reason: str, *, now_ts: int | None = None
    ) -> EditedVideoRecord | None:
        ts = now_ts if now_ts is not None else int(time.time())
        row = self.conn.execute(
            "SELECT * FROM edited_videos WHERE id = ?", (edited_id,)
        ).fetchone()
        if row is None:
            return None
        rec = _row_to_edited(row)
        self.conn.execute(
            """
            UPDATE edited_videos
            SET status = ?, reject_reason = ?, updated_at = ?
            WHERE id = ?
            """,
            (EditStatus.REJECTED_BY_USER, reason, ts, edited_id),
        )
        self.conn.commit()
        if rec.preset_id:
            self.penalize_variant("preset", rec.preset_id, now_ts=ts)
        if rec.hook_text:
            self.penalize_variant("hook", rec.hook_text, now_ts=ts)
        for tid in [t.strip() for t in rec.applied_tricks.split(",") if t.strip()]:
            self.penalize_variant("trick", tid, penalty=0.2, now_ts=ts)
        updated = self.conn.execute(
            "SELECT * FROM edited_videos WHERE id = ?", (edited_id,)
        ).fetchone()
        return _row_to_edited(updated) if updated else None

    def get_variant_stats(self, variant_type: str) -> dict[str, dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM editor_variants WHERE variant_type = ?",
            (variant_type,),
        ).fetchall()
        return {
            str(r["variant_key"]): {
                "uses_count": int(r["uses_count"]),
                "reject_count": int(r["reject_count"]),
                "weight": float(r["weight"]),
                "last_used_at": int(r["last_used_at"]),
            }
            for r in rows
        }

    def list_recent_used(self, limit: int = 5) -> tuple[list[str], list[str]]:
        rows = self.conn.execute(
            """
            SELECT preset_id, hook_text FROM edited_videos
            WHERE status = 'EDITED'
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        presets = [str(r["preset_id"]) for r in rows if r["preset_id"]]
        hooks = [str(r["hook_text"]) for r in rows if r["hook_text"]]
        return presets, hooks

    def list_recent_trick_combos(self, limit: int = 3) -> list[str]:
        rows = self.conn.execute(
            """
            SELECT applied_tricks FROM edited_videos
            WHERE status = 'EDITED' AND applied_tricks != ''
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [str(r["applied_tricks"]) for r in rows if r["applied_tricks"]]

    def start_edit_run(self, mode: str, videos_pending: int, *, now_ts: int | None = None) -> int:
        ts = now_ts if now_ts is not None else int(time.time())
        cur = self.conn.execute(
            "INSERT INTO edit_runs (mode, videos_pending, started_at) VALUES (?, ?, ?)",
            (mode, videos_pending, ts),
        )
        self.conn.commit()
        return int(cur.lastrowid or 0)

    def finish_edit_run(
        self,
        run_id: int,
        *,
        videos_edited: int = 0,
        videos_qc_failed: int = 0,
        videos_failed: int = 0,
        error_message: str = "",
        now_ts: int | None = None,
    ) -> None:
        ts = now_ts if now_ts is not None else int(time.time())
        self.conn.execute(
            """
            UPDATE edit_runs
            SET videos_edited = ?,
                videos_qc_failed = ?,
                videos_failed = ?,
                error_message = ?,
                finished_at = ?
            WHERE id = ?
            """,
            (videos_edited, videos_qc_failed, videos_failed, error_message, ts, run_id),
        )
        self.conn.commit()

    def get_health_summary(self) -> dict[str, Any]:
        status_rows = self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM edited_videos GROUP BY status"
        ).fetchall()
        by_status = {str(r["status"]): int(r["cnt"]) for r in status_rows}
        avg_row = self.conn.execute(
            """
            SELECT AVG(hash_distance) AS avg_hash, AVG(ssim_score) AS avg_ssim
            FROM edited_videos WHERE status = 'EDITED' AND qc_passed = 1
            """
        ).fetchone()
        pending_cnt = self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM videos v
            WHERE v.status = 'DOWNLOADED' AND v.local_path != ''
              AND NOT EXISTS (
                  SELECT 1 FROM edited_videos e
                  WHERE e.raw_aweme_id = v.aweme_id AND e.status = 'EDITED'
              )
            """
        ).fetchone()
        return {
            "edited_by_status": by_status,
            "pending_count": int(pending_cnt["cnt"] or 0) if pending_cnt else 0,
            "avg_hash_distance": round(float(avg_row["avg_hash"] or 0.0), 2) if avg_row else 0.0,
            "avg_ssim_score": round(float(avg_row["avg_ssim"] or 0.0), 4) if avg_row else 0.0,
            "preset_stats": self.get_variant_stats("preset"),
            "trick_stats": self.get_variant_stats("trick"),
            "hook_stats": self.get_variant_stats("hook"),
        }
