"""TikTok Studio Chrome session client for Stage 1 auth & UI probing."""

from __future__ import annotations

from pathlib import Path
import re
import socket
import sys
import time
from typing import Any
from urllib.parse import quote_plus

from DrissionPage import ChromiumOptions, ChromiumPage
from DrissionPage.errors import BrowserConnectError, ContextLostError, PageDisconnectedError

from src.agent3_publisher.models import (
    PublishStatus,
    ScrapedPostMetrics,
    UiProbeResult,
    UploadOutcome,
)
from src.agent3_publisher.vn_hashtag_radar import extract_hashtags_from_captions

DEFAULT_TIKTOK_PROFILE_DIR = Path("data/tiktok_profile")
TIKTOK_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload"
TIKTOK_CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"
TIKTOK_SEARCH_URL = "https://www.tiktok.com/search/video?q={query}"
TIKTOK_CREATIVE_CENTER_URL = (
    "https://ads.tiktok.com/business/creativecenter/inspiration/popular/hashtag/pc/en?countryCode=VN"
)
TIKTOK_LOGIN_URL = "https://www.tiktok.com/login"


class TikTokCaptchaError(RuntimeError):
    """Raised when TikTok requires human CAPTCHA verification (never bypass)."""


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_VIDEO_ID_RE = re.compile(r"/(?:video|analytics)/(\d+)|[?&](?:videoId|item_id)=(\d+)")
_CAPTCHA_TOKENS = (
    "verify to continue",
    "drag the slider",
    "captcha",
    "verifycenter",
    "secsdk-captcha",
)


def parse_compact_count(raw: Any) -> int:
    """Parse TikTok counters like '1.2K', '3.5M', '1,234' into integers."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return max(0, int(raw))
    text = str(raw or "").strip().upper().replace(",", "")
    if not text or text in ("-", "--", "N/A"):
        return 0
    mult = 1.0
    if text.endswith("K"):
        mult = 1_000.0
        text = text[:-1].strip()
    elif text.endswith("M"):
        mult = 1_000_000.0
        text = text[:-1].strip()
    elif text.endswith("B"):
        mult = 1_000_000_000.0
        text = text[:-1].strip()
    match = re.search(r"[\d.]+", text)
    if not match:
        return 0
    try:
        return max(0, int(round(float(match.group(0)) * mult)))
    except ValueError:
        return 0


def parse_metric_float(raw: Any) -> float:
    """Parse percentages ('42.5%') or watch durations ('12.4s', '0:14') into floats."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return max(0.0, float(raw))
    text = str(raw or "").strip().replace(",", ".")
    if not text or text in ("-", "--", "N/A"):
        return 0.0
    time_match = re.fullmatch(r"(\d+):(\d+(?:\.\d+)?)", text)
    if time_match:
        mins = float(time_match.group(1))
        secs = float(time_match.group(2))
        return round(mins * 60.0 + secs, 2)
    num_match = re.search(r"[\d.]+", text)
    if not num_match:
        return 0.0
    try:
        return round(max(0.0, float(num_match.group(0))), 2)
    except ValueError:
        return 0.0


def extract_tiktok_video_id(url: str) -> str:
    match = _VIDEO_ID_RE.search(str(url or ""))
    if not match:
        return ""
    return match.group(1) or match.group(2) or ""


def parse_channel_metrics_rows(raw_rows: list[dict[str, Any]]) -> list[ScrapedPostMetrics]:
    """Normalize raw JS-scraped TikTok Studio Content & Analytics rows."""
    results: list[ScrapedPostMetrics] = []
    for row in raw_rows:
        url = str(row.get("tiktok_url") or "").strip()
        vid = str(row.get("tiktok_video_id") or "").strip() or extract_tiktok_video_id(url)
        caption = str(row.get("caption") or "").strip()
        if not vid and not url and not caption:
            continue
        results.append(
            ScrapedPostMetrics(
                tiktok_video_id=vid,
                tiktok_url=url,
                caption=caption,
                views=parse_compact_count(row.get("views")),
                likes=parse_compact_count(row.get("likes")),
                comments=parse_compact_count(row.get("comments")),
                shares=parse_compact_count(row.get("shares")),
                avg_watch_sec=parse_metric_float(row.get("avg_watch_sec")),
                full_watch_pct=parse_metric_float(row.get("full_watch_pct")),
                fyp_pct=parse_metric_float(row.get("fyp_pct")),
                search_pct=parse_metric_float(row.get("search_pct")),
                eligibility_status=str(row.get("eligibility_status") or "").strip(),
                sound_title=str(row.get("sound_title") or "").strip(),
                posted_at=int(row.get("posted_at") or 0),
            )
        )
    return results


def _has_captcha_signal(url: str, body_text: str, has_captcha_el: bool = False) -> bool:
    if has_captcha_el:
        return True
    low_url = str(url or "").lower()
    low_body = str(body_text or "").lower()
    return any(tok in low_body or tok in low_url for tok in _CAPTCHA_TOKENS)


