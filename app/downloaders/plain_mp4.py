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
from downloaders.filename import get_unique_path, release_reserved_output_path, reserve_unique_output_path, sanitize_filename_core
from filename_rules import apply_date_format, basic_utc_filename
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session, curl_requests
from kvs import real_url as kvs_real_url
from media_decode import decode_media_url_candidates, iter_string_values, normalize_hls_url, unpack_packed_js_blocks
from tool_paths import installed_or_system_tool, tool_or_name
from utils import TreeColumn


def strip_emojis(value: str) -> str:
    return ''.join(ch for ch in value if ord(ch) < 0x10000)


def download_page_mp4(worker, logger, worker_logger_cls, silent_if_unavailable: bool = False, require_title_match: bool = False) -> bool:
    self = worker
    """Fallback for plain HTML pages that expose direct MP4 URLs."""
    try:
        curl_requests()
    except Exception as e:
        if not silent_if_unavailable:
            logger.error(f"Download ({self.id}) curl-cffi unavailable for plain MP4 fallback: {e}")
        return False

    try:
        headers = chrome_html_headers(self.link)
        cookie_jar = add_browser_cookie_header(headers, self.config, self.link, worker_id=self.id, purpose="plain MP4 fallback")
        session = chrome_session()
        response = session.get(self.link, headers=headers, timeout=20)
        response.raise_for_status()
        page = html.unescape(response.text).replace("\\/", "/")
        try:
            page = bytes(page, "utf-8").decode("unicode_escape")
        except Exception:
            pass

        def extract_mp4_candidates(source_page: str, base_url: str) -> list[tuple[str, int]]:
            extracted = []
            for match in re.finditer(r"https?://[^\"'<> ]+?\.mp4(?:\?[^\"'<> ]*)?", source_page, re.I):
                extracted.append((html.unescape(match.group(0)).rstrip(");,"), match.start()))
            for match in re.finditer(r"(?:src|href|file|url)\s*[:=]\s*['\"]([^'\"]+?\.mp4(?:\?[^'\"]*)?)['\"]", source_page, re.I):
                extracted.append((
                    urllib.parse.urljoin(base_url, html.unescape(match.group(1)).replace("\\/", "/")),
                    match.start(),
                ))
            return extracted

        raw_candidates = extract_mp4_candidates(page, self.link)

        deduped_candidates = {}
        for url, pos in raw_candidates:
            deduped_candidates.setdefault(url, pos)
        candidates = list(deduped_candidates.items())
        if not candidates:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) Plain MP4 fallback unavailable: no MP4 URL found in page.")
            return False

        def candidate_key(url: str) -> tuple[int, int, int]:
            lower = url.lower()
            quality_match = re.search(r"(?<!\d)(\d{3,4})p(?!\d)", lower)
            quality = int(quality_match.group(1)) if quality_match else 0
            penalty = 1 if any(word in lower for word in ("preview", "thumb", "trailer", "sprite")) else 0
            return (-penalty, quality, len(url))

        title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
        title = self._prefetched_title or (html.unescape(title_match.group(1)).strip() if title_match else "video")
        title = re.sub(r"\s+on\s+[^-]+$", "", title, flags=re.I)
        title = re.sub(r"\s*[-|]\s*PriorityHost(?:\.com)?\s*$", "", title, flags=re.I)
        title = re.sub(r"\s+", " ", title).strip() or "video"
        filename_core = sanitize_filename_core(title)

        def title_tokens(value: str) -> set[str]:
            stop_words = {
                "the", "and", "for", "with", "that", "this", "from", "she", "her", "him",
                "his", "you", "your", "priorityhost", "com", "video", "full", "watch",
            }
            return {
                token
                for token in re.findall(r"[a-z0-9]{3,}", strip_emojis(value).lower())
                if token not in stop_words
            }

        expected_tokens = title_tokens(title)
        page_video_id = ""
        for pattern in (
            r"\bvideo_id\b\s*[:=]\s*['\"]?(\d{4,})",
            r"\bvideoId\b\s*[:=]\s*['\"]?(\d{4,})",
            r"\bvideoId\b['\"]?\s*:\s*['\"]?(\d{4,})",
            r"\bmedia_id\b\s*[:=]\s*['\"]?(\d{4,})",
        ):
            video_id_match = re.search(pattern, page, re.I)
            if video_id_match:
                page_video_id = video_id_match.group(1)
                break
        if not page_video_id and require_title_match:
            for url, _pos in candidates:
                id_match = re.search(r"/videos/\d{6}/\d{2}/(\d{4,})/", url, re.I)
                if id_match:
                    page_video_id = id_match.group(1)
                    break

        def candidate_has_matching_title(url: str, pos: int) -> bool:
            lower_url = url.lower()
            ad_markers = (
                "adserver", "ads.", "/ads", "vast", "preroll", "pre-roll", "promo",
                "banner", "trafficjunky", "exoclick", "spotx", "juicyads", "/pics/gifs/",
            )
            if any(marker in lower_url for marker in ad_markers):
                return False
            if not require_title_match:
                return True
            if page_video_id and page_video_id in url:
                return True
            if not expected_tokens:
                return False

            script_start = page.rfind("<script", 0, pos)
            script_end = page.find("</script>", pos)
            if script_start != -1 and script_end != -1:
                context = page[script_start:script_end]
            else:
                context = page[max(0, pos - 5000):pos + 5000]
            context = urllib.parse.unquote(html.unescape(context).replace("\\/", "/"))
            if page_video_id and page_video_id not in url and page_video_id not in context:
                return False
            context_tokens = title_tokens(context)
            url_tokens = title_tokens(urllib.parse.unquote(lower_url))
            matched = expected_tokens & (context_tokens | url_tokens)
            required = min(4, max(2, len(expected_tokens) // 3))
            return len(matched) >= required

        if require_title_match:
            before = len(candidates)
            if page_video_id:
                candidates = [
                    (url, pos)
                    for url, pos in candidates
                    if page_video_id in url and candidate_has_matching_title(url, pos)
                ]
            else:
                candidates = [(url, pos) for url, pos in candidates if candidate_has_matching_title(url, pos)]
            if not candidates:
                logger.info(
                    f"Download ({self.id}) Plain MP4 title check rejected {before} candidate(s). "
                    "No direct MP4 candidate metadata matched the page title. Checking signed HLS."
                )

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

        if require_title_match:
            hls_candidates = []

            flashvars_match = re.search(r"var\s+flashvars_\d+\s*=\s*({.+?});", page, re.I | re.S)
            if flashvars_match:
                try:
                    flashvars = json.loads(flashvars_match.group(1))
                except Exception:
                    flashvars = {}
                media_definitions = flashvars.get("mediaDefinitions")
                if isinstance(media_definitions, list):
                    for definition in media_definitions:
                        if not isinstance(definition, dict):
                            continue
                        hls_url = definition.get("videoUrl")
                        if isinstance(hls_url, str) and "master.m3u8" in hls_url:
                            hls_candidates.append(hls_url)

            if not hls_candidates:
                hls_patterns = (
                    r'"videoUrl"\s*:\s*"([^"]+?master\.m3u8[^"]*)"',
                    r'\\"videoUrl\\"\s*:\s*\\"(.+?master\.m3u8[^\\"]*)',
                )
                for pattern in hls_patterns:
                    for match in re.finditer(pattern, page, re.I | re.S):
                        hls_candidates.append(match.group(1))

            cleaned_hls_candidates = []
            for hls_url in hls_candidates:
                hls_url = html.unescape(str(hls_url)).replace("\\/", "/").replace("\\u0026", "&")
                try:
                    hls_url = bytes(hls_url, "utf-8").decode("unicode_escape")
                except Exception:
                    pass
                if hls_url.startswith("http") and "master.m3u8" in hls_url:
                    cleaned_hls_candidates.append(hls_url)
            hls_candidates = cleaned_hls_candidates
            hls_candidates = list(dict.fromkeys(hls_candidates))

            if hls_candidates:
                def hls_quality_key(url: str) -> tuple[int, int]:
                    quality_match = re.search(r"(?<!\d)(\d{3,4})p?[_-]", url.lower())
                    quality = int(quality_match.group(1)) if quality_match else 0
                    return (quality, len(url))

                hls_url = sorted(hls_candidates, key=hls_quality_key, reverse=True)[0]
                reserved_output_path = reserve_unique_output_path(out_dir, f"{filename_core}.mp4")
                filename_core = reserved_output_path.stem
                outtmpl = str(out_dir / f"{filename_core}.%(ext)s")
                before_files = set(out_dir.glob(f"{filename_core}.*"))
                ydl_opts = {
                    "outtmpl": {"default": outtmpl},
                    "logger": worker_logger_cls(self.signals, self.item, self.id, self),
                    "progress_hooks": [self.progress_hook],
                    "noprogress": True,
                    "quiet": True,
                    "warn_when_outdated": False,
                    "external_downloader": {"default": "ffmpeg"},
                    "hls_prefer_native": False,
                    "hls_use_mpegts": True,
                    "http_headers": {
                        "User-Agent": headers["User-Agent"],
                        "Accept": "*/*",
                        "Accept-Language": headers["Accept-Language"],
                        "Referer": self.link,
                    },
                    "overwrites": True,
                }
                ffmpeg_exe = installed_or_system_tool("ffmpeg")
                if ffmpeg_exe:
                    ydl_opts["ffmpeg_location"] = ffmpeg_exe

                logger.info(f"Download ({self.id}) Priority HLS URL detected. Downloading signed HLS.")
                previous_title_override = self._display_title_override
                self._display_title_override = title
                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        run_ytdlp_download(self, ydl, [hls_url])
                finally:
                    self._display_title_override = previous_title_override
                    release_reserved_output_path(reserved_output_path)

                new_files = [
                    path for path in out_dir.glob(f"{filename_core}.*")
                    if path not in before_files and path.is_file()
                ]
                if not new_files:
                    new_files = [path for path in out_dir.glob(f"{filename_core}.*") if path.is_file()]
                if new_files:
                    self._last_saved_path = max(new_files, key=lambda path: path.stat().st_mtime)
                    self._created_files.append(self._last_saved_path)
                if self._last_saved_path:
                    duration = self._probe_video_duration(self._last_saved_path)
                    if duration is not None and duration <= 10:
                        try:
                            self._last_saved_path.unlink()
                        except Exception:
                            pass
                        raise Exception(f"Rejected short video ({duration:.1f}s)")
                    if not self._is_playable_video_file(self._last_saved_path):
                        try:
                            self._last_saved_path.unlink()
                        except Exception:
                            pass
                        raise Exception("Downloaded file is not a playable video")
                logger.info(f"Download ({self.id}) Priority HLS fallback succeeded.")
                return True

        if not candidates:
            return False

        download_error = None
        candidate_queue = sorted(candidates, key=lambda item: candidate_key(item[0]), reverse=True)
        seen_candidate_urls = {url for url, _pos in candidate_queue}
        html_second_passes = 0
        while candidate_queue:
            mp4_url, _pos = candidate_queue.pop(0)
            try:
                media_headers = dict(headers)
                media_headers["Accept"] = "*/*"
                media_headers["Referer"] = self.link
                media_headers.pop("Cookie", None)
                if cookie_jar is not None:
                    try:
                        fresh_cookie_header = cookie_jar.get_cookie_header(mp4_url)
                        if fresh_cookie_header:
                            media_headers["Cookie"] = fresh_cookie_header
                    except Exception:
                        pass

                media_response = session.get(mp4_url, headers=media_headers, stream=True, timeout=30)
                try:
                    content_type = (media_response.headers.get("Content-Type") or "").lower()
                    if media_response.status_code != 200:
                        raise Exception(f"HTTP status {media_response.status_code}")
                    if "html" in content_type:
                        if html_second_passes >= 2:
                            raise Exception(f"Rejected non-video response: {content_type or 'unknown content type'}")
                        nested_page = html.unescape(media_response.text or "").replace("\\/", "/")
                        try:
                            nested_page = bytes(nested_page, "utf-8").decode("unicode_escape")
                        except Exception:
                            pass
                        nested_candidates = [
                            item
                            for item in extract_mp4_candidates(nested_page, mp4_url)
                            if item[0] not in seen_candidate_urls
                        ]
                        if not nested_candidates:
                            raise Exception(f"Rejected non-video response: {content_type or 'unknown content type'}")
                        html_second_passes += 1
                        for nested_url, nested_pos in sorted(nested_candidates, key=lambda item: candidate_key(item[0]), reverse=True):
                            seen_candidate_urls.add(nested_url)
                            candidate_queue.insert(0, (nested_url, nested_pos))
                        logger.info(
                            f"Download ({self.id}) Plain MP4 candidate returned HTML; "
                            f"found {len(nested_candidates)} nested media candidate(s)."
                        )
                        raise Exception("HTML response exposed nested media candidates")
                    if "image" in content_type:
                        raise Exception(f"Rejected non-video response: {content_type or 'unknown content type'}")

                    logger.info(f"Download ({self.id}) Plain MP4 URL detected. Downloading direct MP4.")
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
                                f"{downloaded_size / 1000:.2f} KB"
                                if downloaded_size < 1_000_000
                                else f"{downloaded_size / 1_000_000:.2f} MB"
                            )
                            self.signals.progress.emit(self.item, [
                                (TreeColumn.SIZE, size_str),
                                (TreeColumn.PROGRESS, percent_str),
                            ])
                    duration = self._probe_video_duration(out_path)
                    if duration is not None and duration <= 10:
                        try:
                            out_path.unlink()
                        except Exception:
                            pass
                        raise Exception(f"Rejected short video ({duration:.1f}s)")
                    if not self._is_playable_video_file(out_path):
                        try:
                            out_path.unlink()
                        except Exception:
                            pass
                        raise Exception("Downloaded file is not a playable video")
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
                logger.info(f"Download ({self.id}) Plain MP4 candidate rejected ({e}). Continuing with next available candidate.")

        if download_error is not None:
            raise download_error

        self._created_files.append(out_path)
        self._last_saved_path = out_path
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "✅"),
        ])
        logger.info(f"Download ({self.id}) Plain MP4 fallback succeeded.")
        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⚠️"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) Plain MP4 fallback failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
        ])
        return False
