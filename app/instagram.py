import re
import html
import json
from functools import lru_cache
from urllib.parse import quote, urlparse, urlunparse


def extraction_url(link: str) -> str:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        if host != "instagram.com":
            return link
        path = re.sub(r"^/reels/", "/reel/", parsed.path, flags=re.I)
        return urlunparse(parsed._replace(path=path, query="", fragment=""))
    except Exception:
        return link


def is_reel_url(link: str) -> bool:
    try:
        parsed = urlparse(extraction_url(link))
        return parsed.netloc.lower().removeprefix("www.") == "instagram.com" and parsed.path.lower().startswith("/reel/")
    except Exception:
        return False


def is_post_url(link: str) -> bool:
    try:
        parsed = urlparse(extraction_url(link))
        if parsed.netloc.lower().removeprefix("www.") != "instagram.com":
            return False
        return parsed.path.lower().startswith(("/p/", "/reel/", "/tv/"))
    except Exception:
        return False


def is_highlight_url(link: str) -> bool:
    try:
        parsed = urlparse(extraction_url(link))
        return parsed.netloc.lower().removeprefix("www.") == "instagram.com" and parsed.path.lower().startswith("/stories/highlights/")
    except Exception:
        return False


def is_profile_url(link: str) -> bool:
    try:
        parsed = urlparse(extraction_url(link))
        if parsed.netloc.lower().removeprefix("www.") != "instagram.com":
            return False
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        if len(parts) != 1:
            return False
        return parts[0].lower() not in {
            "about",
            "accounts",
            "developer",
            "explore",
            "p",
            "reel",
            "reels",
            "stories",
            "tv",
        }
    except Exception:
        return False


def profile_username(link: str) -> str | None:
    if not is_profile_url(link):
        return None
    try:
        parsed = urlparse(extraction_url(link))
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        return parts[0] if parts else None
    except Exception:
        return None


def _instagram_api_headers(referer: str) -> dict:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "X-ASBD-ID": "129477",
        "X-IG-App-ID": "936619743392459",
        "X-IG-WWW-Claim": "0",
        "X-Requested-With": "XMLHttpRequest",
    }
    return headers


def _add_instagram_csrf_header(headers: dict) -> None:
    cookie_header = headers.get("Cookie") or ""
    match = re.search(r"(?:^|;\s*)csrftoken=([^;]+)", cookie_header)
    if match:
        headers["X-CSRFToken"] = match.group(1)


def _decode_instagram_text(text: str) -> str:
    text = html.unescape(text or "")
    return (
        text.replace("\\/", "/")
        .replace(r"\u002F", "/")
        .replace(r"\u0026", "&")
        .replace(r"\u003D", "=")
    )


def _request_instagram_json(url: str, headers: dict) -> dict | list | None:
    try:
        from http_client import curl_requests

        response = curl_requests().get(
            url,
            headers=headers,
            impersonate="chrome",
            timeout=15,
        )
        text = response.text or ""
        response.close()
        if response.status_code >= 400:
            return None
        return json.loads(text)
    except Exception:
        return None


def _add_highlight_id(seen: set[str], value) -> None:
    text = str(value or "")
    if text.startswith("highlight:"):
        text = text.split(":", 1)[1]
    if text.isdigit() and len(text) >= 8 and text != "0":
        seen.add(text)


def _walk_for_highlight_ids(obj, seen: set[str], parent_key: str = "") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_text = str(key).lower()
            if isinstance(value, str):
                if value.startswith("highlight:") or ("highlight" in key_text and value.isdigit()):
                    _add_highlight_id(seen, value)
            elif isinstance(value, int) and "highlight" in key_text:
                _add_highlight_id(seen, value)
            _walk_for_highlight_ids(value, seen, key_text)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (str, int)) and "highlight" in parent_key:
                _add_highlight_id(seen, item)
            _walk_for_highlight_ids(item, seen, parent_key)


def _extract_user_id(obj) -> str | None:
    if isinstance(obj, dict):
        for path in (
            ("data", "user", "id"),
            ("data", "user", "pk"),
            ("user", "id"),
            ("user", "pk"),
        ):
            cur = obj
            for part in path:
                cur = cur.get(part) if isinstance(cur, dict) else None
            if cur:
                return str(cur)
        for key, value in obj.items():
            if str(key).lower() in {"id", "pk", "user_id"} and isinstance(value, (str, int)):
                return str(value)
            found = _extract_user_id(value)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _extract_user_id(item)
            if found:
                return found
    return None


