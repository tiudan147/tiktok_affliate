"""HTTP stream downloader with CDN mirror fallback and integrity verification."""

from __future__ import annotations

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
from typing import Iterable

import httpx

from src.agent1_scout.models import DownloadResult, VideoMetadata

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.douyin.com/",
}


def _compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_valid_mp4_header(first_bytes: bytes) -> bool:
    """Check for MP4 'ftyp' box signature in initial bytes."""
    return len(first_bytes) >= 12 and b"ftyp" in first_bytes[:32]


def _stream_download(
    client: httpx.Client,
    urls: Iterable[str],
    dest: Path,
    validate_mp4: bool = False,
) -> tuple[int, str]:
    """Download from the first working mirror URL into `dest` via a .part file."""
    last_error: Exception | None = None
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest.with_suffix(dest.suffix + ".part")

    for url in urls:
        if not url:
            continue
        try:
            with client.stream("GET", url, follow_redirects=True) as resp:
                resp.raise_for_status()
                digest = hashlib.sha256()
                total_bytes = 0
                header_buf = bytearray()

                with part_path.open("wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        if len(header_buf) < 32:
                            need = 32 - len(header_buf)
                            header_buf.extend(chunk[:need])
                        f.write(chunk)
                        digest.update(chunk)
                        total_bytes += len(chunk)

                if total_bytes == 0:
                    raise ValueError(f"Empty response body from {url}")
                if validate_mp4 and not _is_valid_mp4_header(bytes(header_buf)):
                    raise ValueError(
                        f"Downloaded content from {url} is not a valid MP4 stream"
                    )

                os.replace(part_path, dest)
                return total_bytes, digest.hexdigest()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if part_path.exists():
                part_path.unlink(missing_ok=True)

    raise RuntimeError(f"All CDN mirror URLs failed. Last error: {last_error}")


def build_video_filename(
    output_dir: Path,
    *,
    now_dt: datetime | None = None,
    min_seq: int = 1,
) -> str:
    """Build a clean daily sequence filename: <DDMMYYYY>_<NN>.mp4 (e.g. 06122026_01.mp4)."""
    dt = now_dt if now_dt is not None else datetime.now()
    date_prefix = dt.strftime("%d%m%Y")
    pattern = re.compile(rf"^{re.escape(date_prefix)}_(\d+)\.mp4$")

    highest = 0
    if output_dir.exists():
        for p in output_dir.iterdir():
            if not p.is_file():
                continue
            m = pattern.match(p.name)
            if m:
                highest = max(highest, int(m.group(1)))

    next_seq = max(highest + 1, min_seq)
    return f"{date_prefix}_{next_seq:02d}.mp4"


def download_video_assets(
    metadata: VideoMetadata,
    output_dir: Path,
    cookies: dict[str, str] | None = None,
    user_agent: str | None = None,
    force: bool = False,
    timeout_seconds: float = 60.0,
    existing_path: Path | None = None,
    now_dt: datetime | None = None,
    min_seq: int = 1,
) -> DownloadResult:
    """Download the no-watermark video MP4 to `output_dir` as <DDMMYYYY>_<NN>.mp4."""
    if not metadata.play_urls:
        raise ValueError(f"No playable video URLs found for aweme_id={metadata.aweme_id}")

    if existing_path is not None and existing_path.exists() and existing_path.stat().st_size > 0 and not force:
        return DownloadResult(
            aweme_id=metadata.aweme_id,
            video_path=existing_path,
            size_bytes=existing_path.stat().st_size,
            sha256=_compute_sha256(existing_path),
            skipped_existing=True,
            metadata=metadata,
        )

    video_path = output_dir / build_video_filename(
        output_dir, now_dt=now_dt, min_seq=min_seq
    )

    headers = dict(DEFAULT_HEADERS)
    if user_agent:
        headers["User-Agent"] = user_agent

    with httpx.Client(
        headers=headers,
        cookies=cookies or {},
        timeout=httpx.Timeout(timeout_seconds, connect=15.0),
    ) as client:
        size_bytes, sha256 = _stream_download(
            client,
            metadata.play_urls,
            video_path,
            validate_mp4=True,
        )

    return DownloadResult(
        aweme_id=metadata.aweme_id,
        video_path=video_path,
        size_bytes=size_bytes,
        sha256=sha256,
        skipped_existing=False,
        metadata=metadata,
    )
