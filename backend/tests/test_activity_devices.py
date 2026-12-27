"""Phone, tablet or computer, and which browser, from a User-Agent (activity/devices.py)."""

import pytest

from activity import devices

IPHONE_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
IPAD = (
    "Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
ANDROID_TABLET = (
    "Mozilla/5.0 (Linux; Android 14; SM-X710) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
ANDROID_PHONE = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
WINDOWS_EDGE = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
WINDOWS_CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAC_FIREFOX = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.7; rv:133.0) Gecko/20100101 Firefox/133.0"
IPHONE_CHROME = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"
)
MAC_SAFARI = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Safari/605.1.15"
)


@pytest.mark.parametrize(
    ("user_agent", "width", "expected"),
    [
        (IPAD, None, "tablet"),
        (ANDROID_TABLET, 400, "tablet"),
        (ANDROID_PHONE, None, "phone"),
        (IPHONE_SAFARI, None, "phone"),
        (WINDOWS_CHROME, 1280, "computer"),
        (WINDOWS_CHROME, 499, "phone"),
        (WINDOWS_CHROME, 500, "computer"),
        (WINDOWS_CHROME, None, "computer"),
        ("", 0, "computer"),
    ],
)
def test_device(user_agent: str, width: int | None, expected: str) -> None:
    assert devices.device(user_agent, width) == expected


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        (WINDOWS_EDGE, "Edge"),
        (MAC_FIREFOX, "Firefox"),
        (WINDOWS_CHROME, "Chrome"),
        (IPHONE_CHROME, "Chrome"),
        (MAC_SAFARI, "Safari"),
        (IPHONE_SAFARI, "Safari"),
        ("curl/8.0", "other"),
    ],
)
def test_browser(user_agent: str, expected: str) -> None:
    assert devices.browser(user_agent) == expected


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        (WINDOWS_EDGE, "Windows"),
        (MAC_FIREFOX, "Mac"),
        (IPHONE_CHROME, "iPhone"),
        (IPAD, "iPad"),
        (ANDROID_PHONE, "Android"),
        ("Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/133.0", "Linux"),
        ("curl/8.0", "other"),
    ],
)
def test_system(user_agent: str, expected: str) -> None:
    assert devices.system(user_agent) == expected
