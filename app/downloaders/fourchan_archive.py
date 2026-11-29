from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import urlparse

from cancellation_runtime import sleep_interruptibly
from downloaders.filename import get_unique_path, sanitize_filename_core
from filename_rules import apply_date_format, basic_utc_filename
from fourchan import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, archive_failover_url, archive_thread_parts
from http_client import chrome_html_headers, chrome_media_headers, curl_requests
from utils import ItemRoles, TreeColumn


def _wanted_extension(extension: str, media_mode: str) -> bool:
    extension = extension.lower().lstrip(".")
    if media_mode == "images":
        return extension in IMAGE_EXTENSIONS
    if media_mode == "videos":
        return extension in VIDEO_EXTENSIONS
    return extension in IMAGE_EXTENSIONS or extension in VIDEO_EXTENSIONS


def _archive_media(payload: dict, media_mode: str) -> list[tuple[str, str]]:
    thread = next(iter(payload.values()), {})
    posts = [thread.get("op")] + list((thread.get("posts") or {}).values())
    media_items = []
    seen_urls = set()
    for post in posts:
        media = (post or {}).get("media") or {}
        media_url = html.unescape(str(media.get("media_link") or media.get("remote_media_link") or ""))
        if not media_url or media_url in seen_urls:
            continue
        filename = str(media.get("media_filename_processed") or media.get("media_filename") or Path(urlparse(media_url).path).name)
        extension = Path(urlparse(media_url).path).suffix or Path(filename).suffix
        if not _wanted_extension(extension, media_mode):
            continue
        seen_urls.add(media_url)
        media_items.append((media_url, filename))
    return media_items


def _media_url_stem(media_url: str) -> str:
    try:
        return Path(urlparse(media_url).path).stem
    except Exception:
        return ""


def _output_name(worker, filename: str, media_url: str) -> str:
    path = Path(filename)
    media_path = Path(urlparse(media_url).path)
    suffix = media_path.suffix or path.suffix or ".jpg"
    stem = sanitize_filename_core(path.stem, fallback="archive-media")
    general = worker.config["general"]
    if general.get("utc_filenames_only", False):
        stem = basic_utc_filename()
    elif general.get("4chan_utc_filenames", False) and not general.get("4chan_only_filename", False):
        stem = sanitize_filename_core(_media_url_stem(media_url), fallback=stem)
    if general.get("4chan_print_date", False) and not general.get("utc_filenames_only", False):
        stem = apply_date_format(stem, general.get("date_format", 0))
    return f"{stem}{suffix}"


def _is_429_error(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status == 429:
        return True
    return "429" in repr(exc)


def _retry_after_429(worker, logger) -> None:
    worker.set_sleep_seconds(float(worker.sleep_seconds) + 0.5)
    logger.info(
        f"Download ({worker.id}) Too many requests. Increasing sleep timer by 500ms and retrying in 10 seconds..."
    )
    sleep_interruptibly(worker, 10)


def download_archive_thread(worker, logger) -> bool:
    original_link = worker.link
    extraction_link = archive_failover_url(original_link)
    parts = archive_thread_parts(extraction_link)
    if not parts:
        return False

    if extraction_link != original_link:
        logger.info(
            f"Download ({worker.id}) ALERT: archived.moe is blocked by an interactive Cloudflare challenge; "
            "retrying through parallel archive arch.b4k.co."
        )

    scheme, board, thread_id = parts
    root = f"{scheme}://{urlparse(extraction_link).netloc}"
    api_url = f"{root}/_/api/chan/thread/?board={board}&num={thread_id}"
    media_mode = worker.config["general"].get("4chan_thread_media", "all")
    try:
        requests = curl_requests()
        response = requests.get(api_url, headers=chrome_html_headers(extraction_link), impersonate="chrome", timeout=30)
        response.raise_for_status()
        media_items = _archive_media(response.json(), media_mode)
        if not media_items:
            logger.error(f"Download ({worker.id}) Archive thread exposed no downloadable media.")
            worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "❌")])
            return False

        logger.info(f"Download ({worker.id}) 4chan archive thread detected: {len(media_items)} media file(s).")
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.TITLE, original_link),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.BATCH, f"0/{len(media_items)}"),
        ])
        output_dir = Path(worker.path)
        output_dir.mkdir(parents=True, exist_ok=True)
        saved_files = []
        for index, (media_url, filename) in enumerate(media_items, start=1):
            if worker._stop:
                logger.info(f"Download ({worker.id}) stopped.")
                return False
            if index > 1:
                worker._sleep_between_downloads()
            out_path = get_unique_path(output_dir, _output_name(worker, filename, media_url))
            while True:
                try:
                    media_response = requests.get(
                        media_url,
                        headers=chrome_media_headers(extraction_link),
                        impersonate="chrome",
                        stream=True,
                        timeout=45,
                    )
                    media_response.raise_for_status()
                    break
                except Exception as exc:
                    if _is_429_error(exc) and not worker._stop:
                        _retry_after_429(worker, logger)
                        continue
                    raise
            with open(out_path, "wb") as output:
                for chunk in media_response.iter_content(chunk_size=1024 * 256):
                    if worker._stop:
                        raise RuntimeError("User cancelled download.")
                    if chunk:
                        output.write(chunk)
                        active_count = getattr(worker, "_active_download_count", None)
                        if callable(active_count) and active_count() > 1:
                            sleep_interruptibly(worker, 0.025)
            saved_files.append(out_path)
            worker.signals.progress.emit(worker.item, [
                (TreeColumn.PROGRESS, f"{index / len(media_items) * 100:.1f}%"),
                (TreeColumn.BATCH, f"{index}/{len(media_items)}"),
                (TreeColumn.STATUS, "⏳" if index < len(media_items) else "✅"),
            ])
            logger.info(f"Download ({worker.id}) Saved batch component to {out_path}")

        worker._created_files.extend(saved_files)
        worker._last_saved_path = saved_files[-1]
        worker.signals.progress.emit(worker.item, [
            (ItemRoles.SavedFilesRole, [str(path) for path in saved_files]),
        ])
        logger.info(f"Download ({worker.id}) 4chan archive saved {len(saved_files)} media file(s).")
        return True
    except Exception as exc:
        if worker._stop:
            logger.info(f"Download ({worker.id}) stopped.")
            return False
        logger.error(f"Download ({worker.id}) 4chan archive download failed: {exc!r}")
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.STATUS, "❌"),
        ])
        return False
