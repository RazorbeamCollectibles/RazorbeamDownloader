import logging
import re
import sys
import time
import threading
import html
import json
import subprocess
import urllib.parse
from pathlib import Path

from PySide6 import QtCore, QtWidgets
from cancellation_runtime import sleep_interruptibly
from direct_media import direct_4chan_title
from downloaders.archive_org import download_archive_selection
from downloaders.direct import direct_download
from downloaders.fourchan_archive import download_archive_thread
from downloaders.gelbooru import download_gelbooru_list, download_gelbooru_post
from downloaders.gallery_dl_runner import fallback_gallery_dl
from downloaders.segmented import download_segmented_site
from downloaders.segmented_proxy import download_segmented_proxy
from downloaders.twitter_mirror import fetch_twitter_mirror_media
from downloaders.video_preview import attach_twitter_preview_cover
from downloaders.youtube_thumbnail import apply_youtube_generated_thumbnail, final_video_candidate, is_playable_video_file, probe_video_duration
from gallery_runtime import GALLERY_OPERATION_LOCK
from http_client import add_browser_cookie_header, chrome_html_headers, curl_requests
from output_leases import catbox_display_name, catbox_url_key
from process_tracker import ProcessTracker
from runtime_support import looks_like_certificate_failure, looks_like_http_403
from tool_paths import tool_or_name
from url_rules import is_reddit_media_wrapper_url, is_twitter_url, normalize_mirror_url, terminal_source_failure, unwrap_reddit_media_url
from utils import ItemRoles, TreeColumn, ensure_python_deps_path
from youtube_pipeline import is_youtube_url, maybe_log_sponsorblock_processing, resolve_batch_display_title
from worker_run import run_worker_impl

logger = logging.getLogger(__name__)

ANSI_ESCAPE = re.compile(r'\x1b\[[0-9;]*m')


def _yt_dlp():
    import yt_dlp

    return yt_dlp

_FOURCHAN_DIRECT_LOCK = threading.Lock()
_PRIORITY_HLS_LOCK = threading.Lock()
_PRIORITY_HLS_LAST_REQUEST_AT = 0.0

IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "avif"}
VIDEO_EXTENSIONS = {"mp4", "webm", "m4v", "mov", "avi", "mkv"}

from downloaders.filename import format_file_size, get_unique_path


class WorkerSignals(QtCore.QObject):
    progress = QtCore.Signal(object, list)
    finished = QtCore.Signal(int)
    cookies_required = QtCore.Signal(object, str, str)
    article_media_requested = QtCore.Signal(object, str, int)
    article_media_started = QtCore.Signal(object)
    article_media_progress = QtCore.Signal(object)
    article_media_saved = QtCore.Signal(object)
    article_oversize = QtCore.Signal(str, object)
    catalog_updated = QtCore.Signal()


class MyLogger:
    def __init__(self, worker_signals, item, worker_id, worker_ref):
        self.signals = worker_signals
        self.item = item
        self.id = worker_id
        self.worker = worker_ref

    def debug(self, msg):
        pass

    def info(self, msg):
        clean = ANSI_ESCAPE.sub('', msg)
        if "already been downloaded" in clean.lower():
            self.worker._native_existing_output_seen = True

    def warning(self, msg):
        clean = ANSI_ESCAPE.sub('', msg)
        lower = clean.lower()
        if (
            getattr(self.worker, "_browser_hls_handoff_expected", False)
            and "falling back on generic information extractor" in lower
        ):
            return
        terminal_reason = terminal_source_failure(clean)
        if terminal_reason:
            self.worker._record_terminal_source_failure(terminal_reason, clean)
            return
        if looks_like_certificate_failure(clean):
            self.worker._certificate_failure_seen = True
        if (
            ("youtube.com" in self.worker.link.lower() or "youtu.be" in self.worker.link.lower())
            and any(marker in lower for marker in (
                "unable to extract yt initial data",
                "incomplete data received in embedded initial data",
                "failed to parse json",
                "unable to extract web_safari client initial player response",
                "unable to extract player version",
            ))
        ):
            self.worker._cookie_auth_required = True
        if "unable to extract upload date" in lower and "youtube" not in self.worker.link.lower() and "youtu.be" not in self.worker.link.lower():
            return
        logger.warning(f"Download ({self.id}) {clean}")

    def error(self, msg):
        clean = ANSI_ESCAPE.sub('', msg)
        lower = clean.lower()
        if (
            getattr(self.worker, "_browser_hls_handoff_expected", False)
            and "unsupported url" in lower
        ):
            self.worker._had_error = True
            return
        terminal_reason = terminal_source_failure(clean)
        if terminal_reason:
            self.worker._record_terminal_source_failure(terminal_reason, clean)
            return
        if is_twitter_url(self.worker.link) and ("too many requests" in lower or "http error 429" in lower):
            self.worker._twitter_rate_limited = True
        if "winerror 32" in lower and ".part" in lower and is_twitter_url(self.worker.link):
            paths = []
            for path_text in re.findall(r"'([^']+)'", clean):
                if path_text.startswith("\\\\?\\"):
                    path_text = path_text[4:]
                paths.append(Path(path_text))
            self.worker._gallery_finalize_part_path = next((path for path in paths if path.name.endswith(".part")), None)
            self.worker._gallery_finalize_final_path = next((path for path in paths if not path.name.endswith(".part")), None)
            self.worker._gallery_finalize_blocked = True
            logger.warning(f"Download ({self.id}) Twitter gallery finalize locked; attempting recovery.")
            return
        if looks_like_certificate_failure(clean):
            self.worker._certificate_failure_seen = True
        if any(marker in lower for marker in (
            "authentication",
            "cookies-from-browser",
            "cookies for the authentication",
            "login required",
            "log in",
            "sign in",
            "private video",
            "age-restricted",
        )):
            self.worker._cookie_auth_required = True
        if (
            "instagram" in lower
            and "instagram sent an empty media response" in lower
            and not self.worker._cookie_retry_allowed
        ):
            self.worker._had_error = True
            return
        if "winerror 32" in lower and "being used by another process" in lower:
            path_match = re.search(r"'([^']+)'", clean)
            locked_path = path_match.group(1) if path_match else "unknown location"
            if not locked_path.startswith("\\\\"):
                locked_path = locked_path.replace("\\\\", "\\")
            self.worker._file_exists_path = locked_path
            if not self.worker._file_exists_logged:
                logger.info(f"Download ({self.id}) File already exists @ {locked_path}")
                self.worker._file_exists_logged = True
            self.worker._had_error = True
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u26a0\ufe0f"),
                (ItemRoles.HaltedProgressRole, True),
            ])
            return
        # Detect the "no video" case so we can attempt a gallery-dl fallback
        # without marking the overall task as a hard error yet
        if "[piracy]" in lower and "no longer supported" in lower:
            self.worker._had_error = True
            return
        if "unable to extract flashvars" in lower:
            logger.info(f"Download ({self.id}) Native extractor could not read player data. Trying fallback methods.")
            self.worker._had_error = True
        elif "No video could be found" in clean or "no video" in lower or "not a video" in lower:
            logger.info(f"Download ({self.id}) No video found — will attempt image fallback")
            self.worker._no_video_found = True
        elif self.worker._native_playlist_seen:
            self.worker._had_error = True
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])
        else:
            logger.error(f"Download ({self.id}) {clean}")
            self.worker._had_error = True
            # A native extractor error is often only the first failed route.  Keep
            # the row visibly active while the worker moves into its fallbacks.
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])


