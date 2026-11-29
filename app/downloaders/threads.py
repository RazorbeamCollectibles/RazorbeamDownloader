from __future__ import annotations

import html
from html.parser import HTMLParser
import json
import re
from dataclasses import dataclass
from pathlib import Path
import urllib.parse

from catalog import capture_worker_info
from downloaders.filename import get_unique_path, sanitize_filename_core
from filename_rules import apply_date_format
from http_client import chrome_media_headers, curl_requests
from url_rules import canonical_threads_post_url
from utils import TreeColumn


_POST_CODE_RE = re.compile(r"/(?:@[^/]+/post|t)/([^/?#]+)", re.IGNORECASE)
_GOOGLEBOT_USER_AGENT = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
)


@dataclass(frozen=True)
class ThreadsAsset:
    url: str
    media_type: str
    width: int = 0
    height: int = 0


@dataclass(frozen=True)
class ThreadsPost:
    code: str
    username: str
    full_name: str
    caption: str
    timestamp: int | None
    canonical_url: str
    assets: tuple[ThreadsAsset, ...]


class _JsonScriptParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._in_json = False
        self._parts: list[str] = []
        self.scripts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.casefold() != "script":
            return
        attributes = {str(key).casefold(): str(value or "") for key, value in attrs}
        self._in_json = attributes.get("type", "").casefold() == "application/json"
        self._parts = []

    def handle_data(self, data):
        if self._in_json:
            self._parts.append(data)

    def handle_endtag(self, tag):
        if tag.casefold() == "script" and self._in_json:
            value = "".join(self._parts).strip()
            if value:
                self.scripts.append(value)
            self._in_json = False
            self._parts = []


def _walk_post_objects(value, matches: list[dict]) -> None:
    if isinstance(value, dict):
        if value.get("code") and any(key in value for key in (
            "video_versions", "image_versions2", "carousel_media", "media_type",
        )):
            matches.append(value)
        for child in value.values():
            _walk_post_objects(child, matches)
    elif isinstance(value, list):
        for child in value:
            _walk_post_objects(child, matches)


def _caption(post: dict) -> str:
    value = post.get("caption")
    if isinstance(value, dict):
        return str(value.get("text") or "").strip()
    return str(value or "").strip()


def _user(post: dict) -> dict:
    value = post.get("user")
    return value if isinstance(value, dict) else {}


def _richness(post: dict) -> tuple[int, ...]:
    user = _user(post)
    carousel = post.get("carousel_media")
    images = post.get("image_versions2")
    return (
        bool(user.get("username")),
        bool(user.get("full_name")),
        bool(_caption(post)),
        bool(post.get("taken_at")),
        len(carousel) if isinstance(carousel, list) else 0,
        len(post.get("video_versions") or []),
        len(images.get("candidates") or []) if isinstance(images, dict) else 0,
        len(post),
    )


