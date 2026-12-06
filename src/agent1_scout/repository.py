"""SQLite repository for KOLs, discovered videos, and scout runs."""

from __future__ import annotations

from pathlib import Path
import re
import sqlite3
import time
from typing import Sequence

from src.agent1_scout.models import KolRecord, KolStatus, VideoMetadata, VideoStatus

_FILENAME_AWEME_RE = re.compile(r"(?:^|_)(\d{5,25})(?:\.[^.]+)?$")


def extract_aweme_id_from_target(target: str) -> str | None:
    """Extract numeric aweme_id from a bare ID, filename, or file path."""
    cleaned = target.strip()
    if cleaned.isdigit():
        return cleaned
    match = _FILENAME_AWEME_RE.search(cleaned)
    return match.group(1) if match else None


def _row_to_kol(row: sqlite3.Row) -> KolRecord:
    keys = row.keys()
    return KolRecord(
        sec_uid=row["sec_uid"],
        nickname=row["nickname"],
        profile_url=row["profile_url"],
        niche=row["niche"],
        status=row["status"],
        source=row["source"],
        trust_score=float(row["trust_score"]),
        accepted_count=int(row["accepted_count"]),
        rejected_count=int(row["rejected_count"]),
        consecutive_bad_runs=int(row["consecutive_bad_runs"]),
        last_video_time=int(row["last_video_time"]),
        last_checked_at=int(row["last_checked_at"]),
        created_at=int(row["created_at"]),
        updated_at=int(row["updated_at"]),
        note=row["note"],
        follower_count=int(row["follower_count"]) if "follower_count" in keys else 0,
        initial_credibility=float(row["initial_credibility"]) if "initial_credibility" in keys else 0.0,
        credibility_tier=str(row["credibility_tier"] or "") if "credibility_tier" in keys else "",
        paused_until=int(row["paused_until"]) if "paused_until" in keys else 0,
        resume_status=str(row["resume_status"] or "") if "resume_status" in keys else "",
    )


