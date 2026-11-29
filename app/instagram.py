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


def discover_profile_post_urls(worker) -> list[str]:
    """Discover profile permalinks without the username lookup API."""
    from http.cookies import SimpleCookie
    from http_client import browser_cookie_header
    from playwright.sync_api import sync_playwright

    header, _ = browser_cookie_header(worker.config, worker.link, worker_id=worker.id,
                                      purpose="Instagram profile discovery")
    found = dict.fromkeys([])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            context = browser.new_context()
            cookies = SimpleCookie()
            cookies.load(header or "")
            context.add_cookies([
                {"name": name, "value": value.value, "url": "https://www.instagram.com/"}
                for name, value in cookies.items()
            ])
            page = context.new_page()
            response = page.goto(worker.link, wait_until="domcontentloaded", timeout=45000)
            if response is not None and response.status >= 400:
                raise RuntimeError(f"Instagram profile page returned HTTP {response.status}")
            stable = 0
            for _ in range(200):
                if worker._stop:
                    break
                page.wait_for_timeout(1000)
                before = len(found)
                current_path = urlparse(page.url).path.casefold()
                if any(part in current_path for part in ("/accounts/login", "/challenge", "/checkpoint")):
                    raise RuntimeError("Instagram requires login or account verification in the imported session")
                for href in page.locator('a[href]').evaluate_all(
                    "nodes => nodes.map(node => node.getAttribute('href'))"
                ):
                    match = re.fullmatch(r"/(p|reel|tv)/([A-Za-z0-9_-]+)/?(?:\?.*)?", href or "")
                    if match:
                        found[f"https://www.instagram.com/{match[1]}/{match[2]}/"] = None
                stable = stable + 1 if len(found) == before else 0
                if stable >= 8:
                    break
                page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            if not found and not worker._stop:
                visible = page.locator("body").inner_text(timeout=5000).casefold()
                if "this account is private" in visible:
                    raise RuntimeError("Instagram profile is private for the imported session")
                if "log in" in visible or "sign up" in visible:
                    raise RuntimeError("Instagram returned a login wall; imported cookies did not expose profile posts")
                raise RuntimeError("Instagram rendered no accessible post links; profile discovery remains unavailable")
        finally:
            browser.close()
    return list(found)


def count_media_from_url(link: str) -> int | None:
    """Return a safe count without calling Instagram's retired JSON endpoint."""
    try:
        path = urlparse(extraction_url(link)).path.casefold().rstrip("/")
    except Exception:
        return None
    if re.match(r"^/(?:reels?|tv)/[^/]+$", path):
        return 1
    # A /p/ post may be a carousel. gallery-dl supplies the real component
    # count while it runs, so avoid displaying a false total here.
    return None
