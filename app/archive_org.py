from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
import threading
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from utils import BIN_DIR


ARCHIVE_HOSTS = {"archive.org", "www.archive.org"}
ARCHIVE_USER_AGENT = "Razorbeam Downloader/1.4 (+https://github.com/RazorbeamCollectibles/RazorbeamDownloader)"
SEARCH_PAGE_SIZE = 200
METADATA_WORKERS = 8
CREATOR_CACHE_VERSION = 1
CREATOR_CACHE_DIR = BIN_DIR / "archive_org" / "creator_catalogs"
_CACHE_LOCK = threading.RLock()

_FORMAT_LABELS = {
    "archive bittorrent": "TORRENT",
    "item tile": "ITEM TILE",
    "ogg vorbis": "OGG VORBIS",
    "vbr m3u": "VBR M3U",
    "vbr mp3": "VBR MP3",
}
_FORMAT_PRIORITY = {
    "ITEM TILE": 0,
    "OGG VORBIS": 1,
    "TORRENT": 2,
    "VBR M3U": 3,
    "VBR MP3": 4,
}


class ArchiveCatalogCancelled(Exception):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def archive_creator_cache_path(url: str) -> Path | None:
    query = archive_creator_query(url)
    if not query:
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", query.casefold()).strip("-")[:64] or "creator"
    digest = hashlib.sha256(query.encode("utf-8")).hexdigest()[:12]
    return CREATOR_CACHE_DIR / f"{slug}-{digest}.json"


def load_archive_creator_cache(url: str) -> dict | None:
    path = archive_creator_cache_path(url)
    if not path or not path.is_file():
        return None
    try:
        with _CACHE_LOCK:
            value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(value, dict) or value.get("version") != CREATOR_CACHE_VERSION:
        return None
    if not isinstance(value.get("items"), dict):
        return None
    return value


def _write_archive_creator_cache(url: str, cache: dict) -> Path | None:
    path = archive_creator_cache_path(url)
    if not path:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    with _CACHE_LOCK:
        temporary.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        temporary.replace(path)
    return path


def _new_creator_cache(url: str) -> dict:
    return {
        "version": CREATOR_CACHE_VERSION,
        "source_url": url,
        "query": archive_creator_query(url) or "",
        "updated_at": _utc_now(),
        "items": {},
    }


def new_archive_creator_cache(url: str) -> dict:
    return _new_creator_cache(url)


def merge_archive_creator_cache(cache: dict, item: dict, observed_at: str | None = None) -> bool:
    """Merge one live item into an in-memory creator cache."""
    if not isinstance(cache, dict) or not isinstance(item, dict):
        return False
    identifier = _first_text(item.get("identifier"))
    if not identifier:
        return False
    now = observed_at or _utc_now()
    cached_items = cache.setdefault("items", {})
    cached_item = cached_items.get(identifier)
    if not isinstance(cached_item, dict):
        cached_item = {}
    cached_files = cached_item.get("files")
    if not isinstance(cached_files, dict):
        cached_files = {}
    for file_info in item.get("files") or []:
        if not isinstance(file_info, dict):
            continue
        name = _first_text(file_info.get("name"))
        if not name:
            continue
        cached_files[name] = {
            **dict(file_info),
            "active": True,
            "last_seen": now,
        }
    cached_items[identifier] = {
        "identifier": identifier,
        "title": _first_text(item.get("title"), identifier),
        "creator": _first_text(item.get("creator")),
        "active": True,
        "last_seen": now,
        "files": cached_files,
    }
    cache["updated_at"] = now
    return True


def write_archive_creator_cache(url: str, cache: dict) -> Path | None:
    if not isinstance(cache, dict) or not archive_creator_query(url):
        return None
    return _write_archive_creator_cache(url, cache)


def update_archive_creator_cache(url: str, item: dict) -> Path | None:
    """Record one live metadata result without invalidating unseen cached rows."""
    if not archive_creator_query(url):
        return None
    with _CACHE_LOCK:
        cache = load_archive_creator_cache(url) or _new_creator_cache(url)
        if not merge_archive_creator_cache(cache, item):
            return None
        return _write_archive_creator_cache(url, cache)


