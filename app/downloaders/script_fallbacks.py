from __future__ import annotations

import html
import json
import re
import subprocess
import time
import urllib.parse
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from cancellation_runtime import run_ytdlp_download, sleep_interruptibly
from downloaders.filename import get_unique_path, reserve_unique_output_path, sanitize_filename_core
from filename_rules import apply_date_format, basic_utc_filename
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session, curl_requests
from kvs import real_url as kvs_real_url
from media_decode import decode_media_url_candidates, iter_string_values, normalize_hls_url, unpack_packed_js_blocks
from tool_paths import installed_or_system_tool, tool_or_name
from utils import TreeColumn


def strip_emojis(value: str) -> str:
    return ''.join(ch for ch in value if ord(ch) < 0x10000)


def download_kvs_obfuscated(worker, logger, worker_logger_cls, silent_if_unavailable: bool = False) -> bool:
    self = worker
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for KVS fallback: {e}")
        return False

    try:
        page_headers = chrome_html_headers(self.link)
        cookie_jar = add_browser_cookie_header(page_headers, self.config, self.link, worker_id=self.id, purpose="KVS fallback")
        session = chrome_session()
        response = session.get(
            self.link,
            headers=page_headers,
            timeout=20,
        )
        response.raise_for_status()
        page = response.text

        license_match = re.search(r"license_code\s*:\s*'([^']+)'", page)
        license_code = html.unescape(license_match.group(1)) if license_match else ""
        if not license_code:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) KVS fallback unavailable: license_code not found.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            return False

        title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
        title = html.unescape(title_match.group(1)).strip() if title_match else "video"
        title = re.sub(r"^Watch online\s+", "", title, flags=re.I)
        title = re.sub(r"\s+on\s+[^-]+$", "", title, flags=re.I)
        title = re.sub(r"\s+", " ", title).strip() or "video"

        candidates = []
        player_url_match = re.search(r"video_url\s*:\s*'([^']+)'", page)
        if player_url_match and license_code:
            player_url = html.unescape(player_url_match.group(1))
            real_url = kvs_real_url(player_url, license_code)
            if real_url != player_url:
                logger.info(f"Download ({self.id}) Decoy URL detected. Implementing KVS license-code workaround.")
            candidates.append(real_url)

        for match in re.finditer(r'https?://[^"\'<> ]+/get_file/[^"\'<> ]+?\.mp4/', page):
            video_url = html.unescape(match.group(0))
            if "_preview" in video_url.lower() or "screenshots" in video_url.lower():
                continue
            if video_url.startswith("function/0/") and license_code:
                real_url = kvs_real_url(video_url, license_code)
                if real_url != video_url:
                    logger.info(f"Download ({self.id}) Decoy URL detected. Implementing KVS license-code workaround.")
                video_url = real_url
            candidates.append(video_url)

        if not candidates:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) KVS fallback unavailable: page did not expose an MP4 URL.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            return False

        def quality_key(video_url: str) -> tuple[int, int]:
            quality = 0
            quality_match = re.search(r"_(\d+)p\.mp4", video_url)
            if quality_match:
                quality = int(quality_match.group(1))
            return (quality, len(video_url))

        filename_core = re.sub(r'[\\/*?:"<>|]', "", title).strip().rstrip(".")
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

        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, "0%"),
        ])

        download_error = None
        for video_url in sorted(set(candidates), key=quality_key, reverse=True):
            try:
                video_headers = dict(page_headers)
                cookie_header = video_headers.get("Cookie")
                if cookie_jar is not None:
                    try:
                        fresh_cookie_header = cookie_jar.get_cookie_header(video_url)
                        if fresh_cookie_header:
                            cookie_header = fresh_cookie_header
                    except Exception:
                        pass
                if cookie_header:
                    video_headers["Cookie"] = cookie_header

                video_response = session.get(
                    video_url,
                    headers=video_headers,
                    stream=True,
                    timeout=30,
                )
                try:
                    content_type = (video_response.headers.get("Content-Type") or "").lower()
                    if video_response.status_code != 200:
                        raise Exception(f"HTTP status {video_response.status_code}")
                    if "html" in content_type or "image/gif" in content_type:
                        raise Exception(f"Rejected non-video response: {content_type or 'unknown content type'}")

                    total_size = int(video_response.headers.get("Content-Length") or 0)
                    downloaded_size = 0
                    start_time = time.time()

                    with open(out_path, "wb") as out_file:
                        for chunk in video_response.iter_content(chunk_size=1024 * 256):
                            if self._stop:
                                raise Exception("User cancelled download.")
                            if not chunk:
                                continue
                            out_file.write(chunk)
                            downloaded_size += len(chunk)

                            percent_str = (
                                f"{downloaded_size / total_size * 100:.1f}%"
                                if total_size > 0 else "N/A"
                            )
                            elapsed = time.time() - start_time
                            speed = downloaded_size / elapsed if elapsed > 0 else 0
                            speed_str = f"{speed / 1_000_000:.2f} MB/s" if speed else "N/A"
                            size_str = (
                                f"{total_size / 1000:.2f} KB"
                                if 0 < total_size < 1_000_000
                                else f"{total_size / 1_000_000:.2f} MB"
                                if total_size > 0 else "N/A"
                            )

                            self.signals.progress.emit(self.item, [
                                (TreeColumn.SIZE, size_str),
                                (TreeColumn.PROGRESS, percent_str),
                                (TreeColumn.SPEED, speed_str),
                            ])
                finally:
                    video_response.close()

                download_error = None
                break
            except Exception as e:
                download_error = e
                try:
                    if out_path.exists() and out_path.stat().st_size < 1024 * 1024:
                        out_path.unlink()
                except Exception:
                    pass
                logger.info(f"Download ({self.id}) Candidate URL rejected ({e}). Continuing with next available candidate.")

        if download_error is not None:
            raise download_error

        self._created_files.append(out_path)
        self._last_saved_path = out_path
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "✅"),
            (TreeColumn.SPEED, "-"),
        ])
        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⚠️"),
                (TreeColumn.SPEED, "-"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) KVS fallback download failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
            (TreeColumn.SPEED, "-"),
        ])
        return False



