from __future__ import annotations

import base64
import datetime
import html
import logging
import mimetypes
import re
import tempfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from downloaders.filename import get_unique_path, sanitize_filename_core
from downloaders.twitter_mirror import fetch_twitter_mirror_media
from http_client import add_browser_cookie_header, browser_cookie_header, chrome_html_headers, chrome_session
from tool_paths import tool_or_name


_TWITTER_STATUS_RE = re.compile(
    r"https?://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]+)/status/(\d+)",
    re.I,
)
_INSTAGRAM_POST_RE = re.compile(
    r"https?://(?:www\.)?(?:instagram|kkinstagram)\.com/(p|reel|reels|tv)/([A-Za-z0-9_-]+)",
    re.I,
)
_YOUTUBE_VIDEO_RE = re.compile(
    r"https?://(?:(?:www\.)?(?:youtube(?:-nocookie)?\.com)/(?:watch\?[^\s\"'<>]*?v=|embed/|shorts/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{6,})",
    re.I,
)
_SOCIAL_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:(?:x|twitter)\.com/[A-Za-z0-9_]+/status/\d+|"
    r"(?:instagram|kkinstagram)\.com/(?:p|reel|reels|tv)/[A-Za-z0-9_-]+|"
    r"(?:youtube(?:-nocookie)?\.com/(?:watch\?[^\s\"'<>]*?v=|embed/|shorts/)|youtu\.be/)"
    r"[A-Za-z0-9_-]{6,})",
    re.I,
)
SOCIAL_PLACEHOLDER_RE = re.compile(
    r"<div\b[^>]*>\s*RBD_SOCIAL_PLACEHOLDER_(\d+)\s*</div>",
    re.I,
)
_SUPPORTED_MEDIA = {".mp4", ".webm", ".mov", ".m4v", ".jpg", ".jpeg", ".png", ".gif", ".webp"}


@dataclass(frozen=True)
class SocialEmbed:
    provider: str
    url: str


def canonical_social_embed(value: str) -> SocialEmbed | None:
    value = html.unescape(str(value or ""))
    twitter_match = _TWITTER_STATUS_RE.search(value)
    if twitter_match:
        username, status_id = twitter_match.groups()
        return SocialEmbed("twitter", f"https://x.com/{username}/status/{status_id}")

    instagram_match = _INSTAGRAM_POST_RE.search(value)
    if instagram_match:
        kind, shortcode = instagram_match.groups()
        kind = "reel" if kind.lower() == "reels" else kind.lower()
        return SocialEmbed("instagram", f"https://www.instagram.com/{kind}/{shortcode}/")

    youtube_match = _YOUTUBE_VIDEO_RE.search(value)
    if youtube_match:
        return SocialEmbed("youtube", f"https://www.youtube.com/watch?v={youtube_match.group(1)}")
    return None


def canonical_social_embeds(document: str) -> list[SocialEmbed]:
    embeds: list[SocialEmbed] = []
    seen: set[SocialEmbed] = set()
    for match in _SOCIAL_URL_RE.finditer(html.unescape(document or "")):
        embed = canonical_social_embed(match.group(0))
        if embed and embed not in seen:
            seen.add(embed)
            embeds.append(embed)
    return embeds


