from __future__ import annotations

import re
import threading
import time
import uuid
from pathlib import Path

from booru import is_booru_media_url, media_referer, resolve_full_media_url
from downloaders.filename import get_unique_path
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


def direct_download(worker, fourchan_lock, logger) -> bool:
    """Download a direct media URL with native chunked progress reporting."""
    try:
        source_link = resolve_full_media_url(worker.link) if is_booru_media_url(worker.link) else worker.link
        if source_link != worker.link:
            logger.info(f"Download ({worker.id}) Booru sample URL resolved to original media: {source_link}")
        filename = source_link.split("?")[0].split("/")[-1]
        if not filename or not filename.lower().endswith(DIRECT_MEDIA_EXTENSIONS):
            ext = ".mp4" if any(x in worker.link.lower() for x in ("video", ".mp4")) else ".jpg"
            filename = f"instagram_media_{uuid.uuid4().hex[:8]}{ext}"

        filename = re.sub(r'[\\/*?:"<>|]', "", filename)
        is_4chan_direct = "i.4cdn.org" in worker.link.lower()
        is_booru_direct = is_booru_media_url(worker.link)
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
        else:
            path_name = Path(filename)
            stem = apply_date_format(path_name.stem, worker.config["general"].get("date_format", 0))
            filename = f"{stem}{path_name.suffix}"

        out_dir = Path(worker.path)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = get_unique_path(out_dir, filename)
        partial_path = out_path.with_name(f"{out_path.name}.part")
        worker._track_partial_file(partial_path)
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.TITLE, worker.link),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, "0%"),
        ])

        direct_lock = fourchan_lock if is_4chan_direct else threading.Lock()

        def run_attempt(http_version=None) -> None:
            request_kwargs = {}
            if http_version is not None:
                request_kwargs["http_version"] = http_version
            with direct_lock:
                if is_4chan_direct and http_version is None:
                    plural = "s" if worker.sleep_seconds != 1 else ""
                    logger.info(
                        f"Download ({worker.id}) 4chan direct media detected: "
                        f"Sleeping {worker.sleep_seconds:g} second{plural} between each download."
                    )
                    worker._sleep_between_downloads()
                response_ctx = curl_requests().get(
                    source_link,
                    headers=chrome_media_headers(media_referer(source_link) or worker.link),
                    impersonate="chrome",
                    stream=True,
                    timeout=30,
                    **request_kwargs,
                )
                response_ctx.raise_for_status()
                worker._set_active_response(response_ctx)

            try:
                with open(partial_path, "wb") as out_file:
                    response = response_ctx
                    total_size = int(response.headers.get("Content-Length", 0))
                    downloaded_size = 0
                    block_size = 1024 * 64
                    start_time = time.time()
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
                            percent_str = f"{(downloaded_size / total_size) * 100:.1f}%"
                            size_str = (
                                f"{downloaded_size / 1000:.2f} KB"
                                if downloaded_size < 1_000_000
                                else f"{downloaded_size / 1_000_000:.2f} MB"
                            )
                        else:
                            percent_str = "N/A"
                            size_str = "N/A"

                        elapsed = time.time() - start_time
                        speed_str = f"{(downloaded_size / elapsed) / 1_000_000:.2f} MB/s" if elapsed > 0 else "N/A"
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

        try:
            run_attempt()
        except Exception as e:
            if worker._stop or CurlHttpVersion is None or not looks_like_http2_stream_failure(e):
                raise
            logger.info(f"Download ({worker.id}) Direct download hit HTTP/2 stream error; retrying with HTTP/1.1.")
            try:
                partial_path.unlink(missing_ok=True)
            except Exception:
                pass
            run_attempt(CurlHttpVersion.V1_1)

        partial_path.replace(out_path)
        worker._untrack_partial_file(partial_path)
        worker._created_files.append(out_path)
        worker._last_saved_path = out_path
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "✅"),
        ])
        return True

    except Exception as e:
        try:
            worker._cleanup_partial_files()
        except Exception:
            pass
        if worker._stop:
            logger.info(f"Direct download stopped for {worker.link}.")
            worker.signals.progress.emit(worker.item, [
                (TreeColumn.STATUS, "⚠️"),
            ])
            return False
        logger.error(f"Direct download failed for {worker.link}: {e}")
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.STATUS, "❌"),
        ])
        return False
