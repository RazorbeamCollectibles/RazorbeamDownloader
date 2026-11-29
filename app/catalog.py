from __future__ import annotations

from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, quote, urljoin, urlparse
from urllib.request import Request, urlopen

from gallery_runtime import GALLERY_OPERATION_LOCK, GalleryQuietContext
from runtime_support import stored_cookie_file
from url_rules import is_privacy_sensitive_url, is_profile_collection_url
from utils import CATALOG_DATA_DIR, RESOURCE_ROOT


CATALOG_VERSION = 1
CATALOG_INDEX_PATH = CATALOG_DATA_DIR / "index.json"
CATALOG_ICONS_DIR = CATALOG_DATA_DIR / "icons"
CATALOG_ENTRIES_DIR = CATALOG_DATA_DIR / "entries"
CATALOG_RESCAN_COOLDOWN_SECONDS = 120

MISSING_TOOLTIP = "Video missing; the uploader has either deleted it, or rendered it private."
UNLISTED_TOOLTIP = "This video has been unlisted since last scan."
PRIVATE_TOOLTIP = "Private account; configured browser cookies are required to scan or download it."

_LOCK = threading.RLock()
_ACTIVE_SCANS: set[str] = set()
_PENDING_CAPTURES: dict[str, list[tuple[str, list[dict]]]] = {}

_PLATFORMS = {
    "archive_org": ("Archive.org", ("archive.org",)),
    "youtube": ("YouTube", ("youtube.com", "youtu.be")),
    "instagram": ("Instagram", ("instagram.com",)),
    "tiktok": ("TikTok", ("tiktok.com",)),
    "twitter": ("Twitter", ("x.com", "twitter.com", "t.co")),
    "threads": ("Threads", ("threads.com", "threads.net")),
    "vimeo": ("Vimeo", ("vimeo.com",)),
    "facebook": ("Facebook", ("facebook.com", "fb.watch")),
    "dailymotion": ("Dailymotion", ("dailymotion.com", "dai.ly")),
    "twitch": ("Twitch", ("twitch.tv",)),
    "reddit": ("Reddit", ("reddit.com", "redd.it")),
    "soundcloud": ("SoundCloud", ("soundcloud.com",)),
    "lookmovie": ("LookMovie", ("lookmovie.pn",)),
    "profile_media": ("\U0001f51e", ()),
}

_BUNDLED_PLATFORM_ICONS = {
    "archive_org": RESOURCE_ROOT / "assets" / "internetarchive.jpg",
    "twitter": RESOURCE_ROOT / "assets" / "twitter.png",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _scan_is_recent(value: str) -> bool:
    try:
        scanned_at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - scanned_at).total_seconds() < CATALOG_RESCAN_COOLDOWN_SECONDS
    except (TypeError, ValueError):
        return False


def ensure_catalog_config(config: dict) -> dict:
    table = config.setdefault("catalog", {})
    if not isinstance(table, dict):
        table = {}
        config["catalog"] = table
    table["enabled"] = bool(table.get("enabled", True))
    platforms = table.setdefault("platforms", {})
    if not isinstance(platforms, dict):
        platforms = {}
        table["platforms"] = platforms
    privacy_version = int(table.get("privacy_defaults_version") or 0)
    if privacy_version < 2:
        table["privacy_overrides"] = {}
        table["blur_sensitive_entries_by_default"] = False
        table["privacy_defaults_version"] = 2
    table["blur_sensitive_entries_by_default"] = bool(
        table.get("blur_sensitive_entries_by_default", False)
    )
    table["double_click_social_full_post"] = bool(
        table.get("double_click_social_full_post", True)
    )
    privacy_overrides = table.setdefault("privacy_overrides", {})
    if not isinstance(privacy_overrides, dict):
        privacy_overrides = {}
        table["privacy_overrides"] = privacy_overrides
    return table


def platform_label(platform: str) -> str:
    return _PLATFORMS.get(str(platform), (str(platform).replace("_", " ").title(), ()))[0]


def bundled_platform_icon(platform: str) -> str:
    path = _BUNDLED_PLATFORM_ICONS.get(str(platform))
    return str(path) if path and path.is_file() else ""


def platform_sort_key(platform: str, has_icon: bool | None = None) -> tuple[int, str]:
    platform = str(platform)
    if platform == "profile_media":
        group = 2
    elif has_icon is False:
        group = 1
    else:
        group = 0
    return group, platform_label(platform).casefold()


def platform_from_url(url: str) -> str | None:
    try:
        host = (urlparse(str(url or "")).hostname or "").lower().removeprefix("www.")
    except Exception:
        return None
    for platform, (_label, domains) in _PLATFORMS.items():
        if any(host == domain or host.endswith(f".{domain}") for domain in domains):
            return platform
    if is_privacy_sensitive_url(url):
        return "profile_media"
    return None


def platform_enabled(config: dict, platform: str) -> bool:
    table = ensure_catalog_config(config)
    return bool(table["enabled"] and table["platforms"].get(platform, True))


def _catalog_key(platform: str, profile_url: str) -> str:
    digest = hashlib.sha256(f"{platform}\n{profile_url}".encode("utf-8")).hexdigest()[:24]
    return f"{platform}-{digest}"


def _read_json(path: Path, fallback):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return fallback
    return value


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(path)


def _read_index() -> dict:
    value = _read_json(CATALOG_INDEX_PATH, {})
    if not isinstance(value, dict):
        value = {}
    value.setdefault("version", CATALOG_VERSION)
    if not isinstance(value.get("catalogs"), dict):
        value["catalogs"] = {}
    return value


def _entry_path(key: str) -> Path:
    return CATALOG_ENTRIES_DIR / f"{key}.json"


def _load_entry(key: str) -> dict | None:
    value = _read_json(_entry_path(key), None)
    return value if isinstance(value, dict) and isinstance(value.get("items"), dict) else None


def _save_entry(entry: dict) -> None:
    key = str(entry["key"])
    summary = {
        "key": key,
        "platform": entry.get("platform"),
        "platform_label": entry.get("platform_label"),
        "uploader_name": entry.get("uploader_name"),
        "profile_handle": entry.get("profile_handle"),
        "private": entry.get("private"),
        "profile_url": entry.get("profile_url"),
        "favicon_path": entry.get("favicon_path"),
        "updated_at": entry.get("updated_at"),
        "item_count": len(entry.get("items") or {}),
    }
    with _LOCK:
        _write_json(_entry_path(key), entry)
        index = _read_index()
        index["catalogs"][key] = summary
        _write_json(CATALOG_INDEX_PATH, index)


def _catalog_files() -> list[dict]:
    rows = []
    with _LOCK:
        index = _read_index()
        for key in list(index["catalogs"]):
            entry = _load_entry(key)
            if entry:
                rows.append(entry)
    return rows


