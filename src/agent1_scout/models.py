"""Data models for Agent 1 (Douyin Fashion Scout)."""

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class KolStatus(StrEnum):
    TRIAL = "TRIAL"
    TRUSTED = "TRUSTED"
    DOWNGRADED = "DOWNGRADED"
    PAUSED = "PAUSED"
    INACTIVE = "INACTIVE"


class VideoStatus(StrEnum):
    DOWNLOADED = "DOWNLOADED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


@dataclass(slots=True)
class VideoMetadata:
    """Normalized metadata for a Douyin video candidate."""

    aweme_id: str
    desc: str = ""
    author_name: str = ""
    author_sec_uid: str = ""
    duration_ms: int = 0
    width: int = 0
    height: int = 0
    digg_count: int = 0
    comment_count: int = 0
    collect_count: int = 0
    share_count: int = 0
    play_count: int = 0
    play_urls: list[str] = field(default_factory=list)
    cover_url: str = ""
    create_time: int = 0
    source_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DownloadResult:
    """Result returned after downloading a Douyin video."""

    aweme_id: str
    video_path: Path
    size_bytes: int
    sha256: str
    skipped_existing: bool
    metadata: VideoMetadata

    def to_dict(self) -> dict[str, Any]:
        return {
            "aweme_id": self.aweme_id,
            "video_path": str(self.video_path),
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "skipped_existing": self.skipped_existing,
            "metadata": self.metadata.to_dict(),
        }


@dataclass(slots=True)
class VideoCandidate:
    """Extracted video metadata paired with platform flags before filtering."""

    metadata: VideoMetadata
    is_slideshow: bool = False
    is_ads: bool = False
    score: float = 0.0


@dataclass(slots=True)
class FilterResult:
    passed: bool
    reason: str = ""


@dataclass(slots=True)
class InitialCredibilityReport:
    """First-look credibility profile computed from a KOL's recent wall posts."""

    score: float
    tier: str  # HIGH | MEDIUM | LOW
    follower_count: int = 0
    total_posts: int = 0
    clean_video_count: int = 0
    niche_reject_count: int = 0
    boost_match_count: int = 0
    hd_count: int = 0
    median_digg: int = 0
    median_collect: int = 0


@dataclass(slots=True)
class KolRecord:
    """Tracked Douyin KOL record stored in SQLite."""

    sec_uid: str
    nickname: str = ""
    profile_url: str = ""
    niche: str = "fashion"
    status: str = KolStatus.TRIAL
    source: str = "manual"
    trust_score: float = 50.0
    accepted_count: int = 0
    rejected_count: int = 0
    consecutive_bad_runs: int = 0
    last_video_time: int = 0
    last_checked_at: int = 0
    created_at: int = 0
    updated_at: int = 0
    note: str = ""
    follower_count: int = 0
    initial_credibility: float = 0.0
    credibility_tier: str = ""
    paused_until: int = 0
    resume_status: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