def inspect_dom_payload(payload: dict[str, Any]) -> UiProbeResult:
    """Convert raw JS DOM probe dict into a structured `UiProbeResult`."""
    url = str(payload.get("url") or "")
    title = str(payload.get("title") or "")
    body_text = str(payload.get("body_text") or "").lower()
    labels = [str(x).strip() for x in (payload.get("labels") or []) if str(x).strip()]
    labels_low = [x.lower() for x in labels]

    captcha_hit = bool(payload.get("has_captcha_el")) or any(
        tok in body_text or tok in url.lower()
        for tok in (
            "verify to continue",
            "drag the slider",
            "captcha",
            "verifycenter",
            "secsdk-captcha",
        )
    )
    logged_in = (
        "/login" not in url.lower()
        and "log in to tiktok" not in body_text
        and "đăng nhập vào tiktok" not in body_text
        and (bool(payload.get("has_file_input")) or "tiktokstudio" in url.lower())
    )

    def _has_any_label(tokens: tuple[str, ...]) -> bool:
        return any(any(t in lbl for t in tokens) for lbl in labels_low)

    has_sound = _has_any_label(("sound", "âm thanh", "nhạc", "add sound", "music"))
    has_schedule = _has_any_label(("schedule", "lên lịch", "hẹn giờ"))
    has_post = _has_any_label(("post", "đăng"))
    has_product = _has_any_label(("add link", "product", "sản phẩm", "thêm liên kết", "showcase"))

    note = ""
    if captcha_hit:
        note = "TikTok yêu cầu xác minh CAPTCHA — hãy mở auth để xử lý thủ công."
    elif not logged_in:
        note = "Chưa đăng nhập TikTok trong profile hiện tại — hãy chạy lệnh auth."
    else:
        note = "Đã vào giao diện TikTok Studio Upload."

    return UiProbeResult(
        url=url,
        logged_in=logged_in,
        captcha_detected=captcha_hit,
        has_file_input=bool(payload.get("has_file_input")),
        has_caption_box=bool(payload.get("has_caption_box")),
        has_sound_button=has_sound,
        has_schedule_toggle=has_schedule,
        has_post_button=has_post,
        has_product_link=has_product,
        page_title=title,
        detected_labels=labels[:25],
        notes=note,
    )