class ScoutRepository:
    """Persistence layer over `data/db/scout.db`."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def get_kol(self, sec_uid: str) -> KolRecord | None:
        row = self.conn.execute(
            "SELECT * FROM kols WHERE sec_uid = ?", (sec_uid,)
        ).fetchone()
        return _row_to_kol(row) if row else None

    def resolve_kol(self, query: str) -> tuple[KolRecord | None, str, str]:
        """Resolve a KOL by sec_uid, video aweme_id/file path, or nickname.

        Returns (kol_record_or_none, resolved_sec_uid, resolved_nickname).
        """
        cleaned = query.strip()
        if not cleaned:
            return None, "", ""

        # 1. Direct sec_uid
        by_uid = self.get_kol(cleaned)
        if by_uid is not None:
            return by_uid, by_uid.sec_uid, by_uid.nickname

        # 2. Match saved filename/local_path (e.g. 06122026_01.mp4) or aweme_id
        fname = Path(cleaned).name
        if fname:
            by_file = self.conn.execute(
                """
                SELECT kol_sec_uid, author_name FROM videos
                WHERE local_path = ? OR local_path LIKE ? OR local_path LIKE ?
                LIMIT 1
                """,
                (cleaned, f"%/{fname}", f"%\\{fname}"),
            ).fetchone()
            if by_file and by_file["kol_sec_uid"]:
                sec_uid = str(by_file["kol_sec_uid"])
                kol = self.get_kol(sec_uid)
                return kol, sec_uid, str(by_file["author_name"] or "")

        aweme_id = extract_aweme_id_from_target(cleaned)
        if aweme_id:
            vrow = self.conn.execute(
                "SELECT kol_sec_uid, author_name FROM videos WHERE aweme_id = ? LIMIT 1",
                (aweme_id,),
            ).fetchone()
            if vrow and vrow["kol_sec_uid"]:
                sec_uid = str(vrow["kol_sec_uid"])
                kol = self.get_kol(sec_uid)
                return kol, sec_uid, str(vrow["author_name"] or "")

        # 3. Exact nickname (case-insensitive)
        exact = self.conn.execute(
            "SELECT * FROM kols WHERE LOWER(nickname) = LOWER(?) LIMIT 1",
            (cleaned,),
        ).fetchone()
        if exact:
            rec = _row_to_kol(exact)
            return rec, rec.sec_uid, rec.nickname

        # 4. Substring nickname match
        partial = self.conn.execute(
            "SELECT * FROM kols WHERE nickname LIKE ? ORDER BY trust_score DESC LIMIT 1",
            (f"%{cleaned}%",),
        ).fetchone()
        if partial:
            rec = _row_to_kol(partial)
            return rec, rec.sec_uid, rec.nickname

        return None, "", ""

    def find_video_by_target(self, query: str) -> dict | None:
        """Locate a video record by file path, filename, or numeric aweme_id."""
        cleaned = query.strip()
        if not cleaned:
            return None
        fname = Path(cleaned).name
        if fname:
            row = self.conn.execute(
                """
                SELECT * FROM videos
                WHERE local_path = ? OR local_path LIKE ? OR local_path LIKE ?
                LIMIT 1
                """,
                (cleaned, f"%/{fname}", f"%\\{fname}"),
            ).fetchone()
            if row is not None:
                return dict(row)

        aweme_id = extract_aweme_id_from_target(cleaned)
        if aweme_id:
            row = self.conn.execute(
                "SELECT * FROM videos WHERE aweme_id = ? LIMIT 1",
                (aweme_id,),
            ).fetchone()
            if row is not None:
                return dict(row)
        return None

    def upsert_kol(
        self,
        sec_uid: str,
        nickname: str = "",
        profile_url: str = "",
        niche: str = "fashion",
        status: str = KolStatus.TRIAL,
        source: str = "manual",
        note: str = "",
        now_ts: int | None = None,
    ) -> tuple[KolRecord, bool]:
        """Insert a new KOL or refresh its metadata without overriding inactive status."""
        ts = now_ts if now_ts is not None else int(time.time())
        existing = self.get_kol(sec_uid)
        clean_profile = profile_url or f"https://www.douyin.com/user/{sec_uid}"

        if existing is None:
            self.conn.execute(
                """
                INSERT INTO kols (
                    sec_uid, nickname, profile_url, niche, status, source,
                    trust_score, created_at, updated_at, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sec_uid,
                    nickname,
                    clean_profile,
                    niche,
                    status,
                    source,
                    65.0 if status == KolStatus.TRUSTED else 50.0,
                    ts,
                    ts,
                    note,
                ),
            )
            self.conn.commit()
            created = self.get_kol(sec_uid)
            assert created is not None
            return created, True

        new_nickname = nickname or existing.nickname
        new_profile = profile_url or existing.profile_url
        new_note = note or existing.note
        self.conn.execute(
            """
            UPDATE kols
            SET nickname = ?, profile_url = ?, note = ?, updated_at = ?
            WHERE sec_uid = ?
            """,
            (new_nickname, new_profile, new_note, ts, sec_uid),
        )
        self.conn.commit()
        updated = self.get_kol(sec_uid)
        assert updated is not None
        return updated, False

    def update_kol_metrics(
        self,
        sec_uid: str,
        *,
        status: str,
        trust_score: float,
        accepted_count: int,
        rejected_count: int,
        consecutive_bad_runs: int,
        last_video_time: int,
        last_checked_at: int,
        note: str = "",
    ) -> None:
        self.conn.execute(
            """
            UPDATE kols
            SET status = ?,
                trust_score = ?,
                accepted_count = ?,
                rejected_count = ?,
                consecutive_bad_runs = ?,
                last_video_time = ?,
                last_checked_at = ?,
                updated_at = ?,
                note = CASE WHEN ? != '' THEN ? ELSE note END
            WHERE sec_uid = ?
            """,
            (
                status,
                round(trust_score, 2),
                accepted_count,
                rejected_count,
                consecutive_bad_runs,
                last_video_time,
                last_checked_at,
                last_checked_at,
                note,
                note,
                sec_uid,
            ),
        )
        self.conn.commit()

    def update_kol_credibility(
        self,
        sec_uid: str,
        *,
        initial_credibility: float,
        credibility_tier: str,
        follower_count: int = 0,
    ) -> None:
        self.conn.execute(
            """
            UPDATE kols
            SET initial_credibility = ?,
                credibility_tier = ?,
                follower_count = CASE WHEN ? > 0 THEN ? ELSE follower_count END
            WHERE sec_uid = ?
            """,
            (round(initial_credibility, 2), credibility_tier, follower_count, follower_count, sec_uid),
        )
        self.conn.commit()

    def set_kol_status(
        self,
        sec_uid: str,
        status: str,
        note: str = "",
        *,
        trust_score: float | None = None,
    ) -> bool:
        ts = int(time.time())
        if trust_score is not None:
            cur = self.conn.execute(
                """
                UPDATE kols
                SET status = ?,
                    trust_score = ?,
                    updated_at = ?,
                    note = CASE WHEN ? != '' THEN ? ELSE note END
                WHERE sec_uid = ?
                """,
                (status, round(trust_score, 2), ts, note, note, sec_uid),
            )
        else:
            cur = self.conn.execute(
                """
                UPDATE kols
                SET status = ?,
                    updated_at = ?,
                    note = CASE WHEN ? != '' THEN ? ELSE note END
                WHERE sec_uid = ?
                """,
                (status, ts, note, note, sec_uid),
            )
        self.conn.commit()
        return cur.rowcount > 0

    def pause_kol(
        self,
        sec_uid: str,
        *,
        days: int = 7,
        reason: str = "manual_pause",
        now_ts: int | None = None,
    ) -> KolRecord | None:
        """Temporarily pause an active KOL without banning or deleting its downloaded files."""
        kol = self.get_kol(sec_uid)
        if kol is None:
            return None
        ts = now_ts if now_ts is not None else int(time.time())
        prev_status = (
            kol.resume_status
            if kol.status == KolStatus.PAUSED and kol.resume_status
            else (kol.status if kol.status != KolStatus.INACTIVE else KolStatus.TRIAL)
        )
        paused_until = (ts + days * 86400) if days > 0 else 0
        self.conn.execute(
            """
            UPDATE kols
            SET status = ?,
                resume_status = ?,
                paused_until = ?,
                updated_at = ?,
                note = ?
            WHERE sec_uid = ?
            """,
            (KolStatus.PAUSED, prev_status, paused_until, ts, reason or "manual_pause", sec_uid),
        )
        self.conn.commit()
        return self.get_kol(sec_uid)

    def resume_kol(self, sec_uid: str, *, now_ts: int | None = None) -> KolRecord | None:
        """Resume a paused KOL back to its previous status (`TRUSTED`/`TRIAL`)."""
        kol = self.get_kol(sec_uid)
        if kol is None:
            return None
        ts = now_ts if now_ts is not None else int(time.time())
        target_status = (
            kol.resume_status
            if kol.resume_status in (KolStatus.TRUSTED, KolStatus.TRIAL, KolStatus.DOWNGRADED)
            else KolStatus.TRIAL
        )
        self.conn.execute(
            """
            UPDATE kols
            SET status = ?,
                resume_status = '',
                paused_until = 0,
                updated_at = ?,
                note = 'manual_resume'
            WHERE sec_uid = ?
            """,
            (target_status, ts, sec_uid),
        )
        self.conn.commit()
        return self.get_kol(sec_uid)

    def unpause_expired_kols(self, now_ts: int | None = None) -> list[dict]:
        """Auto-resume PAUSED KOLs whose snooze duration (`paused_until`) has elapsed."""
        ts = now_ts if now_ts is not None else int(time.time())
        rows = self.conn.execute(
            """
            SELECT sec_uid, nickname, resume_status
            FROM kols
            WHERE status = ? AND paused_until > 0 AND paused_until <= ?
            """,
            (KolStatus.PAUSED, ts),
        ).fetchall()
        resumed: list[dict] = []
        for row in rows:
            target = (
                str(row["resume_status"])
                if row["resume_status"] in (KolStatus.TRUSTED, KolStatus.TRIAL, KolStatus.DOWNGRADED)
                else KolStatus.TRIAL
            )
            self.conn.execute(
                """
                UPDATE kols
                SET status = ?,
                    resume_status = '',
                    paused_until = 0,
                    updated_at = ?,
                    note = 'auto_resumed'
                WHERE sec_uid = ?
                """,
                (target, ts, row["sec_uid"]),
            )
            resumed.append(
                {"sec_uid": row["sec_uid"], "nickname": row["nickname"], "status": target}
            )
        if resumed:
            self.conn.commit()
        return resumed

    def reward_clean_trusted_kols(
        self, *, exclude_sec_uid: str = "", points: float = 3.0
    ) -> int:
        """Boost trust_score of mistake-free TRUSTED KOLs whenever a bad KOL is banned."""
        ts = int(time.time())
        cur = self.conn.execute(
            """
            UPDATE kols
            SET trust_score = MIN(100.0, trust_score + ?),
                updated_at = ?
            WHERE status = ?
              AND consecutive_bad_runs = 0
              AND sec_uid != ?
            """,
            (points, ts, KolStatus.TRUSTED, exclude_sec_uid),
        )
        self.conn.commit()
        return cur.rowcount

    def get_boost_keyword_weights(self) -> dict[str, float]:
        rows = self.conn.execute(
            "SELECT keyword, weight FROM boost_keyword_weights"
        ).fetchall()
        return {str(r["keyword"]).lower(): float(r["weight"]) for r in rows}

    def update_boost_keyword_weights(
        self, keywords: Sequence[str], *, is_good: bool, now_ts: int | None = None
    ) -> dict[str, float]:
        """Reward boost keywords seen on clean videos; penalize ones letting bad videos slip."""
        ts = now_ts if now_ts is not None else int(time.time())
        updated: dict[str, float] = {}
        for raw_kw in keywords:
            kw = raw_kw.strip().lower()
            if not kw:
                continue
            if is_good:
                self.conn.execute(
                    """
                    INSERT INTO boost_keyword_weights (keyword, clean_hits, bad_hits, weight, updated_at)
                    VALUES (?, 1, 0, 1.05, ?)
                    ON CONFLICT(keyword) DO UPDATE SET
                        clean_hits = boost_keyword_weights.clean_hits + 1,
                        weight = MIN(1.5, boost_keyword_weights.weight + 0.05),
                        updated_at = excluded.updated_at
                    """,
                    (kw, ts),
                )
            else:
                self.conn.execute(
                    """
                    INSERT INTO boost_keyword_weights (keyword, clean_hits, bad_hits, weight, updated_at)
                    VALUES (?, 0, 1, 0.8, ?)
                    ON CONFLICT(keyword) DO UPDATE SET
                        bad_hits = boost_keyword_weights.bad_hits + 1,
                        weight = MAX(0.3, boost_keyword_weights.weight - 0.2),
                        updated_at = excluded.updated_at
                    """,
                    (kw, ts),
                )
            row = self.conn.execute(
                "SELECT weight FROM boost_keyword_weights WHERE keyword = ?", (kw,)
            ).fetchone()
            if row:
                updated[kw] = round(float(row["weight"]), 2)
        self.conn.commit()
        return updated

    def penalize_and_reward_keywords(
        self,
        bad_source: str,
        configured_keywords: Sequence[str],
        *,
        penalty: float = 15.0,
        reward: float = 5.0,
    ) -> dict:
        """Penalize the keyword behind a banned KOL while rewarding mistake-free active keywords."""
        penalized_kw = bad_source[7:] if bad_source.startswith("search:") else ""
        if penalized_kw:
            self.conn.execute(
                """
                INSERT INTO keyword_runs (keyword, status, ban_count, quality_points)
                VALUES (?, 'TRIAL', 1, ?)
                ON CONFLICT(keyword) DO UPDATE SET
                    ban_count = keyword_runs.ban_count + 1,
                    quality_points = keyword_runs.quality_points - ?
                """,
                (penalized_kw, -penalty, penalty),
            )

        rewarded_kws: list[str] = []
        for kw in configured_keywords:
            if not kw or kw == penalized_kw:
                continue
            row = self.conn.execute(
                "SELECT ban_count FROM keyword_runs WHERE keyword = ?", (kw,)
            ).fetchone()
            if row is not None and int(row["ban_count"] or 0) > 0:
                continue
            self.conn.execute(
                """
                INSERT INTO keyword_runs (keyword, status, quality_points)
                VALUES (?, 'TRIAL', ?)
                ON CONFLICT(keyword) DO UPDATE SET
                    quality_points = keyword_runs.quality_points + ?
                """,
                (kw, reward, reward),
            )
            rewarded_kws.append(kw)

        self.conn.commit()
        return {
            "penalized_keyword": penalized_kw,
            "rewarded_keywords": rewarded_kws,
        }

    def delete_kol(self, sec_uid: str) -> bool:
        cur = self.conn.execute("DELETE FROM kols WHERE sec_uid = ?", (sec_uid,))
        self.conn.commit()
        return cur.rowcount > 0

    def pause_kol(
        self,
        sec_uid: str,
        *,
        days: int = 7,
        reason: str = "manual_pause",
        now_ts: int | None = None,
    ) -> KolRecord | None:
        """Temporarily pause an active KOL without banning or deleting its downloaded files."""
        kol = self.get_kol(sec_uid)
        if kol is None:
            return None
        ts = now_ts if now_ts is not None else int(time.time())
        prev_status = (
            kol.resume_status
            if kol.status == KolStatus.PAUSED and kol.resume_status
            else (kol.status if kol.status != KolStatus.INACTIVE else KolStatus.TRIAL)
        )
        paused_until = (ts + days * 86400) if days > 0 else 0
        self.conn.execute(
            """
            UPDATE kols
            SET status = ?,
                resume_status = ?,
                paused_until = ?,
                updated_at = ?,
                note = ?
            WHERE sec_uid = ?
            """,
            (KolStatus.PAUSED, prev_status, paused_until, ts, reason or "manual_pause", sec_uid),
        )
        self.conn.commit()
        return self.get_kol(sec_uid)

    def resume_kol(self, sec_uid: str, *, now_ts: int | None = None) -> KolRecord | None:
        """Resume a paused KOL back to its previous status (`TRUSTED`/`TRIAL`)."""
        kol = self.get_kol(sec_uid)
        if kol is None:
            return None
        ts = now_ts if now_ts is not None else int(time.time())
        target_status = (
            kol.resume_status
            if kol.resume_status in (KolStatus.TRUSTED, KolStatus.TRIAL, KolStatus.DOWNGRADED)
            else KolStatus.TRIAL
        )
        self.conn.execute(
            """
            UPDATE kols
            SET status = ?,
                resume_status = '',
                paused_until = 0,
                updated_at = ?,
                note = 'manual_resume'
            WHERE sec_uid = ?
            """,
            (target_status, ts, sec_uid),
        )
        self.conn.commit()
        return self.get_kol(sec_uid)

    def unpause_expired_kols(self, now_ts: int | None = None) -> list[dict]:
        """Auto-resume PAUSED KOLs whose snooze duration (`paused_until`) has elapsed."""
        ts = now_ts if now_ts is not None else int(time.time())
        rows = self.conn.execute(
            """
            SELECT sec_uid, nickname, resume_status
            FROM kols
            WHERE status = ? AND paused_until > 0 AND paused_until <= ?
            """,
            (KolStatus.PAUSED, ts),
        ).fetchall()
        resumed: list[dict] = []
        for row in rows:
            target = (
                str(row["resume_status"])
                if row["resume_status"] in (KolStatus.TRUSTED, KolStatus.TRIAL, KolStatus.DOWNGRADED)
                else KolStatus.TRIAL
            )
            self.conn.execute(
                """
                UPDATE kols
                SET status = ?,
                    resume_status = '',
                    paused_until = 0,
                    updated_at = ?,
                    note = 'auto_resumed'
                WHERE sec_uid = ?
                """,
                (target, ts, row["sec_uid"]),
            )
            resumed.append(
                {"sec_uid": row["sec_uid"], "nickname": row["nickname"], "status": target}
            )
        if resumed:
            self.conn.commit()
        return resumed

    def list_kols(self, statuses: Sequence[str] | None = None) -> list[KolRecord]:
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            rows = self.conn.execute(
                f"SELECT * FROM kols WHERE status IN ({placeholders}) ORDER BY trust_score DESC, updated_at DESC",
                tuple(statuses),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM kols ORDER BY trust_score DESC, updated_at DESC"
            ).fetchall()
        return [_row_to_kol(r) for r in rows]

    def get_seconds_until_next_due(
        self,
        *,
        normal_cooldown_sec: int,
        downgraded_cooldown_sec: int,
        now_ts: int | None = None,
    ) -> int:
        """Return seconds until the next active KOL is due for scan, or 0 if none exist."""
        ts = now_ts if now_ts is not None else int(time.time())
        rows = self.conn.execute(
            "SELECT status, last_checked_at FROM kols WHERE status IN (?, ?, ?)",
            (KolStatus.TRUSTED, KolStatus.TRIAL, KolStatus.DOWNGRADED),
        ).fetchall()
        waits: list[int] = []
        for r in rows:
            cd = downgraded_cooldown_sec if r["status"] == KolStatus.DOWNGRADED else normal_cooldown_sec
            remaining = max(0, (int(r["last_checked_at"]) + cd) - ts)
            waits.append(remaining)
        return min(waits) if waits else 0

    def get_due_kols(
        self,
        *,
        limit: int,
        normal_cooldown_sec: int,
        downgraded_cooldown_sec: int,
        statuses: Sequence[str] | None = None,
        exclude_sec_uids: Sequence[str] = (),
        now_ts: int | None = None,
    ) -> list[KolRecord]:
        """Return active KOLs eligible for scanning ordered by priority and staleness."""
        if limit <= 0:
            return []
        ts = now_ts if now_ts is not None else int(time.time())
        target_statuses = list(statuses) if statuses is not None else [
            KolStatus.TRUSTED,
            KolStatus.TRIAL,
            KolStatus.DOWNGRADED,
        ]
        if not target_statuses:
            return []

        excluded = [u for u in exclude_sec_uids if u]
        exclude_clause = (
            f" AND sec_uid NOT IN ({','.join('?' for _ in excluded)})" if excluded else ""
        )
        placeholders = ",".join("?" for _ in target_statuses)
        params: list[object] = [*target_statuses]
        params.extend(excluded)
        params.extend(
            [
                KolStatus.DOWNGRADED,
                ts,
                normal_cooldown_sec,
                KolStatus.DOWNGRADED,
                ts,
                downgraded_cooldown_sec,
                limit,
            ]
        )
        rows = self.conn.execute(
            f"""
            SELECT * FROM kols
            WHERE status IN ({placeholders}){exclude_clause}
              AND (
                  (status != ? AND (? - last_checked_at) >= ?)
                  OR (status = ? AND (? - last_checked_at) >= ?)
              )
            ORDER BY
                CASE
                    WHEN status IN ('TRUSTED', 'TRIAL') THEN 0
                    ELSE 1
                END,
                last_checked_at ASC,
                trust_score DESC
            LIMIT ?
            """,
            tuple(params),
        ).fetchall()
        return [_row_to_kol(r) for r in rows]

    def list_all_kol_sec_uids(self) -> set[str]:
        """Return all KOL sec_uids stored in DB (active and inactive) for discovery dedup."""
        rows = self.conn.execute("SELECT sec_uid FROM kols").fetchall()
        return {str(r["sec_uid"]) for r in rows if r["sec_uid"]}

    def has_video(self, aweme_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM videos WHERE aweme_id = ? LIMIT 1", (aweme_id,)
        ).fetchone()
        return row is not None

    def has_downloaded(self, aweme_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM videos WHERE aweme_id = ? AND status = ? LIMIT 1",
            (aweme_id, VideoStatus.DOWNLOADED),
        ).fetchone()
        return row is not None

    def get_existing_video_path(self, aweme_id: str) -> Path | None:
        row = self.conn.execute(
            "SELECT local_path FROM videos WHERE aweme_id = ? LIMIT 1", (aweme_id,)
        ).fetchone()
        if row and row["local_path"]:
            return Path(row["local_path"])
        return None

    def get_next_daily_seq(self, date_prefix: str) -> int:
        """Return next daily sequence number (>=1) across all recorded paths for `date_prefix`."""
        pattern = re.compile(rf"^{re.escape(date_prefix)}_(\d+)\.mp4$")
        rows = self.conn.execute(
            "SELECT local_path FROM videos WHERE local_path LIKE ?",
            (f"%{date_prefix}_%.mp4",),
        ).fetchall()
        highest = 0
        for r in rows:
            fname = Path(r["local_path"]).name
            m = pattern.match(fname)
            if m:
                highest = max(highest, int(m.group(1)))
        return highest + 1

    def list_downloaded_videos_by_kol(self, sec_uid: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM videos WHERE kol_sec_uid = ? AND status = ?",
            (sec_uid, VideoStatus.DOWNLOADED),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_all_downloaded_videos(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM videos WHERE status = ? ORDER BY discovered_at DESC",
            (VideoStatus.DOWNLOADED,),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_video_rejected(self, aweme_id: str, reason: str) -> None:
        ts = int(time.time())
        self.conn.execute(
            """
            UPDATE videos
            SET status = ?, reject_reason = ?, local_path = '', updated_at = ?
            WHERE aweme_id = ?
            """,
            (VideoStatus.REJECTED, reason, ts, aweme_id),
        )
        self.conn.commit()

    def get_by_sha256(self, sha256: str, exclude_aweme_id: str = "") -> str | None:
        """Return an existing aweme_id with the same file sha256, if any."""
        if not sha256:
            return None
        row = self.conn.execute(
            """
            SELECT aweme_id FROM videos
            WHERE sha256 = ? AND status = ? AND aweme_id != ?
            LIMIT 1
            """,
            (sha256, VideoStatus.DOWNLOADED, exclude_aweme_id),
        ).fetchone()
        return str(row["aweme_id"]) if row else None

    def record_video(
        self,
        meta: VideoMetadata,
        *,
        status: str,
        score: float = 0.0,
        reject_reason: str = "",
        local_path: str = "",
        sha256: str = "",
        now_ts: int | None = None,
    ) -> None:
        ts = now_ts if now_ts is not None else int(time.time())
        self.conn.execute(
            """
            INSERT INTO videos (
                aweme_id, kol_sec_uid, author_name, desc, duration_ms,
                width, height, digg_count, comment_count, collect_count,
                share_count, create_time, score, status, reject_reason,
                cover_url, source_url, local_path, sha256, discovered_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(aweme_id) DO UPDATE SET
                score = excluded.score,
                status = excluded.status,
                reject_reason = excluded.reject_reason,
                local_path = CASE WHEN excluded.local_path != '' THEN excluded.local_path ELSE videos.local_path END,
                sha256 = CASE WHEN excluded.sha256 != '' THEN excluded.sha256 ELSE videos.sha256 END,
                updated_at = excluded.updated_at
            """,
            (
                meta.aweme_id,
                meta.author_sec_uid,
                meta.author_name,
                meta.desc,
                meta.duration_ms,
                meta.width,
                meta.height,
                meta.digg_count,
                meta.comment_count,
                meta.collect_count,
                meta.share_count,
                meta.create_time,
                round(score, 2),
                status,
                reject_reason,
                meta.cover_url,
                meta.source_url,
                local_path,
                sha256,
                ts,
                ts,
            ),
        )
        self.conn.commit()

    def list_videos(self, status: str | None = None, limit: int = 20) -> list[dict]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM videos WHERE status = ? ORDER BY discovered_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM videos ORDER BY discovered_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_keyword_search(
        self,
        keyword: str,
        *,
        videos_seen: int = 0,
        new_kols_added: int = 0,
        now_ts: int | None = None,
    ) -> None:
        ts = now_ts if now_ts is not None else int(time.time())
        empty_init = 0 if new_kols_added > 0 else 1
        self.conn.execute(
            """
            INSERT INTO keyword_runs (
                keyword, status, search_count, last_searched_at,
                last_videos_seen, total_videos_seen,
                last_new_kols, total_new_kols, consecutive_empty_runs, removed_reason
            )
            VALUES (?, 'TRIAL', 1, ?, ?, ?, ?, ?, ?, '')
            ON CONFLICT(keyword) DO UPDATE SET
                status = CASE WHEN keyword_runs.status = 'INACTIVE' THEN 'TRIAL' ELSE keyword_runs.status END,
                removed_reason = '',
                search_count = keyword_runs.search_count + 1,
                last_searched_at = excluded.last_searched_at,
                last_videos_seen = excluded.last_videos_seen,
                total_videos_seen = keyword_runs.total_videos_seen + excluded.last_videos_seen,
                last_new_kols = excluded.last_new_kols,
                total_new_kols = keyword_runs.total_new_kols + excluded.last_new_kols,
                consecutive_empty_runs = CASE
                    WHEN excluded.last_new_kols > 0 THEN 0
                    ELSE keyword_runs.consecutive_empty_runs + 1
                END
            """,
            (keyword, ts, videos_seen, videos_seen, new_kols_added, new_kols_added, empty_init),
        )
        self.conn.commit()

    def set_keyword_status(self, keyword: str, status: str, reason: str = "") -> None:
        self.conn.execute(
            """
            INSERT INTO keyword_runs (keyword, status, removed_reason)
            VALUES (?, ?, ?)
            ON CONFLICT(keyword) DO UPDATE SET
                status = excluded.status,
                removed_reason = CASE WHEN excluded.removed_reason != '' THEN excluded.removed_reason ELSE keyword_runs.removed_reason END
            """,
            (keyword, status, reason),
        )
        self.conn.commit()

    def get_keyword_stats(self, configured_keywords: Sequence[str] | None = None) -> list[dict]:
        """Summarize KOL and video counts per keyword, including configured 0-KOL keywords."""
        kol_rows = self.conn.execute(
            """
            SELECT
                SUBSTR(source, 8) AS keyword,
                COUNT(*) AS total_kols,
                SUM(CASE WHEN status = 'TRUSTED' THEN 1 ELSE 0 END) AS trusted_kols,
                SUM(CASE WHEN status = 'TRIAL' THEN 1 ELSE 0 END) AS trial_kols,
                SUM(CASE WHEN status = 'DOWNGRADED' THEN 1 ELSE 0 END) AS downgraded_kols,
                SUM(CASE WHEN status = 'INACTIVE' THEN 1 ELSE 0 END) AS inactive_kols,
                SUM(CASE WHEN last_checked_at > 0 OR status = 'INACTIVE' THEN 1 ELSE 0 END) AS evaluated_kols,
                SUM(accepted_count) AS total_accepted,
                SUM(rejected_count) AS total_rejected,
                ROUND(AVG(trust_score), 1) AS avg_trust_score
            FROM kols
            WHERE source LIKE 'search:%'
            GROUP BY keyword
            """
        ).fetchall()
        by_kw = {str(r["keyword"]): dict(r) for r in kol_rows}

        run_rows = self.conn.execute(
            """
            SELECT keyword, status, search_count, last_searched_at,
                   last_videos_seen, total_videos_seen,
                   last_new_kols, total_new_kols, consecutive_empty_runs,
                   ban_count, quality_points, removed_reason
            FROM keyword_runs
            """
        ).fetchall()
        runs_by_kw = {str(r["keyword"]): dict(r) for r in run_rows}

        ordered_keys: list[str] = []
        active_set = set(configured_keywords or [])
        for kw in configured_keywords or []:
            if kw not in ordered_keys:
                ordered_keys.append(kw)
        for kw in list(by_kw.keys()) + list(runs_by_kw.keys()):
            if kw not in ordered_keys:
                ordered_keys.append(kw)

        merged: list[dict] = []
        for kw in ordered_keys:
            kdata = by_kw.get(kw, {})
            rdata = runs_by_kw.get(kw, {})
            merged.append(
                {
                    "keyword": kw,
                    "active_in_config": kw in active_set if configured_keywords is not None else True,
                    "status": str(rdata.get("status") or ("TRIAL" if kw in active_set else "INACTIVE")),
                    "removed_reason": str(rdata.get("removed_reason") or ""),
                    "search_count": int(rdata.get("search_count") or 0),
                    "last_searched_at": int(rdata.get("last_searched_at") or 0),
                    "last_videos_seen": int(rdata.get("last_videos_seen") or 0),
                    "total_videos_seen": int(rdata.get("total_videos_seen") or 0),
                    "last_new_kols": int(rdata.get("last_new_kols") or 0),
                    "total_new_kols": int(rdata.get("total_new_kols") or 0),
                    "consecutive_empty_runs": int(rdata.get("consecutive_empty_runs") or 0),
                    "ban_count": int(rdata.get("ban_count") or 0),
                    "quality_points": round(float(rdata.get("quality_points") or 0.0), 1),
                    "total_kols": int(kdata.get("total_kols") or 0),
                    "trusted_kols": int(kdata.get("trusted_kols") or 0),
                    "trial_kols": int(kdata.get("trial_kols") or 0),
                    "downgraded_kols": int(kdata.get("downgraded_kols") or 0),
                    "inactive_kols": int(kdata.get("inactive_kols") or 0),
                    "evaluated_kols": int(kdata.get("evaluated_kols") or 0),
                    "total_accepted": int(kdata.get("total_accepted") or 0),
                    "total_rejected": int(kdata.get("total_rejected") or 0),
                    "avg_trust_score": float(kdata.get("avg_trust_score") or 0.0),
                }
            )
        return merged

    def select_optimal_keywords(
        self,
        configured_keywords: Sequence[str],
        *,
        limit: int = 1,
        now_ts: int | None = None,
    ) -> list[str]:
        """Pick the next keyword(s): untried first, then stale high-yield, non-penalized keywords."""
        active = [kw for kw in configured_keywords if kw]
        if not active or limit <= 0:
            return []

        ts = now_ts if now_ts is not None else int(time.time())
        stats = {row["keyword"]: row for row in self.get_keyword_stats(active)}

        untried = [kw for kw in active if stats[kw]["search_count"] == 0]
        if len(untried) >= limit:
            return untried[:limit]

        picked = list(untried)
        remaining = [kw for kw in active if kw not in picked]

        def _priority_score(kw: str) -> float:
            s = stats[kw]
            age_sec = max(1, ts - s["last_searched_at"]) if s["last_searched_at"] > 0 else 86400
            points_factor = max(0.3, min(2.0, 1.0 + s["quality_points"] * 0.02))
            yield_mult = (
                1.0
                + s["trusted_kols"] * 0.6
                + min(s["total_accepted"], 60) * 0.02
                + min(s["total_new_kols"], 10) * 0.15
            ) * points_factor
            if s["ban_count"] > 0 and s["trusted_kols"] == 0:
                yield_mult *= max(0.2, 1.0 - 0.3 * s["ban_count"])
            if s["consecutive_empty_runs"] >= 2 and s["trusted_kols"] == 0:
                yield_mult *= max(0.25, 1.0 - 0.25 * (s["consecutive_empty_runs"] - 1))
            elif s["inactive_kols"] > s["trusted_kols"] and s["trusted_kols"] == 0:
                yield_mult *= 0.6
            return age_sec * yield_mult

        remaining.sort(key=_priority_score, reverse=True)
        picked.extend(remaining[: max(0, limit - len(picked))])
        return picked

    def get_hashtag_suggestions(
        self,
        configured_keywords: Sequence[str] = (),
        reject_keywords: Sequence[str] = (),
        *,
        min_score: float = 40.0,
        limit: int = 8,
    ) -> list[dict]:
        """Extract unused #hashtags from high-scoring downloaded videos as hints for human/Claw."""
        platform_noise = {
            "douyin",
            "抖音",
            "热门",
            "上热门",
            "推荐",
            "我要上热门",
            "抖音小助手",
            "dou+小助手",
            "fyp",
            "foryou",
        }
        excluded = {k.strip().lower() for k in list(configured_keywords) + list(reject_keywords) if k.strip()}
        inactive_rows = self.conn.execute(
            "SELECT keyword FROM keyword_runs WHERE status = 'INACTIVE'"
        ).fetchall()
        excluded.update(str(r["keyword"]).strip().lower() for r in inactive_rows if r["keyword"])

        rows = self.conn.execute(
            """
            SELECT v.desc, v.score, v.digg_count, v.kol_sec_uid
            FROM videos v
            JOIN kols k ON k.sec_uid = v.kol_sec_uid
            WHERE v.status = ?
              AND v.score >= ?
              AND v.desc != ''
              AND k.status = ?
            ORDER BY v.score DESC, v.discovered_at DESC
            LIMIT 250
            """,
            (VideoStatus.DOWNLOADED, min_score, KolStatus.TRUSTED),
        ).fetchall()

        tag_re = re.compile(r"#([^\s#@\[\]()（）【】，,。！？!?/]+)")
        buckets: dict[str, dict] = {}
        for row in rows:
            seen_in_video: set[str] = set()
            for raw_tag in tag_re.findall(str(row["desc"])):
                tag = raw_tag.strip()
                low = tag.lower()
                if len(tag) < 2 or tag.isdigit() or low in platform_noise or low in excluded:
                    continue
                if low in seen_in_video:
                    continue
                seen_in_video.add(low)
                entry = buckets.get(low)
                if entry is None:
                    entry = {
                        "tag": tag,
                        "video_count": 0,
                        "score_sum": 0.0,
                        "max_likes": 0,
                        "kols": set(),
                    }
                    buckets[low] = entry
                entry["video_count"] += 1
                entry["score_sum"] += float(row["score"] or 0.0)
                entry["max_likes"] = max(entry["max_likes"], int(row["digg_count"] or 0))
                if row["kol_sec_uid"]:
                    entry["kols"].add(str(row["kol_sec_uid"]))

        suggestions = [
            {
                "hashtag": v["tag"],
                "video_count": v["video_count"],
                "avg_score": round(v["score_sum"] / v["video_count"], 1),
                "distinct_kols": len(v["kols"]),
                "max_likes": v["max_likes"],
            }
            for v in buckets.values()
        ]
        suggestions.sort(
            key=lambda x: (x["distinct_kols"], x["video_count"], x["avg_score"], x["max_likes"]),
            reverse=True,
        )
        return suggestions[:limit]

    def start_run(self, mode: str, now_ts: int | None = None) -> int:
        ts = now_ts if now_ts is not None else int(time.time())
        cur = self.conn.execute(
            "INSERT INTO scout_runs (mode, started_at) VALUES (?, ?)", (mode, ts)
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def get_last_run_time(self, mode: str) -> int:
        """Return the finished_at timestamp of the latest successful run for `mode`, or 0."""
        row = self.conn.execute(
            """
            SELECT COALESCE(MAX(finished_at), 0) AS last_ts
            FROM scout_runs
            WHERE mode = ? AND finished_at > 0 AND error_message = ''
            """,
            (mode,),
        ).fetchone()
        return int(row["last_ts"]) if row else 0

    def finish_run(
        self,
        run_id: int,
        *,
        kols_checked: int = 0,
        videos_seen: int = 0,
        videos_downloaded: int = 0,
        videos_rejected: int = 0,
        error_message: str = "",
        now_ts: int | None = None,
    ) -> None:
        ts = now_ts if now_ts is not None else int(time.time())
        self.conn.execute(
            """
            UPDATE scout_runs
            SET kols_checked = ?,
                videos_seen = ?,
                videos_downloaded = ?,
                videos_rejected = ?,
                error_message = ?,
                finished_at = ?
            WHERE id = ?
            """,
            (
                kols_checked,
                videos_seen,
                videos_downloaded,
                videos_rejected,
                error_message,
                ts,
                run_id,
            ),
        )
        self.conn.commit()

    def add_run_downloads(self, run_id: int, added: int) -> None:
        if run_id <= 0 or added <= 0:
            return
        self.conn.execute(
            "UPDATE scout_runs SET videos_downloaded = videos_downloaded + ? WHERE id = ?",
            (added, run_id),
        )
        self.conn.commit()

    def get_health_summary(self, limit_runs: int = 5) -> dict:
        """Return a snapshot of KOL counts, video counts, and recent scout runs."""
        kol_rows = self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM kols GROUP BY status"
        ).fetchall()
        kols_by_status = {str(r["status"]): int(r["cnt"]) for r in kol_rows}

        video_rows = self.conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM videos GROUP BY status"
        ).fetchall()
        videos_by_status = {str(r["status"]): int(r["cnt"]) for r in video_rows}

        runs = self.conn.execute(
            """
            SELECT id, mode, kols_checked, videos_seen, videos_downloaded,
                   videos_rejected, error_message, started_at, finished_at
            FROM scout_runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit_runs,),
        ).fetchall()

        recent_downloaded = self.conn.execute(
            """
            SELECT aweme_id, kol_sec_uid, author_name, desc, duration_ms, width, height,
                   digg_count, collect_count, share_count, score, local_path,
                   create_time, discovered_at
            FROM videos
            WHERE status = ?
            ORDER BY discovered_at DESC
            LIMIT 30
            """,
            (VideoStatus.DOWNLOADED,),
        ).fetchall()

        reject_rows = self.conn.execute(
            """
            SELECT reject_reason, COUNT(*) AS cnt
            FROM videos
            WHERE status = ? AND reject_reason != ''
            GROUP BY reject_reason
            ORDER BY cnt DESC
            LIMIT 15
            """,
            (VideoStatus.REJECTED,),
        ).fetchall()

        kol_list_rows = self.conn.execute(
            """
            SELECT sec_uid, nickname, status, source, trust_score,
                   accepted_count, rejected_count, consecutive_bad_runs,
                   last_video_time, last_checked_at, note,
                   follower_count, initial_credibility, credibility_tier,
                   paused_until, resume_status
            FROM kols
            ORDER BY
                CASE status
                    WHEN 'TRUSTED' THEN 0
                    WHEN 'TRIAL' THEN 1
                    WHEN 'DOWNGRADED' THEN 2
                    WHEN 'PAUSED' THEN 3
                    ELSE 4
                END,
                accepted_count DESC,
                rejected_count ASC
            """
        ).fetchall()

        return {
            "kols_by_status": kols_by_status,
            "active_kols_total": (
                kols_by_status.get(KolStatus.TRUSTED, 0)
                + kols_by_status.get(KolStatus.TRIAL, 0)
            ),
            "videos_by_status": videos_by_status,
            "kol_stats": [dict(r) for r in kol_list_rows],
            "recent_runs": [dict(r) for r in runs],
            "recent_downloaded": [dict(r) for r in recent_downloaded],
            "reject_breakdown": [dict(r) for r in reject_rows],
        }

    def get_weekly_audit(self, now_ts: int | None = None) -> dict:
        """Return 7-day rolling operational metrics for OpenClaw weekly project critique."""
        ts = now_ts if now_ts is not None else int(time.time())
        since = ts - 7 * 86400

        run_agg = self.conn.execute(
            """
            SELECT
                COUNT(*) AS runs_total,
                SUM(CASE WHEN error_message != '' THEN 1 ELSE 0 END) AS runs_with_errors,
                COALESCE(SUM(videos_seen), 0) AS videos_seen,
                COALESCE(SUM(videos_downloaded), 0) AS videos_downloaded,
                COALESCE(SUM(videos_rejected), 0) AS videos_rejected
            FROM scout_runs
            WHERE started_at >= ?
            """,
            (since,),
        ).fetchone()

        kols_created_7d = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM kols WHERE created_at >= ?", (since,)
            ).fetchone()[0]
        )
        kols_inactive_7d = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM kols WHERE status = ? AND updated_at >= ?",
                (KolStatus.INACTIVE, since),
            ).fetchone()[0]
        )
        zero_dl_active = int(
            self.conn.execute(
                """
                SELECT COUNT(*) FROM kols k
                WHERE k.status IN (?, ?, ?)
                  AND NOT EXISTS (
                      SELECT 1 FROM videos v
                      WHERE v.kol_sec_uid = k.sec_uid
                        AND v.status = ?
                        AND v.discovered_at >= ?
                  )
                """,
                (
                    KolStatus.TRUSTED,
                    KolStatus.TRIAL,
                    KolStatus.DOWNGRADED,
                    VideoStatus.DOWNLOADED,
                    since,
                ),
            ).fetchone()[0]
        )

        top_kols = self.conn.execute(
            """
            SELECT v.kol_sec_uid AS sec_uid,
                   COALESCE(k.nickname, v.author_name) AS nickname,
                   COUNT(*) AS downloaded_7d
            FROM videos v
            LEFT JOIN kols k ON k.sec_uid = v.kol_sec_uid
            WHERE v.status = ? AND v.discovered_at >= ?
            GROUP BY v.kol_sec_uid
            ORDER BY downloaded_7d DESC
            LIMIT 3
            """,
            (VideoStatus.DOWNLOADED, since),
        ).fetchall()

        kw_dl = self.conn.execute(
            """
            SELECT SUBSTR(k.source, 8) AS keyword,
                   COUNT(*) AS downloaded_7d
            FROM videos v
            JOIN kols k ON k.sec_uid = v.kol_sec_uid
            WHERE v.status = ? AND v.discovered_at >= ? AND k.source LIKE 'search:%'
            GROUP BY keyword
            ORDER BY downloaded_7d DESC
            """,
            (VideoStatus.DOWNLOADED, since),
        ).fetchall()

        rej_7d = self.conn.execute(
            """
            SELECT reject_reason, COUNT(*) AS cnt
            FROM videos
            WHERE status = ? AND updated_at >= ? AND reject_reason != ''
            GROUP BY reject_reason
            ORDER BY cnt DESC
            LIMIT 10
            """,
            (VideoStatus.REJECTED, since),
        ).fetchall()

        return {
            "window_days": 7,
            "since_ts": since,
            "runs_total": int(run_agg["runs_total"] or 0),
            "runs_with_errors": int(run_agg["runs_with_errors"] or 0),
            "videos_seen": int(run_agg["videos_seen"] or 0),
            "videos_downloaded": int(run_agg["videos_downloaded"] or 0),
            "videos_rejected": int(run_agg["videos_rejected"] or 0),
            "kols_created_7d": kols_created_7d,
            "kols_inactive_7d": kols_inactive_7d,
            "active_kols_zero_downloads_7d": zero_dl_active,
            "top_kols_7d": [dict(r) for r in top_kols],
            "keyword_downloads_7d": [dict(r) for r in kw_dl],
            "reject_breakdown_7d": [dict(r) for r in rej_7d],
        }
