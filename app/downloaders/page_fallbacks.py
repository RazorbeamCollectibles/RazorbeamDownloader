from __future__ import annotations

import html
import json
import re
import secrets
import string
import time
import urllib.parse
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from cancellation_runtime import run_ytdlp_download
from downloaders.filename import (
    get_unique_path,
    release_reserved_output_path,
    reserve_unique_output_path,
    sanitize_filename_core,
)
from filename_rules import apply_date_format, basic_utc_filename
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session, curl_requests
from media_decode import decode_media_url_candidates, unpack_packed_js_blocks
from runtime_support import apply_yt_dlp_resume_policy
from tool_paths import installed_or_system_tool
from url_rules import is_vidara_url
from utils import TreeColumn


def strip_emojis(value: str) -> str:
    return ''.join(ch for ch in value if ord(ch) < 0x10000)


PLAYER_MEDIA_EXTENSIONS = ("m3u8", "mpd", "mp4", "webm", "m4v", "flv")
SIGNED_MEDIA_HOSTS = ("d0000d.com", "playmogo.com")


def _signed_media_endpoint(page: str) -> str | None:
    match = re.search(r"/pass_md5/[^'\"\s)]+", str(page or ""), re.I)
    return html.unescape(match.group(0)).replace("\\/", "/") if match else None


def _build_signed_media_url(
    media_prefix: str,
    endpoint: str,
    *,
    nonce: str | None = None,
    expiry_ms: int | None = None,
) -> str:
    prefix = str(media_prefix or "").strip()
    if not prefix.lower().startswith(("http://", "https://")):
        return ""
    token = urllib.parse.unquote(str(endpoint or "").rstrip("/").rsplit("/", 1)[-1])
    if not token:
        return ""
    nonce = nonce or "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))
    expiry_ms = int(expiry_ms if expiry_ms is not None else time.time() * 1000)
    separator = "&" if "?" in prefix else "?"
    return f"{prefix}{nonce}{separator}token={urllib.parse.quote(token, safe='')}&expiry={expiry_ms}"


def _signed_media_title(page: str, page_url: str) -> str:
    match = re.search(r"<title>\s*(.*?)\s*</title>", str(page or ""), re.I | re.S)
    title = html.unescape(match.group(1)).strip() if match else ""
    title = re.sub(r"^\s*Watch\s+", "", title, flags=re.I)
    title = re.sub(r"\s*[-|]\s*(?:DoodStream|Dood|PlayMogo).*?$", "", title, flags=re.I)
    title = re.sub(r"\s+", " ", title).strip()
    if not title or title.casefold() in {"doodstream", "dood", "playmogo", "video"}:
        parts = [part for part in urlparse(page_url).path.split("/") if part]
        title = parts[-1] if parts else "video"
    return sanitize_filename_core(title, fallback="video")


