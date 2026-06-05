from __future__ import annotations

from dataclasses import dataclass, field
import threading
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


def catbox_url_key(url: str | None) -> str | None:
    """Return a stable identity for Catbox media reached through any wrapper."""
    try:
        parsed = urlparse(str(url or ""))
        hostname = (parsed.hostname or "").lower()
        if not hostname.endswith("catbox.moe") or not parsed.path:
            return None
        return f"https://{hostname}{parsed.path}"
    except Exception:
        return None


def catbox_url_from_info(info_dict: dict | None) -> str | None:
    """Find a Catbox media URL inside yt-dlp metadata without scanning arbitrary text."""
    if not isinstance(info_dict, dict):
        return None
    for key in ("url", "webpage_url", "original_url", "media_url"):
        value = info_dict.get(key)
        if isinstance(value, str) and catbox_url_key(value):
            return value
    for key in ("requested_downloads", "entries", "formats"):
        values = info_dict.get(key)
        if not isinstance(values, (list, tuple)):
            continue
        for value in values:
            found = catbox_url_from_info(value)
            if found:
                return found
    return None


def catbox_display_name(url: str | None) -> str:
    key = catbox_url_key(url)
    return Path(urlparse(key or str(url or "")).path).name or "Catbox file"


def resolve_tco_catbox_url(url: str | None) -> str | None:
    """Resolve a t.co redirect without downloading the target media body."""
    try:
        parsed = urlparse(str(url or ""))
        if (parsed.hostname or "").lower() != "t.co":
            return None

        class _NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        request = Request(
            str(url),
            headers={"User-Agent": "Mozilla/5.0"},
            method="HEAD",
        )
        try:
            with build_opener(_NoRedirect()).open(request, timeout=5) as response:
                location = response.headers.get("Location") or response.geturl()
        except HTTPError as error:
            location = error.headers.get("Location")
        target = urljoin(str(url), location or "")
        return catbox_url_key(target)
    except (OSError, URLError, ValueError):
        return None


@dataclass
class _LeaseEntry:
    transfer_lock: threading.Lock = field(default_factory=threading.Lock)
    owner: object | None = None
    completed_path: Path | None = None
    completed_worker_id: int | None = None


class CatboxTransferLease:
    def __init__(
        self,
        registry,
        entry: _LeaseEntry,
        key: str,
        worker,
        *,
        acquired: bool = False,
        skip: bool = False,
        inherited_path: Path | None = None,
    ):
        self.registry = registry
        self.entry = entry
        self.key = key
        self.worker = worker
        self.acquired = acquired
        self.skip = skip
        self.inherited_path = inherited_path
        self._released = False

    def release(self, completed_path: Path | None = None) -> None:
        if self._released:
            return
        self._released = True
        self.registry.release(self, completed_path)


class CatboxTransferRegistry:
    """Serializes Catbox transfers after wrappers resolve to the same media URL."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: dict[str, _LeaseEntry] = {}

    def claim(self, worker, url: str) -> CatboxTransferLease | None:
        key = catbox_url_key(url)
        if not key:
            return None

        with self._lock:
            entry = self._entries.setdefault(key, _LeaseEntry())
            completed_path = self._existing_completed_path(entry)
            if completed_path:
                worker._mark_catbox_duplicate(key, completed_path, entry.completed_worker_id)
                return CatboxTransferLease(self, entry, key, worker, skip=True)

            active_owner = entry.owner
            if active_owner is worker:
                return None

        if active_owner is not None:
            worker._mark_catbox_waiting(active_owner.id, key)

        while not entry.transfer_lock.acquire(timeout=0.1):
            if getattr(worker, "_stop", False):
                return CatboxTransferLease(self, entry, key, worker, skip=True)

        with self._lock:
            completed_path = self._existing_completed_path(entry)
            if completed_path:
                entry.transfer_lock.release()
                worker._mark_catbox_duplicate(key, completed_path, entry.completed_worker_id)
                return CatboxTransferLease(
                    self,
                    entry,
                    key,
                    worker,
                    skip=True,
                )
            entry.owner = worker

        return CatboxTransferLease(self, entry, key, worker, acquired=True)

    def release(self, lease: CatboxTransferLease, completed_path: Path | None = None) -> None:
        if not lease.acquired:
            return
        path = Path(completed_path) if completed_path else None
        with self._lock:
            if path and path.is_file() and not path.name.endswith(".part"):
                lease.entry.completed_path = path
                lease.entry.completed_worker_id = lease.worker.id
            if lease.entry.owner is lease.worker:
                lease.entry.owner = None
        lease.entry.transfer_lock.release()

    @staticmethod
    def _existing_completed_path(entry: _LeaseEntry) -> Path | None:
        path = entry.completed_path
        if path and path.is_file():
            return path
        entry.completed_path = None
        entry.completed_worker_id = None
        return None


CATBOX_TRANSFERS = CatboxTransferRegistry()
