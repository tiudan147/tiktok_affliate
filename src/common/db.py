"""Shared SQLite database initialization for the 3-agent pipeline."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS kols (
    sec_uid TEXT PRIMARY KEY,
    nickname TEXT NOT NULL DEFAULT '',
    profile_url TEXT NOT NULL DEFAULT '',
    niche TEXT NOT NULL DEFAULT 'fashion',
    status TEXT NOT NULL DEFAULT 'TRIAL',
    source TEXT NOT NULL DEFAULT 'manual',
    trust_score REAL NOT NULL DEFAULT 50.0,
    accepted_count INTEGER NOT NULL DEFAULT 0,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    consecutive_bad_runs INTEGER NOT NULL DEFAULT 0,
    last_video_time INTEGER NOT NULL DEFAULT 0,
    last_checked_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    follower_count INTEGER NOT NULL DEFAULT 0,
    initial_credibility REAL NOT NULL DEFAULT 0.0,
    credibility_tier TEXT NOT NULL DEFAULT '',
    paused_until INTEGER NOT NULL DEFAULT 0,
    resume_status TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_kols_status_checked
    ON kols (status, last_checked_at);

CREATE TABLE IF NOT EXISTS videos (
    aweme_id TEXT PRIMARY KEY,
    kol_sec_uid TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL DEFAULT '',
    desc TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    digg_count INTEGER NOT NULL DEFAULT 0,
    comment_count INTEGER NOT NULL DEFAULT 0,
    collect_count INTEGER NOT NULL DEFAULT 0,
    share_count INTEGER NOT NULL DEFAULT 0,
    create_time INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL,
    reject_reason TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    discovered_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_videos_status
    ON videos (status);

CREATE INDEX IF NOT EXISTS idx_videos_kol
    ON videos (kol_sec_uid, create_time);

CREATE TABLE IF NOT EXISTS scout_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    kols_checked INTEGER NOT NULL DEFAULT 0,
    videos_seen INTEGER NOT NULL DEFAULT 0,
    videos_downloaded INTEGER NOT NULL DEFAULT 0,
    videos_rejected INTEGER NOT NULL DEFAULT 0,
    error_message TEXT NOT NULL DEFAULT '',
    started_at INTEGER NOT NULL,
    finished_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS keyword_runs (
    keyword TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'TRIAL',
    search_count INTEGER NOT NULL DEFAULT 0,
    last_searched_at INTEGER NOT NULL DEFAULT 0,
    last_videos_seen INTEGER NOT NULL DEFAULT 0,
    total_videos_seen INTEGER NOT NULL DEFAULT 0,
    last_new_kols INTEGER NOT NULL DEFAULT 0,
    total_new_kols INTEGER NOT NULL DEFAULT 0,
    consecutive_empty_runs INTEGER NOT NULL DEFAULT 0,
    ban_count INTEGER NOT NULL DEFAULT 0,
    quality_points REAL NOT NULL DEFAULT 0.0,
    removed_reason TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS boost_keyword_weights (
    keyword TEXT PRIMARY KEY,
    clean_hits INTEGER NOT NULL DEFAULT 0,
    bad_hits INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL DEFAULT 1.0,
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS pending_hooks (
    aweme_id TEXT PRIMARY KEY,
    hook_text TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'openclaw',
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS pending_tricks (
    aweme_id TEXT PRIMARY KEY,
    tricks TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'openclaw',
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS edited_videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_aweme_id TEXT NOT NULL,
    raw_path TEXT NOT NULL DEFAULT '',
    raw_sha256 TEXT NOT NULL DEFAULT '',
    edited_path TEXT NOT NULL DEFAULT '',
    edited_sha256 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    preset_id TEXT NOT NULL DEFAULT '',
    applied_tricks TEXT NOT NULL DEFAULT '',
    hook_text TEXT NOT NULL DEFAULT '',
    audio_mode TEXT NOT NULL DEFAULT 'altered_original',
    duration_sec REAL NOT NULL DEFAULT 0.0,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    hash_distance REAL NOT NULL DEFAULT 0.0,
    ssim_score REAL NOT NULL DEFAULT 0.0,
    metadata_clean INTEGER NOT NULL DEFAULT 0,
    qc_passed INTEGER NOT NULL DEFAULT 0,
    reject_reason TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_edited_videos_raw
    ON edited_videos (raw_aweme_id, status);

CREATE TABLE IF NOT EXISTS edit_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    videos_pending INTEGER NOT NULL DEFAULT 0,
    videos_edited INTEGER NOT NULL DEFAULT 0,
    videos_qc_failed INTEGER NOT NULL DEFAULT 0,
    videos_failed INTEGER NOT NULL DEFAULT 0,
    error_message TEXT NOT NULL DEFAULT '',
    started_at INTEGER NOT NULL,
    finished_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS editor_variants (
    variant_type TEXT NOT NULL,
    variant_key TEXT NOT NULL,
    uses_count INTEGER NOT NULL DEFAULT 0,
    reject_count INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL DEFAULT 1.0,
    last_used_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (variant_type, variant_key)
);

CREATE TABLE IF NOT EXISTS pending_posts (
    edited_video_id INTEGER PRIMARY KEY,
    caption TEXT NOT NULL DEFAULT '',
    hashtags TEXT NOT NULL DEFAULT '',
    caption_style TEXT NOT NULL DEFAULT '',
    sound_query TEXT NOT NULL DEFAULT '',
    cover_sec REAL NOT NULL DEFAULT -1.0,
    schedule_at INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'openclaw',
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS published_videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    edited_video_id INTEGER NOT NULL,
    raw_aweme_id TEXT NOT NULL DEFAULT '',
    kol_sec_uid TEXT NOT NULL DEFAULT '',
    preset_id TEXT NOT NULL DEFAULT '',
    duration_sec REAL NOT NULL DEFAULT 0.0,
    edited_path TEXT NOT NULL DEFAULT '',
    published_path TEXT NOT NULL DEFAULT '',
    tiktok_video_id TEXT NOT NULL DEFAULT '',
    tiktok_url TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    hashtags TEXT NOT NULL DEFAULT '',
    caption_style TEXT NOT NULL DEFAULT '',
    sound_query TEXT NOT NULL DEFAULT '',
    sound_title TEXT NOT NULL DEFAULT '',
    cover_sec REAL NOT NULL DEFAULT -1.0,
    publish_mode TEXT NOT NULL DEFAULT 'post',
    scheduled_for INTEGER NOT NULL DEFAULT 0,
    posted_hour INTEGER NOT NULL DEFAULT -1,
    posted_weekday INTEGER NOT NULL DEFAULT -1,
    status TEXT NOT NULL,
    error_message TEXT NOT NULL DEFAULT '',
    views INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    avg_watch_sec REAL NOT NULL DEFAULT 0.0,
    full_watch_pct REAL NOT NULL DEFAULT 0.0,
    fyp_pct REAL NOT NULL DEFAULT 0.0,
    search_pct REAL NOT NULL DEFAULT 0.0,
    eligibility_status TEXT NOT NULL DEFAULT '',
    views_early_3h INTEGER NOT NULL DEFAULT 0,
    like_rate REAL NOT NULL DEFAULT 0.0,
    comment_rate REAL NOT NULL DEFAULT 0.0,
    share_rate REAL NOT NULL DEFAULT 0.0,
    feedback_applied INTEGER NOT NULL DEFAULT 0,
    posted_at INTEGER NOT NULL DEFAULT 0,
    last_checked_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_published_videos_edited
    ON published_videos (edited_video_id, status);

CREATE TABLE IF NOT EXISTS publish_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL,
    posts_attempted INTEGER NOT NULL DEFAULT 0,
    posts_succeeded INTEGER NOT NULL DEFAULT 0,
    posts_failed INTEGER NOT NULL DEFAULT 0,
    error_message TEXT NOT NULL DEFAULT '',
    started_at INTEGER NOT NULL,
    finished_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS video_metrics_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    published_video_id INTEGER NOT NULL,
    views INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    comments INTEGER NOT NULL DEFAULT 0,
    shares INTEGER NOT NULL DEFAULT 0,
    captured_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS vn_trending_hashtags (
    tag TEXT PRIMARY KEY,
    tier TEXT NOT NULL DEFAULT 'wave',
    source TEXT NOT NULL DEFAULT 'tiktok_search',
    seed_query TEXT NOT NULL DEFAULT '',
    seen_count INTEGER NOT NULL DEFAULT 1,
    sample_videos INTEGER NOT NULL DEFAULT 0,
    total_sample_likes INTEGER NOT NULL DEFAULT 0,
    uses_count INTEGER NOT NULL DEFAULT 0,
    total_views INTEGER NOT NULL DEFAULT 0,
    quality_points REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    last_seen_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS director_journal_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    journal_date TEXT NOT NULL,
    area TEXT NOT NULL DEFAULT 'general',
    note TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'openclaw',
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_journal_notes_date
    ON director_journal_notes (journal_date);
"""