def _download_signed_media_host(worker, logger, session, page_url: str, page: str) -> bool:
    endpoint = _signed_media_endpoint(page)
    if not endpoint:
        return False

    endpoint_url = urllib.parse.urljoin(page_url, endpoint)
    endpoint_headers = chrome_media_headers(page_url)
    endpoint_headers["X-Requested-With"] = "XMLHttpRequest"
    response = session.get(endpoint_url, headers=endpoint_headers, timeout=20)
    if response.status_code != 200:
        return False
    media_url = _build_signed_media_url(response.text, endpoint)
    if not media_url:
        return False

    media_headers = chrome_media_headers(page_url)
    media_headers.update({
        "Sec-Fetch-Dest": "video",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "cross-site",
    })
    media_response = session.get(media_url, headers=media_headers, stream=True, timeout=(15, 120))
    output_path = None
    temp_path = None
    try:
        content_type = str(media_response.headers.get("Content-Type") or "").lower()
        if media_response.status_code not in (200, 206):
            return False
        if "text/html" in content_type or content_type.startswith("image/"):
            return False

        extension = ".webm" if "webm" in content_type else ".mp4"
        title = _signed_media_title(page, page_url)
        limit = max(25, min(180, int(worker.config.get("general", {}).get("filename_character_limit", 100))))
        if len(title) > limit:
            title = title[: max(1, limit - 3)].rstrip() + "..."
        filename_core = apply_date_format(title, worker.config.get("general", {}).get("date_format", 0))
        output_dir = Path(worker.path)
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = reserve_unique_output_path(output_dir, filename_core + extension)
        temp_path = output_path.with_name(output_path.name + f".{basic_utc_filename()}.part")

        total_size = int(media_response.headers.get("Content-Length") or 0)
        content_range = str(media_response.headers.get("Content-Range") or "")
        range_total = re.search(r"/(\d+)$", content_range)
        if range_total:
            total_size = int(range_total.group(1))
        downloaded_size = 0
        logger.info(f"Download ({worker.id}) Redirected video host accepted. Downloading media.")
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        with temp_path.open("wb") as output:
            for chunk in media_response.iter_content(chunk_size=1024 * 256):
                if worker._stop:
                    raise InterruptedError("User cancelled download.")
                if not chunk:
                    continue
                output.write(chunk)
                downloaded_size += len(chunk)
                percent = f"{min(100.0, downloaded_size / total_size * 100):.1f}%" if total_size else "N/A"
                worker.signals.progress.emit(worker.item, [
                    (TreeColumn.SIZE, worker._format_file_size(downloaded_size)),
                    (TreeColumn.PROGRESS, percent),
                ])

        temp_path.replace(output_path)
        worker._created_files.append(output_path)
        worker._last_saved_path = output_path
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.SIZE, worker._format_file_size(output_path.stat().st_size)),
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "\u2705"),
        ])
        logger.info(f"Download ({worker.id}) Redirected video host download succeeded.")
        return True
    finally:
        media_response.close()
        if temp_path is not None and temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        release_reserved_output_path(output_path)


def _player_media_candidate_key(url: str) -> tuple[int, int, int, int]:
    lower = url.lower()
    quality_match = re.search(r"(?<!\d)(\d{3,4})p(?!\d)", lower)
    quality = int(quality_match.group(1)) if quality_match else 0
    streaming_bonus = 2 if ".m3u8" in lower else 1 if ".mpd" in lower else 0
    mp4_bonus = 1 if ".mp4" in lower else 0
    penalty = 1 if any(word in lower for word in ("thumb", "thumbnail", "sprite", "preview", "trailer", "vast", "ads.")) else 0
    return (-penalty, streaming_bonus, quality, mp4_bonus + len(url))


def _extract_player_media_urls(page: str, base_url: str) -> list[str]:
    scripts = [html.unescape(page).replace("\\/", "/"), *unpack_packed_js_blocks(page)]
    media_urls: list[str] = []
    extension_pattern = "|".join(PLAYER_MEDIA_EXTENSIONS)
    marker_pattern = re.compile(r"\b(?:new\s+)?(?:DPlayer|Artplayer)\b|artplayer-plugin-(?:hls|dash)|dplayer", re.I)
    url_pattern = re.compile(
        rf"""(?:url|src|file)\s*:\s*['\"]([^'\"]+?\.(?:{extension_pattern})(?:\?[^'\"]*)?)['\"]""",
        re.I,
    )
    absolute_pattern = re.compile(rf"https?://[^\"'<> ]+?\.(?:{extension_pattern})(?:\?[^\"'<> ]*)?", re.I)
    source_pattern = re.compile(
        rf"""<source\b[^>]+src=['\"]([^'\"]+?\.(?:{extension_pattern})(?:\?[^'\"]*)?)['\"][^>]*>""",
        re.I,
    )

    for script in scripts:
        if not marker_pattern.search(script):
            continue
        for match in url_pattern.finditer(script):
            media_urls.append(urllib.parse.urljoin(base_url, html.unescape(match.group(1)).strip()))
        for match in source_pattern.finditer(script):
            media_urls.append(urllib.parse.urljoin(base_url, html.unescape(match.group(1)).strip()))
        for match in absolute_pattern.finditer(script):
            media_urls.append(html.unescape(match.group(0)).rstrip(").,;"))
        for encoded_match in re.finditer(r"""(?:url|src|file)\s*:\s*['\"]([^'\"]{12,2000})['\"]""", script, re.I):
            for decoded_url in decode_media_url_candidates(encoded_match.group(1), PLAYER_MEDIA_EXTENSIONS):
                media_urls.append(decoded_url)

    deduped = list(dict.fromkeys(media_urls))
    return [
        url for url in deduped
        if not any(word in url.lower() for word in ("thumbnail", "sprite", "preview", "trailer", "vast", "ads."))
    ]