def download_ajax_reversebuffer(worker, logger, worker_logger_cls, silent_if_unavailable: bool = False) -> bool:
    self = worker
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for AJAX player fallback: {e}")
        return False

    try:
        page_headers = chrome_html_headers(self.link)
        session = chrome_session()
        response = session.get(self.link, headers=page_headers, timeout=20)
        response.raise_for_status()
        page = response.text
        scripts = [page, *unpack_packed_js_blocks(page)]

        player_calls = []
        for script in scripts:
            for match in re.finditer(
                r"multiShowPlayer\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)",
                script,
                re.I,
            ):
                player_calls.append((html.unescape(match.group(1)), html.unescape(match.group(2))))
        player_calls = list(dict.fromkeys(player_calls))
        if not player_calls:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) AJAX player fallback unavailable: player token not found.")
            return False

        parsed = urlparse(self.link)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        media_urls = []
        ajax_headers = dict(page_headers)
        ajax_headers["X-Requested-With"] = "XMLHttpRequest"
        for player_id, provider in player_calls:
            endpoint = urllib.parse.urljoin(origin, f"/get/player/{provider}/")
            logger.info(f"Download ({self.id}) AJAX player endpoint detected. Requesting provider '{provider}'.")
            player_response = session.post(
                endpoint,
                headers=ajax_headers,
                data={"id": player_id},
                timeout=20,
            )
            if player_response.status_code != 200:
                continue
            for url_match in re.finditer(r"https?://[^\"'<> ]+", player_response.text):
                media_url = html.unescape(url_match.group(0)).rstrip(");,")
                if "reversebuffer" in media_url and ("file.mp4" in media_url or "hls.m3u8" in media_url):
                    media_urls.append(media_url)

        media_urls = list(dict.fromkeys(media_urls))
        if not media_urls:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) AJAX player fallback unavailable: reversebuffer media URL not found.")
            return False

        title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
        title = html.unescape(title_match.group(1)).strip() if title_match else "video"
        title = re.sub(r"\s*\|\s*[^|]+$", "", title)
        title = re.sub(r"\s+on\s+[^-]+$", "", title, flags=re.I)
        title = re.sub(r"\s+", " ", title).strip() or "video"
        filename_core = re.sub(r'[\\/*?:"<>|]', "", title).strip().rstrip(".")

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

        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, "0%"),
        ])

        download_error = None
        for media_url in [url for url in media_urls if "file.mp4" in url] + [url for url in media_urls if "file.mp4" not in url]:
            try:
                media_headers = dict(page_headers)
                media_response = session.get(media_url, headers=media_headers, stream=True, timeout=30)
                try:
                    content_type = (media_response.headers.get("Content-Type") or "").lower()
                    if media_response.status_code != 200:
                        raise Exception(f"HTTP status {media_response.status_code}")
                    if "video" not in content_type:
                        raise Exception(f"Rejected non-video response: {content_type or 'unknown content type'}")

                    logger.info(f"Download ({self.id}) Reversebuffer media URL accepted. Downloading MP4.")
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
                            size_str = (
                                f"{total_size / 1000:.2f} KB"
                                if 0 < total_size < 1_000_000
                                else f"{total_size / 1_000_000:.2f} MB"
                                if total_size > 0 else "N/A"
                            )
                            self.signals.progress.emit(self.item, [
                                (TreeColumn.SIZE, size_str),
                                (TreeColumn.PROGRESS, percent_str),
                                (TreeColumn.SPEED, f"{speed / 1_000_000:.2f} MB/s" if speed else "N/A"),
                            ])
                finally:
                    media_response.close()
                download_error = None
                break
            except Exception as e:
                download_error = e
                try:
                    if out_path.exists() and out_path.stat().st_size < 1024 * 1024:
                        out_path.unlink()
                except Exception:
                    pass
                logger.info(f"Download ({self.id}) Reversebuffer candidate rejected ({e}). Continuing with next available candidate.")

        if download_error is not None:
            raise download_error

        self._created_files.append(out_path)
        self._last_saved_path = out_path
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "✅"),
            (TreeColumn.SPEED, "-"),
        ])
        logger.info(f"Download ({self.id}) AJAX reversebuffer fallback succeeded.")
        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⚠️"),
                (TreeColumn.SPEED, "-"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) AJAX reversebuffer fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
            (TreeColumn.SPEED, "-"),
        ])
        return False