def _highlight_urls_from_text(text: str) -> list[str]:
    text = _decode_instagram_text(text)
    seen = set()
    for value in re.findall(r"https?://(?:www\.)?instagram\.com/stories/highlights/(\d+)/?", text, re.I):
        seen.add(value)
    for value in re.findall(r"/stories/highlights/(\d+)/?", text, re.I):
        seen.add(value)
    for value in re.findall(r"(?:highlight:|highlight_reel_id[\"']?\s*[:=]\s*[\"']?)(\d{8,})", text, re.I):
        seen.add(value)
    for value in re.findall(r"[\"']id[\"']\s*:\s*[\"']highlight:(\d{8,})[\"']", text, re.I):
        seen.add(value)
    return [
        f"https://www.instagram.com/stories/highlights/{highlight_id}/"
        for highlight_id in sorted(seen)
        if highlight_id.isdigit()
    ]


def discover_profile_highlight_urls(link: str, config: dict | None = None, worker_id: int | None = None) -> list[str]:
    username = profile_username(link)
    if not username:
        return []
    try:
        from http_client import add_browser_cookie_header, chrome_html_headers, curl_requests

        url = extraction_url(link).rstrip("/") + "/"
        headers = _instagram_api_headers(url)
        if config:
            add_browser_cookie_header(headers, config, url, worker_id=worker_id, purpose="Instagram highlight discovery")
            _add_instagram_csrf_header(headers)
        seen = set()

        profile_api = f"https://www.instagram.com/api/v1/users/web_profile_info/?username={quote(username)}"
        profile_data = _request_instagram_json(profile_api, headers)
        user_id = _extract_user_id(profile_data)
        _walk_for_highlight_ids(profile_data, seen)

        if user_id:
            for tray_url in (
                f"https://www.instagram.com/api/v1/highlights/{quote(user_id)}/highlights_tray/",
                f"https://i.instagram.com/api/v1/highlights/{quote(user_id)}/highlights_tray/",
            ):
                tray_data = _request_instagram_json(tray_url, headers)
                _walk_for_highlight_ids(tray_data, seen)

        if seen:
            return [
                f"https://www.instagram.com/stories/highlights/{highlight_id}/"
                for highlight_id in sorted(seen)
                if highlight_id.isdigit()
            ]

        html_headers = chrome_html_headers("https://www.instagram.com/")
        if config:
            add_browser_cookie_header(html_headers, config, url, worker_id=worker_id, purpose="Instagram highlight discovery")
        response = curl_requests().get(
            url,
            headers=html_headers,
            impersonate="chrome",
            timeout=15,
        )
        text = response.text or ""
        response.close()
    except Exception:
        return []

    return _highlight_urls_from_text(text)


@lru_cache(maxsize=128)
def privacy_status(link: str) -> bool | None:
    """Return True only when an anonymous page response explicitly marks the account private."""
    try:
        from http_client import chrome_html_headers, curl_requests

        url = extraction_url(link)
        response = curl_requests().get(
            url,
            headers=chrome_html_headers("https://www.instagram.com/"),
            impersonate="chrome",
            timeout=10,
        )
        text = response.text or ""
        response.close()
    except Exception:
        return None

    if re.search(r'"is_private"\s*:\s*true', text, re.I):
        return True
    if re.search(r"\bthis account is private\b", text, re.I):
        return True
    if re.search(r'"is_private"\s*:\s*false', text, re.I):
        return False
    if re.search(r'<meta[^>]+property=["\']og:(?:image|video|title)["\']', text, re.I):
        return False
    return None


def count_media_from_url(link: str) -> int | None:
    try:
        import requests

        url = extraction_url(link).rstrip("/") + "/?__a=1&__d=dis"
        headers = {
            "User-Agent": "Mozilla/5.0 Razorbeam Downloader/1.0",
            "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
            "Referer": link,
        }
        response = requests.get(url, headers=headers, timeout=8)
        response.raise_for_status()
        data = response.json()
    except Exception:
        return None

    seen = set()

    def walk(obj):
        if isinstance(obj, dict):
            shortcode = obj.get("shortcode") or obj.get("id")
            typename = str(obj.get("__typename") or obj.get("typename") or "").lower()
            if shortcode and ("image" in typename or "video" in typename or obj.get("display_url") or obj.get("video_url")):
                seen.add(str(shortcode))
            for key in ("edge_sidecar_to_children", "edge_sidecar_to_children.edges"):
                cur = obj
                for part in key.split("."):
                    if isinstance(cur, dict):
                        cur = cur.get(part)
                    else:
                        cur = None
                        break
                if isinstance(cur, list):
                    for entry in cur:
                        node = entry.get("node") if isinstance(entry, dict) else entry
                        if isinstance(node, dict):
                            node_id = node.get("shortcode") or node.get("id") or node.get("display_url") or node.get("video_url")
                            if node_id:
                                seen.add(str(node_id))
            for value in obj.values():
                walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(data)
    return len(seen) or None