def download_video_map(worker, logger, silent_if_unavailable: bool = False) -> bool:
    self = worker
    """Fallback for pages that expose a hidden post-id to media-path map."""
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for video map fallback: {e}")
        return False

    try:
        page_headers = chrome_html_headers(self.link)
        cookie_jar = add_browser_cookie_header(page_headers, self.config, self.link, worker_id=self.id, purpose="video map fallback")
        session = chrome_session()
        response = session.get(self.link, headers=page_headers, timeout=20)
        response.raise_for_status()
        page = html.unescape(response.text).replace("\\/", "/")

        map_match = re.search(r"data-vnfo=(['\"])(.*?)\1", page, re.I | re.S)
        if not map_match:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Video map method failed: hidden media map not found.")
            return False

        try:
            video_map = json.loads(html.unescape(map_match.group(2)).replace("\\/", "/"))
        except Exception:
            video_map = json.loads(html.unescape(map_match.group(2)))
        if not isinstance(video_map, dict) or not video_map:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Video map method failed: hidden media map was empty.")
            return False

        post_id = None
        post_match = re.search(r"data-postid=['\"]([^'\"]+)['\"]", page, re.I)
        if post_match:
            post_id = post_match.group(1)
        if not post_id:
            url_match = re.search(r"/post/([^/?#]+?)(?:\.html)?(?:[?#/]|$)", self.link, re.I)
            if url_match:
                post_id = url_match.group(1)

        media_path = video_map.get(post_id) if post_id else None
        if not media_path:
            post_id, media_path = next(iter(video_map.items()))
        media_url = urllib.parse.urljoin(self.link, str(media_path))

        cjs_match = re.search(r"\$\.post\(\s*['\"]([^'\"]*cjs\.php)['\"]\s*,\s*\{(.*?)\}", page, re.I | re.S)
        if cjs_match:
            payload_block = cjs_match.group(2)
            payload = {}
            for key in ("pid", "aid", "ut", "cipid"):
                value_match = re.search(rf"\b{key}\s*:\s*['\"]([^'\"]+)['\"]", payload_block, re.I)
                if value_match:
                    payload[key] = value_match.group(1)
            if payload:
                unlock_url = urllib.parse.urljoin(self.link, cjs_match.group(1))
                unlock_headers = dict(page_headers)
                origin = f"{urlparse(self.link).scheme}://{urlparse(self.link).netloc}"
                unlock_headers.update({
                    "Accept": "*/*",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "Origin": origin,
                    "X-Requested-With": "XMLHttpRequest",
                })
                logger.info(f"Download ({self.id}) Video map detected. Posting playback unlock request.")
                unlock_response = session.post(unlock_url, data=payload, headers=unlock_headers, timeout=20)
                if unlock_response.status_code >= 400:
                    raise Exception(f"playback unlock returned HTTP status {unlock_response.status_code}")

        title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
        title = html.unescape(title_match.group(1)).strip() if title_match else (post_id or "video")
        title = re.sub(r"\s+#.*$", "", title, flags=re.S).strip()
        title = re.sub(r"\s+on\s+the\s+[^()]+$", "", title, flags=re.I | re.S).strip()
        title = re.sub(r"\s+-\s+\[\d+:\d+(?::\d+)?\].*$", "", title, flags=re.S).strip()
        title = re.sub(r"\s+", " ", title).strip() or (post_id or "video")
        filename_core = re.sub(r'[\\/*?:"<>|]', "", title).strip().rstrip(".") or "video"

        date_format = self.config["general"].get("date_format", 0)
        if date_format != 2:
            import datetime
            date_str = datetime.date.today().strftime("%Y-%m-%d")
            if date_format == 0:
                filename_core = f"{filename_core} - {date_str}"
            elif date_format == 1:
                filename_core = f"{date_str} - {filename_core}"

        out_dir = Path(self.path)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = get_unique_path(out_dir, f"{filename_core}.mp4")

        media_headers = dict(page_headers)
        media_headers.update({
            "Accept": "*/*",
            "Referer": self.link,
            "Sec-Fetch-Dest": "video",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "same-origin",
        })
        if cookie_jar is not None:
            try:
                fresh_cookie_header = cookie_jar.get_cookie_header(media_url)
                if fresh_cookie_header:
                    media_headers["Cookie"] = fresh_cookie_header
            except Exception:
                pass

        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        logger.info(f"Download ({self.id}) Hidden video map media path detected. Downloading mapped video.")
        media_response = session.get(media_url, headers=media_headers, stream=True, timeout=30)
        try:
            content_type = (media_response.headers.get("Content-Type") or "").lower()
            if media_response.status_code not in (200, 206):
                raise Exception(f"HTTP status {media_response.status_code}")
            if "html" in content_type or "image" in content_type:
                raise Exception(f"Rejected non-video response: {content_type or 'unknown content type'}")

            total_size = int(media_response.headers.get("Content-Length") or 0)
            downloaded_size = 0
            start_time = time.time()
            with open(out_path, "wb") as out_file:
                for chunk in media_response.iter_content(chunk_size=1024 * 256):
                    if self._stop:
                        raise Exception("User cancelled download.")
                    if not chunk:
                        continue
                    out_file.write(chunk)
                    downloaded_size += len(chunk)
                    percent_str = f"{downloaded_size / total_size * 100:.1f}%" if total_size else "N/A"
                    elapsed = time.time() - start_time
                    speed = downloaded_size / elapsed if elapsed > 0 else 0
                    size_str = self._format_file_size(downloaded_size)
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.SIZE, size_str),
                        (TreeColumn.PROGRESS, percent_str),
                    ])
        finally:
            media_response.close()

        self._created_files.append(out_path)
        self._last_saved_path = out_path
        self.signals.progress.emit(self.item, [
            (TreeColumn.SIZE, self._format_file_size(out_path.stat().st_size)),
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "\u2705"),
        ])
        logger.info(f"Download ({self.id}) Video map fallback succeeded.")
        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u26a0\ufe0f"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) Video map fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False