def download_hash_embed(worker, logger, worker_logger_cls, silent_if_unavailable: bool = False) -> bool:
    self = worker
    try:
        requests = curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for iframe hash fallback: {e}")
        return False

    try:
        headers = chrome_html_headers(self.link)
        response = requests.get(self.link, headers=headers, impersonate="chrome", timeout=20)
        response.raise_for_status()
        page = html.unescape(response.text)
        embed_urls = []

        patterns = [
            r'<iframe[^>]+src=["\'][^"\']*#([^"\']+)["\']',
            r'<meta[^>]+content=["\'][^"\']*#([^"\']+)["\']',
            r'"embedUrl"\s*:\s*"[^"]*#([^"]+)"',
        ]
        for pattern in patterns:
            for match in re.finditer(pattern, page, re.I):
                fragment = html.unescape(match.group(1)).strip()
                if fragment.startswith(("http://", "https://")):
                    embed_urls.append(fragment)
                elif "." in fragment:
                    embed_urls.append("https://" + fragment.lstrip("/"))

        embed_urls = list(dict.fromkeys(embed_urls))
        if not embed_urls:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Iframe hash method failed: embedded player URL not found.")
            return False

        original_link = self.link
        try:
            for embed_url in embed_urls:
                if self._stop:
                    return False
                logger.info(f"Download ({self.id}) Iframe hash player URL detected. Trying embedded player source.")
                self.link = embed_url
                if self._download_page_mp4(silent_if_unavailable=True):
                    return True
                if self._download_encoded_hls(silent_if_unavailable=True):
                    return True
                if self._download_ajax_reversebuffer(silent_if_unavailable=True):
                    return True
                if self._download_kvs_obfuscated(silent_if_unavailable=True):
                    return True
        finally:
            self.link = original_link

        return False

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⚠️"),
                (TreeColumn.SPEED, "-"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) Iframe hash fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
            (TreeColumn.SPEED, "-"),
        ])
        return False
