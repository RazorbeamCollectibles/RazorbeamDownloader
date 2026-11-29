import logging
from urllib.parse import urlparse, urlunparse


logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "avif"}
VIDEO_EXTENSIONS = {"mp4", "webm", "m4v", "mov", "avi", "mkv"}
ARCHIVE_HOSTS = (
    "archive.4plebs.org",
    "archiveofsins.com",
    "archived.moe",
    "arch.b4k.co",
    "arch.b4k.dev",
    "desuarchive.org",
)


def _host(link: str) -> str:
    return urlparse(link).netloc.lower().removeprefix("www.")


def is_archive_url(link: str) -> bool:
    try:
        host = _host(link)
        return any(host == archive_host or host.endswith(f".{archive_host}") for archive_host in ARCHIVE_HOSTS)
    except Exception:
        return False


def is_thread_url(link: str) -> bool:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        return (
            host == "boards.4chan.org" and "/thread/" in parsed.path
        ) or (is_archive_url(link) and "/thread/" in parsed.path)
    except Exception:
        return False


def archive_thread_parts(link: str) -> tuple[str, str, str] | None:
    try:
        parsed = urlparse(link)
        if not is_archive_url(link):
            return None
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 3 or parts[1] != "thread":
            return None
        return parsed.scheme or "https", parts[0], parts[2]
    except Exception:
        return None


def archive_failover_url(link: str) -> str:
    try:
        parsed = urlparse(link)
        if _host(link) != "archived.moe":
            return link
        return urlunparse(parsed._replace(netloc="arch.b4k.co"))
    except Exception:
        return link


def count_thread_media(link: str, media_mode: str) -> int | None:
    try:
        import requests

        parsed = urlparse(link)
        if _host(link) != "boards.4chan.org":
            return None
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 3 or parts[1] != "thread":
            return None

        board = parts[0]
        thread_id = parts[2]
        response = requests.get(f"https://a.4cdn.org/{board}/thread/{thread_id}.json", timeout=15)
        response.raise_for_status()
        posts = response.json().get("posts", [])

        count = 0
        for post in posts:
            ext = str(post.get("ext", "")).lower().lstrip(".")
            if not ext:
                continue
            if media_mode == "images" and ext not in IMAGE_EXTENSIONS:
                continue
            if media_mode == "videos" and ext not in VIDEO_EXTENSIONS:
                continue
            count += 1
        return count
    except Exception as exc:
        logger.warning(f"Could not pre-count 4chan thread media: {exc}")
        return None
