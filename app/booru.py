import logging
import re
import urllib.parse
from pathlib import Path
from urllib.parse import urlparse, urlunparse

logger = logging.getLogger(__name__)

HOST_PARTS = ("gelbooru.com", "danbooru.donmai.us", "e621.net", "rule34.xxx")
HTML_FALLBACK_HOSTS = ("gelbooru.com", "rule34.xxx")
MEDIA_HOST_PARTS = ("donmai.us", "e621.net", "gelbooru.com", "rule34.xxx")


def is_booru_url(link: str) -> bool:
    try:
        host = urlparse(link).netloc.lower().lstrip("www.")
        return any(host == part or host.endswith(f".{part}") for part in HOST_PARTS)
    except Exception:
        return False


def is_booru_media_url(link: str) -> bool:
    try:
        host = urlparse(link).netloc.lower().lstrip("www.")
        return any(host == part or host.endswith(f".{part}") for part in MEDIA_HOST_PARTS)
    except Exception:
        return False


def media_referer(link: str) -> str | None:
    try:
        host = urlparse(link).netloc.lower().lstrip("www.")
    except Exception:
        return None
    if host.endswith("donmai.us"):
        return "https://danbooru.donmai.us/"
    if host.endswith("e621.net"):
        return "https://e621.net/"
    if host.endswith("gelbooru.com"):
        return "https://gelbooru.com/"
    if host.endswith("rule34.xxx"):
        return "https://rule34.xxx/"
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
        host = parsed.netloc.lower().lstrip("www.")
        path = parsed.path
        rewritten = None
        if host.endswith("donmai.us") and "/sample/" in path:
            rewritten = path.replace("/sample/", "/original/", 1)
            rewritten = re.sub(r"(?<=__)sample-", "", rewritten)
        elif host.endswith("e621.net") and "/data/sample/" in path:
            rewritten = path.replace("/data/sample/", "/data/", 1)
        elif (host.endswith("gelbooru.com") or host.endswith("rule34.xxx")) and "/samples/" in path:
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
        host = parsed.netloc.lower().lstrip("www.")
        query = urllib.parse.parse_qs(parsed.query)
        if host in HTML_FALLBACK_HOSTS:
            return query.get("page", [""])[0] == "post" and query.get("s", [""])[0] == "list"
        if host in ("danbooru.donmai.us", "e621.net"):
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
        if parsed.netloc.lower().lstrip("www.") not in HTML_FALLBACK_HOSTS:
            return False
        query = urllib.parse.parse_qs(parsed.query)
        return query.get("page", [""])[0] == "post" and query.get("s", [""])[0] == "view" and bool(query.get("id"))
    except Exception:
        return False


def is_gelbooru_list_url(link: str) -> bool:
    try:
        parsed = urlparse(link)
        if parsed.netloc.lower().lstrip("www.") not in HTML_FALLBACK_HOSTS:
            return False
        query = urllib.parse.parse_qs(parsed.query)
        return query.get("page", [""])[0] == "post" and query.get("s", [""])[0] == "list"
    except Exception:
        return False