def download_video_host_link(worker, logger, silent_if_unavailable: bool = False) -> bool:
    self = worker
    """Fallback for wrapper pages that link out to the real video host."""
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for video host unwrap fallback: {e}")
        return False

    try:
        supported_hosts = (
            "vidara.so",
            "lulustream.com",
            "luluvdo.com",
            "doodstream.com",
            "myvidplay.com",
            *SIGNED_MEDIA_HOSTS,
        )
        current_host = urlparse(self.link).netloc.lower().removeprefix("www.")
        headers = chrome_html_headers(self.link)
        add_browser_cookie_header(headers, self.config, self.link, worker_id=self.id, purpose="video host unwrap fallback")
        session = chrome_session()
        response = session.get(self.link, headers=headers, timeout=20)
        response.raise_for_status()
        resolved_url = str(response.url)
        resolved_host = urlparse(resolved_url).netloc.lower().removeprefix("www.")
        page = html.unescape(response.text).replace("\\/", "/")

        if current_host in SIGNED_MEDIA_HOSTS or resolved_host in SIGNED_MEDIA_HOSTS:
            if _download_signed_media_host(self, logger, session, resolved_url, page):
                return True
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Redirected video host method failed: signed media request unavailable.")
            return False

        host_links = []
        host_pattern = (
            r"https?://(?:www\.)?"
            r"(?:vidara\.so|lulustream\.com|luluvdo\.com|doodstream\.com|myvidplay\.com|d0000d\.com|playmogo\.com)"
            r"/[^\"'<> \r\n]+"
        )
        for match in re.finditer(host_pattern, page, re.I):
            link = html.unescape(match.group(0)).rstrip(").,;")
            parsed_link = urlparse(link)
            link_host = parsed_link.netloc.lower().removeprefix("www.")
            if link_host in supported_hosts and link.rstrip("/") != self.link.rstrip("/"):
                host_links.append(link)
        host_links = list(dict.fromkeys(host_links))
        if not host_links:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Video host unwrap method failed: no supported host link found.")
            return False

        original_link = self.link
        try:
            for host_link in host_links:
                if self._stop:
                    return False
                try:
                    logger.info(f"Download ({self.id}) Wrapper page exposed video host link. Trying host downloader.")
                    self.link = host_link
                    host_headers = chrome_html_headers(original_link)
                    host_response = session.get(host_link, headers=host_headers, timeout=20)
                    host_response.raise_for_status()
                    resolved_host_url = str(host_response.url)
                    resolved_host_name = urlparse(resolved_host_url).netloc.lower().removeprefix("www.")
                    if resolved_host_name in SIGNED_MEDIA_HOSTS and _download_signed_media_host(
                        self,
                        logger,
                        session,
                        resolved_host_url,
                        html.unescape(host_response.text).replace("\\/", "/"),
                    ):
                        return True
                    if is_vidara_url(host_link) and self._download_vidara_stream(silent_if_unavailable=True):
                        return True
                    if self._download_page_mp4(silent_if_unavailable=True):
                        return True
                    if self._download_encoded_hls(silent_if_unavailable=True):
                        return True
                    if self._download_ajax_reversebuffer(silent_if_unavailable=True):
                        return True
                    if self._download_kvs_obfuscated(silent_if_unavailable=True):
                        return True
                except Exception as candidate_error:
                    if self._stop:
                        return False
                    self._note_403(candidate_error)
                    logger.info(
                        f"Download ({self.id}) Video host candidate failed; trying the next candidate: "
                        f"{candidate_error!r}"
                    )
        finally:
            self.link = original_link

        return False

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u26a0\ufe0f"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) Video host unwrap fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False