_KOLS_MIGRATIONS = (
    ("follower_count", "INTEGER NOT NULL DEFAULT 0"),
    ("initial_credibility", "REAL NOT NULL DEFAULT 0.0"),
    ("credibility_tier", "TEXT NOT NULL DEFAULT ''"),
    ("paused_until", "INTEGER NOT NULL DEFAULT 0"),
    ("resume_status", "TEXT NOT NULL DEFAULT ''"),
)

_KEYWORD_RUNS_MIGRATIONS = (
    ("status", "TEXT NOT NULL DEFAULT 'TRIAL'"),
    ("last_videos_seen", "INTEGER NOT NULL DEFAULT 0"),
    ("total_videos_seen", "INTEGER NOT NULL DEFAULT 0"),
    ("last_new_kols", "INTEGER NOT NULL DEFAULT 0"),
    ("total_new_kols", "INTEGER NOT NULL DEFAULT 0"),
    ("consecutive_empty_runs", "INTEGER NOT NULL DEFAULT 0"),
    ("ban_count", "INTEGER NOT NULL DEFAULT 0"),
    ("quality_points", "REAL NOT NULL DEFAULT 0.0"),
    ("removed_reason", "TEXT NOT NULL DEFAULT ''"),
)

_PUBLISHED_VIDEOS_MIGRATIONS = (
    ("posted_weekday", "INTEGER NOT NULL DEFAULT -1"),
    ("avg_watch_sec", "REAL NOT NULL DEFAULT 0.0"),
    ("full_watch_pct", "REAL NOT NULL DEFAULT 0.0"),
    ("fyp_pct", "REAL NOT NULL DEFAULT 0.0"),
    ("search_pct", "REAL NOT NULL DEFAULT 0.0"),
    ("eligibility_status", "TEXT NOT NULL DEFAULT ''"),
    ("views_early_3h", "INTEGER NOT NULL DEFAULT 0"),
    ("like_rate", "REAL NOT NULL DEFAULT 0.0"),
    ("comment_rate", "REAL NOT NULL DEFAULT 0.0"),
    ("share_rate", "REAL NOT NULL DEFAULT 0.0"),
)

_EDITED_VIDEOS_MIGRATIONS = (
    ("applied_tricks", "TEXT NOT NULL DEFAULT ''"),
)


def _apply_column_migrations(
    conn: sqlite3.Connection,
    table: str,
    migrations: tuple[tuple[str, str], ...],
) -> None:
    existing = {
        str(row["name"])
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    for col_name, col_def in migrations:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    _apply_column_migrations(conn, "kols", _KOLS_MIGRATIONS)
    _apply_column_migrations(conn, "keyword_runs", _KEYWORD_RUNS_MIGRATIONS)
    _apply_column_migrations(conn, "edited_videos", _EDITED_VIDEOS_MIGRATIONS)
    _apply_column_migrations(conn, "published_videos", _PUBLISHED_VIDEOS_MIGRATIONS)


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection with WAL mode and ensure schema exists."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(SCHEMA_SQL)
    _ensure_migrations(conn)
    return conn