def available_platforms() -> list[tuple[str, str]]:
    platforms = {str(row.get("platform")) for row in _catalog_files() if row.get("platform")}
    try:
        from archive_org import has_remembered_archive_catalogs

        if has_remembered_archive_catalogs():
            platforms.add("archive_org")
    except Exception:
        pass
    return sorted(
        ((key, platform_label(key)) for key in platforms),
        key=lambda row: platform_sort_key(row[0]),
    )


def has_catalogs() -> bool:
    return bool(available_platforms())


def remove_catalogs(catalogs: list[dict]) -> int:
    """Remove uploader catalogs from persistent storage without deleting downloads."""
    normal_keys = {
        str(catalog.get("key") or "")
        for catalog in catalogs
        if catalog.get("platform") != "archive_org" and catalog.get("key")
    }
    archive_urls = {
        str(catalog.get("profile_url") or "")
        for catalog in catalogs
        if catalog.get("platform") == "archive_org" and catalog.get("profile_url")
    }
    normal_urls = {
        str(catalog.get("profile_url") or "")
        for catalog in catalogs
        if catalog.get("platform") != "archive_org" and catalog.get("profile_url")
    }
    removed = 0
    with _LOCK:
        index = _read_index()
        for key in normal_keys:
            removed_entry = False
            try:
                path = _entry_path(key)
                if path.is_file():
                    path.unlink()
                    removed_entry = True
            except OSError:
                pass
            if index["catalogs"].pop(key, None) is not None:
                removed_entry = True
            if removed_entry:
                removed += 1
            _PENDING_CAPTURES.pop(key, None)
        for profile_url in normal_urls:
            _PENDING_CAPTURES.pop(profile_url, None)
        if normal_keys:
            _write_json(CATALOG_INDEX_PATH, index)
    if archive_urls:
        from archive_org import forget_archive_catalog

        for source_url in archive_urls:
            if forget_archive_catalog(source_url):
                removed += 1
    return removed


def catalog_snapshot() -> list[dict]:
    rows = _reconcile_profile_media_downloads()
    for row in rows:
        if _repair_catalog_urls(row):
            _save_entry(row)
    archive_downloads: dict[str, dict] = {}
    retained_rows = []
    for row in rows:
        if row.get("platform") != "archive_org":
            retained_rows.append(row)
            continue
        for item in (row.get("items") or {}).values():
            identifier = _first_text(item.get("id"))
            if identifier and item.get("downloaded"):
                archive_downloads[identifier] = item
    rows = retained_rows
    archive_icon = next(CATALOG_ICONS_DIR.glob("archive_org.*"), None) if CATALOG_ICONS_DIR.is_dir() else None
    try:
        from archive_org import (
            cached_archive_items,
            list_remembered_archive_catalogs,
            load_archive_creator_cache,
            load_remembered_archive_catalog,
        )

        archive_catalogs = list_remembered_archive_catalogs()
    except Exception:
        archive_catalogs = []
    for archive in archive_catalogs:
        source_url = str(archive.get("source_url") or "")
        remembered = load_remembered_archive_catalog(source_url) or {}
        combined: dict[str, dict] = {}
        for item in remembered.get("items") or []:
            if isinstance(item, dict) and _first_text(item.get("identifier")):
                combined[_first_text(item.get("identifier"))] = item
        if str(archive.get("mode") or "") == "creator":
            for item in cached_archive_items(load_archive_creator_cache(source_url)):
                if isinstance(item, dict) and _first_text(item.get("identifier")):
                    combined[_first_text(item.get("identifier"))] = item
        archive_items = {}
        for identifier, item in combined.items():
            downloaded = archive_downloads.get(identifier, {})
            files = []
            for raw_file in item.get("files") or []:
                if not isinstance(raw_file, dict):
                    continue
                file_info = dict(raw_file)
                file_info.setdefault("identifier", identifier)
                files.append(file_info)
            archive_items[identifier] = {
                "id": identifier,
                "url": f"https://archive.org/details/{quote(identifier, safe='')}",
                "title": _first_text(item.get("title"), identifier),
                "upload_date": "",
                "status": "missing" if item.get("_cache_stale") else "available",
                "last_seen_at": item.get("_cache_last_seen") or "",
                "downloaded": bool(downloaded),
                "downloaded_at": downloaded.get("downloaded_at", ""),
                "file_count": len(files),
                "files": files,
            }
        rows.append({
            "version": CATALOG_VERSION,
            "key": f"archive-{hashlib.sha256(source_url.encode('utf-8')).hexdigest()[:24]}",
            "platform": "archive_org",
            "platform_label": "Archive.org",
            "uploader_name": str(archive.get("title") or "Archive.org catalog"),
            "profile_handle": "",
            "private": False,
            "profile_url": source_url,
            "favicon_path": str(archive_icon) if archive_icon and archive_icon.is_file() else "",
            "updated_at": str(archive.get("updated_at") or ""),
            "item_count": int(archive.get("item_count") or 0),
            "file_count": int(archive.get("file_count") or 0),
            "archive_mode": str(archive.get("mode") or "item"),
            "items": archive_items,
        })
    return sorted(
        rows,
        key=lambda row: (
            platform_label(str(row.get("platform") or "")).casefold(),
            str(row.get("uploader_name") or "").casefold(),
        ),
    )


def _first_text(*values) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _twitter_handle(*values) -> str:
    for value in values:
        handle = str(value or "").strip().lstrip("@")
        if handle.isdigit():
            continue
        if 1 <= len(handle) <= 15 and all(
            character.isascii() and (character.isalnum() or character == "_")
            for character in handle
        ):
            return handle
    return ""


def _social_handle(platform: str, *values) -> str:
    limits = {"instagram": 30, "threads": 30, "tiktok": 24}
    limit = limits.get(platform)
    if not limit:
        return ""
    for value in values:
        handle = str(value or "").strip().lstrip("@").rstrip("/")
        if handle.isdigit():
            continue
        if 1 <= len(handle) <= limit and all(
            character.isascii()
            and (character.isalnum() or character in {"_", "."})
            for character in handle
        ):
            return handle
    return ""


def _handle_from_url(platform: str, value) -> str:
    url = str(value or "").strip()
    try:
        parsed = urlparse(url)
    except Exception:
        return ""
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    parts = [part for part in parsed.path.split("/") if part]
    if platform == "twitter" and host in {"twitter.com", "x.com"} and parts:
        return "" if parts[0].casefold() in {"i", "home", "search"} else _twitter_handle(parts[0])
    if platform == "tiktok" and host == "tiktok.com" and parts:
        return _social_handle(platform, parts[0])
    if platform == "threads" and host in {"threads.com", "threads.net"} and parts:
        return _social_handle(platform, parts[0])
    if platform == "instagram" and host == "instagram.com" and parts:
        if parts[0].casefold() not in {"p", "reel", "reels", "tv", "stories"}:
            return _social_handle(platform, parts[0])
    return ""