def download_vidara_stream(worker, logger, worker_logger_cls, silent_if_unavailable: bool = False) -> bool:
    self = worker
    """Download Vidara videos by asking the embed page's stream API for its HLS URL."""
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for Vidara fallback: {e}")
        return False

    try:
        parsed = urlparse(self.link)
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) < 2 or parts[0].lower() not in ("v", "e"):
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Vidara method failed: filecode not found in URL.")
            return False

        filecode = parts[1]
        view_url = f"https://vidara.so/v/{filecode}"
        embed_url = f"https://vidara.so/e/{filecode}"
        headers = chrome_html_headers(view_url)
        session = chrome_session()
        embed_response = session.get(embed_url, headers=headers, timeout=20)
        embed_response.raise_for_status()
        page = embed_response.text

        api_headers = dict(headers)
        api_headers.update({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": "https://vidara.so",
            "Referer": embed_url,
        })
        logger.info(f"Download ({self.id}) Vidara embed detected. Requesting stream API.")
        api_response = session.post(
            "https://vidara.so/api/stream",
            headers=api_headers,
            json={"filecode": filecode, "device": "web"},
            timeout=20,
        )
        api_response.raise_for_status()
        data = api_response.json()
        hls_url = data.get("streaming_url")
        if not hls_url:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Vidara method failed: stream API returned no HLS URL.")
            return False

        title = data.get("title") or ""
        if not title:
            title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
            title = html.unescape(title_match.group(1)).strip() if title_match else filecode
        title = re.sub(r"^\s*Watch\s+", "", title, flags=re.I)
        title = re.sub(r"\s+", " ", title).strip() or filecode
        filename_core = re.sub(r'[\\/*?:"<>|]', "", title).strip().rstrip(".") or filecode

        date_format = self.config["general"].get("date_format", 0)
        if date_format != 2:
            import datetime
            date_str = datetime.date.today().strftime("%Y-%m-%d")
            if date_format == 0:
                filename_core = f"{filename_core} - {date_str}"
            elif date_format == 1:
                filename_core = f"{date_str} - {filename_core}"

        out_dir = Path(self.path)
        out_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(out_dir / f"{filename_core}.%(ext)s")
        before_files = set(out_dir.glob(f"{filename_core}.*"))
        ydl_headers = {
            "User-Agent": headers["User-Agent"],
            "Referer": embed_url,
            "Origin": "https://vidara.so",
        }
        ydl_opts = apply_yt_dlp_resume_policy({
            "outtmpl": {"default": outtmpl},
            "logger": worker_logger_cls(self.signals, self.item, self.id, self),
            "progress_hooks": [self.progress_hook],
            "noprogress": True,
            "quiet": True,
            "warn_when_outdated": False,
            "http_headers": ydl_headers,
        })
        ffmpeg_exe = installed_or_system_tool("ffmpeg")
        if ffmpeg_exe:
            ydl_opts["ffmpeg_location"] = ffmpeg_exe

        previous_title_override = self._display_title_override
        self._display_title_override = title
        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        logger.info(f"Download ({self.id}) Vidara stream URL detected. Downloading HLS.")
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                run_ytdlp_download(self, ydl, [hls_url])
        finally:
            self._display_title_override = previous_title_override

        new_files = [path for path in out_dir.glob(f"{filename_core}.*") if path not in before_files and path.is_file()]
        if not new_files:
            new_files = [path for path in out_dir.glob(f"{filename_core}.*") if path.is_file()]
        if new_files:
            self._last_saved_path = max(new_files, key=lambda path: path.stat().st_mtime)
            self._created_files.append(self._last_saved_path)
        self.signals.progress.emit(self.item, [(TreeColumn.TITLE, title)])
        logger.info(f"Download ({self.id}) Vidara stream fallback succeeded.")
        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u26a0\ufe0f"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) Vidara stream fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False



