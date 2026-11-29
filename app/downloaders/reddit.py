from __future__ import annotations

import html
import re
from pathlib import Path
from urllib.parse import urlsplit

from downloaders.filename import get_unique_path, sanitize_filename_core
from filename_rules import apply_date_format
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session
from utils import ItemRoles, TreeColumn


_POST_RE = re.compile(r"/comments/([a-z0-9]+)(?:/|$)", re.IGNORECASE)
_MEDIA_ID_RE = re.compile(r"data-media-id=[\"']([^\"']+)", re.IGNORECASE)
_REDDIT_ASSET_RE = re.compile(
    r"https?://(?:preview|i)\.redd\.it/([^?\"'<> ]+)", re.IGNORECASE
)


def is_reddit_post_url(url: str) -> bool:
    host = (urlsplit(str(url or "")).hostname or "").casefold()
    return bool((host == "reddit.com" or host.endswith(".reddit.com")) and _POST_RE.search(url))


def extract_reddit_gallery_ids(document: str) -> list[str]:
    return list(dict.fromkeys(match.group(1) for match in _MEDIA_ID_RE.finditer(document or "")))


def _page_title(document: str, post_id: str) -> str:
    match = re.search(
        r"<a\b[^>]*class=[\"'][^\"']*\btitle\b[^\"']*[\"'][^>]*>(.*?)</a>",
        document,
        re.IGNORECASE | re.DOTALL,
    )
    if match:
        title = re.sub(r"<[^>]+>", " ", match.group(1))
        title = re.sub(r"\s+", " ", html.unescape(title)).strip()
        if title:
            return title
    return f"Reddit post {post_id}"


def _asset_candidates(document: str, media_id: str) -> list[str]:
    candidates = []
    for match in _REDDIT_ASSET_RE.finditer(html.unescape(document or "")):
        filename = match.group(1)
        if Path(filename).stem.casefold() == media_id.casefold():
            candidates.append(f"https://i.redd.it/{filename}")
    for extension in ("jpg", "png", "jpeg", "webp"):
        candidates.append(f"https://i.redd.it/{media_id}.{extension}")
    return list(dict.fromkeys(candidates))


def _download_image(worker, session, candidates: list[str], destination_stem: str, index: int, total: int):
    last_error = None
    for media_url in candidates:
        response = None
        try:
            headers = chrome_media_headers(worker.link)
            response = session.get(media_url, headers=headers, stream=True, timeout=45, allow_redirects=True)
            if response.status_code == 404:
                continue
            response.raise_for_status()
            content_type = str(response.headers.get("content-type") or "").split(";", 1)[0].casefold()
            if not content_type.startswith("image/"):
                raise RuntimeError(f"unexpected media content type {content_type or 'unknown'}")
            extension = ".jpg" if content_type == "image/jpeg" else f".{content_type.split('/', 1)[1]}"
            output = get_unique_path(Path(worker.path), f"{destination_stem}{extension}")
            partial = output.with_name(f"{output.name}.part")
            worker._track_partial_file(partial)
            expected = int(response.headers.get("content-length") or 0)
            downloaded = 0
            with partial.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if worker._stop:
                        raise RuntimeError("User cancelled download.")
                    if not chunk:
                        continue
                    handle.write(chunk)
                    downloaded += len(chunk)
                    fraction = downloaded / expected if expected else 0.0
                    progress = min(99, int(((index - 1) + fraction) / total * 100))
                    worker.signals.progress.emit(worker.item, [
                        (TreeColumn.PROGRESS, f"{progress}%"),
                        (TreeColumn.BATCH, f"{index}/{total}" if total > 1 else "-"),
                        (TreeColumn.STATUS, "\u23f3"),
                    ])
            if not partial.is_file() or partial.stat().st_size == 0:
                raise RuntimeError("downloaded image was empty")
            partial.replace(output)
            worker._untrack_partial_file(partial)
            return output
        except Exception as exc:
            last_error = exc
        finally:
            if response is not None:
                response.close()
    raise RuntimeError(str(last_error or "no full-resolution image candidate succeeded"))


def download_reddit_post_media(worker, logger) -> bool:
    if not is_reddit_post_url(worker.link):
        return False
    session = None
    try:
        session = chrome_session()
        headers = chrome_html_headers(worker.link)
        add_browser_cookie_header(
            headers,
            worker.config,
            worker.link,
            worker_id=worker.id,
            purpose="Reddit post media",
        )
        response = session.get(worker.link, headers=headers, timeout=45, allow_redirects=True)
        try:
            response.raise_for_status()
            document = response.text
        finally:
            response.close()
        media_ids = extract_reddit_gallery_ids(document)
        if not media_ids:
            raise RuntimeError("post page exposed no gallery media IDs")
        post_match = _POST_RE.search(worker.link)
        post_id = post_match.group(1) if post_match else "reddit"
        title = _page_title(document, post_id)
        filename_core = apply_date_format(
            sanitize_filename_core(title, fallback=f"Reddit post {post_id}"),
            worker.config.get("general", {}).get("date_format", 0),
        )
        Path(worker.path).mkdir(parents=True, exist_ok=True)
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.PROGRESS, "0%"),
            (TreeColumn.BATCH, f"0/{len(media_ids)}" if len(media_ids) > 1 else "-"),
            (TreeColumn.STATUS, "\u23f3"),
        ])
        saved = []
        for index, media_id in enumerate(media_ids, start=1):
            stem = f"{filename_core} ({index})" if len(media_ids) > 1 else filename_core
            output = _download_image(
                worker,
                session,
                _asset_candidates(document, media_id),
                stem,
                index,
                len(media_ids),
            )
            saved.append(output)
            if output not in worker._created_files:
                worker._created_files.append(output)
            worker._last_saved_path = output
            logger.info(
                f"Download ({worker.id}) Saved Reddit image {index}/{len(media_ids)}: {output.name}"
            )
        total_size = sum(path.stat().st_size for path in saved)
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.SIZE, worker._format_file_size(total_size)),
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.BATCH, f"{len(saved)}/{len(media_ids)}" if len(media_ids) > 1 else "-"),
            (TreeColumn.STATUS, "\u2705"),
            (ItemRoles.SavedFilesRole, [str(path) for path in saved]),
        ])
        worker._had_error = False
        worker._completion_logged = True
        logger.info(f"Download ({worker.id}) Reddit post resolver saved {len(saved)} image(s).")
        return True
    except Exception as exc:
        if worker._stop:
            logger.info(f"Download ({worker.id}) stopped.")
        else:
            logger.info(f"Download ({worker.id}) Reddit post media resolver unavailable: {exc}")
        return False
    finally:
        if session is not None:
            session.close()
