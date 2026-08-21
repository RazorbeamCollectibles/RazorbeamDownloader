from __future__ import annotations

import html
import json
import re
from urllib.parse import urlparse

from http_client import add_browser_cookie_header, chrome_html_headers, chrome_session


_PROFILE_RE = re.compile(r"^/@(?P<username>[\w.-]+)/?$")
_UNIVERSAL_DATA_RE = re.compile(
    r'<script[^>]+id=["\']__UNIVERSAL_DATA_FOR_REHYDRATION__["\'][^>]*>(?P<data>.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_SIGI_STATE_RE = re.compile(
    r'<script[^>]+id=["\']SIGI_STATE["\'][^>]*>(?P<data>.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_SEC_UID_RE = re.compile(r"^MS4wLjABAAAA[\w-]{64}$")


def parse_tiktok_profile_url(url: str) -> tuple[str, str] | None:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return None
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if host != "tiktok.com":
        return None
    match = _PROFILE_RE.fullmatch(parsed.path or "")
    if not match:
        return None
    return match.group("username"), str(url)


def is_tiktok_profile_url(url: str) -> bool:
    return parse_tiktok_profile_url(url) is not None


def _json_script_data(webpage: str, pattern: re.Pattern[str]) -> dict:
    match = pattern.search(webpage or "")
    if not match:
        return {}
    try:
        value = json.loads(html.unescape(match.group("data")))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def extract_tiktok_sec_uid(webpage: str, username: str = "") -> str | None:
    universal = _json_script_data(webpage, _UNIVERSAL_DATA_RE)
    detail = (
        universal.get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail", {})
        if universal
        else {}
    )
    user = detail.get("userInfo", {}).get("user", {}) if isinstance(detail, dict) else {}
    sec_uid = user.get("secUid") if isinstance(user, dict) else None
    if isinstance(sec_uid, str) and _SEC_UID_RE.fullmatch(sec_uid):
        return sec_uid

    sigi_state = _json_script_data(webpage, _SIGI_STATE_RE)
    users = sigi_state.get("UserModule", {}).get("users", {}) if sigi_state else {}
    if isinstance(users, dict):
        requested = username.casefold()
        for key, value in users.items():
            if not isinstance(value, dict):
                continue
            unique_id = str(value.get("uniqueId") or key or "")
            if requested and unique_id.casefold() != requested:
                continue
            sec_uid = value.get("secUid")
            if isinstance(sec_uid, str) and _SEC_UID_RE.fullmatch(sec_uid):
                return sec_uid
    return None


def resolve_tiktok_profile_input(url: str, config: dict, worker_id: int | None = None) -> str | None:
    parsed = parse_tiktok_profile_url(url)
    if not parsed:
        return None
    username, profile_url = parsed
    headers = chrome_html_headers("https://www.tiktok.com/")
    add_browser_cookie_header(
        headers,
        config,
        profile_url,
        worker_id=worker_id,
        purpose="TikTok profile lookup",
    )
    response = chrome_session().get(profile_url, headers=headers, timeout=20, allow_redirects=True)
    response.raise_for_status()
    sec_uid = extract_tiktok_sec_uid(response.text, username)
    return f"tiktokuser:{sec_uid}" if sec_uid else None
