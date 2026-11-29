from __future__ import annotations

import html
import json
import re
import time
from urllib.parse import urlencode, urlparse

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
_SEC_UID_RE = re.compile(r"^MS4wLjABAAAA[\w-]{32,96}$")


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

    requested = username.casefold()

    def matching_sec_uid(value):
        if isinstance(value, dict):
            unique_id = str(value.get("uniqueId") or value.get("unique_id") or "")
            candidate = value.get("secUid") or value.get("sec_uid")
            if (
                isinstance(candidate, str)
                and _SEC_UID_RE.fullmatch(candidate)
                and (not requested or not unique_id or unique_id.casefold() == requested)
            ):
                return candidate
            for child in value.values():
                found = matching_sec_uid(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = matching_sec_uid(child)
                if found:
                    return found
        return None

    sec_uid = matching_sec_uid(universal)
    if sec_uid:
        return sec_uid

    sigi_state = _json_script_data(webpage, _SIGI_STATE_RE)
    users = sigi_state.get("UserModule", {}).get("users", {}) if sigi_state else {}
    if isinstance(users, dict):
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
    with chrome_session() as session:
        for attempt in range(3):
            attempt_headers = dict(headers)
            attempt_headers["Cache-Control"] = "no-cache"
            attempt_headers["Pragma"] = "no-cache"
            query = urlencode({"rbd_retry": attempt, "lang": "en"})
            response = session.get(
                f"{profile_url}?{query}",
                headers=attempt_headers,
                timeout=20,
                allow_redirects=True,
            )
            try:
                response.raise_for_status()
                sec_uid = extract_tiktok_sec_uid(response.text, username)
            finally:
                response.close()
            if sec_uid:
                return f"tiktokuser:{sec_uid}"
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
    return None