def _canonical_profile_url(platform: str, handle: str) -> str:
    if platform == "twitter" and handle:
        return f"https://twitter.com/{handle}"
    if platform == "instagram" and handle:
        return f"https://www.instagram.com/{handle}/"
    if platform == "tiktok" and handle:
        return f"https://www.tiktok.com/@{handle}"
    if platform == "threads" and handle:
        return f"https://www.threads.com/@{handle}"
    return ""


def _canonical_item_url(platform: str, value) -> str:
    url = str(value or "").strip()
    try:
        parsed = urlparse(url)
    except Exception:
        return url
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.hostname:
        return url
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    path = parsed.path.rstrip("/")
    if platform == "twitter" and host in {"twitter.com", "x.com"}:
        return f"https://twitter.com{path}"
    if platform == "instagram" and host == "instagram.com":
        return f"https://www.instagram.com{path}/"
    if platform == "tiktok" and host == "tiktok.com":
        return f"https://www.tiktok.com{path}"
    if platform == "threads" and host in {"threads.com", "threads.net"}:
        return f"https://www.threads.com{path}"
    if platform == "youtube" and host in {"youtube.com", "youtu.be"}:
        if host == "youtu.be" and path:
            return f"https://www.youtube.com/watch?v={path.lstrip('/')}"
        return parsed._replace(scheme="https", netloc="www.youtube.com", fragment="").geturl()
    if platform == "archive_org" and host == "archive.org":
        return parsed._replace(scheme="https", netloc="archive.org", fragment="").geturl()
    if platform == "profile_media" and (host == "xhamster.com" or host.endswith(".xhamster.com")):
        return parsed._replace(
            scheme="https", netloc="xhamster.com", query="", fragment=""
        ).geturl().rstrip("/")
    return url


def _social_post_url(platform: str, item: dict, handle: str = "") -> str:
    patterns = {
        "twitter": r"^/[^/]+/status/\d+",
        "instagram": r"^/(?:p|reels?|tv)/[^/]+",
        "tiktok": r"^/@[^/]+/video/\d+",
        "threads": r"^/@[^/]+/post/[^/]+",
        "reddit": r"^/r/[^/]+/comments/[^/]+",
    }
    expected = patterns.get(platform)
    if expected:
        for key in ("post_url", "webpage_url", "permalink", "source_url", "original_url", "url"):
            candidate = str(item.get(key) or "").strip()
            try:
                parsed = urlparse(candidate)
            except Exception:
                continue
            if parsed.scheme in {"http", "https"} and re.match(expected, parsed.path, re.I):
                return _canonical_item_url(platform, candidate)

    generic_id = _first_text(item.get("id"))
    twitter_id = _first_text(item.get("tweet_id"), generic_id)
    instagram_shortcode = _first_text(item.get("post_shortcode"), item.get("shortcode"))
    tiktok_id = _first_text(item.get("post_id"), generic_id)
    threads_code = _first_text(item.get("post_shortcode"), item.get("shortcode"))
    if platform == "twitter" and handle and twitter_id.isdigit():
        return f"https://twitter.com/{handle}/status/{twitter_id}"
    if platform == "instagram" and instagram_shortcode:
        return f"https://www.instagram.com/p/{instagram_shortcode}/"
    if platform == "tiktok" and handle and tiktok_id.isdigit():
        return f"https://www.tiktok.com/@{handle}/video/{tiktok_id}"
    if platform == "threads" and handle and threads_code:
        return f"https://www.threads.com/@{handle}/post/{threads_code}"
    return ""


def _repair_catalog_urls(entry: dict) -> bool:
    platform = str(entry.get("platform") or "")
    items = entry.get("items") if isinstance(entry.get("items"), dict) else {}
    changed = False
    handle = ""
    if platform == "twitter":
        handle = _twitter_handle(entry.get("profile_handle"))
        if not handle:
            for item in items.values():
                if isinstance(item, dict):
                    handle = _handle_from_url(platform, item.get("url"))
                    if handle:
                        break
        if not handle:
            handle = _twitter_handle(entry.get("uploader_name"))
    elif platform in {"instagram", "tiktok", "threads"}:
        handle = _social_handle(platform, entry.get("profile_handle"))
        if not handle:
            handle = _handle_from_url(platform, entry.get("profile_url"))
        if not handle:
            for item in items.values():
                if isinstance(item, dict):
                    handle = _handle_from_url(platform, item.get("url"))
                    if handle:
                        break
        if not handle:
            handle = _social_handle(platform, entry.get("uploader_name"))
    profile_url = _canonical_profile_url(platform, handle)
    if handle and entry.get("profile_handle") != handle:
        entry["profile_handle"] = handle
        changed = True
    if profile_url and entry.get("profile_url") != profile_url:
        entry["profile_url"] = profile_url
        changed = True
    for item in items.values():
        if not isinstance(item, dict):
            continue
        if item.get("url"):
            canonical = _canonical_item_url(platform, item["url"])
            if canonical != item["url"]:
                item["url"] = canonical
                changed = True
        post_url = _social_post_url(platform, item, handle)
        if post_url and item.get("post_url") != post_url:
            item["post_url"] = post_url
            changed = True
    return changed


def _safe_info(info: dict, source_url: str) -> dict:
    fields = (
        "id", "title", "fulltitle", "description", "upload_date", "release_date",
        "timestamp", "release_timestamp", "modified_timestamp", "date", "duration",
        "availability", "webpage_url", "original_url",
        "content", "text", "caption", "tweet_url",
        "channel", "channel_id", "channel_url", "uploader", "uploader_id",
        "uploader_url", "creator", "username", "fullname", "shortcode", "tweet_id",
        "post_url", "post_shortcode", "post_id", "media_id", "permalink",
        "type", "category", "subcategory", "is_private", "private", "user", "author",
    )
    value = {key: info.get(key) for key in fields if info.get(key) is not None}
    value["source_url"] = source_url
    return value


