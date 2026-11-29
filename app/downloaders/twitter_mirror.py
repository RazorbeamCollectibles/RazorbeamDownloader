from __future__ import annotations

from dataclasses import dataclass
import html
import re
from urllib.parse import parse_qs, urlparse

from http_client import add_browser_cookie_header, chrome_html_headers, chrome_session


_MEDIA_URL_RE = re.compile(r"\.(?:mp4|webm|m3u8)(?:[?#]|$)", re.I)


@dataclass(frozen=True)
class TwitterMirrorMedia:
    url: str
    metadata: dict


def parse_twitter_status_url(link: str) -> tuple[str, str] | None:
    """Return (handle, status_id) for X/Twitter status URLs."""
    try:
        parsed = urlparse(str(link or "").strip())
        parts = [part for part in parsed.path.split("/") if part]
    except Exception:
        return None
    if len(parts) >= 2 and parts[0].lower() == "i" and parts[1].lower() == "status":
        status_id = next((part for part in parts[2:] if part.isdigit()), "")
        if status_id:
            return "", status_id
    if len(parts) >= 3 and parts[1].lower() == "status" and parts[2].isdigit():
        return parts[0], parts[2]
    query_status = (parse_qs(parsed.query).get("status") or [""])[0]
    if query_status.isdigit():
        return "", query_status
    return None


def fetch_twitter_mirror_media(link: str, config: dict, worker_id: int | None = None, logger=None) -> TwitterMirrorMedia | None:
    parsed = parse_twitter_status_url(link)
    if not parsed:
        return None
    handle, status_id = parsed
    api_url = f"https://api.fxtwitter.com/2/status/{status_id}?about_account=1"
    session = None
    response = None
    try:
        session = chrome_session()
        headers = chrome_html_headers("https://fxtwitter.com/")
        headers["Accept"] = "application/json,text/plain,*/*"
        add_browser_cookie_header(headers, config, api_url, worker_id=worker_id, purpose="Twitter/X mirror recovery")
        response = session.get(api_url, headers=headers, timeout=12)
        if response.status_code >= 400:
            if logger:
                logger.info(f"Download ({worker_id}) Twitter/X mirror API rejected request: HTTP {response.status_code}.")
            return None
        payload = response.json()
    except Exception as exc:
        if logger:
            logger.info(f"Download ({worker_id}) Twitter/X mirror API lookup failed: {exc!r}")
        return None
    finally:
        if response is not None:
            response.close()
        if session is not None:
            session.close()

    if not isinstance(payload, dict):
        return None
    code = payload.get("code")
    try:
        code_int = int(code) if code is not None else 200
    except (TypeError, ValueError):
        code_int = 200 if str(code).lower() == "ok" else 0
    if code is not None and code_int != 200:
        if logger:
            logger.info(f"Download ({worker_id}) Twitter/X mirror API returned code {code}.")
        return None

    status = payload.get("status") or payload.get("tweet") or payload
    if not isinstance(status, dict):
        return None
    if (status.get("type") or "").lower() == "tombstone":
        if logger:
            logger.info(f"Download ({worker_id}) Twitter/X mirror API reports unavailable media.")
        return None

    candidates = _collect_media_candidates(status)
    if not candidates:
        if logger:
            logger.info(f"Download ({worker_id}) Twitter/X mirror API found no direct media candidates.")
        return None

    best = max(candidates, key=_candidate_score)
    metadata = _metadata_from_status(status, handle, status_id, link)
    return TwitterMirrorMedia(best["url"], metadata)


def _collect_media_candidates(node) -> list[dict]:
    candidates: list[dict] = []

    def walk(value, parent: dict | None = None, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                walk(child_value, value, child_key)
            return
        if isinstance(value, list):
            for child in value:
                walk(child, parent, key)
            return
        if not isinstance(value, str):
            return
        if not _MEDIA_URL_RE.search(value):
            return
        data = dict(parent or {})
        data["url"] = value
        data["_source_key"] = key
        candidates.append(data)

    walk(node)
    return _dedupe_candidates(candidates)


def _dedupe_candidates(candidates: list[dict]) -> list[dict]:
    seen: set[str] = set()
    unique: list[dict] = []
    for candidate in candidates:
        url = candidate.get("url")
        if not url or url in seen:
            continue
        seen.add(url)
        unique.append(candidate)
    return unique


def _candidate_score(candidate: dict) -> tuple[int, int, int, int]:
    url = str(candidate.get("url") or "").lower()
    container = str(candidate.get("container") or candidate.get("format") or "").lower()
    media_type = str(candidate.get("type") or "").lower()
    container_score = 0
    if ".mp4" in url or container == "mp4":
        container_score = 30
    elif ".webm" in url or container == "webm":
        container_score = 20
    elif ".m3u8" in url or container == "m3u8":
        container_score = 10
    if media_type == "video":
        container_score += 5
    elif media_type == "gif":
        container_score += 2

    def as_int(key: str) -> int:
        try:
            return int(float(candidate.get(key) or 0))
        except Exception:
            return 0

    pixels = as_int("width") * as_int("height")
    bitrate = as_int("bitrate")
    size = as_int("size") or as_int("filesize")
    return container_score, pixels, bitrate, size


def _metadata_from_status(status: dict, handle: str, status_id: str, link: str) -> dict:
    author = status.get("author") if isinstance(status.get("author"), dict) else {}
    screen_name = (
        author.get("screen_name")
        or author.get("username")
        or handle
        or ""
    )
    display_name = author.get("name") or screen_name or "Twitter"
    text = (
        status.get("text")
        or status.get("description")
        or status.get("title")
        or status_id
    )
    text = html.unescape(str(text or "")).strip()
    metadata = {
        "id": status_id,
        "display_id": status_id,
        "title": text,
        "description": text,
        "alt_title": text,
        "uploader": html.unescape(str(display_name)).strip(),
        "uploader_id": screen_name,
        "channel": html.unescape(str(display_name)).strip(),
        "channel_id": screen_name,
        "extractor_key": "Twitter",
        "webpage_url": status.get("url") or link,
    }
    if screen_name:
        metadata["uploader_url"] = f"https://x.com/{screen_name}"
        metadata["channel_url"] = f"https://x.com/{screen_name}"
    return metadata