def finalize_archive_creator_cache(
    url: str,
    search_identifiers: set[str] | list[str],
    loaded_identifiers: set[str] | list[str],
    live_files_by_identifier: dict[str, set[str] | list[str]] | None = None,
) -> Path | None:
    """Mark confirmed removals stale while preserving metadata requests that failed."""
    if not archive_creator_query(url):
        return None
    searched = {str(value) for value in search_identifiers if value}
    loaded = {str(value) for value in loaded_identifiers if value}
    live_file_names = {
        str(identifier): {str(name) for name in names if name}
        for identifier, names in (live_files_by_identifier or {}).items()
    }
    now = _utc_now()
    with _CACHE_LOCK:
        cache = load_archive_creator_cache(url) or _new_creator_cache(url)
        for identifier, cached_item in cache.get("items", {}).items():
            if not isinstance(cached_item, dict):
                continue
            if identifier not in searched:
                cached_item["active"] = False
                continue
            if identifier not in loaded:
                continue
            cached_item["active"] = True
            confirmed_names = live_file_names.get(identifier, set())
            for name, cached_file in cached_item.get("files", {}).items():
                if isinstance(cached_file, dict):
                    cached_file["active"] = name in confirmed_names
        cache["updated_at"] = now
        return _write_archive_creator_cache(url, cache)


def cached_archive_items(cache: dict | None) -> list[dict]:
    if not isinstance(cache, dict):
        return []
    results = []
    for identifier, cached_item in cache.get("items", {}).items():
        if not isinstance(cached_item, dict):
            continue
        item_active = bool(cached_item.get("active", True))
        files = []
        for name, cached_file in cached_item.get("files", {}).items():
            if not isinstance(cached_file, dict):
                continue
            file_info = dict(cached_file)
            file_info.setdefault("name", name)
            file_info["_cache_stale"] = not bool(cached_file.get("active", True)) or not item_active
            file_info["_cache_last_seen"] = cached_file.get("last_seen") or cached_item.get("last_seen")
            files.append(file_info)
        results.append({
            "identifier": identifier,
            "title": _first_text(cached_item.get("title"), identifier),
            "creator": _first_text(cached_item.get("creator")),
            "files": files,
            "_cache_stale": not item_active,
            "_cache_last_seen": cached_item.get("last_seen"),
        })
    return results


def _archive_url(url: str) -> urllib.parse.SplitResult | None:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
    except Exception:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if (parsed.hostname or "").lower() not in ARCHIVE_HOSTS:
        return None
    return parsed


def archive_item_identifier(url: str) -> str | None:
    parsed = _archive_url(url)
    if not parsed:
        return None
    parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    if len(parts) >= 2 and parts[0].lower() == "details":
        return parts[1]
    return None


def archive_creator_query(url: str) -> str | None:
    parsed = _archive_url(url)
    if not parsed or parsed.path.rstrip("/").lower() != "/search":
        return None
    query = (urllib.parse.parse_qs(parsed.query).get("query") or [""])[0].strip()
    if not re.search(r"(?i)(?:^|[\s(])creator\s*:", query):
        return None
    return query


def is_archive_creator_search_url(url: str) -> bool:
    return archive_creator_query(url) is not None


def is_archive_catalog_url(url: str) -> bool:
    return bool(archive_item_identifier(url) or archive_creator_query(url))


def is_archive_direct_file_url(url: str) -> bool:
    parsed = _archive_url(url)
    if not parsed:
        return False
    parts = [part for part in parsed.path.split("/") if part]
    return len(parts) >= 3 and parts[0].lower() == "download"


def archive_direct_file_parts(url: str) -> tuple[str, str] | None:
    parsed = _archive_url(url)
    if not parsed:
        return None
    parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    if len(parts) < 3 or parts[0].lower() != "download":
        return None
    return parts[1], "/".join(parts[2:])


def archive_format_label(value: str) -> str:
    normalized = re.sub(r"\s+", " ", str(value or "").strip())
    if not normalized:
        return "OTHER"
    return _FORMAT_LABELS.get(normalized.lower(), normalized.upper())