class TikTokBrowserClient:
    """DrissionPage wrapper using persistent `data/tiktok_profile/`."""

    def __init__(
        self,
        *,
        profile_dir: Path = DEFAULT_TIKTOK_PROFILE_DIR,
        headless: bool = False,
        timeout_seconds: float = 25.0,
        verbose: bool = True,
    ) -> None:
        self.profile_dir = profile_dir
        self.headless = headless
        self.timeout_seconds = timeout_seconds
        self.verbose = verbose

    def _log(self, message: str) -> None:
        if self.verbose:
            print(f"[Agent 3] {message}", file=sys.stderr, flush=True)

    def _create_page(self) -> ChromiumPage:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        options = ChromiumOptions()
        options.set_local_port(_find_free_port())
        options.set_user_data_path(str(self.profile_dir.resolve()))
        options.headless(self.headless)
        options.set_load_mode("none")
        options.set_argument("--disable-blink-features=AutomationControlled")
        try:
            return ChromiumPage(addr_or_opts=options)
        except BrowserConnectError as exc:
            raise RuntimeError(
                f"Khong the mo Chrome voi profile '{self.profile_dir}' vi dang co 1 cua so Chrome khac dung chung profile nay."
            ) from exc

    def open_auth_session(self, start_url: str = TIKTOK_LOGIN_URL) -> None:
        """Open visible Chrome and stay open until TikTok Studio loads after login or browser closes."""
        saved_headless = self.headless
        self.headless = False
        target_url = (
            "https://www.tiktok.com/login?redirect_url=https%3A%2F%2Fwww.tiktok.com%2Ftiktokstudio%2Fupload"
            if start_url == TIKTOK_UPLOAD_URL or start_url == TIKTOK_LOGIN_URL
            else start_url
        )
        page = self._create_page()
        try:
            try:
                page.get(target_url, timeout=self.timeout_seconds)
            except Exception:
                pass
            print(
                "\n[AUTH TIKTOK] Cửa sổ Chrome đang mở — bạn cứ đăng nhập tài khoản Cá nhân "
                "(bằng mã QR hoặc mật khẩu). Trình duyệt sẽ giữ nguyên tới khi đăng nhập xong..."
            )
            while True:
                time.sleep(1.2)
                try:
                    if not page.states.is_alive:
                        break
                    cur_url = str(page.url or "").lower()
                    if cur_url and "/login" not in cur_url and "tiktokstudio" in cur_url:
                        has_upload = bool(
                            page.run_js("return !!document.querySelector('input[type=\"file\"]');")
                        )
                        if has_upload:
                            time.sleep(2.5)
                            print("[AUTH TIKTOK] Đã nhận phiên đăng nhập TikTok Studio thành công!")
                            break
                except ContextLostError:
                    # Page is mid-navigation/redirect during login; keep waiting.
                    continue
                except (BrowserConnectError, PageDisconnectedError):
                    break
                except Exception:
                    continue
        finally:
            self.headless = saved_headless
            try:
                page.quit()
            except Exception:
                pass

    def probe_upload_ui(
        self,
        upload_url: str = TIKTOK_UPLOAD_URL,
        *,
        sample_file: Path | None = None,
    ) -> UiProbeResult:
        """Inspect TikTok Studio upload controls (optionally after attaching a sample video, never posting)."""
        if sample_file is not None and not sample_file.is_file():
            raise FileNotFoundError(f"Sample file not found: {sample_file}")

        self._log(f"1/6 Mở TikTok Studio để đăng video '{video_path.name}'...")
        page = self._create_page()
        try:
            try:
                page.get(upload_url, timeout=self.timeout_seconds)
            except Exception:
                pass
            deadline = time.time() + min(15.0, self.timeout_seconds)
            while time.time() < deadline:
                try:
                    ready = page.run_js(
                        """
                        const hasFile = !!document.querySelector('input[type="file"]');
                        const isLogin = location.href.includes('/login') && document.readyState === 'complete';
                        return hasFile || isLogin;
                        """
                    )
                    if ready:
                        break
                except ContextLostError:
                    pass
                except Exception:
                    pass
                time.sleep(0.8)

            if sample_file is not None:
                try:
                    file_el = page.ele('css:input[type="file"]', timeout=6)
                    if file_el:
                        file_el.input(str(sample_file.resolve()))
                        post_deadline = time.time() + min(22.0, self.timeout_seconds)
                        while time.time() < post_deadline:
                            try:
                                loaded_form = page.run_js(
                                    """
                                    const cap = !!document.querySelector('[contenteditable="true"], textarea');
                                    const btns = Array.from(document.querySelectorAll('button, [role="button"]'))
                                        .map(b => (b.innerText || '').trim().toLowerCase());
                                    const hasPost = btns.some(t => t === 'post' || t === 'đăng' || t.includes('schedule'));
                                    return cap || hasPost;
                                    """
                                )
                                if loaded_form:
                                    time.sleep(2.0)
                                    break
                            except ContextLostError:
                                pass
                            except Exception:
                                pass
                            time.sleep(1.0)
                except Exception:
                    pass

            raw_probe: dict[str, Any] = {}
            for _ in range(4):
                try:
                    res_js = page.run_js(
                        """
                        const labels = [];
                        document.querySelectorAll('button, [role="button"], label, a, span').forEach(el => {
                            const txt = (el.innerText || el.getAttribute('aria-label') || '').trim();
                            if (txt && txt.length >= 2 && txt.length <= 45 && !labels.includes(txt)) {
                                labels.push(txt);
                            }
                        });
                        return {
                            url: location.href,
                            title: document.title || '',
                            has_file_input: !!document.querySelector('input[type="file"]'),
                            has_caption_box: !!document.querySelector('[contenteditable="true"], textarea'),
                            has_captcha_el: !!document.querySelector('[id*="captcha"], [class*="captcha"], iframe[src*="captcha"]'),
                            body_text: (document.body ? document.body.innerText : '').slice(0, 1200),
                            labels: labels.slice(0, 60)
                        };
                        """
                    )
                    if isinstance(res_js, dict):
                        raw_probe = res_js
                        break
                except ContextLostError:
                    time.sleep(0.8)
            res = inspect_dom_payload(raw_probe)
            if res.captcha_detected:
                raise TikTokCaptchaError(res.notes)
            return res
        finally:
            page.quit()

    def _dismiss_onboarding_popups(self, page: ChromiumPage) -> None:
        try:
            page.run_js(
                """
                document.querySelectorAll('button').forEach(b => {
                    const t = (b.innerText || '').trim().toLowerCase();
                    if (t === 'got it' || t === 'not now' || t === 'skip') b.click();
                });
                """
            )
        except Exception:
            pass

    def _wait_for_post_button_ready(
        self, page: ChromiumPage, *, timeout_sec: float = 120.0, stage_label: str = "kiểm duyệt ban đầu"
    ) -> bool:
        """Wait until TikTok upload & copyright/content checks finish enabling the Post button."""
        started = time.time()
        deadline = started + max(15.0, timeout_sec)
        last_ping = started
        while time.time() < deadline:
            try:
                ok = page.run_js(
                    """
                    const p = document.querySelector('button[data-e2e="post_video_button"]');
                    const cap = document.querySelector('[contenteditable="true"].public-DraftEditor-content, [contenteditable="true"]');
                    if (!p || !cap) return false;
                    return !p.disabled
                        && p.getAttribute('data-disabled') !== 'true'
                        && p.getAttribute('aria-disabled') !== 'true';
                    """
                )
                if ok:
                    return True
            except ContextLostError:
                pass
            except Exception:
                pass
            now = time.time()
            if now - last_ping >= 10.0:
                self._log(f"Đang chờ TikTok {stage_label}... ({int(now - started)}s)")
                last_ping = now
            time.sleep(1.2)
        return False

    def _select_sound_on_studio(
        self,
        page: ChromiumPage,
        *,
        sound_query: str = "",
    ) -> str:
        """Attempt Trick-1 sound picking via Search / Favourites / For You / Unlimited; returns title or ''."""
        try:
            opened = page.run_js(
                """
                const btn = Array.from(document.querySelectorAll('button.editor-entrance, button'))
                    .find(b => (b.innerText || '').trim().toLowerCase() === 'sounds');
                if (btn) { btn.click(); return true; }
                return false;
                """
            )
            if not opened:
                return ""
            time.sleep(2.5)

            if sound_query.strip():
                search_inp = page.ele('css:input[placeholder="Search sounds"]', timeout=4)
                if search_inp:
                    search_inp.click()
                    search_inp.input(sound_query.strip() + "\n")
                    time.sleep(3.5)

            chosen_title = ""
            tab_groups: list[tuple[str, ...]] = (
                [("")]
                if sound_query.strip()
                else [("favourites", "favorites"), ("for you",), ("unlimited",)]
            )
            for tab_aliases in tab_groups:
                if tab_aliases and tab_aliases[0]:
                    page.run_js(
                        """
                        const aliases = arguments[0].split(',');
                        const tab = Array.from(document.querySelectorAll('button[role="tab"]'))
                            .find(b => aliases.includes((b.innerText || '').trim().toLowerCase()));
                        if (tab) tab.click();
                        """,
                        ",".join(tab_aliases),
                    )
                    time.sleep(3.0)

                row_picked = page.run_js(
                    """
                    const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'))
                        .filter(p => !p.hidden && p.getBoundingClientRect().height > 0);
                    const scope = panels[0] || document;
                    const rows = Array.from(scope.querySelectorAll('div[role="listitem"][data-item-id]'));
                    if (!rows.length) return null;
                    const row = rows[0];
                    row.scrollIntoView({block: 'center'});
                    return row.getAttribute('data-item-id') || '';
                    """
                )
                if not row_picked:
                    continue
                row_el = page.ele(f'css:div[role="listitem"][data-item-id="{row_picked}"]', timeout=3)
                if not row_el:
                    continue
                try:
                    row_el.hover()
                    time.sleep(0.6)
                except Exception:
                    pass

                picked = page.run_js(
                    """
                    const itemId = arguments[0];
                    const row = document.querySelector(`div[role="listitem"][data-item-id="${itemId}"]`);
                    if (!row) return '';
                    const titleEl = row.querySelector('.MusicPanelMusicItem__infoBasicTitle');
                    const title = titleEl ? (titleEl.innerText || '').trim() : '';
                    const plusIcon = row.querySelector('[data-testid="PlusBold"], [data-icon="PlusBold"], [data-icon="plus-bold"]');
                    let targetBtn = plusIcon ? plusIcon.closest('button, [role="button"]') : null;
                    if (!targetBtn) {
                        const btns = Array.from(row.querySelectorAll('button, [role="button"]'))
                            .filter(b => b.getBoundingClientRect().width > 0);
                        if (btns.length) targetBtn = btns[btns.length - 1];
                    }
                    if (targetBtn) {
                        targetBtn.click();
                        return title || 'Selected Sound';
                    }
                    return '';
                    """,
                    row_picked,
                )
                if isinstance(picked, str) and picked.strip():
                    chosen_title = picked.strip()
                    break

            time.sleep(1.5)
            if chosen_title:
                for _ in range(8):
                    saved = page.run_js(
                        """
                        const saveBtn = Array.from(document.querySelectorAll('button'))
                            .find(b => (b.innerText || '').trim().toLowerCase() === 'save');
                        if (!saveBtn) return false;
                        if (saveBtn.disabled || saveBtn.getAttribute('data-disabled') === 'true') return false;
                        saveBtn.click();
                        return true;
                        """
                    )
                    if saved:
                        break
                    time.sleep(0.6)
                time.sleep(2.0)
                sound_banner = page.run_js(
                    """
                    const sc = document.querySelector('.sound-container, .sound');
                    return sc ? (sc.innerText || '').split('\\n')[0].trim() : '';
                    """
                )
                if isinstance(sound_banner, str) and sound_banner.strip() and "original sound" not in sound_banner.lower():
                    chosen_title = sound_banner.strip()
            else:
                page.run_js(
                    """
                    const cancelBtn = Array.from(document.querySelectorAll('button'))
                        .find(b => (b.innerText || '').trim().toLowerCase() === 'cancel');
                    if (cancelBtn) cancelBtn.click();
                    """
                )
                time.sleep(0.8)
                # Dismiss "Are you sure that you want to exit?" modal if Sound editor popped it
                page.run_js(
                    """
                    const modal = document.querySelector('[role="dialog"], .TUXModal, [class*="modal"]');
                    if (modal && (modal.innerText || '').toLowerCase().includes('progress and changes')) {
                        const exitBtn = Array.from(modal.querySelectorAll('button'))
                            .find(b => (b.innerText || '').trim().toLowerCase() === 'exit');
                        if (exitBtn) exitBtn.click();
                    }
                    """
                )
            return chosen_title
        except Exception:
            return ""

    def upload_video(
        self,
        video_path: Path,
        *,
        caption: str,
        hashtags: list[str] | None = None,
        sound_mode: str = "auto",
        sound_query: str = "",
        publish_mode: str = "post",
        upload_url: str = TIKTOK_UPLOAD_URL,
    ) -> UploadOutcome:
        """Upload one edited MP4 to TikTok Studio Web, attach caption/sound, wait for checks, and Post."""
        if not video_path.is_file():
            raise FileNotFoundError(f"Edited video not found: {video_path}")

        clean_tags = [f"#{t.strip().lstrip('#')}" for t in (hashtags or []) if t.strip()]
        full_caption = " ".join(part for part in [caption.strip(), " ".join(clean_tags)] if part).strip()

        self._log(f"1/6 Mở TikTok Studio để đăng video '{video_path.name}'...")
        page = self._create_page()
        try:
            try:
                page.get(upload_url, timeout=self.timeout_seconds)
            except Exception:
                pass

            deadline = time.time() + min(20.0, self.timeout_seconds)
            while time.time() < deadline:
                try:
                    state = page.run_js(
                        """
                        return {
                            url: location.href,
                            has_file: !!document.querySelector('input[type="file"]'),
                            has_captcha: !!document.querySelector('[id*="captcha"], [class*="captcha"], iframe[src*="captcha"]'),
                            body: (document.body ? document.body.innerText : '').slice(0, 600).toLowerCase()
                        };
                        """
                    )
                    if isinstance(state, dict):
                        if state.get("has_captcha") or "captcha" in str(state.get("url", "")).lower():
                            raise TikTokCaptchaError("TikTok yêu cầu xác minh CAPTCHA.")
                        if "/login" in str(state.get("url", "")).lower():
                            return UploadOutcome(
                                success=False,
                                status=PublishStatus.FAILED,
                                error_message="Chưa đăng nhập TikTok — hãy chạy lệnh auth.",
                            )
                        if state.get("has_file"):
                            break
                except TikTokCaptchaError:
                    raise
                except Exception:
                    pass
                time.sleep(0.8)

            file_el = page.ele('css:input[type="file"]', timeout=10)
            if not file_el:
                return UploadOutcome(
                    success=False,
                    status=PublishStatus.FAILED,
                    error_message="Không tìm thấy ô chọn file upload trên TikTok Studio.",
                )
            self._log(f"2/6 Đang nạp file '{video_path.name}' và chờ TikTok kiểm duyệt video...")
            file_el.input(str(video_path.resolve()))

            if not self._wait_for_post_button_ready(
                page,
                timeout_sec=max(110.0, self.timeout_seconds * 4.0),
                stage_label="tải lên & kiểm duyệt video",
            ):
                return UploadOutcome(
                    success=False,
                    status=PublishStatus.FAILED,
                    error_message="Quá thời gian chờ tải lên hoặc kiểm duyệt ban đầu trên TikTok Studio.",
                )

            self._dismiss_onboarding_popups(page)
            time.sleep(0.5)

            if full_caption:
                self._log(f"3/6 Đã qua kiểm duyệt — đang điền mô tả & {len(clean_tags)} hashtag...")
                cap_el = page.ele('css:[contenteditable="true"].public-DraftEditor-content', timeout=5) or page.ele(
                    'css:[contenteditable="true"]', timeout=5
                )
                if cap_el:
                    cap_el.click()
                    time.sleep(0.2)
                    page.run_js(
                        """
                        const ed = document.querySelector('[contenteditable="true"].public-DraftEditor-content, [contenteditable="true"]');
                        if (ed) {
                            ed.focus();
                            document.execCommand('selectAll', false, null);
                            document.execCommand('delete', false, null);
                        }
                        """
                    )
                    time.sleep(0.2)
                    cap_el.input(full_caption)
                    time.sleep(0.6)

            sound_title = ""
            if sound_mode != "none":
                self._log("4/6 Đang mở mục Âm thanh để chọn nhạc trên TikTok Studio...")
                sound_title = self._select_sound_on_studio(page, sound_query=sound_query)
                if sound_title:
                    self._log(f"4/6 Đã chọn nhạc '{sound_title}' — chờ kiểm tra bản quyền âm thanh...")
                else:
                    self._log("4/6 Không chọn được bài nhạc riêng — tiếp tục kiểm tra trước khi đăng...")
                # Re-wait until copyright/content checks clear after attaching sound
                self._wait_for_post_button_ready(
                    page, timeout_sec=90.0, stage_label="kiểm duyệt âm thanh"
                )
            else:
                self._log("4/6 Bỏ qua chọn nhạc (sound_mode=none).")

            self._dismiss_onboarding_popups(page)
            post_btn = page.ele('css:button[data-e2e="post_video_button"]', timeout=6)
            if not post_btn:
                return UploadOutcome(
                    success=False,
                    status=PublishStatus.FAILED,
                    sound_title=sound_title,
                    error_message="Không tìm thấy nút Post sau khi hoàn tất kiểm duyệt.",
                )
            self._log("5/6 Đang bấm nút Đăng bài và chờ TikTok xác nhận...")
            post_btn.click()

            confirm_deadline = time.time() + 60.0
            posted_confirmed = False
            final_url = ""
            while time.time() < confirm_deadline:
                try:
                    # Dismiss any "Post now?" / "Continue to post?" confirmation modal while checking
                    page.run_js(
                        """
                        document.querySelectorAll('[role="dialog"] button, .TUXModal button, [class*="modal"] button').forEach(b => {
                            const t = (b.innerText || '').trim().toLowerCase();
                            if (t === 'post now' || t === 'continue' || t === 'confirm' || t === 'post') b.click();
                        });
                        """
                    )
                    info = page.run_js(
                        """
                        const body = (document.body ? document.body.innerText : '').toLowerCase();
                        return {
                            url: location.href,
                            has_captcha: !!document.querySelector('[id*="captcha"], [class*="captcha"]'),
                            ok: location.href.includes('/content')
                                || body.includes('your video is being uploaded')
                                || body.includes('your video has been uploaded')
                                || body.includes('manage your posts')
                                || body.includes('video published')
                                || body.includes('upload another video')
                        };
                        """
                    )
                    if isinstance(info, dict):
                        if info.get("has_captcha"):
                            raise TikTokCaptchaError("TikTok yêu cầu xác minh CAPTCHA khi bấm Đăng.")
                        final_url = str(info.get("url") or "")
                        if info.get("ok"):
                            posted_confirmed = True
                            break
                except TikTokCaptchaError:
                    raise
                except ContextLostError:
                    pass
                except Exception:
                    pass
                time.sleep(1.2)

            if not posted_confirmed:
                return UploadOutcome(
                    success=False,
                    status=PublishStatus.FAILED,
                    sound_title=sound_title,
                    error_message="Đã bấm Post nhưng chưa nhận được trang xác nhận đăng thành công.",
                )

            self._log("6/6 TikTok đã xác nhận đăng bài thành công.")
            return UploadOutcome(
                success=True,
                status=PublishStatus.SCHEDULED if publish_mode == "schedule" else PublishStatus.POSTED,
                tiktok_url=final_url,
                sound_title=sound_title,
            )
        finally:
            try:
                page.quit()
            except Exception:
                pass

    def _scrape_single_video_analytics(self, page: Any, item: dict[str, Any]) -> None:
        analytics_url = str(item.get("analytics_url") or "").strip()
        vid = str(item.get("tiktok_video_id") or "").strip()
        if not analytics_url and vid:
            analytics_url = f"https://www.tiktok.com/tiktokstudio/analytics/{vid}"
        if not analytics_url:
            return
        try:
            page.get(analytics_url, timeout=self.timeout_seconds)
        except Exception:
            return
        deadline = time.time() + min(12.0, self.timeout_seconds)
        while time.time() < deadline:
            try:
                snap = page.run_js(
                    """
                    return {
                        url: location.href,
                        has_captcha: !!document.querySelector('[id*="captcha"], [class*="captcha"], iframe[src*="captcha"]'),
                        body: document.body ? document.body.innerText : ''
                    };
                    """
                )
                if isinstance(snap, dict):
                    body = str(snap.get("body") or "")
                    if _has_captcha_signal(str(snap.get("url") or ""), body, bool(snap.get("has_captcha"))):
                        raise TikTokCaptchaError("TikTok yêu cầu xác minh CAPTCHA khi đọc Analytics video.")
                    low = body.lower()
                    if not item.get("eligibility_status"):
                        if "muted" in low or "tắt tiếng" in low:
                            item["eligibility_status"] = "muted"
                        elif any(
                            tok in low
                            for tok in (
                                "not eligible",
                                "unoriginal",
                                "ai-generated",
                                "ai generated",
                                "do ai",
                                "không đủ điều kiện",
                                "không phải là nguyên tác",
                                "chất lượng thấp",
                                "hạn chế",
                            )
                        ):
                            item["eligibility_status"] = "ineligible"
                        elif any(tok in low for tok in ("removed", "violation", "vi phạm")):
                            item["eligibility_status"] = "violation"
                    if (
                        "average watch time" in low
                        or "watched full video" in low
                        or "thời gian xem trung bình" in low
                        or "for you" in low
                    ):
                        lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
                        for idx, line in enumerate(lines):
                            ll = line.lower()
                            val = lines[idx + 1] if idx + 1 < len(lines) else ""
                            if ("video views" in ll or "lượt xem video" in ll) and val and not item.get("views"):
                                item["views"] = val
                            elif ("average watch time" in ll or "thời gian xem trung bình" in ll) and val:
                                item["avg_watch_sec"] = val
                            elif ("watched full video" in ll or "xem hết video" in ll) and val:
                                item["full_watch_pct"] = val
                            elif (ll == "for you" or "dành cho bạn" in ll) and val and "%" in val:
                                item["fyp_pct"] = val
                            elif (ll == "search" or "tìm kiếm" in ll) and val and "%" in val:
                                item["search_pct"] = val
                        break
            except TikTokCaptchaError:
                raise
            except Exception:
                pass
            time.sleep(0.8)

    def sync_channel_metrics(
        self,
        *,
        max_posts: int = 20,
        fetch_video_analytics: bool = True,
    ) -> list[ScrapedPostMetrics]:
        self._log("Đang mở TikTok Studio (Quản lý nội dung) để quét số liệu bài đăng...")
        page = self._create_page()
        try:
            try:
                page.get(TIKTOK_CONTENT_URL, timeout=self.timeout_seconds)
            except Exception:
                pass

            deadline = time.time() + min(22.0, self.timeout_seconds)
            page_payload: dict[str, Any] = {}
            while time.time() < deadline:
                try:
                    snap = page.run_js(
                        """
                        const body = document.body ? document.body.innerText : '';
                        const low = body.toLowerCase();
                        const hasCaptcha = !!document.querySelector('[id*="captcha"], [class*="captcha"], iframe[src*="captcha"]');
                        const rows = [];
                        const seenHref = new Set();

                        const detectElig = (tLow) => {
                            if (tLow.includes('muted') || tLow.includes('tắt tiếng')) return 'muted';
                            if (
                                tLow.includes('not eligible') || tLow.includes('unoriginal')
                                || tLow.includes('ai-generated') || tLow.includes('ai generated')
                                || tLow.includes('do ai') || tLow.includes('không đủ điều kiện')
                                || tLow.includes('không phải là nguyên tác') || tLow.includes('chất lượng thấp')
                                || tLow.includes('hạn chế')
                            ) return 'ineligible';
                            if (tLow.includes('removed') || tLow.includes('violation') || tLow.includes('vi phạm')) return 'violation';
                            return '';
                        };

                        const pushRowFromEl = (el, videoLink) => {
                            const txt = (el.innerText || '').trim();
                            if (!txt) return;
                            const vLink = videoLink || el.querySelector('a[href*="/video/"]');
                            const anaLink = el.querySelector('a[href*="analytics"]');
                            const lines = txt.split(/\\n+/).map(s => s.trim()).filter(Boolean);
                            const statNums = lines.filter(l => /^\\d+(?:[.,]\\d+)?\\s*[KMBkmb]?$/.test(l));
                            const captionText = vLink ? (vLink.innerText || '').trim() : '';
                            rows.push({
                                tiktok_url: vLink ? vLink.href : '',
                                analytics_url: anaLink ? anaLink.href : '',
                                caption: captionText || lines.find(l => !/^\\d{1,2}:\\d{2}$/.test(l)) || lines[0] || '',
                                views: statNums[0] || '0',
                                likes: statNums[1] || '0',
                                comments: statNums[2] || '0',
                                shares: statNums[3] || '0',
                                eligibility_status: detectElig(txt.toLowerCase()),
                                raw_text: txt.slice(0, 280)
                            });
                        };

                        // TikTok Studio mới dùng DIV wrapper ẩn class -> bám từ anchor a[href*="/video/"] đi lên container chứa đúng 1 bài
                        document.querySelectorAll('a[href*="/video/"]').forEach(a => {
                            const href = a.href || a.getAttribute('href') || '';
                            if (!href || seenHref.has(href)) return;
                            seenHref.add(href);
                            let rowEl = a.closest('tr, [role="row"]');
                            if (!rowEl) {
                                let cur = a;
                                for (let i = 0; i < 10 && cur && cur.parentElement; i++) {
                                    const p = cur.parentElement;
                                    const vids = new Set(
                                        Array.from(p.querySelectorAll('a[href*="/video/"]'))
                                            .map(x => x.href || x.getAttribute('href') || '')
                                            .filter(Boolean)
                                    );
                                    if (vids.size !== 1) break;
                                    cur = p;
                                }
                                rowEl = cur;
                            }
                            if (rowEl) pushRowFromEl(rowEl, a);
                        });

                        // Fallback cho bảng legacy (hoặc mock DOM cũ)
                        if (rows.length === 0) {
                            document.querySelectorAll('table tbody tr, [data-e2e*="post-item"], [class*="table-row"], [class*="post-row"]').forEach(el => {
                                pushRowFromEl(el, null);
                            });
                        }

                        const doneLoading = low.includes('no posts yet')
                            || low.includes('chưa có bài đăng')
                            || rows.length > 0
                            || location.href.includes('/login');
                        return {
                            url: location.href,
                            has_captcha: hasCaptcha,
                            body_text: body.slice(0, 1500),
                            rows: rows,
                            ready: doneLoading
                        };
                        """
                    )
                    if isinstance(snap, dict):
                        page_payload = snap
                        if _has_captcha_signal(
                            str(snap.get("url") or ""),
                            str(snap.get("body_text") or ""),
                            bool(snap.get("has_captcha")),
                        ):
                            raise TikTokCaptchaError("TikTok yêu cầu xác minh CAPTCHA khi đọc dữ liệu kênh.")
                        if snap.get("ready"):
                            break
                except TikTokCaptchaError:
                    raise
                except ContextLostError:
                    pass
                except Exception:
                    pass
                time.sleep(0.9)

            cur_url = str(page_payload.get("url") or "").lower()
            body_low = str(page_payload.get("body_text") or "").lower()
            if "/login" in cur_url or "log in to tiktok" in body_low or "đăng nhập vào tiktok" in body_low:
                raise RuntimeError("Chưa đăng nhập TikTok trong profile hiện tại — hãy chạy lệnh auth.")
            if "no posts yet" in body_low or "chưa có bài đăng" in body_low:
                self._log("Kênh hiện chưa có bài đăng nào trên TikTok Studio.")
                return []

            raw_rows = list(page_payload.get("rows") or [])[: max(1, max_posts)]
            self._log(f"Đọc được {len(raw_rows)} bài trên kênh — đang lấy thêm giữ chân & nguồn đề xuất...")
            if fetch_video_analytics:
                for idx, item in enumerate(raw_rows[: min(len(raw_rows), 10)], 1):
                    self._log(f"  Đang đọc Analytics bài {idx}/{min(len(raw_rows), 10)}...")
                    if item.get("tiktok_video_id") or item.get("analytics_url") or item.get("tiktok_url"):
                        if not item.get("tiktok_video_id"):
                            item["tiktok_video_id"] = extract_tiktok_video_id(
                                str(item.get("analytics_url") or item.get("tiktok_url") or "")
                            )
                        self._scrape_single_video_analytics(page, item)

            return parse_channel_metrics_rows(raw_rows)
        finally:
            try:
                page.quit()
            except Exception:
                pass

    def _scrape_tiktok_search_tags(
        self, page: Any, query: str
    ) -> list[dict[str, Any]]:
        url = TIKTOK_SEARCH_URL.format(query=quote_plus(query))
        try:
            page.get(url, timeout=self.timeout_seconds)
        except Exception:
            pass
        deadline = time.time() + min(15.0, self.timeout_seconds)
        payload: dict[str, Any] = {}
        while time.time() < deadline:
            try:
                snap = page.run_js(
                    """
                    const body = document.body ? document.body.innerText : '';
                    const hasCaptcha = !!document.querySelector('[id*="captcha"], [class*="captcha"], iframe[src*="captcha"]');
                    const items = [];
                    const cards = document.querySelectorAll('[data-e2e="search_video-item"], [data-e2e="search-card-desc"], [class*="DivItemContainer"], [class*="video-feed-item"]');
                    cards.forEach(el => {
                        const txt = (el.innerText || '').trim();
                        if (!txt || !txt.includes('#')) return;
                        const likeEl = el.querySelector('[data-e2e*="like"], strong[data-e2e*="count"]');
                        const likesTxt = likeEl ? (likeEl.innerText || '') : '0';
                        items.push({ text: txt.slice(0, 400), likes_raw: likesTxt });
                    });
                    if (items.length === 0) {
                        document.querySelectorAll('a[href*="/tag/"]').forEach(a => {
                            const txt = (a.innerText || '').trim();
                            if (txt) items.push({ text: txt.startsWith('#') ? txt : ('#' + txt), likes_raw: '0' });
                        });
                    }
                    return {
                        url: location.href,
                        has_captcha: hasCaptcha,
                        body_text: body.slice(0, 1200),
                        items: items.slice(0, 40)
                    };
                    """
                )
                if isinstance(snap, dict):
                    payload = snap
                    if _has_captcha_signal(
                        str(snap.get("url") or ""),
                        str(snap.get("body_text") or ""),
                        bool(snap.get("has_captcha")),
                    ):
                        raise TikTokCaptchaError(
                            f"TikTok yêu cầu xác minh CAPTCHA khi tìm hashtag VN cho '{query}'."
                        )
                    if snap.get("items"):
                        break
            except TikTokCaptchaError:
                raise
            except ContextLostError:
                pass
            except Exception:
                pass
            time.sleep(1.0)

        caption_items = [
            {
                "text": str(it.get("text") or ""),
                "likes": parse_compact_count(it.get("likes_raw")),
            }
            for it in (payload.get("items") or [])
        ]
        return extract_hashtags_from_captions(
            caption_items, seed_query=query, source="tiktok_search"
        )

    def _scrape_creative_center_tags(
        self, page: Any
    ) -> tuple[list[dict[str, Any]], bool]:
        """Try reading VN trending hashtags from TikTok Creative Center (stops cleanly if gated)."""
        try:
            page.get(TIKTOK_CREATIVE_CENTER_URL, timeout=self.timeout_seconds)
        except Exception:
            return [], False
        deadline = time.time() + min(12.0, self.timeout_seconds)
        while time.time() < deadline:
            try:
                snap = page.run_js(
                    """
                    const body = document.body ? document.body.innerText : '';
                    const hasCaptcha = !!document.querySelector('[id*="captcha"], [class*="captcha"], iframe[src*="captcha"]');
                    const tags = [];
                    document.querySelectorAll('a[href*="/hashtag/"], [class*="hashtagName"], [class*="CardPc_title"]').forEach(el => {
                        const t = (el.innerText || '').trim();
                        if (t) tags.push({ text: t.startsWith('#') ? t : ('#' + t), likes: 0 });
                    });
                    if (tags.length === 0 && body.includes('#')) {
                        const matches = body.match(/#[a-zA-Z0-9_\\u00C0-\\u1EF9]{3,32}/g) || [];
                        matches.slice(0, 40).forEach(m => tags.push({ text: m, likes: 0 }));
                    }
                    return {
                        url: location.href,
                        has_captcha: hasCaptcha,
                        body_text: body.slice(0, 1200),
                        tags: tags.slice(0, 40)
                    };
                    """
                )
                if isinstance(snap, dict):
                    if _has_captcha_signal(
                        str(snap.get("url") or ""),
                        str(snap.get("body_text") or ""),
                        bool(snap.get("has_captcha")),
                    ):
                        return [], True
                    if snap.get("tags"):
                        return (
                            extract_hashtags_from_captions(
                                list(snap.get("tags") or []),
                                seed_query="creative_center_vn",
                                source="creative_center",
                            ),
                            False,
                        )
            except Exception:
                pass
            time.sleep(1.0)
        return [], False

    def scrape_vn_trending_hashtags(
        self,
        seed_queries: list[str],
        *,
        use_creative_center: bool = True,
        max_queries: int = 3,
    ) -> dict[str, Any]:
        """Scrape potential Vietnam fashion hashtags from TikTok Search & Creative Center."""
        queries = [q.strip() for q in seed_queries if q.strip()][: max(1, max_queries)]
        page = self._create_page()
        raw_candidates: list[dict[str, Any]] = []
        cc_blocked = False
        try:
            for idx, q in enumerate(queries, 1):
                self._log(f"Săn hashtag VN ({idx}/{len(queries)}): đang tìm '{q}' trên TikTok...")
                raw_candidates.extend(self._scrape_tiktok_search_tags(page, q))
                time.sleep(0.8)
            if use_creative_center:
                self._log("Đang đọc thêm bảng xu hướng TikTok Creative Center (Việt Nam)...")
                cc_tags, cc_blocked = self._scrape_creative_center_tags(page)
                raw_candidates.extend(cc_tags)
            return {
                "queries_scanned": queries,
                "candidates": raw_candidates,
                "creative_center_captcha_blocked": cc_blocked,
            }
        finally:
            try:
                page.quit()
            except Exception:
                pass
