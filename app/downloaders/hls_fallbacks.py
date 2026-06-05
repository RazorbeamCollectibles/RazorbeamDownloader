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


def download_encoded_hls(worker, logger, worker_logger_cls, silent_if_unavailable: bool = False) -> bool:
    self = worker
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for HLS fallback: {e}")
        return False

    try:
        headers = chrome_media_headers(self.link)
        headers.update({
            "Connection": "keep-alive",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
            "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not(A)Brand";v="99"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        })
        session = chrome_session()
        response = session.get(self.link, headers=headers, timeout=20)
        response.raise_for_status()
        page = response.text
        cookie_header = "; ".join(f"{cookie.name}={cookie.value}" for cookie in session.cookies.jar)
        if cookie_header:
            headers["Cookie"] = cookie_header

        parsed_self = urlparse(self.link)
        if re.search(r"/[^/]+/video/?$", parsed_self.path):
            video_links = []
            for match in re.finditer(r'data-url="([^"]+/video/\d+)"', page):
                video_links.append(urllib.parse.urljoin(self.link, html.unescape(match.group(1))))
            video_links = list(dict.fromkeys(video_links))
            if not video_links:
                if not silent_if_unavailable:
                    logger.error(f"Download ({self.id}) Encoded HLS batch found no video links.")
                return False

            logger.info(f"Download ({self.id}) Encoded HLS batch detected {len(video_links)} video link(s).")
            original_link = self.link
            completed = 0
            try:
                for index, video_link in enumerate(video_links, start=1):
                    if self._stop:
                        break
                    if index > 1:
                        delay = 8.5
                        logger.info(f"Download ({self.id}) Slow batch mode: waiting {delay:.1f}s before next video.")
                        self.signals.progress.emit(self.item, [
                            (TreeColumn.STATUS, "🐌"),
                            (TreeColumn.BATCH, f"Waiting {delay:.1f}s"),
                        ])
                        sleep_interruptibly(self, delay)
                    logger.info(f"Download ({self.id}) Slow batch mode downloading {index}/{len(video_links)}: {video_link}")
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.STATUS, "🐌"),
                        (TreeColumn.BATCH, f"{index}/{len(video_links)}"),
                    ])
                    self.link = video_link
                    if self._download_encoded_hls(silent_if_unavailable=False):
                        completed += 1
                return completed > 0
            finally:
                self.link = original_link

        current_path = urlparse(self.link).path.rstrip("/")
        if "/photo/" in current_path:
            photo_match = re.search(
                rf'data-url="{re.escape(current_path)}"[^>]+data-src="([^"]+)"',
                page,
                re.S,
            ) or re.search(r'<meta property="og:image" content="([^"]+)"', page, re.I)
            if not photo_match:
                if not silent_if_unavailable:
                    logger.error(f"Download ({self.id}) Photo source not found.")
                return False

            photo_url = html.unescape(photo_match.group(1))
            title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
            title = html.unescape(title_match.group(1)).strip() if title_match else current_path.rsplit("/", 1)[-1]
            title = re.sub(r"\s+on\s+[^-]+$", "", title, flags=re.I)
            title = re.sub(r'[\\/*?:"<>|]', "", re.sub(r"\s+", " ", title)).strip() or "photo"
            suffix = Path(urlparse(photo_url).path).suffix or ".jpg"
            out_dir = Path(self.path)
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = get_unique_path(out_dir, f"{title}{suffix}")

            logger.info(f"Download ({self.id}) Encoded HLS host photo source detected. Downloading image.")
            image_response = session.get(photo_url, headers=headers, stream=True, timeout=30)
            image_response.raise_for_status()
            total_size = int(image_response.headers.get("Content-Length") or 0)
            downloaded_size = 0
            start_time = time.time()
            self.signals.progress.emit(self.item, [
                (TreeColumn.TITLE, title),
                (TreeColumn.STATUS, "⏳"),
                (TreeColumn.PROGRESS, "0%"),
            ])
            with open(out_path, "wb") as out_file:
                for chunk in image_response.iter_content(chunk_size=1024 * 256):
                    if self._stop:
                        raise Exception("User cancelled download.")
                    if not chunk:
                        continue
                    out_file.write(chunk)
                    downloaded_size += len(chunk)
                    percent_str = f"{downloaded_size / total_size * 100:.1f}%" if total_size else "N/A"
                    elapsed = time.time() - start_time
                    speed = downloaded_size / elapsed if elapsed > 0 else 0
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.SIZE, f"{total_size / 1_000_000:.2f} MB" if total_size else "N/A"),
                        (TreeColumn.PROGRESS, percent_str),
                        (TreeColumn.SPEED, f"{speed / 1_000_000:.2f} MB/s" if speed else "N/A"),
                    ])
            self._created_files.append(out_path)
            self._last_saved_path = out_path
            self.signals.progress.emit(self.item, [
                (TreeColumn.PROGRESS, "100%"),
                (TreeColumn.STATUS, "✅"),
                (TreeColumn.SPEED, "-"),
            ])
            logger.info(f"Download ({self.id}) Encoded HLS image fallback succeeded.")
            return True

        encoded_values = []
        data_video = None
        item_match = re.search(
            rf'data-url="{re.escape(current_path)}".*?data-video="([^"]+)"',
            page,
            re.S,
        )
        if item_match:
            data_video = item_match.group(1)
        else:
            fallback_match = re.search(r'data-video="([^"]+)"', page, re.S)
            if fallback_match:
                data_video = fallback_match.group(1)

        if data_video:
            data = json.loads(html.unescape(data_video))
            encoded_values.extend(iter_string_values(data))
        else:
            for match in re.finditer(
                r"""(?:data-video|data-src|data-file|data-hls|source|file|url|src)\s*[:=]\s*['"]([^'"]{12,2000})['"]""",
                page,
                re.I,
            ):
                value = html.unescape(match.group(1)).strip()
                compact = re.sub(r"\s+", "", value)
                if "m3u8" in value.lower() or re.fullmatch(r"[A-Za-z0-9_+/=-]+", compact):
                    encoded_values.append(value)

        hls_candidates = []
        for encoded_value in encoded_values:
            hls_candidates.extend(decode_media_url_candidates(encoded_value, ("m3u8",)))
        hls_candidates = list(dict.fromkeys(hls_candidates))
        hls_url = hls_candidates[0] if hls_candidates else None
        if not hls_url:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) HLS fallback unavailable: decoded playlist URL not found.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            return False
        normalized_hls_url = normalize_hls_url(hls_url)
        if normalized_hls_url != hls_url:
            logger.info(f"Download ({self.id}) Encoded HLS signature cleaned.")
        hls_url = normalized_hls_url

        logger.info(f"Download ({self.id}) Encoded HLS URL detected. Implementing base64-style media decode workaround.")
        playlist_check = session.get(hls_url, headers=headers, timeout=20)
        playlist_text = playlist_check.text.lstrip()
        if not playlist_text.startswith("#EXTM3U"):
            title_match = re.search(r"<title>\s*(.*?)\s*</title>", playlist_check.text, re.I | re.S)
            server_message = (
                html.unescape(title_match.group(1)).strip()
                if title_match else playlist_text[:120].replace("\n", " ")
            )
            logger.error(
                f"Download ({self.id}) Decoded HLS URL returned invalid playlist content. "
                f"Server response: {server_message}"
            )
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "❌"),
                (TreeColumn.SPEED, "-"),
            ])
            return False

        title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
        title = html.unescape(title_match.group(1)).strip() if title_match else "video"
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
        playlist_path = out_path.with_suffix(".m3u8")
        playlist_base = hls_url.rsplit("/", 1)[0] + "/"
        playlist_lines = []
        for line in playlist_text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                stripped = urllib.parse.urljoin(playlist_base, stripped)
            playlist_lines.append(stripped)
        playlist_path.write_text("\n".join(playlist_lines) + "\n", encoding="utf-8")

        ydl_headers = {key: value for key, value in headers.items() if key.lower() != "cookie"}
        ydl_opts = {
            "logger": worker_logger_cls(self.signals, self.item, self.id, self),
            "progress_hooks": [self.progress_hook],
            "noprogress": True,
            "quiet": True,
            "warn_when_outdated": False,
            "overwrites": True,
            "outtmpl": {"default": str(out_dir / f"{filename_core}.%(ext)s")},
            "http_headers": ydl_headers,
        }
        ffmpeg_exe = installed_or_system_tool("ffmpeg")
        if ffmpeg_exe:
            ydl_opts["ffmpeg_location"] = ffmpeg_exe

        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, "0%"),
        ])

        try:
            import subprocess

            ffmpeg_exe = tool_or_name("ffmpeg")

            cmd = [
                ffmpeg_exe,
                "-y",
                "-hide_banner",
                "-loglevel", "error",
                "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
                "-allowed_extensions", "ALL",
                "-i", str(playlist_path),
                "-c", "copy",
                str(out_path),
            ]
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⏳"),
                (TreeColumn.PROGRESS, "Assembling HLS..."),
            ])
            result = self._run_tracked_process(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            if result.returncode != 0:
                raise Exception(f"ffmpeg HLS assembly failed: {result.stderr.strip()}")

            self._created_files.append(out_path)
            self._last_saved_path = out_path
            self.signals.progress.emit(self.item, [
                (TreeColumn.SIZE, f"{out_path.stat().st_size / 1_000_000:.2f} MB"),
                (TreeColumn.PROGRESS, "100%"),
                (TreeColumn.STATUS, "✅"),
                (TreeColumn.SPEED, "-"),
            ])
            logger.info(f"Download ({self.id}) Encoded HLS fallback succeeded using ffmpeg HLS assembly.")
        except Exception as e:
            if self._stop:
                raise
            logger.info(f"Download ({self.id}) ffmpeg HLS assembly failed ({e}). Trying rbdownloader HLS download.")
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                run_ytdlp_download(self, ydl, [playlist_path.resolve().as_uri()])
            if out_path.exists():
                self._last_saved_path = out_path
            logger.info(f"Download ({self.id}) Encoded HLS fallback succeeded using rbdownloader local playlist download.")
        finally:
            try:
                playlist_path.unlink(missing_ok=True)
            except Exception:
                pass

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
        logger.error(f"Download ({self.id}) HLS fallback download failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
            (TreeColumn.SPEED, "-"),
        ])
        return False