def download_dplayer_artplayer_sources(worker, logger, worker_logger_cls, silent_if_unavailable: bool = False) -> bool:
    self = worker
    """Fallback for DPlayer and ArtPlayer pages that expose video.url or quality URLs."""
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) DPlayer/ArtPlayer fallback unavailable: curl-cffi unavailable: {e}")
        return False

    try:
        headers = chrome_html_headers(self.link)
        add_browser_cookie_header(headers, self.config, self.link, worker_id=self.id, purpose="DPlayer/ArtPlayer fallback")
        session = chrome_session()
        response = session.get(self.link, headers=headers, timeout=20)
        response.raise_for_status()
        page = html.unescape(response.text).replace("\\/", "/")
        if not re.search(r"\b(?:new\s+)?(?:DPlayer|Artplayer)\b|artplayer-plugin-(?:hls|dash)|dplayer", page, re.I):
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) DPlayer/ArtPlayer method failed: player markers not found.")
            return False

        media_urls = _extract_player_media_urls(page, self.link)
        if not media_urls:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) DPlayer/ArtPlayer method failed: media source not found.")
            return False

        title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
        title = html.unescape(title_match.group(1)).strip() if title_match else "video"
        title = re.sub(r"\s+on\s+[^-]+$", "", title, flags=re.I)
        title = re.sub(r"^\s*Watch\s+", "", title, flags=re.I)
        title = re.sub(r"\s+", " ", title).strip() or "video"
        filename_core = re.sub(r'[\\/*?:"<>|]', "", title).strip().rstrip(".") or "video"

        date_format = self.config["general"].get("date_format", 0)
        if date_format != 2:
            import datetime
            date_str = datetime.date.today().strftime("%Y-%m-%d")
            if date_format == 0:
                filename_core = f"{filename_core} - {date_str}"
            elif date_format == 1:
                filename_core = f"{date_str} - {filename_core}"

        media_url = sorted(media_urls, key=_player_media_candidate_key, reverse=True)[0]
        out_dir = Path(self.path)
        out_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(out_dir / f"{filename_core}.%(ext)s")
        before_files = set(out_dir.glob(f"{filename_core}.*"))
        ydl_headers = {
            "User-Agent": headers["User-Agent"],
            "Referer": self.link,
        }
        ydl_opts = apply_yt_dlp_resume_policy({
            "outtmpl": {"default": outtmpl},
            "logger": worker_logger_cls(self.signals, self.item, self.id, self),
            "progress_hooks": [self.progress_hook],
            "noprogress": True,
            "quiet": True,
            "warn_when_outdated": False,
            "http_headers": ydl_headers,
        })
        ffmpeg_exe = installed_or_system_tool("ffmpeg")
        if ffmpeg_exe:
            ydl_opts["ffmpeg_location"] = ffmpeg_exe

        previous_title_override = self._display_title_override
        self._display_title_override = title
        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        logger.info(f"Download ({self.id}) DPlayer/ArtPlayer media source detected. Downloading player source.")
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                run_ytdlp_download(self, ydl, [media_url])
        finally:
            self._display_title_override = previous_title_override

        new_files = [path for path in out_dir.glob(f"{filename_core}.*") if path not in before_files and path.is_file()]
        if not new_files:
            new_files = [path for path in out_dir.glob(f"{filename_core}.*") if path.is_file()]
        if new_files:
            self._last_saved_path = max(new_files, key=lambda path: path.stat().st_mtime)
            self._created_files.append(self._last_saved_path)
        self.signals.progress.emit(self.item, [(TreeColumn.TITLE, title)])
        logger.info(f"Download ({self.id}) DPlayer/ArtPlayer fallback succeeded.")
        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u26a0\ufe0f")])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) DPlayer/ArtPlayer fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
        return False


