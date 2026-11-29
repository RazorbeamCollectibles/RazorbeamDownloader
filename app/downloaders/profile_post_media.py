from __future__ import annotations

import html
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from cancellation_runtime import sleep_interruptibly
from downloaders.filename import get_unique_path, sanitize_filename_core
from filename_rules import apply_date_format
from gallery_files import find_existing_duplicate_by_md5
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session
from utils import TreeColumn


_POST_PATH = re.compile(r"/post/[^\"'<>?#]+/?", re.I)
_NEXT_LINK = re.compile(
    r"<a\b[^>]*\bhref=[\"']([^\"']+)[\"'][^>]*>\s*(?:next|›|»|&raquo;)\s*</a>",
    re.I,
)
_VIDEO_BLOCK = re.compile(r"<video\b([^>]*)>(.*?)</video\s*>", re.I | re.S)
_SOURCE_URL = re.compile(r"<source\b[^>]*\bsrc=[\"']([^\"']+)[\"']", re.I)
_VIDEO_SRC = re.compile(r"\bsrc=[\"']([^\"']+)[\"']", re.I)
_TITLE_PREFIX = "".join(chr(code) for code in (110, 115, 102, 119))


@dataclass(frozen=True)
class MediaPost:
    page_url: str
    media_url: str
    title: str


def extract_post_links(page: str, base_url: str) -> list[str]:
    links = []
    seen = set()
    for match in _POST_PATH.finditer(html.unescape(page or "")):
        url = urllib.parse.urljoin(base_url, match.group(0))
        if url not in seen:
            seen.add(url)
            links.append(url)
    return links


def extract_next_page(page: str, base_url: str) -> str | None:
    match = _NEXT_LINK.search(html.unescape(page or ""))
    return urllib.parse.urljoin(base_url, match.group(1)) if match else None


def _attribute(attributes: str, name: str) -> str:
    match = re.search(rf"\b{re.escape(name)}=[\"']([^\"']*)[\"']", attributes, re.I)
    return html.unescape(match.group(1)) if match else ""


def _media_score(url: str, attributes: str, body: str) -> tuple[int, int]:
    parsed = urllib.parse.urlsplit(url)
    lower_url = urllib.parse.unquote(url).lower()
    lower_block = f"{attributes} {body}".lower()
    score = 0
    if "/content/" in lower_url:
        score += 20
    if {"md5", "expires"}.issubset(urllib.parse.parse_qs(parsed.query)):
        score += 20
    poster = _attribute(attributes, "poster")
    if poster and Path(urllib.parse.urlsplit(poster).path).stem == Path(parsed.path).stem:
        score += 30
    if any(marker in lower_block or marker in lower_url for marker in (
        "explainer", "advert", "preroll", "pre-roll", "promo", "banner", "sponsor",
    )):
        score -= 100
    return score, -len(url)


def extract_primary_media_url(page: str, page_url: str) -> str | None:
    candidates = []
    for video_match in _VIDEO_BLOCK.finditer(html.unescape(page or "").replace("\\/", "/")):
        attributes, body = video_match.groups()
        source_match = _SOURCE_URL.search(body)
        if not source_match:
            source_match = _VIDEO_SRC.search(attributes)
        if not source_match:
            continue
        url = urllib.parse.urljoin(page_url, html.unescape(source_match.group(1)))
        if urllib.parse.urlsplit(url).path.lower().endswith((".mp4", ".webm", ".m3u8")):
            candidates.append((_media_score(url, attributes, body), url))
    if not candidates:
        return None
    score, url = max(candidates, key=lambda item: item[0])
    return url if score[0] >= 0 else None


def extract_page_title(page: str, page_url: str) -> str:
    match = re.search(r"<title\b[^>]*>(.*?)</title>", page or "", re.I | re.S)
    title = html.unescape(match.group(1)).strip() if match else ""
    title = re.sub(rf"^(?:{re.escape(_TITLE_PREFIX)}\s*:\s*)+", "", title, flags=re.I)
    host = (urllib.parse.urlsplit(page_url).hostname or "").lower().removeprefix("www.")
    brand = re.escape(host.split(".", 1)[0]) if host else ""
    if brand:
        title = re.sub(rf"\s*[-|]\s*{brand}(?:\.[a-z]+)?\s*$", "", title, flags=re.I)
    return re.sub(r"\s+", " ", title).strip() or "video"


def _response_text(session, url: str, config: dict, worker_id: int) -> str:
    headers = chrome_html_headers(url)
    add_browser_cookie_header(headers, config, url, worker_id=worker_id, purpose="profile media resolver")
    response = session.get(url, headers=headers, timeout=25)
    try:
        response.raise_for_status()
        return response.text
    finally:
        response.close()


def _discover_posts(worker, logger, session) -> list[MediaPost]:
    path = urllib.parse.urlsplit(worker.link).path.lower()
    if path.startswith("/post/"):
        page = _response_text(session, worker.link, worker.config, worker.id)
        media_url = extract_primary_media_url(page, worker.link)
        return [MediaPost(worker.link, media_url, extract_page_title(page, worker.link))] if media_url else []

    page_url = worker.link
    page_seen = set()
    post_urls = []
    post_seen = set()
    while page_url and page_url not in page_seen and not worker._stop:
        page_seen.add(page_url)
        page = _response_text(session, page_url, worker.config, worker.id)
        for post_url in extract_post_links(page, page_url):
            if post_url not in post_seen:
                post_seen.add(post_url)
                post_urls.append(post_url)
        page_url = extract_next_page(page, page_url)

    logger.info(f"Download ({worker.id}) Profile media discovery found {len(post_urls)} post(s).")
    posts = []
    for index, post_url in enumerate(post_urls, start=1):
        if worker._stop:
            break
        page = _response_text(session, post_url, worker.config, worker.id)
        media_url = extract_primary_media_url(page, post_url)
        if not media_url:
            logger.info(f"Download ({worker.id}) Profile media post {index}/{len(post_urls)} exposed no content media; skipping.")
            continue
        posts.append(MediaPost(post_url, media_url, extract_page_title(page, post_url)))
    return posts