def capture_worker_info(worker, info: dict | None) -> None:
    if not isinstance(info, dict):
        return
    safe = _safe_info(info, getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    worker._catalog_info.update(safe)
    identity = _first_text(safe.get("webpage_url"), safe.get("id"), safe.get("original_url"))
    if identity:
        worker._catalog_items[identity] = safe


def capture_gallery_info(worker, info: dict | None, media_url: str = "") -> None:
    if not isinstance(info, dict):
        return
    value = dict(info)
    source_url = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    if platform_from_url(source_url) == "instagram":
        post_url = _first_text(value.get("post_url"), value.get("permalink"))
        if post_url.startswith(("http://", "https://")):
            value["webpage_url"] = post_url
    if media_url:
        value["media_url"] = media_url
    capture_worker_info(worker, value)


def _profile_from_info(source_url: str, info: dict) -> tuple[str, str, str, str] | None:
    platform = platform_from_url(
        _first_text(info.get("webpage_url"), info.get("original_url"), source_url)
    )
    if not platform or platform == "archive_org":
        return None
    uploader = _first_text(
        info.get("channel"), info.get("uploader"), info.get("fullname"),
        info.get("creator"), info.get("username"), info.get("uploader_id"),
    )
    user = info.get("user") if isinstance(info.get("user"), dict) else {}
    profile_url = _first_text(info.get("channel_url"), info.get("uploader_url"))
    identifier = _first_text(info.get("channel_id"), info.get("uploader_id"), info.get("username"))
    handle = _first_text(info.get("username"), info.get("uploader_id"))
    author = info.get("author") if isinstance(info.get("author"), dict) else {}
    if platform == "youtube" and not profile_url and identifier:
        profile_url = f"https://www.youtube.com/channel/{identifier}"
    elif platform in {"instagram", "tiktok", "threads"}:
        social_handle = _social_handle(
            platform,
            info.get("username"),
            user.get("username"),
            _handle_from_url(platform, profile_url),
            _handle_from_url(platform, source_url),
            info.get("uploader"),
            info.get("uploader_id"),
        )
        if social_handle:
            identifier = social_handle
            handle = social_handle
            profile_url = _canonical_profile_url(platform, social_handle)
    elif platform == "twitter":
        twitter_handle = _twitter_handle(
            info.get("username"),
            author.get("screen_name"),
            _handle_from_url(platform, profile_url),
            _handle_from_url(platform, source_url),
            info.get("uploader"),
        )
        if twitter_handle:
            identifier = twitter_handle
            handle = twitter_handle
            profile_url = f"https://twitter.com/{twitter_handle}"
    elif platform == "reddit" and identifier:
        profile_url = f"https://www.reddit.com/user/{identifier.lstrip('u/')}"
    elif platform == "profile_media" and is_profile_collection_url(source_url):
        profile_url = source_url
        parsed_collection = urlparse(source_url)
        collection_parts = [part for part in parsed_collection.path.split("/") if part]
        query_name = _first_text(*(parse_qs(parsed_collection.query).get("q") or []))
        collection_name = query_name
        if not collection_name and len(collection_parts) > 1:
            collection_name = collection_parts[1]
        if collection_name:
            identifier = collection_name
            handle = collection_name
            uploader = collection_name
    elif platform == "profile_media" and not profile_url:
        parsed_source = urlparse(source_url)
        source_host = (parsed_source.hostname or "").casefold().removeprefix("www.")
        if source_host:
            profile_url = f"{parsed_source.scheme or 'https'}://{source_host}/"
            identifier = identifier or source_host
            handle = handle or source_host
            uploader = uploader or source_host
    if not profile_url:
        return None
    if not uploader:
        uploader = identifier or urlparse(profile_url).path.strip("/") or platform_label(platform)
    if not handle:
        path_parts = [part for part in urlparse(profile_url).path.split("/") if part]
        handle = path_parts[-1] if path_parts else ""
    return platform, uploader, profile_url, handle.lstrip("@")


def catalog_entry_is_sensitive(entry: dict) -> bool:
    return is_privacy_sensitive_url(str(entry.get("profile_url") or ""))


def _item_url(platform: str, info: dict, fallback: str = "") -> str:
    if platform == "instagram":
        for candidate in (
            info.get("post_url"), info.get("permalink"), info.get("webpage_url"),
            info.get("original_url"), fallback,
        ):
            url = str(candidate or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            parsed = urlparse(url)
            host = (parsed.hostname or "").casefold().removeprefix("www.")
            if host == "instagram.com" and re.match(r"^/(?:p|reels?|tv|stories)/", parsed.path, re.I):
                return url.split("?", 1)[0].rstrip("/") + "/"
        return ""
    url = _first_text(info.get("webpage_url"), info.get("original_url"))
    item_id = _first_text(
        info.get("post_shortcode"), info.get("shortcode"), info.get("tweet_id"), info.get("id")
    )
    if url.startswith(("http://", "https://")):
        return url
    if platform == "youtube" and item_id:
        return f"https://www.youtube.com/watch?v={item_id}"
    if platform == "tiktok" and item_id:
        username = _first_text(info.get("uploader_id"), info.get("username")).lstrip("@")
        if username:
            return f"https://www.tiktok.com/@{username}/video/{item_id}"
    if platform == "twitter" and item_id:
        username = _first_text(info.get("uploader_id"), info.get("username")).lstrip("@")
        if username:
            return f"https://x.com/{username}/status/{item_id}"
    return fallback if fallback.startswith(("http://", "https://")) else ""


def _normalized_item(platform: str, info: dict, fallback_url: str = "") -> dict | None:
    url = _canonical_item_url(platform, _item_url(platform, info, fallback_url))
    item_id = _first_text(
        info.get("post_shortcode"), info.get("post_id"), info.get("shortcode"),
        info.get("tweet_id"), info.get("id"), url,
    )
    if not item_id or (not url and platform != "instagram"):
        return None
    availability = str(info.get("availability") or "").casefold()
    status = "unlisted" if availability == "unlisted" else "available"
    upload_date = _first_text(info.get("upload_date"), info.get("release_date"))
    if not upload_date:
        raw_date = info.get("date")
        if hasattr(raw_date, "strftime"):
            upload_date = raw_date.strftime("%Y%m%d")
        else:
            upload_date = _first_text(raw_date)
    if not upload_date:
        timestamp = next(
            (
                info.get(key)
                for key in ("timestamp", "release_timestamp", "modified_timestamp")
                if info.get(key) is not None
            ),
            None,
        )
        try:
            upload_date = datetime.fromtimestamp(float(timestamp), timezone.utc).strftime("%Y%m%d")
        except (TypeError, ValueError, OSError, OverflowError):
            upload_date = ""
    handle = ""
    if platform == "twitter":
        handle = _twitter_handle(
            info.get("username"), info.get("uploader_id"),
            (info.get("author") or {}).get("screen_name") if isinstance(info.get("author"), dict) else "",
            _handle_from_url(platform, info.get("webpage_url")),
        )
    elif platform in {"instagram", "tiktok", "threads"}:
        handle = _social_handle(
            platform, info.get("username"), info.get("uploader_id"),
            _handle_from_url(platform, info.get("webpage_url")),
        )
    title_fields = (
        ("content", "text", "caption", "title", "fulltitle", "description")
        if platform == "twitter"
        else ("title", "fulltitle", "content", "caption", "description", "text")
    )
    title = item_id
    for field in title_fields:
        candidate = re.sub(r"\s+", " ", str(info.get(field) or "")).strip()
        if candidate and candidate != item_id:
            title = candidate[:500]
            break
    item = {
        "id": item_id,
        "url": url,
        "actionable": bool(url),
        "title": title,
        "upload_date": upload_date,
        "timestamp": info.get("timestamp"),
        "duration": info.get("duration"),
        "status": status,
        "last_seen_at": _utc_now(),
    }
    post_url = _social_post_url(platform, info, handle)
    if post_url:
        item["post_url"] = post_url
    return item


def _item_storage_key(platform: str, item: dict) -> str:
    item_id = _first_text(item.get("id"))
    if platform == "instagram" and item_id:
        return f"instagram:{item_id}"
    if platform == "profile_media":
        identity = _profile_media_item_identity(item)
        if identity:
            return f"profile_media:{identity}"
    return _first_text(item.get("url"), item_id)


def _profile_media_item_identity(value) -> str:
    candidates = []
    if isinstance(value, dict):
        candidates.extend(value.get(key) for key in ("id", "url", "source_url", "webpage_url"))
    else:
        candidates.append(value)
    for candidate in candidates:
        text = str(candidate or "").strip()
        direct = re.fullmatch(r"(?i)(xh[a-z0-9]{5,})", text)
        if direct:
            return direct.group(1).casefold()
        try:
            parsed = urlparse(text)
        except Exception:
            continue
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        if host != "xhamster.com" and not host.endswith(".xhamster.com"):
            continue
        match = re.search(r"(?i)(?:^|[-/])(xh[a-z0-9]{5,})(?:$|/)", parsed.path.rstrip("/"))
        if match:
            return match.group(1).casefold()
    return ""


def _better_title(current: str, incoming: str, item_id: str) -> str:
    current = str(current or "").strip()
    incoming = str(incoming or "").strip()
    if incoming and incoming != item_id:
        return incoming
    return current or incoming or item_id


def _merge_item(previous: dict, item: dict) -> dict:
    merged = {**previous, **item}
    item_id = _first_text(item.get("id"), previous.get("id"))
    merged["title"] = _better_title(previous.get("title"), item.get("title"), item_id)
    merged["downloaded"] = bool(previous.get("downloaded") or item.get("downloaded"))
    merged["downloaded_at"] = _first_text(item.get("downloaded_at"), previous.get("downloaded_at"))
    if not item.get("upload_date") and previous.get("upload_date"):
        merged["upload_date"] = previous["upload_date"]
    if not item.get("url") and previous.get("url") and previous.get("url_verified"):
        merged["url"] = previous["url"]
    merged["actionable"] = bool(merged.get("url"))
    return merged


def _migrate_entry_items(entry: dict, platform: str) -> bool:
    previous = entry.get("items") or {}
    migrated: dict[str, dict] = {}
    for raw in previous.values():
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        key = _item_storage_key(platform, item)
        if not key:
            continue
        migrated[key] = _merge_item(migrated.get(key, {}), item)
    entry["items"] = migrated
    return migrated != previous


def _reconcile_profile_media_downloads(rows: list[dict] | None = None) -> list[dict]:
    rows = rows if rows is not None else _catalog_files()
    changed: set[str] = set()
    downloaded: dict[str, str] = {}
    for entry in rows:
        platform = str(entry.get("platform") or "")
        if _migrate_entry_items(entry, platform):
            changed.add(str(entry.get("key") or ""))
        if platform != "profile_media":
            continue
        for item in (entry.get("items") or {}).values():
            identity = _profile_media_item_identity(item)
            if identity and item.get("downloaded"):
                downloaded[identity] = max(downloaded.get(identity, ""), str(item.get("downloaded_at") or ""))
    for entry in rows:
        if entry.get("platform") != "profile_media":
            continue
        for item in (entry.get("items") or {}).values():
            identity = _profile_media_item_identity(item)
            if not identity or identity not in downloaded or item.get("downloaded"):
                continue
            item["downloaded"] = True
            item["downloaded_at"] = downloaded[identity]
            changed.add(str(entry.get("key") or ""))
    for entry in rows:
        if str(entry.get("key") or "") in changed:
            _save_entry(entry)
    return rows


def catalog_item_is_downloaded(url: str) -> bool:
    identity = _profile_media_item_identity(url)
    if not identity:
        return False
    for entry in _reconcile_profile_media_downloads():
        if entry.get("platform") != "profile_media":
            continue
        item = (entry.get("items") or {}).get(f"profile_media:{identity}")
        if item and item.get("downloaded"):
            return True
    return False


def profile_media_downloaded_identities() -> set[str]:
    identities: set[str] = set()
    for entry in _reconcile_profile_media_downloads():
        if entry.get("platform") != "profile_media":
            continue
        for item in (entry.get("items") or {}).values():
            identity = _profile_media_item_identity(item)
            if identity and item.get("downloaded"):
                identities.add(identity)
    return identities


def destination_profile_media_identities(directory) -> set[str]:
    root = Path(str(directory or ""))
    if not root.is_dir():
        return set()
    identities: set[str] = set()
    try:
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            match = re.search(r"(?i)(xh[a-z0-9]{5,})", path.stem)
            if match:
                identities.add(match.group(1).casefold())
    except OSError:
        pass
    return identities


def destination_contains_catalog_item(url: str, directory) -> bool:
    identity = _profile_media_item_identity(url)
    return bool(identity and identity in destination_profile_media_identities(directory))


def _private_from_rows(rows: list[dict]) -> bool | None:
    for info in rows:
        for candidate in (info, info.get("user") if isinstance(info, dict) else None):
            if not isinstance(candidate, dict):
                continue
            if candidate.get("is_private") is True or candidate.get("private") is True:
                return True
            if candidate.get("is_private") is False or candidate.get("private") is False:
                return False
    return None


def _yt_dlp_options(config: dict, flat: bool) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "ignoreerrors": True,
        "extract_flat": "in_playlist" if flat else False,
        "lazy_playlist": False,
        "playlist_items": None,
    }
    browser = config.get("general", {}).get("cookies", "None")
    if browser and browser != "None":
        cookie_file = stored_cookie_file(browser)
        if cookie_file:
            options["cookiefile"] = str(cookie_file)
        else:
            options["cookiesfrombrowser"] = (browser, None, None, None)
    return options


def _walk_entries(value) -> list[dict]:
    if not isinstance(value, dict):
        return []
    entries = value.get("entries")
    if entries is None:
        return [value]
    result = []
    for entry in entries:
        if isinstance(entry, dict):
            result.extend(_walk_entries(entry))
    return result


def _scan_with_ytdlp(profile_url: str, platform: str, config: dict) -> tuple[list[dict], bool]:
    from yt_dlp import YoutubeDL

    scan_url = profile_url
    if platform == "youtube" and not re.search(r"/(?:videos|shorts|streams)/?$", scan_url):
        scan_url = scan_url.rstrip("/") + "/videos"
    if platform == "tiktok":
        try:
            from downloaders.tiktok_profile import resolve_tiktok_profile_input

            scan_url = resolve_tiktok_profile_input(profile_url, config) or profile_url
        except Exception:
            pass
    # Catalog discovery only needs playlist metadata. Fully resolving every
    # YouTube video is slow and can abort a large channel scan on one token or
    # player-response failure, leaving only the downloaded seed in the catalog.
    with YoutubeDL(_yt_dlp_options(config, flat=True)) as ydl:
        value = ydl.extract_info(scan_url, download=False)
    return _walk_entries(value), bool(value)


def _scan_with_gallery_dl(profile_url: str, platform: str, config: dict) -> tuple[list[dict], bool]:
    from gallery_dl import config as gdl_config, job as gdl_job

    with GALLERY_OPERATION_LOCK:
        gdl_config.clear()
        gdl_config.load(files=[], strict=False)
        browser = config.get("general", {}).get("cookies", "None")
        if browser and browser != "None":
            cookie_file = stored_cookie_file(browser)
            gdl_config.set(("extractor",), "cookies", str(cookie_file) if cookie_file else [browser])
        data_job = gdl_job.DataJob(profile_url, file=None, ensure_ascii=False, resolve=2)
        with GalleryQuietContext():
            data_job.run()
        metadata = list(data_job.data_meta)
        urls = list(data_job.data_urls)
    rows = []
    for index, raw in enumerate(metadata):
        info = dict(raw) if isinstance(raw, dict) else {}
        url = urls[index] if index < len(urls) else ""
        if platform == "instagram":
            info["webpage_url"] = _first_text(info.get("post_url"), info.get("permalink"))
        elif platform == "twitter":
            tweet_id = _first_text(info.get("tweet_id"), info.get("id"))
            username = _first_text(info.get("username"), (info.get("author") or {}).get("screen_name") if isinstance(info.get("author"), dict) else "")
            info["webpage_url"] = _first_text(info.get("tweet_url"), f"https://x.com/{username}/status/{tweet_id}" if username and tweet_id else "", url)
        else:
            info["webpage_url"] = _first_text(info.get("webpage_url"), info.get("post_url"), url)
        rows.append(info)
    return rows, data_job.exception is None


def _scan_profile(profile_url: str, platform: str, config: dict) -> tuple[list[dict], bool]:
    if platform in {"instagram", "profile_media"}:
        try:
            rows, complete = _scan_with_gallery_dl(profile_url, platform, config)
            if rows:
                return rows, complete
        except Exception:
            pass
    try:
        rows, complete = _scan_with_ytdlp(profile_url, platform, config)
        if rows:
            return rows, complete
    except Exception:
        pass
    if platform in {"twitter", "reddit"}:
        try:
            return _scan_with_gallery_dl(profile_url, platform, config)
        except Exception:
            pass
    return [], False


def _probe_url(url: str, config: dict) -> str:
    try:
        from yt_dlp import YoutubeDL

        with YoutubeDL(_yt_dlp_options(config, flat=False)) as ydl:
            info = ydl.extract_info(url, download=False)
        if isinstance(info, dict):
            availability = str(info.get("availability") or "").casefold()
            return "unlisted" if availability == "unlisted" else "available"
    except Exception:
        pass
    return "missing"


class _IconParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.casefold() != "link":
            return
        values = {str(key).casefold(): str(value or "") for key, value in attrs}
        href = values.get("href", "").strip()
        if "icon" in values.get("rel", "").casefold() and href and href not in self.hrefs:
            self.hrefs.append(href)


def _existing_favicon(platform: str) -> Path | None:
    if not CATALOG_ICONS_DIR.is_dir():
        return None
    return next(
        (path for path in CATALOG_ICONS_DIR.glob(f"{platform}.*") if path.is_file()),
        None,
    )


def _favicon_png(platform: str, payload: bytes) -> str:
    from PIL import Image

    with Image.open(BytesIO(payload)) as source:
        source.load()
        image = source.convert("RGBA")
    image.thumbnail((256, 256), Image.Resampling.LANCZOS)
    if image.width < 1 or image.height < 1:
        raise ValueError("favicon has no visible dimensions")
    path = CATALOG_ICONS_DIR / f"{platform}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".png.tmp")
    image.save(temporary, format="PNG", optimize=True)
    temporary.replace(path)
    return str(path)


def _favicon_candidates(final_url: str, parser: _IconParser) -> list[str]:
    origin = urlparse(final_url)
    root = origin._replace(path="/", params="", query="", fragment="").geturl()
    values = [
        *(urljoin(final_url, href) for href in parser.hrefs),
        urljoin(root, "/favicon.ico"),
        urljoin(root, "/favicon.png"),
        urljoin(root, "/apple-touch-icon.png"),
    ]
    return list(dict.fromkeys(
        value for value in values if urlparse(value).scheme.casefold() in {"http", "https"}
    ))


def _favicon_for(platform: str, profile_url: str) -> str:
    existing = _existing_favicon(platform)
    if existing:
        return str(existing)
    bundled = bundled_platform_icon(platform)
    if bundled:
        return bundled
    final_url = profile_url
    parser = _IconParser()
    try:
        request = Request(profile_url, headers={"User-Agent": "Mozilla/5.0 RazorbeamDownloader/1.5"})
        with urlopen(request, timeout=15) as response:
            document = response.read(1_000_000).decode("utf-8", errors="replace")
            final_url = response.geturl()
        parser.feed(document)
    except Exception:
        pass
    headers = {
        "User-Agent": "Mozilla/5.0 RazorbeamDownloader/1.5",
        "Referer": final_url,
    }
    for icon_url in _favicon_candidates(final_url, parser):
        try:
            with urlopen(Request(icon_url, headers=headers), timeout=15) as response:
                payload = response.read(2_000_000)
            return _favicon_png(platform, payload)
        except Exception:
            continue
    return ""


def _refresh_entry_favicon(key: str, platform: str, profile_url: str) -> None:
    def run() -> None:
        icon_path = _favicon_for(platform, profile_url)
        if not icon_path:
            return
        entry = _load_entry(key)
        if not entry or Path(str(entry.get("favicon_path") or "")).is_file():
            return
        entry["favicon_path"] = icon_path
        _save_entry(entry)

    threading.Thread(
        target=run,
        name=f"rbd-catalog-favicon-{platform}",
        daemon=True,
    ).start()


def _new_entry(platform: str, uploader: str, profile_url: str, profile_handle: str = "") -> dict:
    key = _catalog_key(platform, profile_url)
    return {
        "version": CATALOG_VERSION,
        "key": key,
        "platform": platform,
        "platform_label": platform_label(platform),
        "uploader_name": uploader,
        "profile_handle": profile_handle,
        "profile_url": profile_url,
        "private": False,
        "favicon_path": "",
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
        "last_scanned_at": "",
        "items": {},
    }


def _existing_entry_for_profile(
    platform: str, profile_handle: str, profile_url: str = ""
) -> dict | None:
    handle = str(profile_handle or "").strip().lstrip("@").casefold()
    if not handle:
        return None
    requested_url = str(profile_url or "").strip().rstrip("/").casefold()
    return next(
        (
            entry
            for entry in _catalog_files()
            if str(entry.get("platform") or "") == platform
            and str(entry.get("profile_handle") or "").strip().lstrip("@").casefold() == handle
            and (
                platform != "profile_media"
                or not requested_url
                or str(entry.get("profile_url") or "").strip().rstrip("/").casefold()
                == requested_url
            )
        ),
        None,
    )


def record_profile_collection_discovery(
    worker, urls: list[str], logger: logging.Logger | None = None
) -> bool:
    source_url = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    if not urls or not is_profile_collection_url(source_url):
        return False
    config = worker.config
    if not platform_enabled(config, "profile_media"):
        return False
    profile = _profile_from_info(source_url, {"webpage_url": source_url})
    if not profile:
        return False
    platform, uploader, profile_url, profile_handle = profile
    existing = _existing_entry_for_profile(platform, profile_handle, profile_url)
    entry = existing or _load_entry(_catalog_key(platform, profile_url)) or _new_entry(
        platform, uploader, profile_url, profile_handle
    )
    _migrate_entry_items(entry, platform)
    now = _utc_now()
    for url in urls:
        parsed = urlparse(url)
        parts = [part for part in parsed.path.split("/") if part]
        item_id = parts[1] if len(parts) > 1 else (parts[-1] if parts else url)
        slug = parts[-1] if parts else item_id
        item = _normalized_item(
            platform,
            {
                "id": item_id,
                "title": re.sub(r"[-_]+", " ", slug).strip() or item_id,
                "webpage_url": url,
            },
            url,
        )
        if not item:
            continue
        key = _item_storage_key(platform, item)
        if key:
            entry["items"][key] = _merge_item(entry["items"].get(key, {}), item)
    entry["updated_at"] = now
    _save_entry(entry)
    if logger:
        logger.info(
            f"Download ({worker.id}) Catalog recorded {len(urls)} discovered collection item(s)."
        )
    worker.signals.catalog_updated.emit()
    return True


def record_profile_collection_item_downloaded(
    worker, item_url: str, logger: logging.Logger | None = None
) -> bool:
    source_url = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    if not item_url or not is_profile_collection_url(source_url):
        return False
    profile = _profile_from_info(source_url, {"webpage_url": source_url})
    if not profile:
        return False
    platform, uploader, profile_url, profile_handle = profile
    existing = _existing_entry_for_profile(platform, profile_handle, profile_url)
    entry = existing or _load_entry(_catalog_key(platform, profile_url)) or _new_entry(
        platform, uploader, profile_url, profile_handle
    )
    item = _normalized_item(
        platform,
        {"webpage_url": item_url, "original_url": item_url},
        item_url,
    )
    if not item:
        return False
    now = _utc_now()
    item["downloaded"] = True
    item["downloaded_at"] = now
    item["url_verified"] = True
    key = _item_storage_key(platform, item)
    if not key:
        return False
    entry["items"][key] = _merge_item(entry["items"].get(key, {}), item)
    entry["updated_at"] = now
    _save_entry(entry)
    return True


def _same_catalog_page(left: str, right: str) -> bool:
    try:
        left_url = urlparse(str(left or ""))
        right_url = urlparse(str(right or ""))
        return (
            (left_url.hostname or "").casefold().removeprefix("www.")
            == (right_url.hostname or "").casefold().removeprefix("www.")
            and left_url.path.rstrip("/").casefold() == right_url.path.rstrip("/").casefold()
        )
    except Exception:
        return False


def _merge_downloaded_capture(
    entry: dict,
    platform: str,
    source_url: str,
    captured: list[dict],
    now: str,
) -> bool:
    mark_profile = _same_catalog_page(source_url, entry.get("profile_url", "")) and any(
        not info.get("_catalog_seed_only") for info in captured
    )
    for info in captured:
        if info.get("_catalog_seed_only"):
            continue
        item = _normalized_item(platform, info, source_url)
        if not item or (item.get("url") and _same_catalog_page(item["url"], entry.get("profile_url", ""))):
            continue
        item["downloaded"] = True
        item["downloaded_at"] = now
        item["url_verified"] = bool(item.get("url"))
        storage_key = _item_storage_key(platform, item)
        if storage_key:
            entry["items"][storage_key] = _merge_item(entry["items"].get(storage_key, {}), item)
    return mark_profile


def _update_catalog(
    source_url: str,
    captured: list[dict],
    config: dict,
    *,
    force_scan: bool = False,
) -> bool:
    seed = next((row for row in captured if _profile_from_info(source_url, row)), None)
    if seed is None:
        try:
            from yt_dlp import YoutubeDL

            with YoutubeDL(_yt_dlp_options(config, flat=False)) as ydl:
                fetched = ydl.extract_info(source_url, download=False)
            if isinstance(fetched, dict):
                captured.append(_safe_info(fetched, source_url))
                seed = captured[-1]
        except Exception:
            return False
    profile = _profile_from_info(source_url, seed or {})
    if not profile:
        return False
    platform, uploader, profile_url, profile_handle = profile
    if not platform_enabled(config, platform):
        return False
    existing_entry = _existing_entry_for_profile(platform, profile_handle, profile_url)
    key = str((existing_entry or {}).get("key") or _catalog_key(platform, profile_url))
    with _LOCK:
        if key in _ACTIVE_SCANS:
            _PENDING_CAPTURES.setdefault(key, []).append((source_url, list(captured)))
            return True
        _ACTIVE_SCANS.add(key)
    entry = None
    mark_profile_downloaded = False
    seen: set[str] = set()
    try:
        entry = existing_entry or _load_entry(key) or _new_entry(platform, uploader, profile_url, profile_handle)
        _migrate_entry_items(entry, platform)
        entry["uploader_name"] = uploader or entry.get("uploader_name")
        entry["profile_handle"] = profile_handle or entry.get("profile_handle", "")
        entry["profile_url"] = profile_url or entry.get("profile_url", "")
        now = _utc_now()
        mark_profile_downloaded = _merge_downloaded_capture(
            entry, platform, source_url, captured, now
        )
        entry["updated_at"] = now
        _save_entry(entry)

        if platform == "twitter" and not force_scan:
            # A completed tweet already carries the post metadata needed by the
            # catalog. Crawling the entire account here can activate gallery-dl's
            # process-wide Twitter backoff and stall unrelated queued downloads.
            scanned, complete = [], False
        elif platform == "profile_media" and not is_profile_collection_url(profile_url):
            scanned, complete = [], False
        elif not force_scan and _scan_is_recent(entry.get("last_scanned_at", "")):
            scanned, complete = [], False
        else:
            scanned, complete = _scan_profile(profile_url, platform, config)
        if platform == "instagram":
            private = _private_from_rows(scanned)
            if private is None:
                try:
                    from instagram import privacy_status

                    private = privacy_status(profile_url)
                except Exception:
                    private = None
            if private is not None:
                entry["private"] = private
        for info in scanned:
            item = _normalized_item(platform, info)
            if not item:
                continue
            item["url_verified"] = bool(item.get("url"))
            storage_key = _item_storage_key(platform, item)
            if not storage_key:
                continue
            seen.add(storage_key)
            previous = entry["items"].get(storage_key, {})
            downloaded = mark_profile_downloaded or bool(previous.get("downloaded"))
            entry["items"][storage_key] = _merge_item(previous, {
                **item,
                "downloaded": downloaded,
                "downloaded_at": now if mark_profile_downloaded else previous.get("downloaded_at", ""),
            })
        if complete and seen:
            for storage_key, item in entry["items"].items():
                if storage_key not in seen and item.get("url"):
                    item["status"] = _probe_url(item["url"], config)
        entry["last_scanned_at"] = _utc_now() if complete else entry.get("last_scanned_at", "")
        entry["updated_at"] = _utc_now()
        fetch_favicon = (
            not force_scan
            and not Path(str(entry.get("favicon_path") or "")).is_file()
        )
        with _LOCK:
            for pending_source, pending_rows in _PENDING_CAPTURES.pop(key, []):
                pending_now = _utc_now()
                pending_profile = _merge_downloaded_capture(
                    entry, platform, pending_source, pending_rows, pending_now
                )
                if pending_profile:
                    for storage_key in seen:
                        item = entry["items"].get(storage_key)
                        if not item:
                            continue
                        item["downloaded"] = True
                        item["downloaded_at"] = pending_now
            _save_entry(entry)
            _ACTIVE_SCANS.discard(key)
        if fetch_favicon:
            _refresh_entry_favicon(key, platform, profile_url)
        return True
    finally:
        with _LOCK:
            if key in _ACTIVE_SCANS and entry is not None:
                for pending_source, pending_rows in _PENDING_CAPTURES.pop(key, []):
                    _merge_downloaded_capture(
                        entry, platform, pending_source, pending_rows, _utc_now()
                    )
                _save_entry(entry)
            _ACTIVE_SCANS.discard(key)


def _record_archive_download(worker) -> bool:
    selected = worker.config.get("general", {}).get("archive_selected_files") or []
    if not selected:
        return False
    profile_url = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    key = _catalog_key("archive_org", profile_url)
    entry = _load_entry(key) or _new_entry("archive_org", "Archive.org", profile_url)
    now = _utc_now()
    for raw in selected:
        if not isinstance(raw, dict):
            continue
        urls = raw.get("urls") if isinstance(raw.get("urls"), list) else [raw.get("url")]
        url = next((str(value) for value in urls if str(value or "").startswith("http")), "")
        if not url:
            continue
        entry["items"][url] = {
            "id": _first_text(raw.get("identifier"), raw.get("name"), url),
            "url": url,
            "title": _first_text(raw.get("title"), raw.get("name"), url),
            "upload_date": "",
            "status": "available",
            "last_seen_at": now,
            "downloaded": True,
            "downloaded_at": now,
        }
    entry["updated_at"] = now
    _save_entry(entry)
    return True


def _record_lookmovie_download(worker) -> bool:
    source_url = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    parsed = urlparse(source_url)
    if platform_from_url(source_url) != "lookmovie" or not parsed.hostname:
        return False
    saved_path = getattr(worker, "_last_saved_path", None)
    if not saved_path or not Path(saved_path).is_file():
        created = [Path(path) for path in getattr(worker, "_created_files", [])]
        saved_path = next((path for path in reversed(created) if path.is_file()), None)
    if not saved_path:
        return False
    title = re.sub(r"^EXP\s+-\s+", "", Path(saved_path).stem.strip(), flags=re.I)
    captured = dict(getattr(worker, "_catalog_info", {}) or {})
    title = _first_text(title, captured.get("title"), captured.get("fulltitle"), source_url)
    series_name = re.split(r"\s+-\s+(?:E\d+\s+-\s+S\d+|S\d+E\d+)\b", title, maxsplit=1, flags=re.I)[0]
    profile_url = parsed._replace(fragment="").geturl()
    item_id = _first_text(parsed.fragment, captured.get("id"), source_url)
    key = _catalog_key("lookmovie", profile_url)
    entry = _load_entry(key) or _new_entry("lookmovie", series_name or "LookMovie", profile_url)
    now = _utc_now()
    item = {
        "id": item_id,
        "url": source_url,
        "actionable": True,
        "title": title,
        "upload_date": _first_text(captured.get("upload_date"), captured.get("release_date")),
        "status": "available",
        "last_seen_at": now,
        "downloaded": True,
        "downloaded_at": now,
        "url_verified": True,
    }
    storage_key = _item_storage_key("lookmovie", item)
    entry["uploader_name"] = series_name or entry.get("uploader_name") or "LookMovie"
    entry["updated_at"] = now
    entry["items"][storage_key] = _merge_item(entry["items"].get(storage_key, {}), item)
    _save_entry(entry)
    if not Path(str(entry.get("favicon_path") or "")).is_file():
        _refresh_entry_favicon(key, "lookmovie", profile_url)
    return True


def start_catalog_update(worker, logger: logging.Logger | None = None) -> None:
    if getattr(worker, "_catalog_update_started", False):
        return
    worker._catalog_update_started = True
    config = worker.config
    if not ensure_catalog_config(config).get("enabled"):
        return
    source_url = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    platform = platform_from_url(source_url)
    if platform == "profile_media" and is_profile_collection_url(source_url):
        return
    if platform == "archive_org":
        if _record_archive_download(worker):
            worker.signals.catalog_updated.emit()
        return
    if platform == "lookmovie":
        if _record_lookmovie_download(worker):
            if logger:
                logger.info(f"Download ({worker.id}) Catalog updated for LookMovie.")
            worker.signals.catalog_updated.emit()
        return
    if not platform or not platform_enabled(config, platform):
        return
    captured = list(getattr(worker, "_catalog_items", {}).values())
    if getattr(worker, "_catalog_info", None):
        captured.append(dict(worker._catalog_info))

    def run() -> None:
        try:
            if _update_catalog(source_url, captured, config):
                if logger:
                    logger.info(f"Download ({worker.id}) Catalog updated for {platform_label(platform)}.")
                worker.signals.catalog_updated.emit()
        except Exception as exc:
            if logger:
                logger.debug(f"Catalog update skipped after download ({worker.id}): {exc}")

    threading.Thread(target=run, name=f"rbd-catalog-{worker.id}", daemon=True).start()


def refresh_all(config: dict, callback=None) -> None:
    def run() -> None:
        for entry in _catalog_files():
            platform = str(entry.get("platform") or "")
            profile_url = str(entry.get("profile_url") or "")
            if not profile_url or not platform_enabled(config, platform):
                continue
            seed = {
                "uploader": entry.get("uploader_name"),
                "uploader_url": profile_url,
                "webpage_url": profile_url,
                "_catalog_seed_only": True,
            }
            _update_catalog(profile_url, [seed], config, force_scan=True)
        try:
            from archive_org import list_remembered_archive_catalogs, load_archive_catalog, remember_archive_catalog

            if platform_enabled(config, "archive_org"):
                for row in list_remembered_archive_catalogs():
                    url = str(row.get("source_url") or "")
                    if not url:
                        continue
                    try:
                        remember_archive_catalog(url, load_archive_catalog(url))
                    except Exception:
                        continue
        finally:
            if callable(callback):
                callback()

    threading.Thread(target=run, name="rbd-catalog-refresh", daemon=True).start()
