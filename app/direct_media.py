import json
import re
from pathlib import Path
from urllib.parse import urlparse
import urllib.parse
import urllib.request


IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "avif"}
VIDEO_EXTENSIONS = {"mp4", "webm", "m4v", "mov", "avi", "mkv"}


def direct_4chan_title(link: str) -> str | None:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        if host != "i.4cdn.org":
            return None
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2:
            return None
        board = parts[0]
        suffix = Path(parts[-1]).suffix.lower() or ""
        return f"4chan - /{board}/ - {suffix}"
    except Exception:
        return None


def youtube_video_id(link: str) -> str | None:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        if host == "youtu.be":
            candidate = parsed.path.strip("/").split("/")[0]
            return candidate or None
        if host.endswith("youtube.com"):
            if parsed.path == "/watch":
                values = urllib.parse.parse_qs(parsed.query).get("v") or []
                return values[0] if values else None
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live"}:
                return parts[1]
        return None
    except Exception:
        return None


def youtube_image_video_id(link: str) -> str | None:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        if not (host.endswith("ytimg.com") or host.endswith("ggpht.com") or host.endswith("googleusercontent.com")):
            return None
        path_parts = [part for part in parsed.path.split("/") if part]
        for part in path_parts:
            if len(part) == 11 and re.fullmatch(r"[\w-]{11}", part):
                return part
        query = urllib.parse.parse_qs(parsed.query)
        for values in query.values():
            for value in values:
                for match in re.finditer(r"[\w-]{11}", value):
                    return match.group(0)
        return None
    except Exception:
        return None


def _site_label_from_url(link: str) -> str:
    try:
        host = urlparse(link).netloc.lower().removeprefix("www.")
    except Exception:
        host = ""
    if "cdninstagram.com" in host or "instagram.com" in host:
        return "Instagram"
    if host == "i.4cdn.org":
        return "4chan"
    if host.endswith("ytimg.com") or host.endswith("ggpht.com") or host.endswith("googleusercontent.com"):
        return "YouTube"
    if "twimg.com" in host:
        return "X"
    if "redd.it" in host:
        return "Reddit"
    if "imgur.com" in host:
        return "Imgur"
    if host:
        parts = host.split(".")
        return (parts[-2] if len(parts) >= 2 else parts[0]).title()
    return "Direct media"


def _direct_media_kind(link: str, fallback: str = "image") -> str:
    suffix = Path(urlparse(link).path).suffix.lower().lstrip(".")
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix == "pdf":
        return "PDF"
    if suffix in {"mp3", "m4a", "flac", "wav"}:
        return "audio"
    return fallback


def _fetch_youtube_video_title(video_id: str) -> str | None:
    if not video_id:
        return None
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    request = urllib.request.Request(
        f"https://www.youtube.com/oembed?{urllib.parse.urlencode({'url': watch_url, 'format': 'json'})}",
        headers={"User-Agent": "Razorbeam Downloader/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = response.read(65536).decode("utf-8", errors="replace")
        title = (json.loads(payload).get("title") or "").strip()
        return title or None
    except Exception:
        return None


def direct_media_title(link: str, youtube_thumbnail_video_id: str | None = None) -> str:
    if direct_4chan := direct_4chan_title(link):
        return direct_4chan
    if video_id := (youtube_image_video_id(link) or youtube_thumbnail_video_id):
        title = _fetch_youtube_video_title(video_id) or video_id
        return f"YouTube Thumbnail - {title}"
    return f"{_site_label_from_url(link)} - {_direct_media_kind(link)}"
