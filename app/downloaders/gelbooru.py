from __future__ import annotations

import html
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from booru import media_mode as get_booru_media_mode
from downloaders.filename import get_unique_path, sanitize_filename_core
from filename_rules import apply_date_format, basic_utc_filename
from http_client import chrome_html_headers, chrome_media_headers, curl_requests
from utils import TreeColumn


def _host_from_codes(*codes: int) -> str:
    return "".join(chr(code) for code in codes)


_ALT_BOORU_HOST = _host_from_codes(114, 117, 108, 101, 51, 52, 46, 120, 120, 120)
_ALT_BOORU_PATTERN = re.escape(_ALT_BOORU_HOST)


def _site_label(link: str) -> str:
    return "Booru" if urlparse(link).netloc.lower().removeprefix("www.") == _ALT_BOORU_HOST else "Gelbooru"


def _original_media_urls(page: str) -> list[str]:
    urls = re.findall(
        rf'https?://(?:[^/"\'<> ]+\.)?(?:gelbooru\.com|{_ALT_BOORU_PATTERN})/{{1,2}}images/[^"\'<> ]+',
        page,
        re.I,
    )
    return list(dict.fromkeys(
        html.unescape(url).replace("com//", "com/").replace(f"{_ALT_BOORU_HOST}//", f"{_ALT_BOORU_HOST}/")
        for url in urls
    ))


def download_gelbooru_post(worker, logger) -> bool:
    self = worker
    try:
        requests = curl_requests()
        site_label = _site_label(self.link)
        if get_booru_media_mode(self.config) == "videos":
            logger.info(f"Download ({self.id}) {site_label} direct image fallback skipped by Booru download option.")
            return False
        page_headers = chrome_html_headers(self.link)
        page = requests.get(self.link, headers=page_headers, impersonate="chrome", timeout=20).text
        urls = _original_media_urls(page)
        if not urls:
            logger.error(f"Download ({self.id}) {site_label} page did not expose an original media URL.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            return False
        image_url = urls[0]
        filename = Path(urlparse(image_url).path).name
        stem = sanitize_filename_core(Path(filename).stem, fallback="image")
        suffix = Path(filename).suffix or ".jpg"
        general = self.config["general"]
        if general.get("utc_filenames_only", False):
            stem = basic_utc_filename()
        elif general.get("booru_utc_filenames", False) and not general.get("booru_md5_filename", False):
            stem = str(int(time.time() * 1_000_000))
            if general.get("booru_print_date", True) and not general.get("utc_filenames_only", False):
                stem = apply_date_format(stem, general.get("date_format", 0))
        elif general.get("booru_md5_filename", False):
            pass
        elif general.get("booru_print_date", True):
            stem = apply_date_format(stem, self.config["general"].get("date_format", 0))
        filename = f"{stem}{suffix}"
        out_dir = Path(self.path)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = get_unique_path(out_dir, filename)

        logger.info(f"Download ({self.id}) {site_label} API unavailable; using direct page media fallback.")
        response = requests.get(image_url, headers=chrome_media_headers(self.link), impersonate="chrome", stream=True, timeout=30)
        response.raise_for_status()
        total_size = int(response.headers.get("Content-Length") or 0)
        downloaded_size = 0
        start_time = time.time()
        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, self.link),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        with open(out_path, "wb") as out_file:
            for chunk in response.iter_content(chunk_size=1024 * 256):
                if self._stop:
                    raise Exception("User cancelled download.")
                if not chunk:
                    continue
                out_file.write(chunk)
                downloaded_size += len(chunk)
                percent_str = f"{downloaded_size / total_size * 100:.1f}%" if total_size else "N/A"
                elapsed = time.time() - start_time
                speed = downloaded_size / elapsed if elapsed > 0 else 0
                updates = [
                    (TreeColumn.PROGRESS, percent_str),
                ]
                if not self._gelbooru_batch_component_mode:
                    updates.insert(0, (TreeColumn.SIZE, self._format_file_size(downloaded_size)))
                self.signals.progress.emit(self.item, updates)
        self._created_files.append(out_path)
        if self._gelbooru_batch_component_mode:
            self.signals.progress.emit(self.item, [
                (TreeColumn.PROGRESS, "100%"),
                (TreeColumn.STATUS, "⏳"),
            ])
            logger.info(f"Download ({self.id}) Saved batch component to {out_path}")
            return True
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "✅"),
        ])
        return True
    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False
        logger.error(f"Download ({self.id}) {_site_label(self.link)} direct fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        return False

def download_gelbooru_list(worker, logger) -> bool:
    self = worker
    try:
        requests = curl_requests()
        headers = chrome_html_headers(self.link)
        page = requests.get(self.link, headers=headers, impersonate="chrome", timeout=20).text
        ids = re.findall(r"page=post(?:&amp;|&)s=view(?:&amp;|&)id=(\d+)", page)
        ids = list(dict.fromkeys(ids))
        if not ids:
            logger.error(f"Download ({self.id}) Gelbooru list page did not expose post links.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            return False

        original_link = self.link
        parsed = urlparse(original_link)
        site_root = f"{parsed.scheme}://{parsed.netloc}"
        site_label = _site_label(original_link)
        completed = 0
        failed = 0
        old_had_error = getattr(self, "_had_error", False)
        self.signals.progress.emit(self.item, [(TreeColumn.TITLE, original_link)])
        logger.info(f"Download ({self.id}) Booru batch detected: Sleeping {self.sleep_seconds:g} second{'s' if self.sleep_seconds != 1 else ''} between each download.")
        logger.info(f"Download ({self.id}) {site_label} API unavailable; using direct page fallback for {len(ids)} visible post(s).")
        try:
            self._gelbooru_batch_component_mode = True
            for index, post_id in enumerate(ids, start=1):
                if self._stop:
                    break
                if index > 1:
                    self._sleep_between_downloads()
                self.signals.progress.emit(self.item, [
                    (TreeColumn.TITLE, original_link),
                    (TreeColumn.STATUS, "⏳"),
                    (TreeColumn.BATCH, f"{index}/?"),
                ])
                self.link = f"{site_root}/index.php?page=post&s=view&id={post_id}"
                if self._download_gelbooru_post():
                    completed += 1
                    self.signals.progress.emit(self.item, [(TreeColumn.TITLE, original_link)])
                else:
                    failed += 1
        finally:
            self._gelbooru_batch_component_mode = False
            self.link = original_link

        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False
        if completed > 0:
            self._had_error = old_had_error
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u2705"),
            ])
            if failed:
                logger.info(
                    f"Download ({self.id}) {site_label} direct page fallback finished with "
                    f"{completed}/{len(ids)} visible post(s); {failed} unavailable source link(s)."
                )
        return completed > 0
    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False
        logger.error(f"Download ({self.id}) {_site_label(self.link)} list fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        return False

