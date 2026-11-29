from __future__ import annotations

import re
import threading
import urllib.parse
import uuid
from pathlib import Path

from archive_org import archive_direct_file_urls, is_archive_direct_file_url
from booru import is_booru_media_url, media_referer, resolve_full_media_url
from downloaders.filename import format_file_size, get_unique_path
from filename_rules import apply_date_format, basic_utc_filename
from http_client import chrome_media_headers, curl_requests
from runtime_support import looks_like_http2_stream_failure
from utils import TreeColumn

try:
    from curl_cffi.const import CurlHttpVersion
except Exception:
    CurlHttpVersion = None


DIRECT_MEDIA_EXTENSIONS = (
    ".webp",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".mp4",
    ".mp3",
    ".webm",
    ".pdf",
    ".css",
    ".js",
    ".ico",
)


def direct_source_filename(source_link: str) -> str:
    parsed = urllib.parse.urlsplit(str(source_link or ""))
    query_name = (urllib.parse.parse_qs(parsed.query).get("fn") or [""])[0]
    filename = urllib.parse.unquote(query_name or Path(parsed.path).name)
    return re.sub(r'[\\/*?:"<>|]', "", filename)


def _display_percent(worker, item_percent: float) -> str:
    total = max(0, int(getattr(worker, "_direct_batch_total", 0) or 0))
    if total <= 1:
        return f"{item_percent:.1f}%" if item_percent % 1 else f"{int(item_percent)}%"
    index = max(0, min(total - 1, int(getattr(worker, "_direct_batch_index", 0) or 0)))
    aggregate = ((index + max(0.0, min(100.0, item_percent)) / 100.0) / total) * 100.0
    return f"{aggregate:.1f}%"


def _completion_status(worker) -> str:
    total = max(0, int(getattr(worker, "_direct_batch_total", 0) or 0))
    index = max(0, int(getattr(worker, "_direct_batch_index", 0) or 0))
    return "✅" if total <= 1 or index + 1 >= total else "⏳"


