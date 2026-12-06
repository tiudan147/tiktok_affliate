"""Douyin video metadata and no-watermark stream extractor using DrissionPage."""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import socket
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote, unquote

from DrissionPage import ChromiumOptions, ChromiumPage
from DrissionPage.errors import BrowserConnectError

from src.agent1_scout.models import VideoCandidate, VideoMetadata

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
AWEME_ID_PATTERN = re.compile(r"/(?:video|note)/(\d+)|modal_id=(\d+)")
USER_SEC_UID_PATTERN = re.compile(r"/user/([A-Za-z0-9_-]+)")
DEFAULT_PROFILE_DIR = Path("data/browser_profile")


class CaptchaRequiredError(RuntimeError):
    """Raised when Douyin gates a page behind a human verification challenge."""


def extract_douyin_url(text: str) -> str:
    """Extract the first HTTP(S) URL from raw input or Douyin share text."""
    match = URL_PATTERN.search(text.strip())
    if not match:
        raise ValueError(f"No valid URL found in input: {text!r}")
    return match.group(0).rstrip(".,;!?")


def extract_kol_url(raw_input: str) -> str:
    """Normalize a Douyin KOL sec_uid or profile/share URL into a navigable URL."""
    cleaned = raw_input.strip()
    if URL_PATTERN.search(cleaned):
        return extract_douyin_url(cleaned)
    return f"https://www.douyin.com/user/{cleaned}"


def extract_sec_uid_from_url(url: str) -> str:
    match = USER_SEC_UID_PATTERN.search(url)
    return match.group(1) if match else ""


def _parse_packet_json(packet: Any) -> dict[str, Any] | None:
    if not packet or not packet.response:
        return None
    body = packet.response.body
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            return None
    return body if isinstance(body, dict) else None


def parse_aweme_candidate(aweme: dict[str, Any], source_url: str = "") -> VideoCandidate:
    """Convert raw Douyin aweme payload into VideoCandidate with ad/slideshow flags."""
    meta = parse_aweme_detail(aweme, source_url=source_url)
    is_slideshow = aweme.get("aweme_type") == 68 or bool(aweme.get("images"))
    is_ads = bool(aweme.get("is_ads")) or bool(aweme.get("ad_info"))
    return VideoCandidate(metadata=meta, is_slideshow=is_slideshow, is_ads=is_ads)


def _is_dash_split_url(url: str) -> bool:
    """Detect DASH video-only / audio-only segment URLs that lack muxed audio."""
    return "/play/dash/" in url or "/media-video-" in url or "/media-audio-" in url


def _select_best_play_urls(video_obj: dict[str, Any]) -> list[str]:
    """Select watermark-free muxed MP4 stream URLs ordered from highest to fallback quality."""
    muxed_urls: list[str] = []
    fallback_urls: list[str] = []

    def _add_url(raw_url: str) -> None:
        clean_url = raw_url.replace("playwm", "play")
        target = fallback_urls if _is_dash_split_url(clean_url) else muxed_urls
        if clean_url not in target:
            target.append(clean_url)

    bit_rate_list = video_obj.get("bit_rate") or []
    if isinstance(bit_rate_list, list) and bit_rate_list:
        # Prefer H.264 (is_h265 == 0) with highest bitrate for broad editor compatibility.
        sorted_streams = sorted(
            (item for item in bit_rate_list if isinstance(item, dict)),
            key=lambda item: (
                0 if item.get("is_h265", 0) == 0 else 1,
                -(item.get("bit_rate") or 0),
            ),
        )
        for stream in sorted_streams:
            play_addr = stream.get("play_addr") or {}
            for url in play_addr.get("url_list") or []:
                if isinstance(url, str):
                    _add_url(url)

    play_addr = video_obj.get("play_addr") or {}
    for url in play_addr.get("url_list") or []:
        if isinstance(url, str):
            _add_url(url)

    return muxed_urls or fallback_urls


