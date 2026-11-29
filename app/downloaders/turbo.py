from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from downloaders.filename import sanitize_filename_core, truncate_filename_core
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_session
from utils import TreeColumn


_TURBO_HOST = "turbo.cr"
_FILES_RE = re.compile(r"\bconst\s+FILES\s*=\s*\[(.*?)\]\s*;", re.DOTALL)
_ENTRY_RE = re.compile(
    r'\{\s*id:\s*"(?P<id>(?:\\.|[^"\\])*)"\s*,\s*'
    r'name:\s*"(?P<name>(?:\\.|[^"\\])*)"\s*,\s*'
    r'size:\s*(?P<size>\d+)\b.*?\bdur:\s*(?P<duration>\d+)\b.*?\}',
    re.DOTALL,
)
_TITLE_RE = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class TurboItem:
    media_id: str
    filename: str
    size: int = 0
    duration: int = 0

    @property
    def watch_url(self) -> str:
        return f"https://{_TURBO_HOST}/v/{self.media_id}"


def _decode_js_string(value: str) -> str:
    try:
        return json.loads(f'"{value}"')
    except (TypeError, ValueError, json.JSONDecodeError):
        return str(value or "").replace(r"\/", "/")


def parse_turbo_album(document: str) -> tuple[str, list[TurboItem]]:
    title_match = _TITLE_RE.search(str(document or ""))
    title = ""
    if title_match:
        title = html.unescape(re.sub(r"<[^>]+>", " ", title_match.group(1)))
        title = re.sub(r"\s+", " ", title).strip()

    files_match = _FILES_RE.search(str(document or ""))
    items: list[TurboItem] = []
    if files_match:
        for match in _ENTRY_RE.finditer(files_match.group(1)):
            media_id = _decode_js_string(match.group("id")).strip()
            filename = _decode_js_string(match.group("name")).strip()
            if not media_id or not filename:
                continue
            items.append(TurboItem(
                media_id=media_id,
                filename=filename,
                size=int(match.group("size") or 0),
                duration=int(match.group("duration") or 0),
            ))
    items.sort(key=lambda item: (item.filename.casefold(), item.media_id.casefold()))
    return title, items


def _turbo_media_id(link: str, expected_prefix: str) -> str:
    parsed = urlparse(str(link or ""))
    host = (parsed.hostname or "").casefold().removeprefix("www.")
    parts = [part for part in parsed.path.split("/") if part]
    if host != _TURBO_HOST or len(parts) != 2 or parts[0].casefold() != expected_prefix:
        return ""
    return parts[1]


def _request_headers(worker, url: str, purpose: str) -> dict:
    headers = chrome_html_headers(f"https://{_TURBO_HOST}/")
    add_browser_cookie_header(
        headers,
        worker.config,
        url,
        worker_id=worker.id,
        purpose=purpose,
    )
    headers["Cache-Control"] = "no-cache"
    return headers


def _signed_media(session, worker, media_id: str) -> tuple[str, str]:
    api_url = f"https://{_TURBO_HOST}/api/sign?v={media_id}"
    response = session.get(
        api_url,
        headers=_request_headers(worker, api_url, "Turbo media link"),
        timeout=30,
    )
    try:
        response.raise_for_status()
        payload = response.json()
    finally:
        response.close()
    if not isinstance(payload, dict) or not payload.get("success"):
        raise ValueError("Turbo did not return a usable signed media link.")
    media_url = str(payload.get("url") or "").strip()
    filename = str(payload.get("original_filename") or payload.get("filename") or "").strip()
    if not media_url.startswith(("https://", "http://")):
        raise ValueError("Turbo returned an invalid signed media link.")
    return media_url, filename


def _seed_catalog(worker, items: list[TurboItem], logger) -> None:
    try:
        from catalog import record_profile_collection_discovery

        record_profile_collection_discovery(
            worker, [item.watch_url for item in items], logger
        )
    except Exception as exc:
        logger.debug(
            f"Download ({worker.id}) Turbo Catalog registration skipped: {exc!r}"
        )