class _OpenGraphParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values: dict[str, list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        attributes = {str(key).lower(): str(value or "") for key, value in attrs}
        key = (attributes.get("property") or attributes.get("name") or "").lower()
        value = attributes.get("content") or ""
        if key and value:
            self.values.setdefault(key, []).append(value)


def _instagram_page_media(worker, embed: SocialEmbed, logger: logging.Logger) -> tuple[list[tuple[str, bytes, str]], dict]:
    try:
        with chrome_session() as session:
            return _instagram_page_media_in_session(worker, embed, logger, session)
    except Exception as exc:
        logger.debug(f"Download ({worker.id}) Embedded Instagram page detail for {embed.url}: {exc!r}")
        return [], {}


def _instagram_page_media_in_session(worker, embed: SocialEmbed, logger: logging.Logger, session) -> tuple[list[tuple[str, bytes, str]], dict]:
    headers = chrome_html_headers("https://www.instagram.com/")
    add_browser_cookie_header(
        headers,
        worker.config,
        embed.url,
        worker_id=worker.id,
        purpose="article embedded Instagram media",
    )
    try:
        response = session.get(embed.url, headers=headers, timeout=30, allow_redirects=True)
        try:
            response.raise_for_status()
            parser = _OpenGraphParser()
            parser.feed(response.text or "")
        finally:
            response.close()
    except Exception as exc:
        logger.debug(f"Download ({worker.id}) Embedded Instagram page detail for {embed.url}: {exc!r}")
        return [], {}

    video_urls = parser.values.get("og:video:secure_url", []) or parser.values.get("og:video", [])
    image_urls = parser.values.get("og:image:secure_url", []) or parser.values.get("og:image", [])
    media_urls = video_urls or image_urls
    assets: list[tuple[str, bytes, str]] = []
    seen_urls: set[str] = set()
    for media_url in media_urls:
        media_url = html.unescape(media_url)
        if not media_url or media_url in seen_urls:
            continue
        seen_urls.add(media_url)
        try:
            media_response = session.get(media_url, headers=headers, timeout=45, allow_redirects=True)
            try:
                media_response.raise_for_status()
                mime = str(media_response.headers.get("content-type") or "").split(";", 1)[0].strip()
                if not mime:
                    mime = mimetypes.guess_type(media_url)[0] or "application/octet-stream"
                extension = mimetypes.guess_extension(mime) or Path(media_url.split("?", 1)[0]).suffix or ".bin"
                if extension == ".jpe":
                    extension = ".jpg"
                assets.append((mime, bytes(media_response.content), extension.lower()))
            finally:
                media_response.close()
        except Exception as exc:
            logger.debug(f"Download ({worker.id}) Embedded Instagram asset detail for {media_url}: {exc!r}")

    title = (parser.values.get("og:title") or [""])[0]
    description = (parser.values.get("og:description") or [""])[0]
    uploader = "Instagram"
    uploader_id = "instagram"
    identity_match = re.search(r"^(.+?)\s+\(@([A-Za-z0-9_.]+)\)", title)
    if identity_match:
        uploader, uploader_id = identity_match.groups()
    else:
        handle_match = re.search(r"@([A-Za-z0-9_.]+)", title)
        if handle_match:
            uploader_id = handle_match.group(1)
            uploader = uploader_id
    return assets, {
        "id": embed.url.rstrip("/").rsplit("/", 1)[-1],
        "extractor_key": "Instagram",
        "title": title,
        "description": description,
        "uploader": uploader,
        "uploader_id": uploader_id,
    }


def _flatten_info(extracted: dict) -> dict:
    info = dict(extracted or {})
    entries = info.get("entries")
    if isinstance(entries, list):
        first = next((entry for entry in entries if isinstance(entry, dict)), None)
        if first:
            merged = dict(info)
            merged.update(first)
            return merged
    return info


def social_media_files(
    worker,
    embed: SocialEmbed,
    logger: logging.Logger,
    progress_callback=None,
) -> tuple[list[tuple[str, bytes, str]], dict]:
    """Retrieve one social post once for inline and standalone output."""
    if embed.provider == "youtube":
        from youtube_pipeline import download_article_youtube_media

        return download_article_youtube_media(worker, embed.url, logger)

    try:
        import yt_dlp
    except ImportError:
        logger.warning(f"Download ({worker.id}) Embedded social media unavailable: yt-dlp is not installed.")
        return ([], {}) if embed.provider != "instagram" else _instagram_page_media(worker, embed, logger)

    with tempfile.TemporaryDirectory(prefix=f"rbd-article-{embed.provider}-") as temp_dir:
        headers = chrome_html_headers()
        cookie_header, _cookie_jar = browser_cookie_header(
            worker.config,
            embed.url,
            worker_id=worker.id,
            purpose=f"article embedded {embed.provider} media",
        )
        if cookie_header:
            headers["Cookie"] = cookie_header
        options = {
            "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            "merge_output_format": "mp4",
            "outtmpl": str(Path(temp_dir) / "%(id)s-%(playlist_index)s.%(ext)s"),
            "ffmpeg_location": tool_or_name("ffmpeg"),
            "http_headers": headers,
            "noplaylist": embed.provider in {"twitter", "youtube"},
            "quiet": True,
            "no_warnings": True,
            "retries": 3,
        }
        if progress_callback is not None:
            def report_progress(update):
                if update.get("status") == "downloading":
                    downloaded = int(update.get("downloaded_bytes") or 0)
                    total = int(update.get("total_bytes") or update.get("total_bytes_estimate") or 0)
                    if total > 0:
                        progress_callback(min(99, round(downloaded / total * 100)))
                elif update.get("status") == "finished":
                    progress_callback(99)

            options["progress_hooks"] = [report_progress]
        extraction_error: Exception | None = None
        info: dict = {}
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                extracted = ydl.extract_info(embed.url, download=True)
                if isinstance(extracted, dict):
                    info = _flatten_info(extracted)
        except Exception as exc:
            extraction_error = exc

        if extraction_error is not None and embed.provider == "twitter":
            mirror = fetch_twitter_mirror_media(embed.url, worker.config, worker.id)
            if mirror:
                mirror_options = dict(options)
                mirror_options["http_headers"] = chrome_html_headers("https://x.com/")
                try:
                    with yt_dlp.YoutubeDL(mirror_options) as ydl:
                        extracted = ydl.extract_info(mirror.url, download=True)
                        if isinstance(extracted, dict):
                            info = _flatten_info(extracted)
                        for key, value in mirror.metadata.items():
                            if value and (key in {"title", "description", "uploader", "uploader_id"} or not info.get(key)):
                                info[key] = value
                    extraction_error = None
                except Exception as exc:
                    extraction_error = exc

        results: list[tuple[str, bytes, str]] = []
        for path in sorted(Path(temp_dir).rglob("*")):
            if not path.is_file() or path.suffix.lower() not in _SUPPORTED_MEDIA or path.name.endswith(".part"):
                continue
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            results.append((mime, path.read_bytes(), path.suffix.lower()))
        if results:
            return results, info

        if embed.provider == "instagram":
            page_assets, page_info = _instagram_page_media(worker, embed, logger)
            if page_assets:
                page_info.update({key: value for key, value in info.items() if value})
                return page_assets, page_info

        if extraction_error is not None:
            logger.debug(
                f"Download ({worker.id}) Embedded {provider_label(embed.provider)} retrieval detail "
                f"for {embed.url}: {extraction_error!r}"
            )
        return [], {}


def provider_label(provider: str) -> str:
    if provider == "twitter":
        return "Twitter/X"
    if provider == "instagram":
        return "Instagram"
    if provider == "youtube":
        return "YouTube"
    return provider.title()


def _normalize_fullwidth_ascii(value: object) -> str:
    """Collapse full-width ASCII without altering non-Latin writing."""
    normalized = []
    for character in str(value or ""):
        codepoint = ord(character)
        if 0xFF01 <= codepoint <= 0xFF5E:
            normalized.append(chr(codepoint - 0xFEE0))
        elif codepoint == 0x3000:
            normalized.append(" ")
        else:
            normalized.append(character)
    return "".join(normalized)


def _card_markup(embed: SocialEmbed, info: dict, assets: list[tuple[str, bytes, str]]) -> str:
    provider = embed.provider
    status_match = _TWITTER_STATUS_RE.search(embed.url)
    fallback_handle = status_match.group(1) if status_match else provider
    handle = _normalize_fullwidth_ascii(
        info.get("uploader_id") or info.get("channel_id") or info.get("creator") or fallback_handle
    ).strip().lstrip("@")
    display_name = _normalize_fullwidth_ascii(
        info.get("uploader") or info.get("channel") or handle or provider_label(provider)
    ).strip()
    text = _normalize_fullwidth_ascii(info.get("description") or info.get("title") or "").strip()
    timestamp = info.get("timestamp")
    date_text = ""
    try:
        date_text = datetime.datetime.fromtimestamp(float(timestamp)).strftime("%b %d, %Y").replace(" 0", " ")
    except Exception:
        pass

    media_tags: list[str] = []
    for mime, payload, _extension in assets:
        encoded = base64.b64encode(payload).decode("ascii")
        escaped_uri = html.escape(f"data:{mime};base64,{encoded}", quote=True)
        label = html.escape(provider_label(provider))
        if mime.startswith("image/"):
            media_tags.append(f'<img src="{escaped_uri}" alt="Embedded {label} media">')
        else:
            media_tags.append(
                f'<video controls playsinline preload="metadata" src="{escaped_uri}">'
                f"Embedded {label} video is not supported by this browser.</video>"
            )

    safe_name = html.escape(display_name)
    safe_handle = html.escape(handle)
    safe_text = html.escape(text).replace("\n", "<br>")
    safe_url = html.escape(embed.url, quote=True)
    safe_date = html.escape(date_text)
    initial = html.escape((display_name or handle or provider_label(provider))[:1].upper())
    mark = "X" if provider == "twitter" else "Instagram" if provider == "instagram" else "YouTube"
    return (
        f'<figure class="rbd-social-card rbd-social-{provider}">'
        '<div class="rbd-social-card-header">'
        f'<span class="rbd-social-avatar">{initial}</span>'
        '<span class="rbd-social-identity">'
        f'<strong>{safe_name}</strong><span>@{safe_handle}</span></span>'
        f'<span class="rbd-social-mark">{html.escape(mark)}</span></div>'
        f'<div class="rbd-social-copy">{safe_text}</div>'
        '<div class="rbd-social-card-media">' + "".join(media_tags) + "</div>"
        '<div class="rbd-social-card-footer">'
        f'<span>{safe_date}</span><a href="{safe_url}">View original post</a>'
        "</div></figure>"
    )


def social_card_markup(
    embed: SocialEmbed,
    info: dict,
    assets: list[tuple[str, bytes, str]],
) -> str:
    return _card_markup(embed, info, assets)


def embed_social_media(
    worker,
    document: str,
    embeds: list[SocialEmbed],
    logger: logging.Logger,
    providers: set[str] | None = None,
) -> tuple[str, list[dict]]:
    media_by_index: dict[int, str] = {}
    successful_posts: list[dict] = []
    attempted = 0
    for index, embed in enumerate(embeds):
        if providers is not None and embed.provider not in providers:
            continue
        attempted += 1
        if worker._stop:
            break
        logger.info(
            f"Download ({worker.id}) Embedding {provider_label(embed.provider)} media "
            f"{index + 1}/{len(embeds)}..."
        )
        assets, info = social_media_files(worker, embed, logger)
        if assets:
            media_by_index[index] = _card_markup(embed, info, assets)
            successful_posts.append({"embed": embed, "info": info, "assets": assets})

    replaced = 0

    def replace_placeholder(match: re.Match) -> str:
        nonlocal replaced
        markup = media_by_index.get(int(match.group(1)), "")
        if markup:
            replaced += 1
        return markup

    document = SOCIAL_PLACEHOLDER_RE.sub(replace_placeholder, document)
    if media_by_index and not replaced:
        logger.warning(
            f"Download ({worker.id}) Embedded social media placement markers unavailable; "
            "media was not appended outside the article."
        )
    unavailable = attempted - len(successful_posts)
    if unavailable:
        logger.info(
            f"Download ({worker.id}) Embedded social media unavailable for "
            f"{unavailable} of {len(embeds)} post(s)."
        )
    return document, successful_posts


def save_social_media_separately(worker, posts: list[dict], logger: logging.Logger) -> list[Path]:
    from youtube_pipeline import _filename_core

    saved: list[Path] = []
    reported: list[dict[str, str]] = []
    for post in posts:
        embed = post.get("embed")
        if not isinstance(embed, SocialEmbed):
            continue
        info = dict(post.get("info") or {})
        assets = list(post.get("assets") or [])
        twitter_match = _TWITTER_STATUS_RE.search(embed.url)
        instagram_match = _INSTAGRAM_POST_RE.search(embed.url)
        youtube_match = _YOUTUBE_VIDEO_RE.search(embed.url)
        media_id = (
            twitter_match.group(2)
            if twitter_match
            else instagram_match.group(2)
            if instagram_match
            else youtube_match.group(1)
            if youtube_match
            else embed.provider
        )
        info.setdefault("id", media_id)
        info.setdefault("extractor_key", provider_label(embed.provider))
        core = sanitize_filename_core(_filename_core(info, embed.url, worker.config, media_id), fallback=media_id)
        for asset_index, (mime, payload, extension) in enumerate(assets, start=1):
            suffix = extension or mimetypes.guess_extension(mime) or ".bin"
            numbered_core = core if len(assets) == 1 else f"{core} - {asset_index}"
            output = get_unique_path(Path(worker.path), f"{numbered_core}{suffix}")
            output.write_bytes(payload)
            worker._created_files.append(output)
            saved.append(output)
            if embed.provider == "youtube":
                logger.info(
                    f"Download ({worker.id}) A separate YouTube video file was created because the "
                    f"article setting is enabled: {output.name}"
                )
            else:
                logger.info(
                    f"Download ({worker.id}) Saved embedded {provider_label(embed.provider)} media separately: "
                    f"{output.name}"
                )
            reported.append({"url": embed.url, "path": str(output), "parent_id": worker.id})
    if reported:
        worker.signals.article_media_saved.emit(reported)
    return saved