def _number(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _best_video(media: dict) -> ThreadsAsset | None:
    candidates: dict[str, ThreadsAsset] = {}
    for value in media.get("video_versions") or []:
        if not isinstance(value, dict):
            continue
        url = html.unescape(str(value.get("url") or "")).replace("\\/", "/")
        if not url.startswith(("http://", "https://")):
            continue
        width = _number(value.get("width"))
        height = _number(value.get("height"))
        key = urllib.parse.urlsplit(url)._replace(query="", fragment="").geturl()
        asset = ThreadsAsset(url, "video", width, height)
        previous = candidates.get(key)
        if previous is None or (width * height, width, height) > (
            previous.width * previous.height, previous.width, previous.height,
        ):
            candidates[key] = asset
    if not candidates:
        return None
    return max(candidates.values(), key=lambda item: (
        item.width * item.height, item.width, item.height, len(item.url),
    ))


def _best_image(media: dict) -> ThreadsAsset | None:
    versions = media.get("image_versions2")
    if not isinstance(versions, dict):
        return None
    candidates = []
    for value in versions.get("candidates") or []:
        if not isinstance(value, dict):
            continue
        url = html.unescape(str(value.get("url") or "")).replace("\\/", "/")
        if url.startswith(("http://", "https://")):
            candidates.append(ThreadsAsset(
                url,
                "image",
                _number(value.get("width")),
                _number(value.get("height")),
            ))
    return max(candidates, key=lambda item: (
        item.width * item.height, item.width, item.height, len(item.url),
    )) if candidates else None


def _post_assets(post: dict) -> tuple[ThreadsAsset, ...]:
    carousel = post.get("carousel_media")
    components = carousel if isinstance(carousel, list) and carousel else [post]
    assets = []
    seen = set()
    for component in components:
        if not isinstance(component, dict):
            continue
        asset = _best_video(component) or _best_image(component)
        if asset and asset.url not in seen:
            seen.add(asset.url)
            assets.append(asset)
    return tuple(assets)


def extract_threads_post(page: str, source_url: str) -> ThreadsPost:
    canonical = canonical_threads_post_url(source_url)
    code_match = _POST_CODE_RE.search(urllib.parse.urlsplit(canonical).path)
    target_code = code_match.group(1) if code_match else ""

    parser = _JsonScriptParser()
    parser.feed(page or "")
    posts: list[dict] = []
    for script in parser.scripts:
        try:
            value = json.loads(script)
        except (TypeError, ValueError):
            continue
        _walk_post_objects(value, posts)

    if not target_code:
        canonical_match = re.search(
            r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)',
            page or "",
            re.IGNORECASE,
        )
        if canonical_match:
            canonical = canonical_threads_post_url(html.unescape(canonical_match.group(1)))
            code_match = _POST_CODE_RE.search(urllib.parse.urlsplit(canonical).path)
            target_code = code_match.group(1) if code_match else ""

    exact = [post for post in posts if str(post.get("code") or "") == target_code]
    if not exact:
        raise ValueError(
            "requested post metadata was not exposed; the post may be private, deleted, or unavailable"
        )
    post = max(exact, key=_richness)
    assets = _post_assets(post)
    if not assets:
        raise ValueError("requested post exposed no downloadable image or video media")

    user = _user(post)
    path_match = re.match(r"/@([^/]+)/post/", urllib.parse.urlsplit(canonical).path, re.I)
    username = str(user.get("username") or (path_match.group(1) if path_match else "")).lstrip("@")
    try:
        timestamp = int(post.get("taken_at")) if post.get("taken_at") is not None else None
    except (TypeError, ValueError):
        timestamp = None
    return ThreadsPost(
        code=target_code,
        username=username,
        full_name=str(user.get("full_name") or "").strip(),
        caption=_caption(post),
        timestamp=timestamp,
        canonical_url=canonical,
        assets=assets,
    )


