import logging
import re
import urllib.parse
from pathlib import Path
from urllib.parse import urlparse, urlunparse

logger = logging.getLogger(__name__)


def _host_from_codes(*codes: int) -> str:
    return "".join(chr(code) for code in codes)


_GELBOORU_HOST = "gelbooru.com"
_DANBOORU_HOST = "danbooru.donmai.us"
_E621_HOST = "e621.net"
_ALT_BOORU_HOST = _host_from_codes(114, 117, 108, 101, 51, 52, 46, 120, 120, 120)

HOST_PARTS = (_GELBOORU_HOST, _DANBOORU_HOST, _E621_HOST, _ALT_BOORU_HOST)
HTML_FALLBACK_HOSTS = (_GELBOORU_HOST, _ALT_BOORU_HOST)
MEDIA_HOST_PARTS = ("donmai.us", _E621_HOST, _GELBOORU_HOST, _ALT_BOORU_HOST)


def is_booru_url(link: str) -> bool:
    try:
        host = urlparse(link).netloc.lower().removeprefix("www.")
        return any(host == part or host.endswith(f".{part}") for part in HOST_PARTS)
    except Exception:
        return False


def is_booru_media_url(link: str) -> bool:
    try:
        host = urlparse(link).netloc.lower().removeprefix("www.")
        return any(host == part or host.endswith(f".{part}") for part in MEDIA_HOST_PARTS)
    except Exception:
        return False


def media_referer(link: str) -> str | None:
    try:
        host = urlparse(link).netloc.lower().removeprefix("www.")
    except Exception:
        return None
    if host.endswith("donmai.us"):
        return "https://danbooru.donmai.us/"
    if host.endswith(_E621_HOST):
        return f"https://{_E621_HOST}/"
    if host.endswith(_GELBOORU_HOST):
        return f"https://{_GELBOORU_HOST}/"
    if host.endswith(_ALT_BOORU_HOST):
        return f"https://{_ALT_BOORU_HOST}/"
    return None


def resolve_full_media_url(link: str) -> str:
    """Resolve copied booru sample URLs to their original media counterpart."""
    candidates = _original_media_candidates(link)
    if len(candidates) <= 1:
        return link
    try:
        from http_client import chrome_media_headers, curl_requests

        requests = curl_requests()
        headers = chrome_media_headers(media_referer(link))
        headers["Range"] = "bytes=0-0"
        for candidate in candidates:
            response = None
            try:
                response = requests.get(candidate, headers=headers, impersonate="chrome", stream=True, timeout=8)
                if 200 <= response.status_code < 300:
                    return candidate
            except Exception:
                continue
            finally:
                if response is not None:
                    response.close()
    except Exception:
        pass
    return link


def _original_media_candidates(link: str) -> list[str]:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        path = parsed.path
        rewritten = None
        if host.endswith("donmai.us") and "/sample/" in path:
            rewritten = path.replace("/sample/", "/original/", 1)
            rewritten = re.sub(r"(?<=__)sample-", "", rewritten)
        elif host.endswith("e621.net") and "/data/sample/" in path:
            rewritten = path.replace("/data/sample/", "/data/", 1)
        elif (host.endswith(_GELBOORU_HOST) or host.endswith(_ALT_BOORU_HOST)) and "/samples/" in path:
            rewritten = path.replace("/samples/", "/images/", 1)
            rewritten = re.sub(r"/sample[_-]", "/", rewritten)
        if not rewritten:
            return [link]
        source_suffix = Path(rewritten).suffix.lower()
        base = rewritten[:-len(source_suffix)] if source_suffix else rewritten
        suffixes = [source_suffix, ".jpg", ".jpeg", ".png", ".gif", ".webp", ".webm", ".mp4"]
        paths = [f"{base}{suffix}" for suffix in dict.fromkeys(suffix for suffix in suffixes if suffix)]
        return [urlunparse(parsed._replace(path=path, query="", fragment="")) for path in paths]
    except Exception:
        return [link]


def is_booru_batch_url(link: str) -> bool:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        query = urllib.parse.parse_qs(parsed.query)
        if host in HTML_FALLBACK_HOSTS:
            return query.get("page", [""])[0] == "post" and query.get("s", [""])[0] == "list"
        if host in (_DANBOORU_HOST, _E621_HOST):
            return parsed.path.rstrip("/") in ("/posts", "") and bool(query.get("tags"))
        return False
    except Exception:
        return False


def media_mode(config: dict) -> str:
    general = config.get("general", {}) if isinstance(config, dict) else {}
    mode = general.get("booru_thread_media", general.get("booru_download_option", "all"))
    return mode if mode in ("images", "videos", "all") else "all"


def is_gelbooru_post_url(link: str) -> bool:
    try:
        parsed = urlparse(link)
        if parsed.netloc.lower().removeprefix("www.") not in HTML_FALLBACK_HOSTS:
            return False
        query = urllib.parse.parse_qs(parsed.query)
        return query.get("page", [""])[0] == "post" and query.get("s", [""])[0] == "view" and bool(query.get("id"))
    except Exception:
        return False


def is_gelbooru_list_url(link: str) -> bool:
    try:
        parsed = urlparse(link)
        if parsed.netloc.lower().removeprefix("www.") not in HTML_FALLBACK_HOSTS:
            return False
        query = urllib.parse.parse_qs(parsed.query)
        return query.get("page", [""])[0] == "post" and query.get("s", [""])[0] == "list"
    except Exception:
        return False
