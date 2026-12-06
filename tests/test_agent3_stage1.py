"""Stage 1 tests for Agent 3 config, DOM probe parser, and CLI exit codes."""

import json
from pathlib import Path

from src.agent3_publisher import cli
from src.agent3_publisher.config import load_publisher_config, set_publisher_config_value
from src.agent3_publisher.models import UiProbeResult
from src.agent3_publisher.tiktok_browser import TikTokCaptchaError, inspect_dom_payload


def test_publisher_config_load_and_openclaw_cadence_set(tmp_path: Path) -> None:
    cfg_path = tmp_path / "publisher.yaml"
    cfg_default = load_publisher_config(cfg_path)
    assert cfg_default.publish.mode == "post"
    assert cfg_default.publish.max_posts_per_run == 1

    k1, v1 = set_publisher_config_value(cfg_path, "publish.daily_post_cap", "4")
    k2, v2 = set_publisher_config_value(cfg_path, "publish.min_hours_between_posts", "3.5")
    assert (k1, v1) == ("publish.daily_post_cap", 4)
    assert (k2, v2) == ("publish.min_hours_between_posts", 3.5)

    reloaded = load_publisher_config(cfg_path)
    assert reloaded.publish.daily_post_cap == 4
    assert reloaded.publish.min_hours_between_posts == 3.5


def test_inspect_dom_payload_detects_studio_controls_login_and_captcha() -> None:
    studio = inspect_dom_payload(
        {
            "url": "https://www.tiktok.com/tiktokstudio/upload",
            "title": "TikTok Studio",
            "has_file_input": True,
            "has_caption_box": True,
            "has_captcha_el": False,
            "body_text": "Upload video Description Sounds Schedule Post",
            "labels": ["Select video", "Sounds", "Schedule", "Post"],
        }
    )
    assert studio.logged_in is True
    assert studio.captcha_detected is False
    assert studio.has_file_input is True
    assert studio.has_sound_button is True
    assert studio.has_schedule_toggle is True
    assert studio.has_post_button is True

    login = inspect_dom_payload(
        {
            "url": "https://www.tiktok.com/login",
            "title": "Log in | TikTok",
            "has_file_input": False,
            "has_caption_box": False,
            "has_captcha_el": False,
            "body_text": "Log in to TikTok",
            "labels": ["Use QR code"],
        }
    )
    assert login.logged_in is False

    captcha = inspect_dom_payload(
        {
            "url": "https://www.tiktok.com/tiktokstudio/upload",
            "has_captcha_el": True,
            "body_text": "Verify to continue: Drag the slider",
            "labels": [],
        }
    )
    assert captcha.captcha_detected is True


def test_cli_probe_ui_returns_exit_code_2_on_captcha_and_0_when_ready(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    cfg_path = tmp_path / "publisher.yaml"

    class _CaptchaClient:
        def __init__(self, **_kw):
            pass

        def probe_upload_ui(self, **_kw):
            raise TikTokCaptchaError("Captcha triggered")

    monkeypatch.setattr(cli, "TikTokBrowserClient", _CaptchaClient)
    rc_cap = cli.main(["--config", str(cfg_path), "probe-ui", "--json"])
    assert rc_cap == 2
    assert json.loads(capsys.readouterr().out)["error"] == "captcha_required"

    class _ReadyClient:
        def __init__(self, **_kw):
            pass

        def probe_upload_ui(self, **_kw):
            return UiProbeResult(
                url="https://www.tiktok.com/tiktokstudio/upload",
                logged_in=True,
                has_file_input=True,
                has_caption_box=True,
                has_sound_button=True,
                has_post_button=True,
                notes="OK",
            )

    monkeypatch.setattr(cli, "TikTokBrowserClient", _ReadyClient)
    rc_ok = cli.main(["--config", str(cfg_path), "probe-ui", "--json"])
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["has_sound_button"] is True