def fetch_threads_post(source_url: str) -> ThreadsPost:
    canonical = canonical_threads_post_url(source_url)
    headers = {
        "User-Agent": _GOOGLEBOT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    response = curl_requests().get(canonical, headers=headers, impersonate="chrome", timeout=30)
    try:
        response.raise_for_status()
        return extract_threads_post(response.text, canonical)
    finally:
        response.close()


def _asset_extension(asset: ThreadsAsset) -> str:
    if asset.media_type == "video":
        return ".mp4"
    suffix = Path(urllib.parse.urlsplit(asset.url).path).suffix.casefold()
    return suffix if suffix in {".jpg", ".jpeg", ".png", ".webp"} else ".jpg"


def _filename_stem(post: ThreadsPost) -> str:
    caption = re.sub(r"\s+", " ", post.caption).strip()
    title = caption[:160].rstrip(" .") or f"Threads post {post.code}"
    owner = post.full_name or post.username
    if owner and post.username and owner.casefold() != post.username.casefold():
        title = f"{owner} (@{post.username}) - {title}"
    elif owner:
        title = f"{owner} - {title}"
    return sanitize_filename_core(title)


def _download_asset(worker, post: ThreadsPost, asset: ThreadsAsset, index: int, total: int) -> Path:
    out_dir = Path(worker.path)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = apply_date_format(
        _filename_stem(post),
        worker.config.get("general", {}).get("date_format", 0),
    )
    if total > 1:
        stem = f"{stem} ({index})"
    destination = get_unique_path(out_dir, f"{stem}{_asset_extension(asset)}")
    partial = destination.with_name(f"{destination.name}.part")
    worker._track_partial_file(partial)
    headers = chrome_media_headers(post.canonical_url)
    response = curl_requests().get(asset.url, headers=headers, impersonate="chrome", stream=True, timeout=45)
    worker._set_active_response(response)
    try:
        response.raise_for_status()
        content_type = str(response.headers.get("Content-Type") or "").casefold()
        expected_type = "video" if asset.media_type == "video" else "image"
        if expected_type not in content_type and "octet-stream" not in content_type:
            raise RuntimeError(f"unexpected {asset.media_type} content type {content_type or 'unknown'}")
        component_total = _number(response.headers.get("Content-Length"))
        downloaded = 0
        with partial.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if worker._stop:
                    raise RuntimeError("User cancelled download.")
                if not chunk:
                    continue
                handle.write(chunk)
                downloaded += len(chunk)
                fraction = downloaded / component_total if component_total else 0.0
                progress = min(99, int(((index - 1) + fraction) / total * 100))
                worker.signals.progress.emit(worker.item, [
                    (TreeColumn.PROGRESS, f"{progress}%"),
                    (TreeColumn.BATCH, f"{index}/{total}" if total > 1 else "-"),
                    (TreeColumn.STATUS, "\u23f3"),
                ])
        if not partial.is_file() or partial.stat().st_size == 0:
            raise RuntimeError("downloaded media was empty")
        partial.replace(destination)
        worker._untrack_partial_file(partial)
    finally:
        response.close()
        worker._clear_active_response()
    if asset.media_type == "video" and not worker._is_playable_video_file(destination):
        destination.unlink(missing_ok=True)
        raise RuntimeError("downloaded Threads file is not playable video media")
    return destination


def download_threads_post(worker, logger) -> bool:
    try:
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        post = fetch_threads_post(worker.link)
        logger.info(
            f"Download ({worker.id}) Threads metadata matched requested post {post.code}; "
            f"{len(post.assets)} media item(s)."
        )
        capture_worker_info(worker, {
            "id": post.code,
            "shortcode": post.code,
            "title": post.caption or f"Threads post {post.code}",
            "description": post.caption,
            "timestamp": post.timestamp,
            "webpage_url": post.canonical_url,
            "original_url": worker.link,
            "uploader": post.full_name or post.username,
            "uploader_id": post.username,
            "username": post.username,
            "uploader_url": f"https://www.threads.com/@{post.username}" if post.username else "",
        })
        saved = []
        for index, asset in enumerate(post.assets, start=1):
            path = _download_asset(worker, post, asset, index, len(post.assets))
            saved.append(path)
            if path not in worker._created_files:
                worker._created_files.append(path)
            worker._last_saved_path = path
            logger.info(
                f"Download ({worker.id}) Saved Threads media {index}/{len(post.assets)}: {path.name}"
            )
        total_size = sum(path.stat().st_size for path in saved if path.is_file())
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.TITLE, post.caption or f"Threads post {post.code}"),
            (TreeColumn.SIZE, worker._format_file_size(total_size)),
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.BATCH, f"{len(saved)}/{len(post.assets)}" if len(post.assets) > 1 else "-"),
            (TreeColumn.STATUS, "\u2705"),
        ])
        worker._had_error = False
        worker._completion_logged = True
        logger.info(f"Download ({worker.id}) Threads post resolver saved {len(saved)} file(s).")
        return True
    except Exception as exc:
        if worker._stop:
            logger.info(f"Download ({worker.id}) stopped.")
            worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u26a0\ufe0f")])
        else:
            worker._had_error = True
            logger.error(f"Download ({worker.id}) Threads post resolver failed: {exc}")
            worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u274c")])
        return False
