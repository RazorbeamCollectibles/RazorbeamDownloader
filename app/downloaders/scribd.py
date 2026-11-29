"""Download documents through Scribd's own permitted download control."""

from http.cookies import SimpleCookie
from pathlib import Path
import tempfile
from urllib.parse import urlparse
from zipfile import ZipFile, is_zipfile

from downloaders.filename import get_unique_path, sanitize_filename_core
from http_client import browser_cookie_header, chrome_html_headers
from utils import TreeColumn


def is_scribd_document_url(url: str) -> bool:
    parsed = urlparse(str(url or ""))
    parts = parsed.path.strip("/").split("/")
    return (
        parsed.scheme in {"http", "https"}
        and (parsed.hostname or "").lower() in {"scribd.com", "www.scribd.com"}
        and len(parts) >= 2
        and parts[0] == "document"
        and parts[1].isdigit()
    )


def _validate_document(path: Path, suffix: str) -> None:
    with path.open("rb") as document:
        header = document.read(512)
    if not header:
        raise RuntimeError("Scribd returned an empty document")
    if suffix == ".pdf" and not header.startswith(b"%PDF-"):
        raise RuntimeError("Scribd did not return a valid PDF")
    if suffix == ".doc" and not header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise RuntimeError("Scribd did not return a valid Word document")
    if suffix == ".docx":
        if not is_zipfile(path):
            raise RuntimeError("Scribd did not return a valid Word document")
        with ZipFile(path) as archive:
            if "word/document.xml" not in archive.namelist():
                raise RuntimeError("Scribd did not return a valid Word document")
    if suffix == ".txt":
        if header.lstrip().lower().startswith((b"<!doctype html", b"<html")):
            raise RuntimeError("Scribd returned a webpage instead of text")
        try:
            header.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise RuntimeError("Scribd did not return a text document") from exc


def download_scribd_document(worker, logger) -> bool:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    try:
        cookie_header, _ = browser_cookie_header(
            worker.config, worker.link, worker_id=worker.id, purpose="Scribd document"
        )
        logger.info(f"Download ({worker.id}) Scribd: opening document download in Chromium.")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            try:
                context = browser.new_context(
                    accept_downloads=True, user_agent=chrome_html_headers()["User-Agent"]
                )
                if cookie_header:
                    parsed = SimpleCookie()
                    parsed.load(cookie_header)
                    context.add_cookies([
                        {"name": name, "value": morsel.value, "url": "https://www.scribd.com/"}
                        for name, morsel in parsed.items()
                    ])
                    logger.info(f"Download ({worker.id}) Scribd: using launch cookies.")
                page = context.new_page()
                response = page.goto(worker.link, wait_until="domcontentloaded", timeout=45000)
                if response is None or response.status >= 400:
                    raise RuntimeError("Scribd document page is unavailable")
                if worker._stop:
                    raise RuntimeError("Download cancelled")
                button = page.get_by_role("button", name="Download", exact=True)
                try:
                    button.first.wait_for(state="visible", timeout=15000)
                except PlaywrightTimeout:
                    button = page.get_by_text("Download", exact=True)
                    try:
                        button.first.wait_for(state="visible", timeout=5000)
                    except PlaywrightTimeout:
                        raise RuntimeError("Scribd does not offer a download for this document or account") from None
                try:
                    with page.expect_download(timeout=15000) as event:
                        button.first.click(timeout=10000)
                    download = event.value
                except PlaywrightTimeout:
                    confirm = page.get_by_role("button", name="Download document")
                    if confirm.count() == 0:
                        raise RuntimeError("Scribd requires login, a subscription, or download permission")
                    with page.expect_download(timeout=20000) as event:
                        confirm.first.click(timeout=10000)
                    download = event.value
                if worker._stop:
                    raise RuntimeError("Download cancelled")
                filename = sanitize_filename_core(Path(download.suggested_filename).name)
                if not filename.lower().endswith((".pdf", ".txt", ".doc", ".docx")):
                    raise RuntimeError("Scribd returned an unsupported document format")
                output = Path(worker.path).expanduser()
                output.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".rbd-scribd-", dir=output) as temporary_dir:
                    temporary = Path(temporary_dir) / filename
                    download.save_as(str(temporary))
                    if worker._stop:
                        raise RuntimeError("Download cancelled")
                    _validate_document(temporary, temporary.suffix.lower())
                    target = get_unique_path(output, filename)
                    temporary.replace(target)
            finally:
                browser.close()
        worker._created_files.append(target)
        worker._last_saved_path = target
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.SIZE, worker._format_file_size(target.stat().st_size)),
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "\u2705"),
        ])
        logger.info(f"Download ({worker.id}) Scribd document saved: {target.name}")
        return True
    except Exception as exc:
        if worker._stop:
            logger.info(f"Download ({worker.id}) Scribd download stopped.")
        else:
            worker._had_error = True
            logger.error(f"Download ({worker.id}) Scribd download failed: {exc}")
            worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u274c")])
        return False