def download_jwplayer_sources(worker, logger, silent_if_unavailable: bool = False) -> bool:
    self = worker
    """Fallback for ordinary JWPlayer pages that expose MP4/HLS sources in page JS."""
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for JWPlayer fallback: {e}")
        return False

    try:
        headers = chrome_html_headers(self.link)
        add_browser_cookie_header(headers, self.config, self.link, worker_id=self.id, purpose="JWPlayer fallback")
        session = chrome_session()
        response = session.get(self.link, headers=headers, timeout=20)
        response.raise_for_status()
        page = html.unescape(response.text).replace("\\/", "/")
        scripts = [page, *unpack_packed_js_blocks(page)]
        if not any("jwplayer" in script.lower() or ".setup(" in script.lower() for script in scripts):
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) JWPlayer method failed: player markers not found.")
            return False

        media_urls = []
        for script in scripts:
            for match in re.finditer(
                r"""(?:file|src|source|streaming_url)\s*[:=]\s*['"]([^'"]+\.(?:m3u8|mp4)(?:\?[^'"]*)?)['"]""",
                script,
                re.I,
            ):
                media_urls.append(urllib.parse.urljoin(self.link, html.unescape(match.group(1)).strip()))
            for match in re.finditer(r"""https?://[^"'<> ]+\.(?:m3u8|mp4)(?:\?[^"'<> ]*)?""", script, re.I):
                media_urls.append(html.unescape(match.group(0)).rstrip(").,;"))
            for encoded_match in re.finditer(
                r"""(?:file|src|source|streaming_url)\s*[:=]\s*['"]([^'"]{12,2000})['"]""",
                script,
                re.I,
            ):
                for decoded_url in decode_media_url_candidates(encoded_match.group(1), ("m3u8", "mp4")):
                    media_urls.append(decoded_url)

        media_urls = list(dict.fromkeys(media_urls))
        media_urls = [
            url for url in media_urls
            if not any(word in url.lower() for word in ("thumbnail", "sprite", "preview", "vast", "ads."))
        ]
        if not media_urls:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) JWPlayer method failed: media source not found.")
            return False

        title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
        title = html.unescape(title_match.group(1)).strip() if title_match else "video"
        title = re.sub(r"\s+on\s+[^-]+$", "", title, flags=re.I)
        title = re.sub(r"^\s*Watch\s+", "", title, flags=re.I)
        title = re.sub(r"\s+", " ", title).strip() or "video"
        filename_core = re.sub(r'[\\/*?:"<>|]', "", title).strip().rstrip(".") or "video"

        date_format = self.config["general"].get("date_format", 0)
        if date_format != 2:
            import datetime
            date_str = datetime.date.today().strftime("%Y-%m-%d")
            if date_format == 0:
                filename_core = f"{filename_core} - {date_str}"
            elif date_format == 1:
                filename_core = f"{date_str} - {filename_core}"

        def candidate_key(url: str) -> tuple[int, int, int]:
            lower = url.lower()
            quality_match = re.search(r"(?<!\d)(\d{3,4})p(?!\d)", lower)
            quality = int(quality_match.group(1)) if quality_match else 0
            hls_bonus = 1 if ".m3u8" in lower else 0
            return (hls_bonus, quality, len(url))

        media_url = sorted(media_urls, key=candidate_key, reverse=True)[0]
        out_dir = Path(self.path)
        out_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(out_dir / f"{filename_core}.%(ext)s")
        before_files = set(out_dir.glob(f"{filename_core}.*"))
        ydl_headers = {
            "User-Agent": headers["User-Agent"],
            "Referer": self.link,
        }
        ydl_opts = apply_yt_dlp_resume_policy({
            "outtmpl": {"default": outtmpl},
            "logger": worker_logger_cls(self.signals, self.item, self.id, self),
            "progress_hooks": [self.progress_hook],
            "noprogress": True,
            "quiet": True,
            "warn_when_outdated": False,
            "http_headers": ydl_headers,
        })
        ffmpeg_exe = installed_or_system_tool("ffmpeg")
        if ffmpeg_exe:
            ydl_opts["ffmpeg_location"] = ffmpeg_exe

        previous_title_override = self._display_title_override
        self._display_title_override = title
        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        logger.info(f"Download ({self.id}) JWPlayer media source detected. Downloading player source.")
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                run_ytdlp_download(self, ydl, [media_url])
        finally:
            self._display_title_override = previous_title_override

        new_files = [path for path in out_dir.glob(f"{filename_core}.*") if path not in before_files and path.is_file()]
        if not new_files:
            new_files = [path for path in out_dir.glob(f"{filename_core}.*") if path.is_file()]
        if new_files:
            self._last_saved_path = max(new_files, key=lambda path: path.stat().st_mtime)
            self._created_files.append(self._last_saved_path)
        self.signals.progress.emit(self.item, [(TreeColumn.TITLE, title)])
        logger.info(f"Download ({self.id}) JWPlayer fallback succeeded.")
        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⚠️"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) JWPlayer fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
        ])
        return False