def parse_aweme_detail(aweme: dict[str, Any], source_url: str = "") -> VideoMetadata:
    """Normalize a Douyin `aweme_detail` dict into VideoMetadata."""
    video_obj = aweme.get("video") or {}
    author = aweme.get("author") or {}
    stats = aweme.get("statistics") or {}

    cover_urls = (
        (video_obj.get("origin_cover") or {}).get("url_list")
        or (video_obj.get("cover") or {}).get("url_list")
        or []
    )
    cover_url = cover_urls[0] if cover_urls else ""

    play_urls = _select_best_play_urls(video_obj)

    return VideoMetadata(
        aweme_id=str(aweme.get("aweme_id") or ""),
        desc=str(aweme.get("desc") or "").strip(),
        author_name=str(author.get("nickname") or "").strip(),
        author_sec_uid=str(author.get("sec_uid") or "").strip(),
        duration_ms=int(video_obj.get("duration") or aweme.get("duration") or 0),
        width=int(video_obj.get("width") or 0),
        height=int(video_obj.get("height") or 0),
        digg_count=int(stats.get("digg_count") or 0),
        comment_count=int(stats.get("comment_count") or 0),
        collect_count=int(stats.get("collect_count") or 0),
        share_count=int(stats.get("share_count") or 0),
        play_count=int(stats.get("play_count") or 0),
        play_urls=play_urls,
        cover_url=cover_url,
        create_time=int(aweme.get("create_time") or 0),
        source_url=source_url,
    )


def _find_aweme_detail_recursive(obj: Any, target_id: str | None = None) -> dict[str, Any] | None:
    """Recursively locate an aweme detail object inside SSR hydration payloads."""
    if isinstance(obj, dict):
        if "aweme_detail" in obj and isinstance(obj["aweme_detail"], dict):
            return obj["aweme_detail"]
        if "awemeDetail" in obj and isinstance(obj["awemeDetail"], dict):
            return obj["awemeDetail"]
        if "aweme_id" in obj and "video" in obj and isinstance(obj["video"], dict):
            if not target_id or str(obj["aweme_id"]) == target_id:
                return obj
        for value in obj.values():
            found = _find_aweme_detail_recursive(value, target_id)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_aweme_detail_recursive(item, target_id)
            if found:
                return found
    return None


def _cookies_to_dict(raw_cookies: Any) -> dict[str, str]:
    if isinstance(raw_cookies, dict):
        return {str(k): str(v) for k, v in raw_cookies.items()}
    if hasattr(raw_cookies, "as_dict"):
        return {str(k): str(v) for k, v in raw_cookies.as_dict().items()}
    result: dict[str, str] = {}
    if isinstance(raw_cookies, list):
        for item in raw_cookies:
            if isinstance(item, dict) and "name" in item and "value" in item:
                result[str(item["name"])] = str(item["value"])
    return result


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _extract_aweme_id_from_url(url: str) -> str | None:
    match = AWEME_ID_PATTERN.search(url)
    if not match:
        return None
    return match.group(1) or match.group(2)


def _check_captcha(page: ChromiumPage, url: str) -> None:
    title = page.title or ""
    if "验证码" in title:
        raise CaptchaRequiredError(
            f"Douyin yeu cau xac minh Captcha tai {url!r} (title: {title!r}). "
            "Hay chay lenh `auth` hoac mo trinh duyet khong --headless de xac minh 1 lan vao profile."
        )


