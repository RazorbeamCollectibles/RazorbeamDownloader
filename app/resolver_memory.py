from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse

from utils import LOCAL_DATA_DIR, MEMORY_DIR, migrate_local_data_file


_CACHE_PATH = migrate_local_data_file(
    LOCAL_DATA_DIR / "resolver_memory.json",
    MEMORY_DIR / "resolver_memory.json",
)
_LOCK = threading.Lock()
_TTL_SECONDS = 90 * 24 * 60 * 60


def _normalized_host(url: str) -> str:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower().strip(".")
    except Exception:
        return ""
    if not host:
        return ""
    parts = host.split(".")
    if len(parts) > 2 and re.fullmatch(r"(?:www|ww|www?\d+|web|player|watch)", parts[0]):
        host = ".".join(parts[1:])
    return host


def _load() -> dict:
    try:
        data = json.loads(_CACHE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict) -> None:
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        temp = _CACHE_PATH.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        temp.replace(_CACHE_PATH)
    except Exception:
        pass


def record_browser_hls_success(url: str) -> None:
    host = _normalized_host(url)
    if not host:
        return
    with _LOCK:
        data = _load()
        browser_hls = data.setdefault("browser_hls", {})
        current = browser_hls.get(host) if isinstance(browser_hls.get(host), dict) else {}
        browser_hls[host] = {
            "successes": int(current.get("successes") or 0) + 1,
            "last_success": int(time.time()),
        }
        _save(data)


def browser_hls_host_is_remembered(url: str) -> bool:
    host = _normalized_host(url)
    if not host:
        return False
    with _LOCK:
        entry = (_load().get("browser_hls") or {}).get(host)
    if not isinstance(entry, dict):
        return False
    last_success = int(entry.get("last_success") or 0)
    return last_success > 0 and (time.time() - last_success) <= _TTL_SECONDS


def looks_like_streaming_player_url(url: str) -> bool:
    """Narrow post-extractor heuristic. Never used as an initial URL dispatcher."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception:
        return False
    path = urllib.parse.unquote(parsed.path or "").lower()
    fragment = urllib.parse.unquote(parsed.fragment or "")
    query = urllib.parse.unquote(parsed.query or "")
    combined = f"{path}#{fragment}?{query}"

    episode_marker = bool(
        re.search(r"(?i)(?:^|[^a-z0-9])s\d{1,3}[-_. ]*e\d{1,4}(?:[^a-z0-9]|$)", combined)
    )
    strong_player_path = any(
        token in path
        for token in (
            "/shows/play/",
            "/show/play/",
            "/movies/play/",
            "/movie/play/",
            "/watch/",
            "/stream/",
            "/player/",
        )
    )
    return strong_player_path and (
        episode_marker or "/movie" in path or "/movies" in path or "/show" in path
    )


def should_try_browser_hls_early(url: str) -> bool:
    return browser_hls_host_is_remembered(url) or looks_like_streaming_player_url(url)