def group_archive_files(files: list[dict]) -> list[tuple[str, list[dict]]]:
    groups: OrderedDict[str, list[dict]] = OrderedDict()
    for file_info in files:
        label = archive_format_label(file_info.get("format", ""))
        groups.setdefault(label, []).append(file_info)
    return sorted(
        groups.items(),
        key=lambda pair: (_FORMAT_PRIORITY.get(pair[0], 100), pair[0].casefold()),
    )


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event and cancel_event.is_set():
        raise ArchiveCatalogCancelled()


def _fetch_json(url: str, cancel_event: threading.Event | None = None) -> dict:
    _check_cancelled(cancel_event)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": ARCHIVE_USER_AGENT,
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()
    _check_cancelled(cancel_event)
    value = json.loads(payload.decode("utf-8", errors="replace"))
    if not isinstance(value, dict):
        raise ValueError("Archive.org returned an invalid JSON response.")
    return value


def _first_text(value, fallback: str = "") -> str:
    if isinstance(value, list):
        value = value[0] if value else fallback
    return str(value or fallback).strip()


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _file_size(value) -> int | None:
    try:
        size = int(value)
    except (TypeError, ValueError):
        return None
    return max(0, size)


def _download_url(identifier: str, name: str) -> str:
    return (
        "https://archive.org/download/"
        f"{urllib.parse.quote(identifier, safe='')}/"
        f"{urllib.parse.quote(name, safe='/')}"
    )


def _storage_urls(payload: dict, name: str) -> list[str]:
    directory = _first_text(payload.get("dir"))
    if not directory:
        return []
    encoded_path = "/".join(
        urllib.parse.quote(part, safe="")
        for part in f"{directory.rstrip('/')}/{name.lstrip('/')}".split("/")
        if part
    )
    hosts = []
    for host in [
        *(payload.get("workable_servers") or []),
        payload.get("d1"),
        payload.get("d2"),
        payload.get("server"),
    ]:
        host = _first_text(host)
        if host and host not in hosts:
            hosts.append(host)
    return [f"https://{host}/{encoded_path}" for host in hosts]


def _catalog_file(identifier: str, item_title: str, raw: dict, payload: dict) -> dict | None:
    name = _first_text(raw.get("name"))
    if not name or name.endswith("/"):
        return None
    if _truthy(raw.get("private")) or _truthy(raw.get("hidden")):
        return None
    primary_url = _download_url(identifier, name)
    return {
        "identifier": identifier,
        "item_title": item_title,
        "name": name,
        "title": _first_text(raw.get("title"), name),
        "format": _first_text(raw.get("format"), "Other"),
        "source": _first_text(raw.get("source")),
        "size": _file_size(raw.get("size")),
        "url": primary_url,
        "urls": [*_storage_urls(payload, name), primary_url],
    }


def load_archive_item(
    identifier: str,
    cancel_event: threading.Event | None = None,
) -> dict:
    identifier = str(identifier or "").strip()
    if not identifier:
        raise ValueError("Archive.org item identifier is missing.")
    metadata_url = f"https://archive.org/metadata/{urllib.parse.quote(identifier, safe='')}"
    payload = _fetch_json(metadata_url, cancel_event)
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    title = _first_text(metadata.get("title"), identifier)
    files = []
    for raw in payload.get("files") or []:
        if not isinstance(raw, dict):
            continue
        if file_info := _catalog_file(identifier, title, raw, payload):
            files.append(file_info)
    return {
        "identifier": identifier,
        "title": title,
        "creator": _first_text(metadata.get("creator")),
        "files": files,
    }


def archive_direct_file_urls(url: str) -> list[str]:
    parts = archive_direct_file_parts(url)
    if not parts:
        return [url]
    identifier, name = parts
    metadata_url = f"https://archive.org/metadata/{urllib.parse.quote(identifier, safe='')}"
    try:
        payload = _fetch_json(metadata_url)
    except Exception:
        return [url]
    candidates = [*_storage_urls(payload, name), url]
    return list(dict.fromkeys(candidate for candidate in candidates if candidate))