def direct_download(worker, fourchan_lock, logger) -> bool:
    """Download a direct media URL with native chunked progress reporting."""
    display_title = str(getattr(worker, "_direct_title_override", "") or worker.link)
    try:
        source_link = resolve_full_media_url(worker.link) if is_booru_media_url(worker.link) else worker.link
        if source_link != worker.link:
            logger.info(f"Download ({worker.id}) Booru sample URL resolved to original media: {source_link}")
        download_links = (
            archive_direct_file_urls(source_link)
            if is_archive_direct_file_url(source_link)
            else [source_link]
        )
        filename = direct_source_filename(source_link)
        if not filename or not filename.lower().endswith(DIRECT_MEDIA_EXTENSIONS):
            ext = ".mp4" if any(x in worker.link.lower() for x in ("video", ".mp4")) else ".jpg"
            filename = f"instagram_media_{uuid.uuid4().hex[:8]}{ext}"

        is_4chan_direct = "i.4cdn.org" in worker.link.lower()
        is_booru_direct = is_booru_media_url(worker.link)
        is_archive_direct = is_archive_direct_file_url(source_link)
        if worker.config["general"].get("utc_filenames_only", False):
            path_name = Path(filename)
            filename = f"{basic_utc_filename()}{path_name.suffix}"
        elif is_booru_direct and worker.config["general"].get("booru_md5_filename", False):
            path_name = Path(filename)
            md5_matches = re.findall(r"(?i)(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", worker.link)
            if md5_matches:
                filename = f"{md5_matches[-1].lower()}{path_name.suffix}"
        elif is_4chan_direct:
            if worker.config["general"].get("4chan_print_date", False):
                path_name = Path(filename)
                stem = apply_date_format(path_name.stem, worker.config["general"].get("date_format", 0))
                filename = f"{stem}{path_name.suffix}"
        elif is_archive_direct and worker.config["general"].get("archive_org_disable_date", False):
            pass
        else:
            path_name = Path(filename)
            stem = apply_date_format(path_name.stem, worker.config["general"].get("date_format", 0))
            filename = f"{stem}{path_name.suffix}"

        out_dir = Path(worker.path)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / filename
        expected_video = out_path.suffix.lower() in {".mp4", ".webm"}
        if out_path.is_dir():
            out_path = get_unique_path(out_dir, filename)
        elif out_path.is_file() and out_path.stat().st_size > 0:
            if expected_video and not worker._is_playable_video_file(out_path):
                logger.warning(
                    f"Download ({worker.id}) Existing file is not playable; preserving it and "
                    "downloading to a new filename."
                )
                out_path = get_unique_path(out_dir, filename)
            else:
                logger.info(f"Download ({worker.id}) File already exists @ {out_path}")
                worker._created_files.append(out_path)
                worker._last_saved_path = out_path
                worker.signals.progress.emit(worker.item, [
                    (TreeColumn.TITLE, display_title),
                    (
                        TreeColumn.SIZE,
                        format_file_size(
                            out_path.stat().st_size,
                            worker.config.get("general", {}).get("filesize_format", "binary"),
                        ),
                    ),
                    (TreeColumn.PROGRESS, _display_percent(worker, 100.0)),
                    (TreeColumn.STATUS, _completion_status(worker)),
                ])
                return True
        partial_path = out_path.with_name(f"{out_path.name}.part")
        worker._track_partial_file(partial_path)
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.TITLE, display_title),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, _display_percent(worker, 0.0)),
        ])

        direct_lock = fourchan_lock if is_4chan_direct else threading.Lock()

        def run_attempt(download_link: str, http_version=None) -> None:
            resume_from = partial_path.stat().st_size if partial_path.exists() else 0
            request_kwargs = {}
            if http_version is not None:
                request_kwargs["http_version"] = http_version
            request_headers = chrome_media_headers(
                str(getattr(worker, "_direct_referer_override", "") or "")
                or media_referer(source_link)
                or worker.link
            )
            if resume_from > 0:
                request_headers["Range"] = f"bytes={resume_from}-"
                logger.info(f"Download ({worker.id}) Resuming direct download at byte {resume_from}.")
            with direct_lock:
                if is_4chan_direct and http_version is None:
                    plural = "s" if worker.sleep_seconds != 1 else ""
                    logger.info(
                        f"Download ({worker.id}) 4chan direct media detected: "
                        f"Sleeping {worker.sleep_seconds:g} second{plural} between each download."
                    )
                    worker._sleep_between_downloads()
                response_ctx = curl_requests().get(
                    download_link,
                    headers=request_headers,
                    impersonate="chrome",
                    stream=True,
                    timeout=30,
                    **request_kwargs,
                )
                response_ctx.raise_for_status()
                worker._set_active_response(response_ctx)

            try:
                response = response_ctx
                content_type = str(response.headers.get("Content-Type") or "").casefold()
                if expected_video and (
                    "html" in content_type
                    or content_type.startswith("text/")
                    or content_type.startswith("image/")
                ):
                    raise ValueError(
                        f"Rejected non-video response: {content_type or 'unknown content type'}"
                    )
                resumed = resume_from > 0 and getattr(response, "status_code", None) == 206
                if resume_from > 0 and not resumed:
                    logger.info(f"Download ({worker.id}) Server ignored resume request; restarting direct download.")
                    resume_from = 0
                with open(partial_path, "ab" if resumed else "wb") as out_file:
                    response_size = int(response.headers.get("Content-Length", 0))
                    total_size = response_size + resume_from if resumed else response_size
                    downloaded_size = resume_from if resumed else 0
                    block_size = 1024 * 64
                    chunks = response.iter_content(chunk_size=block_size)

                    while True:
                        if worker._stop:
                            raise Exception("User cancelled download.")

                        try:
                            buffer = next(chunks)
                        except StopIteration:
                            break
                        if not buffer:
                            continue

                        downloaded_size += len(buffer)
                        out_file.write(buffer)
                        if total_size > 0:
                            percent_str = _display_percent(
                                worker, (downloaded_size / total_size) * 100
                            )
                            size_str = format_file_size(
                                downloaded_size,
                                worker.config.get("general", {}).get("filesize_format", "binary"),
                            )
                        else:
                            percent_str = "N/A"
                            size_str = "N/A"

                        worker.signals.progress.emit(worker.item, [
                            (TreeColumn.SIZE, size_str),
                            (TreeColumn.PROGRESS, percent_str),
                        ])
            finally:
                try:
                    response_ctx.close()
                except Exception:
                    pass
                worker._clear_active_response()

        for candidate_index, download_link in enumerate(download_links, start=1):
            try:
                try:
                    run_attempt(download_link)
                except Exception as exc:
                    if (
                        worker._stop
                        or CurlHttpVersion is None
                        or not looks_like_http2_stream_failure(exc)
                    ):
                        raise
                    logger.info(
                        f"Download ({worker.id}) Direct download hit HTTP/2 stream error; "
                        "retrying with HTTP/1.1."
                    )
                    try:
                        partial_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                    run_attempt(download_link, CurlHttpVersion.V1_1)
                break
            except Exception:
                if worker._stop or candidate_index >= len(download_links):
                    raise
                logger.info(
                    f"Download ({worker.id}) Archive.org storage endpoint failed; "
                    "trying another mirror."
                )

        if expected_video and not worker._is_playable_video_file(partial_path):
            raise ValueError("Downloaded response is not a playable video.")
        partial_path.replace(out_path)
        worker._untrack_partial_file(partial_path)
        worker._created_files.append(out_path)
        worker._last_saved_path = out_path
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.PROGRESS, _display_percent(worker, 100.0)),
            (TreeColumn.STATUS, _completion_status(worker)),
        ])
        return True

    except Exception as e:
        try:
            worker._cleanup_partial_files()
        except Exception:
            pass
        if worker._stop:
            logger.info(f"Direct download stopped for {display_title}.")
            worker.signals.progress.emit(worker.item, [
                (TreeColumn.STATUS, "⚠️"),
            ])
            return False
        logger.error(f"Direct download failed for {display_title}: {e}")
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.STATUS, "❌"),
        ])
        return False
