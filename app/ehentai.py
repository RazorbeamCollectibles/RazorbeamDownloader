from __future__ import annotations

import re
from html import unescape
from urllib.parse import urlparse, urlunparse

from http_client import add_browser_cookie_header, chrome_html_headers, chrome_session


_GALLERY_URL_PATTERNS = (
    re.compile(r'''https?://(?:g\.)?(?:e-hentai|exhentai)\.org/g/(\d+)/([0-9a-f]+)/?''', re.IGNORECASE),
    re.compile(r'''["'](/g/(\d+)/([0-9a-f]+)/?)["']''', re.IGNORECASE),
)


def is_image_page_url(url: str) -> bool:
    try:
        return urlparse(str(url or "")).path.lower().startswith("/s/")
    except Exception:
        return False


def parse_gallery_url_from_image_page(html: str, image_page_url: str) -> str | None:
    text = unescape(str(html or ""))
    parsed = urlparse(str(image_page_url or ""))
    for pattern in _GALLERY_URL_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        groups = match.groups()
        if groups[0].startswith("/g/"):
            return urlunparse(parsed._replace(path=groups[0], query="", fragment=""))
        gid, token = groups[0], groups[1]
        return urlunparse(parsed._replace(path=f"/g/{gid}/{token}/", query="", fragment=""))
    return None


def normalize_gallery_url(url: str, config: dict, *, worker_id: int | None = None) -> str:
    if not is_image_page_url(url):
        return url
    headers = chrome_html_headers()
    add_browser_cookie_header(
        headers,
        config,
        url,
        worker_id=worker_id,
        purpose="gallery URL normalization",
    )
    try:
        response = chrome_session().get(url, headers=headers, timeout=20)
        if response.status_code >= 400:
            return url
        return parse_gallery_url_from_image_page(response.text, url) or url
    except Exception:
        return url


_LENGTH_PATTERNS = (
    re.compile(
        r">\s*Length:\s*</td>\s*<td[^>]*>\s*([\d,]+)\s+pages?\s*</td>",
        re.IGNORECASE,
    ),
    re.compile(r"\bLength:\s*</[^>]+>\s*<[^>]+>\s*([\d,]+)\s+pages?\b", re.IGNORECASE),
    re.compile(r"\b([\d,]+)\s+pages?\b", re.IGNORECASE),
)


def parse_gallery_page_count(html: str) -> int | None:
    text = unescape(str(html or ""))
    for pattern in _LENGTH_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        try:
            value = int(match.group(1).replace(",", ""))
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return None


def count_gallery_pages(url: str, config: dict, *, worker_id: int | None = None) -> int | None:
    headers = chrome_html_headers()
    add_browser_cookie_header(
        headers,
        config,
        url,
        worker_id=worker_id,
        purpose="gallery page count",
    )
    try:
        response = chrome_session().get(url, headers=headers, timeout=20)
        if response.status_code >= 400:
            return None
        return parse_gallery_page_count(response.text)
    except Exception:
        return None