def _capture_catalog_item(worker, item: TurboItem, filename: str) -> None:
    try:
        from catalog import capture_worker_info

        capture_worker_info(worker, {
            "id": item.media_id,
            "title": filename or item.filename,
            "webpage_url": item.watch_url,
            "original_url": item.watch_url,
            "duration": item.duration,
        })
    except Exception:
        pass


def _download_items(worker, items: list[TurboItem], logger) -> bool:
    total = len(items)
    if not total:
        logger.error(f"Download ({worker.id}) Turbo album contained no downloadable videos.")
        worker._had_error = True
        worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "❌")])
        return False

    original_link = worker.link
    failures = 0
    worker._direct_batch_total = total
    worker.signals.progress.emit(worker.item, [
        (TreeColumn.BATCH, f"0/{total}" if total > 1 else "-"),
        (TreeColumn.PROGRESS, "0%"),
        (TreeColumn.STATUS, "⏳"),
    ])
    try:
        with chrome_session() as session:
            for index, item in enumerate(items):
                if worker._stop:
                    break
                worker._direct_batch_index = index
                worker.signals.progress.emit(worker.item, [
                    (TreeColumn.TITLE, item.filename),
                    (TreeColumn.BATCH, f"{index + 1}/{total}" if total > 1 else "-"),
                ])
                logger.info(
                    f"Download ({worker.id}) Turbo video {index + 1}/{total}: {item.filename}"
                )
                try:
                    media_url, signed_filename = _signed_media(
                        session, worker, item.media_id
                    )
                    worker.link = media_url
                    worker._direct_title_override = signed_filename or item.filename
                    worker._direct_referer_override = item.watch_url
                    if worker._download_direct():
                        _capture_catalog_item(worker, item, signed_filename or item.filename)
                    else:
                        failures += 1
                except Exception as exc:
                    failures += 1
                    logger.error(
                        f"Download ({worker.id}) Turbo video {index + 1}/{total} failed: {exc}"
                    )
                finally:
                    worker.link = original_link
                    worker._direct_title_override = ""
                    worker._direct_referer_override = ""
                if index + 1 < total and not worker._stop and worker.sleep_seconds > 0:
                    worker._sleep_between_downloads()
    finally:
        worker.link = original_link
        worker._direct_title_override = ""
        worker._direct_referer_override = ""
        worker._direct_batch_total = 0
        worker._direct_batch_index = 0

    if worker._stop:
        return False
    completed = total - failures
    logger.info(
        f"Download ({worker.id}) Turbo batch complete: {completed}/{total} videos downloaded."
    )
    if failures:
        worker._had_error = True
        worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "❌")])
        return False
    return True


def download_turbo(worker, logger) -> bool:
    album_id = _turbo_media_id(worker.link, "a")
    video_id = _turbo_media_id(worker.link, "v")
    if not album_id and not video_id:
        return False

    if video_id:
        return _download_items(
            worker, [TurboItem(video_id, f"{video_id}.mp4")], logger
        )

    logger.info(f"Download ({worker.id}) Turbo album detected. Retrieving video list.")
    with chrome_session() as session:
        response = session.get(
            worker.link,
            headers=_request_headers(worker, worker.link, "Turbo album lookup"),
            timeout=30,
        )
        try:
            response.raise_for_status()
            title, items = parse_turbo_album(response.text)
        finally:
            response.close()

    logger.info(f"Download ({worker.id}) Turbo album resolved: {len(items)} video(s).")
    if len(items) > 25:
        logger.info(
            f"Download ({worker.id}) Turbo album contains {len(items)} videos; "
            "this exceeds 25 downloads and may take a while."
        )
    _seed_catalog(worker, items, logger)

    if (
        title
        and worker.config.get("general", {}).get("batch_download_folders", False)
        and not getattr(worker, "_batch_output_folder_applied", False)
    ):
        folder = truncate_filename_core(
            sanitize_filename_core(title, fallback="Turbo album"), 120
        )
        worker.path = str(Path(worker.path) / folder)
        Path(worker.path).mkdir(parents=True, exist_ok=True)
        worker._batch_output_folder_applied = True
        logger.info(f"Download ({worker.id}) Batch output folder: {folder}")

    return _download_items(worker, items, logger)