def _advanced_search_url(query: str, page: int) -> str:
    parameters = [
        ("q", query),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "mediatype"),
        ("rows", str(SEARCH_PAGE_SIZE)),
        ("page", str(page)),
        ("output", "json"),
    ]
    return "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(parameters)


def _search_identifiers(
    query: str,
    cancel_event: threading.Event | None,
    progress: Callable[[int, int, str], None] | None,
) -> list[dict]:
    page = 1
    documents: list[dict] = []
    total = 0
    while page == 1 or len(documents) < total:
        payload = _fetch_json(_advanced_search_url(query, page), cancel_event)
        response = payload.get("response") if isinstance(payload.get("response"), dict) else {}
        if page == 1:
            try:
                total = max(0, int(response.get("numFound", 0)))
            except (TypeError, ValueError):
                total = 0
        batch = [doc for doc in response.get("docs") or [] if isinstance(doc, dict)]
        documents.extend(batch)
        if progress:
            progress(min(len(documents), total or len(documents)), total, "Finding creator items")
        if not batch or len(documents) >= total:
            break
        page += 1
        _check_cancelled(cancel_event)

    seen = set()
    unique = []
    for document in documents:
        identifier = _first_text(document.get("identifier"))
        if not identifier or identifier in seen:
            continue
        seen.add(identifier)
        unique.append(document)
    return unique


def load_archive_catalog(
    url: str,
    cancel_event: threading.Event | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    item_callback: Callable[[dict], None] | None = None,
) -> dict:
    if identifier := archive_item_identifier(url):
        if progress:
            progress(0, 1, "Loading item metadata")
        item = load_archive_item(identifier, cancel_event)
        if item_callback:
            item_callback(item)
        if progress:
            progress(1, 1, "Item metadata loaded")
        return {"mode": "item", "source_url": url, "items": [item]}

    query = archive_creator_query(url)
    if not query:
        raise ValueError("This is not an Archive.org item or creator query URL.")

    documents = _search_identifiers(query, cancel_event, progress)
    total = len(documents)
    if not documents:
        return {
            "mode": "creator",
            "source_url": url,
            "query": query,
            "items": [],
            "search_identifiers": [],
            "loaded_identifiers": [],
            "live_files_by_identifier": {},
        }

    results: dict[str, dict] = {}
    loaded_identifiers: set[str] = set()
    live_files_by_identifier: dict[str, list[str]] = {}
    completed = 0
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=METADATA_WORKERS)
    futures = {
        executor.submit(load_archive_item, _first_text(document.get("identifier")), cancel_event): _first_text(
            document.get("identifier")
        )
        for document in documents
    }
    try:
        for future in concurrent.futures.as_completed(futures):
            _check_cancelled(cancel_event)
            identifier = futures[future]
            completed += 1
            try:
                item = future.result()
            except ArchiveCatalogCancelled:
                raise
            except Exception:
                item = None
            if item:
                loaded_identifiers.add(identifier)
                live_files_by_identifier[identifier] = [
                    _first_text(file_info.get("name"))
                    for file_info in item.get("files") or []
                    if isinstance(file_info, dict) and _first_text(file_info.get("name"))
                ]
                if item.get("files"):
                    results[identifier] = item
                    if item_callback:
                        item_callback(item)
            if progress:
                progress(completed, total, "Loading downloadable files")
    finally:
        cancelled = bool(cancel_event and cancel_event.is_set())
        executor.shutdown(wait=not cancelled, cancel_futures=cancelled)

    ordered_items = []
    for document in documents:
        identifier = _first_text(document.get("identifier"))
        if identifier in results:
            ordered_items.append(results[identifier])
    return {
        "mode": "creator",
        "source_url": url,
        "query": query,
        "items": ordered_items,
        "search_identifiers": [
            _first_text(document.get("identifier"))
            for document in documents
            if _first_text(document.get("identifier"))
        ],
        "loaded_identifiers": sorted(loaded_identifiers),
        "live_files_by_identifier": live_files_by_identifier,
    }