def _extension(media_url: str) -> str:
    suffix = Path(urllib.parse.urlsplit(media_url).path).suffix.lower()
    return suffix if suffix in {".mp4", ".webm"} else ".mp4"


def _download_post(
    worker,
    logger,
    session,
    post: MediaPost,
    index: int,
    total: int,
    accumulated_size: int,
) -> tuple[Path, bool]:
    out_dir = Path(worker.path)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = apply_date_format(sanitize_filename_core(post.title), worker.config["general"].get("date_format", 0))
    filename = f"{stem}{_extension(post.media_url)}"
    expected = out_dir / filename
    if expected.is_file() and expected.stat().st_size > 0:
        logger.info(f'Download ({worker.id}) Batch component already present: "{expected.name}" Skipping...')
        return expected, True

    destination = get_unique_path(out_dir, filename)
    partial = destination.with_name(f"{destination.name}.part")
    worker._track_partial_file(partial)
    headers = chrome_media_headers(post.page_url)
    add_browser_cookie_header(headers, worker.config, post.page_url, worker_id=worker.id, purpose="profile media transfer")
    response = session.get(post.media_url, headers=headers, stream=True, timeout=30)
    worker._set_active_response(response)
    try:
        response.raise_for_status()
        content_type = str(response.headers.get("Content-Type") or "").lower()
        if "video" not in content_type and "octet-stream" not in content_type:
            raise RuntimeError(f"unexpected media content type {content_type or 'unknown'}")
        component_total = int(response.headers.get("Content-Length") or 0)
        downloaded = 0
        with partial.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if worker._stop:
                    raise RuntimeError("User cancelled download.")
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                component_fraction = downloaded / component_total if component_total else 0.0
                overall = min(99, int(((index - 1) + component_fraction) / total * 100))
                worker.signals.progress.emit(worker.item, [
                    (TreeColumn.SIZE, worker._format_file_size(accumulated_size + downloaded)),
                    (TreeColumn.PROGRESS, f"{overall}%"),
                    (TreeColumn.BATCH, f"{index}/{total}" if total > 1 else "-"),
                    (TreeColumn.STATUS, "\u23f3"),
                ])
        partial.replace(destination)
        worker._untrack_partial_file(partial)
    finally:
        response.close()
        worker._clear_active_response()

    duplicate = find_existing_duplicate_by_md5(destination, exclude={destination})
    if duplicate:
        destination.unlink(missing_ok=True)
        logger.info(f'Download ({worker.id}) Batch component already present: "{duplicate.name}" Skipping...')
        return duplicate, True
    if not worker._is_playable_video_file(destination):
        destination.unlink(missing_ok=True)
        raise RuntimeError("downloaded file is not playable video media")
    logger.info(f"Download ({worker.id}) Saved batch component {index}/{total}: {destination.name}")
    return destination, False


def download_profile_post_media(worker, logger) -> bool:
    session = None
    try:
        session = chrome_session()
        posts = _discover_posts(worker, logger, session)
        if not posts:
            raise RuntimeError("no content media found")
        total = len(posts)
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.TITLE, worker.link),
            (TreeColumn.PROGRESS, "0%"),
            (TreeColumn.BATCH, f"0/{total}" if total > 1 else "-"),
            (TreeColumn.STATUS, "\u23f3"),
        ])
        accumulated_size = 0
        saved = []
        for index, post in enumerate(posts, start=1):
            if worker._stop:
                raise RuntimeError("User cancelled download.")
            path, skipped = _download_post(
                worker,
                logger,
                session,
                post,
                index,
                total,
                accumulated_size,
            )
            if path not in saved:
                saved.append(path)
            if path not in worker._created_files:
                worker._created_files.append(path)
            worker._last_saved_path = path
            accumulated_size = sum(candidate.stat().st_size for candidate in saved if candidate.is_file())
            worker.signals.progress.emit(worker.item, [
                (TreeColumn.SIZE, worker._format_file_size(accumulated_size)),
                (TreeColumn.PROGRESS, f"{int(index / total * 100)}%"),
                (TreeColumn.BATCH, f"{index}/{total}" if total > 1 else "-"),
                (TreeColumn.STATUS, "\u23f3" if index < total else "\u2705"),
            ])
            if index < total and not skipped and worker.sleep_seconds > 0:
                plural = "s" if worker.sleep_seconds != 1 else ""
                logger.info(f"Download ({worker.id}) Sleeping {worker.sleep_seconds:g} second{plural} (download).")
                sleep_interruptibly(worker, worker.sleep_seconds)
                logger.info(f"Download ({worker.id}) Sleep complete. Resuming download.")
        worker._had_error = False
        worker._completion_logged = True
        logger.info(f"Download ({worker.id}) Profile media resolver saved {len(saved)} unique file(s).")
        return True
    except Exception as exc:
        if worker._stop:
            logger.info(f"Download ({worker.id}) stopped.")
            worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u26a0\ufe0f")])
        else:
            worker._had_error = True
            logger.error(f"Download ({worker.id}) Profile media resolver failed: {exc!r}")
            worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u274c")])
        return False
    finally:
        if session is not None:
            session.close()
