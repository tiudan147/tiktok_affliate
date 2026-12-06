"""Data models for Agent 3 (TikTok Publisher & Feedback Collector)."""

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class PublishStatus(StrEnum):
    PENDING = "PENDING"
    POSTED = "POSTED"
    SCHEDULED = "SCHEDULED"
    FAILED = "FAILED"


@dataclass(slots=True)
class UiProbeResult:
    """Observed readiness of TikTok Studio Web upload UI elements."""

    url: str
    logged_in: bool
    captcha_detected: bool = False
    has_file_input: bool = False
    has_caption_box: bool = False
    has_sound_button: bool = False
    has_schedule_toggle: bool = False
    has_post_button: bool = False
    has_product_link: bool = False
    page_title: str = ""
    detected_labels: list[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class UploadOutcome:
    """Result of uploading one edited video to TikTok Studio Web."""

    success: bool
    status: str = PublishStatus.POSTED
    tiktok_video_id: str = ""
    tiktok_url: str = ""
    sound_title: str = ""
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class PublishedVideoRecord:
    """Persisted post metadata and latest TikTok performance stats."""

    id: int
    edited_video_id: int
    raw_aweme_id: str
    kol_sec_uid: str
    preset_id: str
    duration_sec: float
    edited_path: str
    published_path: str
    tiktok_video_id: str
    tiktok_url: str
    caption: str
    hashtags: str
    caption_style: str
    sound_query: str
    sound_title: str
    cover_sec: float
    publish_mode: str
    scheduled_for: int
    posted_hour: int
    posted_weekday: int
    status: str
    error_message: str
    views: int
    likes: int
    comments: int
    shares: int
    avg_watch_sec: float
    full_watch_pct: float
    fyp_pct: float
    search_pct: float
    eligibility_status: str
    views_early_3h: int
    like_rate: float
    comment_rate: float
    share_rate: float
    feedback_applied: bool
    posted_at: int
    last_checked_at: int
    created_at: int
    updated_at: int


@dataclass(slots=True)
class ScrapedPostMetrics:
    """Live metrics scraped from TikTok Studio Content & per-video Analytics."""

    tiktok_video_id: str = ""
    tiktok_url: str = ""
    caption: str = ""
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    avg_watch_sec: float = 0.0
    full_watch_pct: float = 0.0
    fyp_pct: float = 0.0
    search_pct: float = 0.0
    eligibility_status: str = ""
    sound_title: str = ""
    posted_at: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