class DownloadWorker(QtCore.QRunnable):
    def __init__(self, item, config, link, path, preset):
        super().__init__()
        self.item: QtWidgets.QTreeWidgetItem = item
        self.source_link = link
        self.link = normalize_mirror_url(link)
        self.path = path
        self.preset = preset
        self.id = self.item.data(0, ItemRoles.IdRole)
        self.config = config
        self._stop = False
        self._had_error = False
        self._no_video_found = False
        self._cookie_auth_required = False
        self._last_saved_path: Path | None = None
        self._created_files: list[Path] = []
        self._display_title_override: str | None = None
        self._prefetched_title: str | None = None
        self._source_metadata: dict | None = None
        self._catalog_info: dict = {}
        self._catalog_items: dict[str, dict] = {}
        self._catalog_update_started = False
        self._youtube_batch_title: str | None = None
        self._site_403_seen = False
        self._certificate_failure_seen = False
        self._terminal_source_failure: str | None = None
        self._terminal_source_detail_logged = False
        self._process_tracker = ProcessTracker()
        self._response_lock = threading.Lock()
        self._active_response = None
        self._last_progress_log_key = None
        self._last_progress_log_bucket = 0
        self._overall_progress_percent = 0
        self._long_video_notice_logged = False
        self._logged_batch_component_paths = set()
        self._logged_postprocessor_starts = set()
        self._logged_sponsorblock_ids = set()
        self._native_playlist_seen = False
        self._native_existing_output_seen = False
        self._native_playlist_recovery_logged = False
        self._native_collection_total = 0
        self._native_collection_completed = 0
        self._native_collection_finalized_paths: set[str] = set()
        self._native_collection_urls: list[str] = []
        self._native_collection_path_urls: dict[str, str] = {}
        self._twitter_rate_limited = False
        self._gelbooru_batch_component_mode = False
        self._completion_logged = False
        self._partial_files: set[Path] = set()
        self._gallery_finalize_blocked = False
        self._gallery_finalize_part_path: Path | None = None
        self._gallery_finalize_final_path: Path | None = None
        self._skip_next_gallery_sleep = False
        self._native_playlist_sleep_seconds: float | None = None
        self._catbox_duplicate = False
        self._file_exists_path: str | None = None
        self._file_exists_logged = False
        self._cookie_retry_allowed = bool(self.item.data(0, ItemRoles.CookieRetryAllowedRole))
        self._cookie_prompted = bool(self.item.data(0, ItemRoles.CookiePromptedRole))
        self._webpage_retry = bool(self.item.data(0, ItemRoles.WebpageRetryRole))
        self.sleep_seconds = float(self.item.data(0, ItemRoles.SleepSecondsRole) or self._default_sleep_seconds())
        self.signals = WorkerSignals()
        self.setAutoDelete(True)

    def _default_sleep_seconds(self) -> float:
        return float(self.config["general"].get("default_sleep_seconds", 1.25) or 0.0)

    def _record_terminal_source_failure(self, reason: str, detail: str) -> None:
        self._terminal_source_failure = self._terminal_source_failure or reason
        self._had_error = True
        if self._terminal_source_detail_logged:
            return
        self._terminal_source_detail_logged = True
        logger.debug(f"RBD_VERBOSE_DETAIL Download ({self.id}) terminal source failure: {detail}")
        logger.error(f"Download ({self.id}) {self._terminal_source_failure}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])

    def _filesize_format(self) -> str:
        return self.config.get("general", {}).get("filesize_format", "binary")

    def _format_file_size(self, size_bytes) -> str:
        return format_file_size(size_bytes, self._filesize_format())

    def _sleep_between_downloads(self) -> None:
        sleep_interruptibly(self, self.sleep_seconds)

    def _request_cookie_import(self, site_name: str) -> bool:
        if self._cookie_prompted:
            return False
        self._cookie_prompted = True
        logger.info(f"Download ({self.id}) {site_name} requires browser cookies. Requesting cookie import.")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u26a0\ufe0f"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        self.signals.cookies_required.emit(self.item, self.link, site_name)
        return True

    def stop(self):
        self._stop = True
        self._terminate_active_process()
        self._close_active_response()
        self._cleanup_partial_files()

    def _set_catbox_display_title(self, url: str) -> None:
        title = catbox_display_name(url)
        self._display_title_override = title
        self.signals.progress.emit(self.item, [(TreeColumn.TITLE, title)])

    def _mark_catbox_waiting(self, active_worker_id: int, url: str) -> None:
        self._set_catbox_display_title(url)
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u23f3"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        logger.info(
            f"Download ({self.id}) Catbox transfer already active in Download ({active_worker_id}). "
            f"Waiting for completed output: {catbox_display_name(url)}"
        )

    def _mark_catbox_duplicate(self, url: str, path: Path, retained_worker_id: int | None = None) -> None:
        path = Path(path)
        self._catbox_duplicate = True
        self._set_catbox_display_title(url)
        self._last_saved_path = path
        updates = [
            (TreeColumn.STATUS, "\u2b07\ufe0f"),
            (ItemRoles.HaltedProgressRole, True),
            (ItemRoles.SavedFilesRole, [str(path)]),
        ]
        if retained_worker_id is not None and retained_worker_id != self.id:
            updates.append((ItemRoles.HandoffTargetRole, retained_worker_id))
        self.signals.progress.emit(self.item, updates)
        logger.info(
            f"Download ({self.id}) Catbox duplicate output detected; existing file retained: "
            f"{path.name}"
        )

    def _track_partial_file(self, path: Path) -> None:
        self._partial_files.add(Path(path))

    def _untrack_partial_file(self, path: Path) -> None:
        self._partial_files.discard(Path(path))

    def _cleanup_partial_files(self) -> None:
        for path in list(self._partial_files):
            try:
                path = Path(path)
                path.unlink(missing_ok=True)
            except Exception:
                continue
            self._partial_files.discard(path)

    def _track_ytdlp_partial_files(self, progress: dict) -> None:
        info_dict = progress.get("info_dict") or {}
        for candidate in (
            progress.get("tmpfilename"),
            progress.get("filename"),
            info_dict.get("tmpfilename"),
        ):
            if not candidate:
                continue
            path = Path(candidate)
            if path.name.lower().endswith((".part", ".ytdl")):
                self._track_partial_file(path)

    def set_sleep_seconds(self, seconds: float):
        self.sleep_seconds = max(0.0, float(seconds))

    def _set_active_process(self, process) -> None:
        self._process_tracker.set(process)

    def _clear_active_process(self, process) -> None:
        self._process_tracker.clear(process)

    def _terminate_active_process(self) -> None:
        self._process_tracker.terminate()

    def _set_active_response(self, response) -> None:
        with self._response_lock:
            self._active_response = response

    def _clear_active_response(self) -> None:
        with self._response_lock:
            self._active_response = None

    def _close_active_response(self) -> None:
        with self._response_lock:
            response = self._active_response
            self._active_response = None
        if response is None:
            return
        try:
            response.close()
        except Exception:
            pass

    def _emit_gallery_download_progress(self, downloaded: int, total: int | None) -> None:
        if not catbox_url_key(self.link):
            return
        if not total:
            return
        try:
            percent = max(0, min(100, int(downloaded * 100 / total)))
        except (TypeError, ValueError, ZeroDivisionError):
            return
        self.signals.progress.emit(self.item, [(TreeColumn.PROGRESS, f"{percent}%")])
        bucket = min(100, percent - (percent % 5))
        key = ("gallery", bucket)
        if bucket >= 5 and key != self._last_progress_log_key:
            self._last_progress_log_key = key
            logger.info(f"Download ({self.id}) Gallery transfer {bucket}% downloaded.")

    def _run_tracked_process(self, args, **kwargs):
        return self._process_tracker.run(
            args,
            should_cancel=lambda: self._stop,
            cancellation_exception_factory=lambda: _yt_dlp().utils.DownloadCancelled("User cancelled download."),
            **kwargs,
        )

    def _note_403(self, exc: Exception) -> None:
        if looks_like_http_403(exc):
            self._site_403_seen = True
        if looks_like_certificate_failure(exc):
            self._certificate_failure_seen = True

    def _wait_for_priority_hls_slot(self) -> None:
        global _PRIORITY_HLS_LAST_REQUEST_AT
        gap_seconds = max(0.0, float(self.sleep_seconds))
        with _PRIORITY_HLS_LOCK:
            elapsed = time.time() - _PRIORITY_HLS_LAST_REQUEST_AT
            if elapsed < gap_seconds:
                delay = gap_seconds - elapsed
                plural = "s" if gap_seconds != 1 else ""
                logger.info(f"Download ({self.id}) Priority host throttle: Sleeping {gap_seconds:g} second{plural} between each download.")
                sleep_interruptibly(self, delay)
            _PRIORITY_HLS_LAST_REQUEST_AT = time.time()

    def _try_prefetch_page_title(self) -> None:
        """Best-effort UI title fetch, independent of extractor/download success."""
        try:
            requests = curl_requests()
            headers = chrome_html_headers(self.link)
            response = requests.get(self.link, headers=headers, impersonate="chrome", timeout=15)
            page = response.text or ""
            if not page:
                return

            title = ""
            og_match = re.search(
                r"<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']+)",
                page,
                re.I | re.S,
            )
            if not og_match:
                og_match = re.search(
                    r"<meta[^>]+content=[\"']([^\"']+)[\"'][^>]+property=[\"']og:title[\"']",
                    page,
                    re.I | re.S,
                )
            if og_match:
                title = og_match.group(1)
            else:
                title_match = re.search(r"<title[^>]*>\s*(.*?)\s*</title>", page, re.I | re.S)
                if title_match:
                    title = title_match.group(1)

            title = html.unescape(title)
            title = re.sub(r"\s+", " ", title).strip()
            title = re.sub(r"\s*[-|]\s*PriorityHost(?:\.com)?\s*$", "", title, flags=re.I).strip()
            if not title:
                return
            blocked_titles = (
                "access denied",
                "attention required",
                "just a moment",
                "403 forbidden",
                "404 not found",
            )
            if any(marker in title.lower() for marker in blocked_titles):
                return

            self._prefetched_title = title
            self._display_title_override = title
            self.signals.progress.emit(self.item, [(TreeColumn.TITLE, title)])
        except Exception:
            return

    def _try_prefetch_reddit_media_metadata(self) -> dict | None:
        if self._source_metadata:
            return self._source_metadata
        if not is_reddit_media_wrapper_url(self.source_link):
            return None

        media_url = unwrap_reddit_media_url(self.source_link) or self.link
        parsed_media = urllib.parse.urlparse(media_url)
        media_id = next(
            (
                part
                for part in parsed_media.path.split("/")
                if part and not part.lower().endswith(".m3u8")
            ),
            "",
        )
        if not media_id:
            return None

        probes = [
            f"https://www.reddit.com/api/info.json?url={urllib.parse.quote(media_url, safe='')}",
            f"https://www.reddit.com/api/info.json?url={urllib.parse.quote(f'https://v.redd.it/{media_id}', safe='')}",
            f"https://www.reddit.com/search.json?q={urllib.parse.quote(media_id)}&restrict_sr=off&type=link&limit=5",
        ]
        requests = curl_requests()
        session = requests.Session(impersonate="chrome")

        def accept_metadata(data: dict) -> dict | None:
            title = str(data.get("title") or "").strip()
            if not title:
                return None
            permalink = str(data.get("permalink") or "")
            metadata = {
                "title": html.unescape(title),
                "id": media_id,
                "webpage_url": f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink,
            }
            self._source_metadata = metadata
            self._display_title_override = metadata["title"]
            logger.info(f"Download ({self.id}) Reddit media metadata found: {metadata['title']}")
            return metadata

        for probe in probes:
            try:
                headers = chrome_html_headers("https://www.reddit.com/")
                headers["Accept"] = "application/json,text/plain,*/*"
                add_browser_cookie_header(headers, self.config, probe, worker_id=self.id, purpose="Reddit metadata lookup")
                response = session.get(probe, headers=headers, timeout=8)
                if response.status_code >= 400:
                    raise RuntimeError(f"HTTP {response.status_code}")
                payload = response.json() if hasattr(response, "json") else json.loads(response.text or "{}")
                children = (((payload or {}).get("data") or {}).get("children") or [])
                for child in children:
                    data = (child or {}).get("data") or {}
                    if metadata := accept_metadata(data):
                        return metadata
            except Exception as exc:
                logger.debug(f"Download ({self.id}) Reddit media metadata probe failed: {exc!r}")

        search_url = f"https://old.reddit.com/search?q={urllib.parse.quote(media_id)}&restrict_sr=&sort=relevance&t=all"
        try:
            headers = chrome_html_headers("https://old.reddit.com/")
            add_browser_cookie_header(headers, self.config, search_url, worker_id=self.id, purpose="Reddit metadata lookup")
            response = session.get(search_url, headers=headers, timeout=8)
            if response.status_code < 400:
                page = response.text or ""
                title_match = re.search(
                    r'<a[^>]+class="[^"]*\bsearch-title\b[^"]*"[^>]*href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>',
                    page,
                    re.I | re.S,
                )
                if title_match:
                    metadata = {
                        "title": re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", title_match.group("title")))).strip(),
                        "id": media_id,
                        "webpage_url": html.unescape(title_match.group("href")),
                    }
                    if metadata["title"]:
                        self._source_metadata = metadata
                        self._display_title_override = metadata["title"]
                        logger.info(f"Download ({self.id}) Reddit media metadata found: {metadata['title']}")
                        return metadata
        except Exception as exc:
            logger.debug(f"Download ({self.id}) Reddit media metadata HTML probe failed: {exc!r}")

        wrapper_query = urllib.parse.parse_qs(urllib.parse.urlparse(self.source_link).query)
        subreddit = (wrapper_query.get("utm_name") or [""])[0].strip()
        if subreddit:
            metadata = {
                "title": subreddit,
                "id": media_id,
                "webpage_url": self.source_link,
            }
            self._source_metadata = metadata
            logger.info(
                f"Download ({self.id}) Reddit post title not exposed by media wrapper; "
                f"using subreddit metadata: {subreddit}"
            )
            return metadata

        logger.info(f"Download ({self.id}) Reddit post title not exposed by media wrapper; using media identifier.")
        metadata = {
            "title": "Reddit media",
            "id": media_id,
            "webpage_url": self.source_link,
        }
        self._source_metadata = metadata
        return metadata

    def _maybe_log_download_percent(self, d: dict, percent_text: str) -> None:
        key = d.get("filename") or (d.get("info_dict") or {}).get("id") or self.link
        if key != self._last_progress_log_key:
            self._last_progress_log_key = key
            self._last_progress_log_bucket = 0
        percent_value = None
        downloaded = d.get("downloaded_bytes")
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if downloaded and total:
            try:
                percent_value = float(downloaded) / float(total) * 100.0
            except Exception:
                percent_value = None
        if percent_value is None:
            match = re.search(r"(\d+(?:\.\d+)?)%", percent_text or "")
            if match:
                percent_value = float(match.group(1))
        if percent_value is None:
            return
        bucket = int(percent_value // 25) * 25
        if bucket >= 100:
            return
        if bucket > self._last_progress_log_bucket and bucket > 0:
            self._last_progress_log_bucket = bucket
            logger.info(f"Download ({self.id}) {self._progress_phase_label(d)} {min(bucket, 100)}% downloaded.")

    def _log_download_phase_finished(self, d: dict) -> None:
        key = d.get("filename") or (d.get("info_dict") or {}).get("id") or self.link
        if key != self._last_progress_log_key:
            self._last_progress_log_key = key
            self._last_progress_log_bucket = 0
        if self._last_progress_log_bucket >= 100:
            return
        self._last_progress_log_bucket = 100
        logger.info(f"Download ({self.id}) {self._progress_phase_label(d)} 100% downloaded.")

    def _maybe_log_long_video(self, info_dict: dict) -> None:
        if self._long_video_notice_logged:
            return
        try:
            duration = float(info_dict.get("duration") or 0)
        except (TypeError, ValueError):
            return
        if duration <= 3600:
            return
        self._long_video_notice_logged = True
        hours = int(duration // 3600)
        minutes = int(duration % 3600 // 60)
        logger.info(
            f"Download ({self.id}) Long video detected ({hours}h {minutes:02d}m); "
            "this download will take longer than usual."
        )

    def _progress_phase_label(self, d: dict) -> str:
        filename = str(d.get("filename") or "").lower()
        info_dict = d.get("info_dict") or {}
        ext = str(info_dict.get("ext") or Path(filename).suffix.lstrip(".")).lower()
        vcodec = str(info_dict.get("vcodec") or "").lower()
        acodec = str(info_dict.get("acodec") or "").lower()
        if ext in {"m4a", "mp3", "opus", "ogg", "aac", "wav", "flac"} or (acodec and acodec != "none" and vcodec == "none"):
            return "Audio track"
        if ext in {"mp4", "webm", "mkv", "mov", "m4v"} or (vcodec and vcodec != "none"):
            return "Video track"
        return "File"

    def _configure_native_collection_progress(self, total: int) -> None:
        self._native_collection_total = max(0, int(total))
        self._native_collection_completed = 0
        self._native_collection_finalized_paths.clear()
        if self._native_collection_total:
            self.signals.progress.emit(self.item, [
                (TreeColumn.PROGRESS, "0%"),
                (TreeColumn.BATCH, f"0/{self._native_collection_total}"),
            ])

    def _mark_native_collection_component_finalized(self, filepath: str | Path) -> None:
        if self._native_collection_total <= 0:
            return
        resolved = str(Path(filepath).resolve())
        if resolved in self._native_collection_finalized_paths:
            return
        self._native_collection_finalized_paths.add(resolved)
        self._native_collection_completed = min(
            self._native_collection_total,
            self._native_collection_completed + 1,
        )
        percent = round(
            self._native_collection_completed * 100 / self._native_collection_total
        )
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, f"{percent}%"),
            (
                TreeColumn.BATCH,
                f"{self._native_collection_completed}/{self._native_collection_total}",
            ),
        ])

    def _native_collection_url_for_path(self, filepath: str | Path) -> str:
        resolved = str(Path(filepath).resolve())
        mapped = self._native_collection_path_urls.get(resolved)
        if mapped:
            return mapped
        stem = Path(filepath).stem.casefold()
        identifiers = set(re.findall(r"\b(?:xh)?[a-z0-9]{6,}\b", stem))
        for url in self._native_collection_urls:
            lowered = url.casefold()
            if any(identifier in lowered for identifier in identifiers):
                return url
        return ""

    def postprocessor_hook(self, d: dict) -> None:
        from catalog import capture_worker_info

        capture_worker_info(self, d.get("info_dict"))
        status = d.get("status")
        name = str(d.get("postprocessor") or d.get("name") or "")
        lower = name.lower()
        if status == "started":
            if name and name in self._logged_postprocessor_starts:
                return
            if name:
                self._logged_postprocessor_starts.add(name)
            if "merger" in lower or "ffmpeg" in lower:
                logger.info(f"Download ({self.id}) FFmpeg: Merging video and audio.")
                if self._overall_progress_percent >= 80:
                    self._emit_overall_progress(95)
            elif "sponsor" in lower:
                logger.info(f"Download ({self.id}) SponsorBlock: Applying final video changes via ffmpeg.")
        elif status == "finished":
            info_dict = d.get("info_dict") or {}
            for candidate in (info_dict.get("filepath"), d.get("filepath"), d.get("filename")):
                if not candidate:
                    continue
                path = Path(candidate)
                if not path.is_file():
                    continue
                self._last_saved_path = path
                if path not in self._created_files:
                    self._created_files.append(path)
                source_url = str(
                    info_dict.get("webpage_url")
                    or info_dict.get("original_url")
                    or ""
                )
                if self._native_collection_total > 0 and source_url:
                    self._native_collection_path_urls[str(path.resolve())] = source_url
                break

    def progress_hook(self, d):
        from catalog import capture_worker_info

        capture_worker_info(self, d.get("info_dict"))
        self._maybe_log_long_video(d.get("info_dict") or {})
        if self._stop:
            yt_dlp = _yt_dlp()
            raise yt_dlp.utils.DownloadCancelled("User cancelled download.")

        if d['status'] == 'downloading':
            self._track_ytdlp_partial_files(d)
            percent = d.get('_percent_str', 'N/A').strip()
            info_dict = d.get('info_dict') or {}

            speed = d.get('speed')
            f"{speed / 1_000_000:.2f} MB/s" if speed else "N/A"

            downloaded_bytes = d.get("downloaded_bytes")
            total_size_bytes = d.get("total_bytes") or d.get("total_bytes_estimate")
            size_str = self._format_file_size(downloaded_bytes or total_size_bytes)

            maybe_log_sponsorblock_processing(self.link, info_dict, self.config, self._logged_sponsorblock_ids)
            self._maybe_log_download_percent(d, percent)
            overall_percent = self._overall_download_percent(d, percent)

            title = self._display_title_override or direct_4chan_title(self.link) or info_dict.get('title') or self._prefetched_title or 'Unknown'
            batch_updates = []
            playlist_index = info_dict.get("playlist_index")
            playlist_total = (
                info_dict.get("playlist_count")
                or info_dict.get("n_entries")
                or info_dict.get("__last_playlist_index")
            )
            if playlist_index:
                self._native_playlist_seen = True
                batch_title = resolve_batch_display_title(self.link, info_dict, self._youtube_batch_title)
                if batch_title:
                    self._youtube_batch_title = batch_title
                    title = batch_title
                if playlist_total:
                    try:
                        playlist_index_num = int(playlist_index)
                        playlist_total_num = int(playlist_total)
                        overall_percent = max(1, min(100, int(playlist_index_num / playlist_total_num * 100)))
                        batch_updates.append((TreeColumn.BATCH, f"{playlist_index_num}/{playlist_total_num}"))
                        batch_updates.append((TreeColumn.PROGRESS, f"{overall_percent}%"))
                    except Exception:
                        batch_updates.append((TreeColumn.BATCH, f"{playlist_index}/{playlist_total}"))
                else:
                    batch_updates.append((TreeColumn.BATCH, f"{playlist_index}/?"))
                    batch_updates.append((TreeColumn.PROGRESS, "0%"))
            elif playlist_total:
                batch_title = resolve_batch_display_title(self.link, info_dict, self._youtube_batch_title)
                if batch_title:
                    self._youtube_batch_title = batch_title
                    title = batch_title

            if self._native_collection_total > 0 and not playlist_index:
                overall_percent = round(
                    (
                        self._native_collection_completed
                        + max(0, min(100, overall_percent)) / 100.0
                    )
                    * 100
                    / self._native_collection_total
                )
                batch_updates.append((
                    TreeColumn.BATCH,
                    f"{self._native_collection_completed}/{self._native_collection_total}",
                ))

            base_updates = [
                (TreeColumn.TITLE, title),
                (TreeColumn.SIZE, size_str),
                (TreeColumn.PROGRESS, f"{overall_percent}%"),
                (TreeColumn.STATUS, "⏳"),
            ]
            if any(index == TreeColumn.BATCH and str(value).endswith("/?") for index, value in batch_updates):
                base_updates = [update for update in base_updates if update[0] != TreeColumn.SIZE]
            if any(index == TreeColumn.PROGRESS for index, _value in batch_updates):
                base_updates = [update for update in base_updates if update[0] != TreeColumn.PROGRESS]
            self.signals.progress.emit(self.item, base_updates + batch_updates)

        elif d['status'] == 'finished':
            self._log_download_phase_finished(d)
            filename = d.get("filename")
            info_dict = d.get("info_dict") or {}
            if filename:
                path = Path(filename)
                if path.exists():
                    self._last_saved_path = path
                    if path not in self._created_files:
                        self._created_files.append(path)
                    self._log_native_batch_component(path, info_dict)
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⏳"),
            ])
            if self._should_sleep_after_native_component(info_dict):
                plural = "s" if self.sleep_seconds != 1 else ""
                logger.info(f"Download ({self.id}) Sleeping {self.sleep_seconds:g} second{plural} (download).")
                self._sleep_between_downloads()

    def _should_sleep_after_native_component(self, info_dict: dict) -> bool:
        if self._stop:
            return False
        link_lower = (self.link or "").lower()
        if "youtu" in link_lower:
            return False
        playlist_index = info_dict.get("playlist_index")
        if not playlist_index:
            return False
        playlist_total = (
            info_dict.get("playlist_count")
            or info_dict.get("n_entries")
            or info_dict.get("__last_playlist_index")
        )
        if not playlist_total:
            return True
        try:
            return int(playlist_index) < int(playlist_total)
        except Exception:
            return True

    def _log_native_batch_component(self, path: Path, info_dict: dict) -> None:
        playlist_index = info_dict.get("playlist_index")
        playlist_total = (
            info_dict.get("playlist_count")
            or info_dict.get("n_entries")
            or info_dict.get("__last_playlist_index")
        )
        if not (playlist_index or playlist_total):
            return
        resolved = str(Path(path).resolve())
        if resolved in self._logged_batch_component_paths:
            return
        self._logged_batch_component_paths.add(resolved)
        if playlist_index and playlist_total:
            logger.info(f"Download ({self.id}) Saved batch component {playlist_index}/{playlist_total}: {Path(path).name}")
        else:
            logger.info(f"Download ({self.id}) Saved batch component: {Path(path).name}")

    def _overall_download_percent(self, d: dict, percent_text: str) -> int:
        match = re.search(r"(\d+(?:\.\d+)?)%", percent_text or "")
        raw_percent = float(match.group(1)) if match else 0.0
        if "youtu" not in (self.link or "").lower():
            return round(raw_percent)
        phase = self._progress_phase_label(d)
        if phase == "Video track":
            weighted = raw_percent * 0.80
        elif phase == "Audio track":
            weighted = 80.0 + raw_percent * 0.15
        else:
            weighted = raw_percent * 0.95
        self._overall_progress_percent = max(self._overall_progress_percent, round(weighted))
        return self._overall_progress_percent

    def _emit_overall_progress(self, value: int) -> None:
        if "youtu" not in (self.link or "").lower():
            return
        self._overall_progress_percent = max(self._overall_progress_percent, int(value))
        self.signals.progress.emit(
            self.item,
            [(TreeColumn.PROGRESS, f"{self._overall_progress_percent}%")],
        )

    def _is_playable_video_file(self, path: Path) -> bool:
        return is_playable_video_file(self, path)

    def _probe_video_duration(self, path: Path) -> float | None:
        return probe_video_duration(self, path)

    def _final_video_candidate(self) -> Path | None:
        return final_video_candidate(self)

    def _apply_youtube_generated_thumbnail(self) -> None:
        apply_youtube_generated_thumbnail(self, logger)

    def _convert_twitter_gif_files(self, files: list[Path]) -> list[Path]:
        """Convert X/Twitter video-backed GIF posts to GIF without dropping source frames."""
        ffmpeg_exe = tool_or_name("ffmpeg")
        converted_files: list[Path] = []

        for path in files:
            path = Path(path)
            if path.suffix.lower() not in {".mp4", ".webm", ".m4v", ".mov"}:
                converted_files.append(path)
                continue

            gif_path = path.with_suffix(".gif")
            palette_path = get_unique_path(path.parent, f"{path.stem}.palette.png")
            try:
                if gif_path.exists():
                    try:
                        path.unlink()
                    except Exception:
                        pass
                    logger.info(f"Download ({self.id}) Twitter/X GIF already present: {gif_path.name}. Skipping duplicate conversion.")
                    converted_files.append(gif_path)
                    continue

                logger.info(f"Download ({self.id}) Twitter/X GIF detected. Building 256-color ffmpeg palette with source timing...")
                palette_result = subprocess.run(
                    [
                        ffmpeg_exe,
                        "-y",
                        "-i", str(path),
                        "-vf", "scale=iw:-1:flags=lanczos,palettegen=max_colors=256:reserve_transparent=0:stats_mode=full",
                        str(palette_path),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                    timeout=180,
                )
                if palette_result.returncode != 0 or not palette_path.is_file():
                    raise Exception((palette_result.stderr or "ffmpeg GIF palette generation failed").strip())

                result = subprocess.run(
                    [
                        ffmpeg_exe,
                        "-y",
                        "-i", str(path),
                        "-i", str(palette_path),
                        "-filter_complex", "scale=iw:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=sierra2_4a",
                        "-loop", "0",
                        str(gif_path),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                    timeout=180,
                )
                if result.returncode != 0 or not gif_path.is_file():
                    raise Exception((result.stderr or "ffmpeg GIF conversion failed").strip())

                try:
                    path.unlink()
                except Exception:
                    pass
                logger.info(f"Download ({self.id}) Twitter/X GIF preserved as {gif_path.name}")
                converted_files.append(gif_path)
            except Exception as e:
                logger.warning(f"Download ({self.id}) Twitter/X GIF conversion failed for {path.name}: {e}")
                converted_files.append(path)
            finally:
                try:
                    palette_path.unlink(missing_ok=True)
                except Exception:
                    pass

        return converted_files

    def _reject_unknown_video_files(self) -> bool:
        candidates = [Path(path) for path in self._created_files if Path(path).exists()]
        if self._last_saved_path and Path(self._last_saved_path).exists():
            candidates.append(Path(self._last_saved_path))
        candidates = list(dict.fromkeys(candidates))
        unknown_video_files = [path for path in candidates if path.suffix.lower() == ".unknown_video"]
        if not unknown_video_files:
            return False

        for path in unknown_video_files:
            try:
                path.unlink()
            except OSError:
                pass
        rejected = {path.resolve() for path in unknown_video_files if path.exists()}
        self._created_files = [
            Path(path) for path in self._created_files
            if Path(path).suffix.lower() != ".unknown_video" or Path(path).resolve() in rejected
        ]
        if self._last_saved_path and Path(self._last_saved_path).suffix.lower() == ".unknown_video":
            self._last_saved_path = None
        logger.error(
            f"Download ({self.id}) Rejected {len(unknown_video_files)} unknown_video file(s); "
            "extractor returned non-media content."
        )
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        self._had_error = True
        return True

    def _validate_created_media(self) -> bool:
        if self._reject_unknown_video_files():
            return False

        candidates = [Path(path) for path in self._created_files if Path(path).exists()]
        if self._last_saved_path and Path(self._last_saved_path).exists():
            candidates.append(Path(self._last_saved_path))
        candidates = list(dict.fromkeys(candidates))

        if not candidates:
            logger.error(f"Download ({self.id}) Extractor returned success but created no output file.")
            return False

        video_candidates = [
            path for path in candidates
            if path.suffix.lower().lstrip(".") in VIDEO_EXTENSIONS
        ]
        if not video_candidates:
            return True

        invalid = [path for path in video_candidates if not self._is_playable_video_file(path)]
        if not invalid:
            return True

        logger.error(f"Download ({self.id}) Downloaded file is not a playable video.")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❓"),
        ])
        self._had_error = True
        return False

    def _fallback_gallery_dl(self) -> bool:
        return fallback_gallery_dl(self, logger, GALLERY_OPERATION_LOCK)

    def _fetch_twitter_mirror_media(self):
        return fetch_twitter_mirror_media(self.link, self.config, self.id, logger)

    def _convert_webp_to_jpg(self):
        """Convert only files created by this worker."""
        try:
            ensure_python_deps_path()
            from PIL import Image
        except ImportError as exc:
            logger.warning(
                f"Download ({self.id}) PIL (Pillow) is not usable ({exc}). "
                "Webp to JPG conversion skipped."
            )
            return

        try:
            count = 0
            replacements: dict[Path, Path] = {}
            for item in list(dict.fromkeys(self._created_files)):
                item = Path(item)
                if not item.is_file() or item.suffix.lower() != ".webp":
                    continue
                try:
                    jpg_path = get_unique_path(item.parent, item.with_suffix(".jpg").name)
                    with Image.open(item) as img:
                        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                            background = Image.new('RGB', img.size, (255, 255, 255))
                            mask = img.split()[3] if img.mode == 'RGBA' else None
                            background.paste(img, mask=mask)
                            img = background
                        else:
                            img = img.convert('RGB')
                        img.save(jpg_path, 'JPEG', quality=95)
                    item.unlink()
                    replacements[item] = jpg_path
                    count += 1
                    logger.info(f"Download ({self.id}) Converted {item.name} to {jpg_path.name}")
                except Exception as e:
                    logger.error(f"Download ({self.id}) Failed to convert {item} to jpg: {e}")
            if count > 0:
                self._created_files = list(dict.fromkeys(
                    replacements.get(Path(path), Path(path))
                    for path in self._created_files
                ))
                if self._last_saved_path:
                    self._last_saved_path = replacements.get(
                        Path(self._last_saved_path), Path(self._last_saved_path)
                    )
                logger.info(f"Download ({self.id}) Converted {count} webp file(s) to jpg.")
        except Exception as e:
            logger.error(f"Download ({self.id}) Webp to JPG conversion directory scan failed: {e}")

    def emit_finished(self):
        if self._catbox_duplicate:
            self.signals.finished.emit(self.id)
            return
        self._reject_unknown_video_files()
        if self._stop:
            self.signals.finished.emit(self.id)
            return
        if self._had_error:
            self.signals.finished.emit(self.id)
            return
        if is_youtube_url(self.link):
            from downloaders.twitter_compat import ensure_youtube_twitter_compatibility

            ensure_youtube_twitter_compatibility(self, logger)
        if self._stop:
            self.signals.finished.emit(self.id)
            return
        from downloaders.intro_trim import trim_xhamster_openings

        if not trim_xhamster_openings(self, logger):
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u274c"),
            ])
            self.signals.finished.emit(self.id)
            return
        if self.config.get("general", {}).get("experimental_intro_trim", False):
            from downloaders.intro_trim import trim_detected_site_intros

            trim_detected_site_intros(self, logger)
        archive_selection = bool(
            self.config.get("general", {}).get("archive_selected_files")
        )
        if not archive_selection:
            self._convert_webp_to_jpg()
            if not self._stop and is_twitter_url(self.link):
                attach_twitter_preview_cover(self, logger)
        saved_files = [
            str(path) for path in dict.fromkeys(Path(path) for path in self._created_files)
            if Path(path).is_file()
        ]
        if self._last_saved_path and Path(self._last_saved_path).is_file():
            last_saved = str(Path(self._last_saved_path))
            if last_saved not in saved_files:
                saved_files.append(last_saved)
        if saved_files:
            size_updates = []
            try:
                final_size = sum(Path(path).stat().st_size for path in saved_files if Path(path).is_file())
                if final_size > 0:
                    size_updates.append((TreeColumn.SIZE, self._format_file_size(final_size)))
            except OSError:
                size_updates = []
            self.signals.progress.emit(self.item, [(ItemRoles.SavedFilesRole, saved_files), *size_updates])
            if not self._completion_logged:
                logger.info(f"Download ({self.id}) ({Path(saved_files[-1]).name}) finished.")
                self._completion_logged = True
        from catalog import start_catalog_update

        start_catalog_update(self, logger)
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "✅"),
        ])
        self.signals.finished.emit(self.id)

    def _download_direct(self) -> bool:
        return direct_download(self, _FOURCHAN_DIRECT_LOCK, logger)

    def _download_archive_selection(self) -> bool:
        return download_archive_selection(self, logger)

    def _download_4chan_archive_thread(self) -> bool:
        return download_archive_thread(self, logger)

    def _download_page_mp4(self, silent_if_unavailable: bool = False, require_title_match: bool = False) -> bool:
        from downloaders.plain_mp4 import download_page_mp4

        return download_page_mp4(self, logger, MyLogger, silent_if_unavailable, require_title_match)

    def _download_video_map(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.page_fallbacks import download_video_map

        return download_video_map(self, logger, silent_if_unavailable)

    def _download_video_host_link(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.page_fallbacks import download_video_host_link

        return download_video_host_link(self, logger, silent_if_unavailable)

    def _download_vidara_stream(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.page_fallbacks import download_vidara_stream

        return download_vidara_stream(self, logger, MyLogger, silent_if_unavailable)

    def _download_jwplayer_sources(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.page_fallbacks import download_jwplayer_sources

        return download_jwplayer_sources(self, logger, MyLogger, silent_if_unavailable)

    def _download_dplayer_artplayer_sources(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.page_fallbacks import download_dplayer_artplayer_sources

        return download_dplayer_artplayer_sources(self, logger, MyLogger, silent_if_unavailable)

    def _download_gelbooru_post(self) -> bool:
        return download_gelbooru_post(self, logger)

    def _download_gelbooru_list(self) -> bool:
        return download_gelbooru_list(self, logger)

    def _download_kvs_obfuscated(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.script_fallbacks import download_kvs_obfuscated

        return download_kvs_obfuscated(self, logger, MyLogger, silent_if_unavailable)

    def _download_ajax_reversebuffer(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.script_fallbacks import download_ajax_reversebuffer

        return download_ajax_reversebuffer(self, logger, MyLogger, silent_if_unavailable)

    def _download_hash_embed(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.script_fallbacks import download_hash_embed

        return download_hash_embed(self, logger, MyLogger, silent_if_unavailable)

    def _download_encoded_hls(self, silent_if_unavailable: bool = False) -> bool:
        from downloaders.hls_fallbacks import download_encoded_hls

        return download_encoded_hls(self, logger, MyLogger, silent_if_unavailable)

    # ------------------------------------------------------------------
    # Custom Downloader for Segmented site website to bypass Cloudflare and rbdownloader limitations
    # ------------------------------------------------------------------
    def _download_segmented_site(self):
        download_segmented_site(self, logger)

    def _download_segmented_proxy(self) -> bool:
        return download_segmented_proxy(self, logger, MyLogger)

    # ------------------------------------------------------------------
    def run(self):
        try:
            self._run_impl()
        except Exception as e:
            logger.exception(f"Download ({self.id}) worker crashed: {e}")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u274c"),
            ])
            self.emit_finished()

    def _run_impl(self):
        run_worker_impl(self, logger, MyLogger, _yt_dlp)
