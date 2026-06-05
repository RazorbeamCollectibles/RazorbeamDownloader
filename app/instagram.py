import re
from functools import lru_cache
from urllib.parse import urlparse, urlunparse


def extraction_url(link: str) -> str:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().lstrip("www.")
        if host != "instagram.com":
            return link
        path = re.sub(r"^/reels/", "/reel/", parsed.path, flags=re.I)
        return urlunparse(parsed._replace(path=path, query="", fragment=""))
    except Exception:
        return link


def is_reel_url(link: str) -> bool:
    try:
        parsed = urlparse(extraction_url(link))
        return parsed.netloc.lower().lstrip("www.") == "instagram.com" and parsed.path.lower().startswith("/reel/")
    except Exception:
        return False


def is_post_url(link: str) -> bool:
    try:
        parsed = urlparse(extraction_url(link))
        if parsed.netloc.lower().lstrip("www.") != "instagram.com":
            return False
        return parsed.path.lower().startswith(("/p/", "/reel/", "/tv/"))
    except Exception:
        return False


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