class DouyinBrowserExtractor:
    """Use real Chrome via DrissionPage to capture Douyin video API payloads."""

    def __init__(
        self,
        headless: bool = False,
        profile_dir: Path = DEFAULT_PROFILE_DIR,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.headless = headless
        self.profile_dir = profile_dir
        self.timeout_seconds = timeout_seconds
        self._shared_page: ChromiumPage | None = None
        self.last_profile_meta: dict[str, Any] = {}

    @contextmanager
    def session(self) -> Iterator[DouyinBrowserExtractor]:
        """Keep a single Chrome instance open across multiple KOL/search operations."""
        if self._shared_page is not None:
            yield self
            return

        page = self._create_page()
        self._shared_page = page
        try:
            yield self
        finally:
            self._shared_page = None
            page.quit()

    @contextmanager
    def _borrow_page(self) -> Iterator[ChromiumPage]:
        if self._shared_page is not None:
            try:
                yield self._shared_page
            finally:
                try:
                    self._shared_page.listen.stop()
                except Exception:  # noqa: BLE001
                    pass
            return

        page = self._create_page()
        try:
            yield page
        finally:
            page.quit()

    def _create_page(self) -> ChromiumPage:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        options = ChromiumOptions()
        options.set_local_port(_find_free_port())
        options.set_user_data_path(str(self.profile_dir.resolve()))
        options.headless(self.headless)
        options.set_load_mode("none")
        options.set_argument("--mute-audio")
        options.set_argument("--disable-blink-features=AutomationControlled")
        try:
            return ChromiumPage(addr_or_opts=options)
        except BrowserConnectError as exc:
            raise RuntimeError(
                f"Khong the mo Chrome voi profile '{self.profile_dir}' vi dang co 1 cua so Chrome "
                "khac dung chung profile nay dang mo (vi du cua so `auth`). "
                "Hay quay lai terminal `auth` nhan Enter hoac dong cua so Chrome do roi thu lai."
            ) from exc

    def _extract_from_ssr(self, page: ChromiumPage, target_id: str | None) -> dict[str, Any] | None:
        # 1. Try RENDER_DATA script tag
        render_data_raw = page.run_js(
            "const el = document.getElementById('RENDER_DATA'); return el ? el.textContent : null;"
        )
        if isinstance(render_data_raw, str) and render_data_raw:
            try:
                decoded = json.loads(unquote(render_data_raw))
                found = _find_aweme_detail_recursive(decoded, target_id)
                if found:
                    return found
            except json.JSONDecodeError:
                pass

        # 2. Try window._ROUTER_DATA hydration state
        router_data = page.run_js("return window._ROUTER_DATA || null;")
        if router_data:
            found = _find_aweme_detail_recursive(router_data, target_id)
            if found:
                return found

        return None

    def _extract_dom_video_urls(self, page: ChromiumPage) -> list[str]:
        urls = page.run_js(
            """
            const urls = [];
            document.querySelectorAll('video, video source').forEach(el => {
                const src = el.currentSrc || el.src;
                if (src && src.startsWith('http')) urls.push(src);
            });
            return urls;
            """
        )
        if not isinstance(urls, list):
            return []
        return [u for u in urls if isinstance(u, str) and u.startswith("http")]

    def _extract_dom_profile_video_urls(self, page: ChromiumPage, limit: int) -> list[str]:
        links = page.run_js(
            """
            const out = [];
            const seen = new Set();
            document.querySelectorAll('a[href*="/video/"]').forEach(a => {
                const m = a.href.match(/\\/video\\/(\\d+)/);
                if (m && !seen.has(m[1])) {
                    seen.add(m[1]);
                    out.push('https://www.douyin.com/video/' + m[1]);
                }
            });
            return out;
            """
        )
        if not isinstance(links, list):
            return []
        return [str(u) for u in links[:limit] if isinstance(u, str)]

    def _extract_detail_on_page(
        self, page: ChromiumPage, target_url: str
    ) -> tuple[VideoCandidate | None, str]:
        page.listen.start(
            [
                "aweme/v1/web/aweme/detail",
                "aweme/v1/web/aweme/post",
            ]
        )
        page.get(target_url, timeout=self.timeout_seconds)

        aweme_detail: dict[str, Any] | None = None
        for packet in page.listen.steps(timeout=min(self.timeout_seconds, 15.0)):
            final_url = page.url or target_url
            target_id = _extract_aweme_id_from_url(final_url)
            body = _parse_packet_json(packet)
            if body:
                candidate = _find_aweme_detail_recursive(body, target_id)
                if candidate and _select_best_play_urls(candidate.get("video") or {}):
                    aweme_detail = candidate
                    break

        final_url = page.url or target_url
        _check_captcha(page, final_url)
        target_id = _extract_aweme_id_from_url(final_url)

        if aweme_detail is None:
            aweme_detail = self._extract_from_ssr(page, target_id)

        if aweme_detail is not None:
            cand = parse_aweme_candidate(aweme_detail, source_url=final_url)
            if cand.metadata.play_urls:
                return cand, final_url

        dom_urls = self._extract_dom_video_urls(page)
        if dom_urls:
            fallback_id = target_id or "douyin_video"
            meta = VideoMetadata(
                aweme_id=fallback_id,
                play_urls=dom_urls,
                source_url=final_url,
            )
            return VideoCandidate(metadata=meta), final_url

        return None, final_url

    def extract_video(self, raw_input: str) -> tuple[VideoMetadata, dict[str, str], str]:
        """Navigate to a Douyin video URL and return (VideoMetadata, cookies, user_agent)."""
        target_url = extract_douyin_url(raw_input)
        with self._borrow_page() as page:
            cand, final_url = self._extract_detail_on_page(page, target_url)
            cookies = _cookies_to_dict(page.cookies(all_domains=True))
            user_agent = str(page.user_agent or "")

            if cand is not None:
                return cand.metadata, cookies, user_agent

            title = page.title or ""
            raise RuntimeError(
                f"Could not extract video stream from {final_url!r} (page title: {title!r}). "
                "Douyin may have shown a login wall or captcha."
            )

    def extract_kol_posts(
        self, raw_input: str, max_videos: int = 20, fallback_detail_limit: int = 5
    ) -> tuple[str, str, str, list[VideoCandidate], dict[str, str], str]:
        """Fetch recent posts from a KOL profile URL or sec_uid."""
        target_url = extract_kol_url(raw_input)
        self.last_profile_meta = {}
        with self._borrow_page() as page:
            page.listen.start(["aweme/v1/web/aweme/post", "aweme/v1/web/user/profile/other"])
            page.get(target_url, timeout=self.timeout_seconds)

            sec_uid = extract_sec_uid_from_url(target_url)
            nickname = ""
            follower_count = 0
            candidates: list[VideoCandidate] = []
            seen_ids: set[str] = set()
            saw_empty_post = False
            saw_profile = False

            for packet in page.listen.steps(timeout=min(self.timeout_seconds, 15.0)):
                if packet and "aweme/post" in (packet.url or ""):
                    raw_body = packet.response.body if packet.response else None
                    if raw_body in (None, "", b""):
                        saw_empty_post = True

                body = _parse_packet_json(packet)
                if body:
                    user_info = body.get("user")
                    if isinstance(user_info, dict):
                        saw_profile = True
                        sec_uid = str(user_info.get("sec_uid") or sec_uid)
                        nickname = str(user_info.get("nickname") or nickname)
                        fc = int(
                            user_info.get("follower_count")
                            or user_info.get("mplatform_followers_count")
                            or 0
                        )
                        if fc > follower_count:
                            follower_count = fc

                    aweme_list = body.get("aweme_list")
                    if isinstance(aweme_list, list):
                        for item in aweme_list:
                            if not isinstance(item, dict):
                                continue
                            author_obj = item.get("author") or {}
                            if isinstance(author_obj, dict) and follower_count == 0:
                                fc = int(
                                    author_obj.get("follower_count")
                                    or author_obj.get("mplatform_followers_count")
                                    or 0
                                )
                                if fc > follower_count:
                                    follower_count = fc
                            cand = parse_aweme_candidate(
                                item,
                                source_url=f"https://www.douyin.com/video/{item.get('aweme_id', '')}",
                            )
                            if cand.metadata.aweme_id and cand.metadata.aweme_id not in seen_ids:
                                seen_ids.add(cand.metadata.aweme_id)
                                candidates.append(cand)
                                if not sec_uid and cand.metadata.author_sec_uid:
                                    sec_uid = cand.metadata.author_sec_uid
                                if not nickname and cand.metadata.author_name:
                                    nickname = cand.metadata.author_name
                            if len(candidates) >= max_videos:
                                break

                if len(candidates) >= max_videos or (candidates and saw_profile):
                    break
                if saw_empty_post and saw_profile:
                    break

            self.last_profile_meta = {"follower_count": follower_count}

            final_url = page.url or target_url
            sec_uid = sec_uid or extract_sec_uid_from_url(final_url)
            if not candidates:
                _check_captcha(page, final_url)

            # Guest fallback: when Douyin returns empty aweme/post JSON without login,
            # read visible video links from the profile DOM and inspect up to `fallback_detail_limit`.
            if not candidates and fallback_detail_limit > 0:
                dom_links = self._extract_dom_profile_video_urls(
                    page, min(max_videos, fallback_detail_limit)
                )
                for video_url in dom_links:
                    page.listen.stop()
                    cand, _ = self._extract_detail_on_page(page, video_url)
                    if cand is not None and cand.metadata.aweme_id not in seen_ids:
                        seen_ids.add(cand.metadata.aweme_id)
                        candidates.append(cand)

            cookies = _cookies_to_dict(page.cookies(all_domains=True))
            user_agent = str(page.user_agent or "")
            return sec_uid, nickname, final_url, candidates[:max_videos], cookies, user_agent

    def search_fashion_posts(
        self,
        keyword: str,
        max_videos: int = 20,
        *,
        max_scrolls: int = 0,
        known_sec_uids: set[str] | None = None,
        target_new_kols: int = 0,
        candidate_filter: Any = None,
    ) -> tuple[list[VideoCandidate], dict[str, str], str]:
        """Search Douyin videos by keyword and scroll deeper when few unknown KOLs appear."""
        search_url = f"https://www.douyin.com/search/{quote(keyword)}?type=video"
        known = known_sec_uids or set()
        with self._borrow_page() as page:
            page.listen.start(
                [
                    "aweme/v1/web/search/item",
                    "aweme/v1/web/general/search",
                ]
            )
            page.get(search_url, timeout=self.timeout_seconds)

            candidates: list[VideoCandidate] = []
            seen_ids: set[str] = set()
            new_authors: set[str] = set()

            def _consume_packets(wait_sec: float) -> int:
                added = 0
                for packet in page.listen.steps(timeout=wait_sec):
                    body = _parse_packet_json(packet)
                    if not body:
                        continue
                    items = body.get("data") or body.get("aweme_list") or []
                    if not isinstance(items, list):
                        continue
                    for entry in items:
                        if not isinstance(entry, dict):
                            continue
                        aweme = entry.get("aweme_info") or entry
                        if not isinstance(aweme, dict) or not aweme.get("aweme_id"):
                            continue
                        cand = parse_aweme_candidate(
                            aweme,
                            source_url=f"https://www.douyin.com/video/{aweme['aweme_id']}",
                        )
                        if cand.metadata.aweme_id not in seen_ids:
                            seen_ids.add(cand.metadata.aweme_id)
                            candidates.append(cand)
                            added += 1
                            sec_uid = cand.metadata.author_sec_uid
                            if sec_uid and sec_uid not in known:
                                if candidate_filter is None or candidate_filter(cand):
                                    new_authors.add(sec_uid)
                        if len(candidates) >= max_videos:
                            break
                    if added > 0:
                        break
                return added

            _consume_packets(min(self.timeout_seconds, 20.0))

            for _ in range(max(0, max_scrolls)):
                if len(candidates) >= max_videos:
                    break
                if target_new_kols > 0 and len(new_authors) >= target_new_kols:
                    break
                try:
                    page.run_js("window.scrollBy(0, 1800);")
                except Exception:  # noqa: BLE001
                    break
                added_more = _consume_packets(min(self.timeout_seconds, 7.0))
                if added_more == 0:
                    break

            if not candidates:
                _check_captcha(page, page.url or search_url)

            cookies = _cookies_to_dict(page.cookies(all_domains=True))
            user_agent = str(page.user_agent or "")
            return candidates[:max_videos], cookies, user_agent

    def open_auth_session(self, start_url: str = "https://www.douyin.com/") -> None:
        """Launch visible Chrome with the shared profile so the user can sign in once."""
        saved_headless = self.headless
        self.headless = False
        page = self._create_page()
        try:
            page.get(start_url, timeout=self.timeout_seconds)
            input(
                "\n[AUTH] Hay dang nhap / xac minh tren cua so Chrome vua mo, "
                "sau do nhan Enter tai day de luu phien va dong trinh duyet..."
            )
        finally:
            self.headless = saved_headless
            page.quit()
