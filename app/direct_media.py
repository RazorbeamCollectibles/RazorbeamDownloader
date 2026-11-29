from pathlib import Path
from urllib.parse import urlparse
import urllib.parse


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
