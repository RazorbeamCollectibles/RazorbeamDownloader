from __future__ import annotations

import html
import http.server
import json
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from urllib.parse import urlparse

from cancellation_runtime import sleep_interruptibly
from downloaders.filename import get_unique_path
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session, curl_requests
from media_decode import decode_media_url_candidates, iter_string_values, normalize_hls_url, unpack_packed_js_blocks
from subtitle_options import subtitle_language_name
from tool_paths import tool_or_name
from utils import LOCAL_DATA_DIR, TreeColumn


_REJECTED_PLAYER_SOURCE_TOKENS = (
    "adserver",
    "doubleclick",
    "googlesyndication",
    "imasdk",
    "vast",
    "vpaid",
    "/advert",
    "/preroll",
)


def _is_content_player_source(value: str) -> bool:
    lower = html.unescape(str(value or "")).lower()
    return bool(lower) and not any(token in lower for token in _REJECTED_PLAYER_SOURCE_TOKENS)


def _walk_json_values(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_json_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json_values(child)


def _structured_player_sources(page: str, base_url: str) -> tuple[list[str], list[str]]:
    """Return canonical media URLs and player documents without site-specific rules."""
    media: list[str] = []
    documents: list[str] = []
    for match in re.finditer(
        r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
        page,
        re.I | re.S,
    ):
        try:
            payload = json.loads(html.unescape(match.group(1)).strip())
        except Exception:
            continue
        for item in _walk_json_values(payload):
            item_type = item.get("@type")
            types = item_type if isinstance(item_type, list) else [item_type]
            if not any(str(kind).lower() == "videoobject" for kind in types):
                continue
            for key in ("contentUrl", "contentURL", "embedUrl"):
                raw = item.get(key)
                values = raw if isinstance(raw, list) else [raw]
                for value in values:
                    if not isinstance(value, str) or not _is_content_player_source(value):
                        continue
                    resolved = urllib.parse.urljoin(base_url, html.unescape(value).strip())
                    if ".m3u8" in resolved.lower():
                        media.append(resolved)
                    elif key == "embedUrl" and resolved.lower().startswith(("http://", "https://")):
                        documents.append(resolved)

    for video_match in re.finditer(r"<video\b[^>]*>(.*?)</video>", page, re.I | re.S):
        for source_match in re.finditer(r"<source\b[^>]*\bsrc=[\"']([^\"']+)[\"']", video_match.group(1), re.I):
            value = html.unescape(source_match.group(1)).strip()
            if value and _is_content_player_source(value):
                resolved = urllib.parse.urljoin(base_url, value)
                if ".m3u8" in resolved.lower():
                    media.append(resolved)

    return list(dict.fromkeys(media)), list(dict.fromkeys(documents))


def _encoded_player_source_values(page: str) -> list[str]:
    """Collect encoded media tokens used to assign a player source at runtime."""
    if not re.search(r"\batob\s*\(", page, re.I):
        return []
    values = []
    for match in re.finditer(
        r"(?:var|let|const)\s+[A-Za-z_$][\w$]*\s*=\s*([\"'])([A-Za-z0-9_+/=-]{24,4000})\1",
        page,
        re.I,
    ):
        values.append(match.group(2))
    return list(dict.fromkeys(values))


def _absolutize_hls_playlist(playlist_text: str, playlist_url: str) -> str:
    base_url = playlist_url.rsplit("/", 1)[0] + "/"
    lines = []
    for line in playlist_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            stripped = re.sub(
                r'URI=([\"\'])(.*?)(\1)',
                lambda match: f'URI={match.group(1)}{urllib.parse.urljoin(base_url, match.group(2))}{match.group(1)}',
                stripped,
                flags=re.I,
            )
        elif stripped:
            stripped = urllib.parse.urljoin(base_url, stripped)
        lines.append(stripped)
    return "\n".join(lines) + "\n"


def _hls_playlist_resource_urls(playlist_text: str, playlist_url: str) -> list[str]:
    """Return finite media resources, excluding child playlists."""
    base_url = playlist_url.rsplit("/", 1)[0] + "/"
    resources: list[str] = []
    next_uri_is_playlist = False
    for line in playlist_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            if stripped.upper().startswith("#EXT-X-STREAM-INF"):
                next_uri_is_playlist = True
            continue
        resolved = urllib.parse.urljoin(base_url, stripped)
        if next_uri_is_playlist or ".m3u8" in urllib.parse.urlparse(resolved).path.lower():
            next_uri_is_playlist = False
            continue
        next_uri_is_playlist = False
        resources.append(resolved)
    return list(dict.fromkeys(resources))


def _register_hls_playlist_resources(state: dict, playlist_text: str, playlist_url: str) -> None:
    resources = _hls_playlist_resource_urls(playlist_text, playlist_url)
    if not resources:
        return
    with state["lock"]:
        state["resource_urls"].update(resources)
        if "#EXT-X-ENDLIST" in playlist_text.upper():
            state["finite_resource_urls"].update(resources)


def _hls_bridge_progress(state: dict) -> tuple[float | None, int, int | None]:
    """Return completion percent, unique bytes retrieved, and estimated final bytes."""
    with state["lock"]:
        finite_urls = set(state.get("finite_resource_urls") or ())
        if not finite_urls:
            return None, int(state.get("bytes") or 0), None
        resource_bytes = dict(state.get("resource_bytes") or {})
        resource_lengths = dict(state.get("resource_lengths") or {})
        completed = set(state.get("completed_resource_urls") or ())
        total_units = len(finite_urls)
        completed_units = 0.0
        for resource_url in finite_urls:
            expected = int(resource_lengths.get(resource_url) or 0)
            retrieved = int(resource_bytes.get(resource_url) or 0)
            if resource_url in completed:
                completed_units += 1.0
            elif expected > 0 and retrieved > 0:
                completed_units += min(1.0, retrieved / expected)
        percent = max(0.0, min(99.9, completed_units * 100.0 / total_units))

        observed_sizes = [
            int(resource_bytes[url])
            for url in completed
            if url in finite_urls and int(resource_bytes.get(url) or 0) > 0
        ]
        declared_sizes = [
            int(resource_lengths[url])
            for url in finite_urls
            if int(resource_lengths.get(url) or 0) > 0
        ]
        samples = observed_sizes or declared_sizes
        estimated_total = None
        if samples:
            average_size = sum(samples) / len(samples)
            estimated_total = int(sum(
                int(resource_lengths.get(url) or average_size)
                for url in finite_urls
            ))
        return percent, int(state.get("bytes") or 0), estimated_total


def _hls_mp4_copy_output_args(output_path) -> list[str]:
    """Select the best A/V streams for MP4 and drop HLS metadata/subtitle streams.

    HLS commonly exposes timed_id3 as a data stream. Mapping every input stream
    into MP4 makes ffmpeg fail even when the video and audio are otherwise valid.
    With no explicit -map, ffmpeg performs normal best-stream selection; -sn/-dn
    prevent subtitle/data streams from being selected.
    """
    return [
        "-sn",
        "-dn",
        "-map_metadata", "0",
        "-c", "copy",
        "-movflags", "+faststart",
        str(output_path),
    ]


def _extract_hls_subtitle_sidecars(worker, logger, bridge_input_url: str, output_path: Path) -> list[Path]:
    """Extract HLS subtitle streams when TV/Movies subtitle retrieval is enabled."""
    tv_movies = worker.config.get("tv_movies", {})
    if not isinstance(tv_movies, dict) or not bool(tv_movies.get("retrieve_subtitles", False)):
        return []

    logger.info(f"Download ({worker.id}) Subtitle retrieval enabled; inspecting HLS tracks.")
    common_input = [
        "-protocol_whitelist", "file,http,tcp,crypto",
        "-allowed_extensions", "ALL",
        "-rw_timeout", "15000000",
        "-f", "hls",
        "-i", bridge_input_url,
    ]
    probe_cmd = [
        tool_or_name("ffprobe"),
        "-v", "error",
        *common_input,
        "-select_streams", "s",
        "-show_entries", "stream=index:stream_tags=language,title",
        "-of", "json",
    ]
    probe = worker._run_tracked_process(
        probe_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    if probe.returncode != 0:
        detail = (probe.stderr or "").strip()
        logger.warning(
            f"Download ({worker.id}) Subtitle track inspection failed"
            f"{f': {detail}' if detail else '.'}"
        )
        return []

    try:
        streams = json.loads(probe.stdout or "{}").get("streams") or []
    except (TypeError, ValueError):
        streams = []
    if not streams:
        logger.info(
            f"Download ({worker.id}) Subtitle retrieval complete: "
            "no subtitle tracks were available in the HLS stream."
        )
        return []

    selected_language = str(tv_movies.get("subtitle_language") or "en").strip().lower()
    if selected_language == "ask":
        selected_language = "en"
    language_aliases = {
        "en": {"en", "eng", "english"},
        "es": {"es", "spa", "spanish", "espanol"},
        "fr": {"fr", "fra", "fre", "french"},
        "de": {"de", "deu", "ger", "german"},
        "it": {"it", "ita", "italian"},
        "pt": {"pt", "por", "portuguese"},
        "ja": {"ja", "jpn", "japanese"},
        "ko": {"ko", "kor", "korean"},
        "zh": {"zh", "zho", "chi", "chinese"},
        "ar": {"ar", "ara", "arabic"},
        "hi": {"hi", "hin", "hindi"},
        "ru": {"ru", "rus", "russian"},
        "nl": {"nl", "nld", "dut", "dutch"},
        "pl": {"pl", "pol", "polish"},
        "tr": {"tr", "tur", "turkish"},
    }
    accepted = language_aliases.get(selected_language, {selected_language})
    matching_streams = []
    for stream in streams:
        tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
        raw_language = str(tags.get("language") or tags.get("title") or "").strip().lower()
        normalized = re.sub(r"[^a-z]+", "", raw_language)
        if any(normalized == alias or normalized.startswith(alias) for alias in accepted):
            matching_streams.append(stream)
    if not matching_streams:
        logger.info(
            f"Download ({worker.id}) Subtitle retrieval: no "
            f"{subtitle_language_name(selected_language)} HLS track; "
            "checking external providers after download."
        )
        return []
    streams = matching_streams[:1]

    extracted: list[Path] = []
    used_labels: dict[str, int] = {}
    for stream in streams:
        if worker._stop:
            break
        try:
            stream_index = int(stream.get("index"))
        except (TypeError, ValueError):
            continue
        tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
        raw_label = str(tags.get("language") or tags.get("title") or "und").strip().lower()
        label = re.sub(r"[^a-z0-9_-]+", "-", raw_label).strip("-") or "und"
        used_labels[label] = used_labels.get(label, 0) + 1
        if used_labels[label] > 1:
            label = f"{label}-{used_labels[label]}"
        subtitle_path = get_unique_path(
            output_path.parent,
            f"{output_path.stem}.{label}.srt",
        )
        extract_cmd = [
            tool_or_name("ffmpeg"),
            "-y",
            "-hide_banner",
            "-loglevel", "error",
            *common_input,
            "-map", f"0:{stream_index}",
            "-c:s", "srt",
            str(subtitle_path),
        ]
        result = worker._run_tracked_process(
            extract_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if result.returncode != 0 or not subtitle_path.is_file() or subtitle_path.stat().st_size <= 0:
            try:
                subtitle_path.unlink(missing_ok=True)
            except OSError:
                pass
            detail = (result.stderr or "").strip()
            logger.warning(
                f"Download ({worker.id}) Subtitle track {label} could not be retrieved"
                f"{f': {detail}' if detail else '.'}"
            )
            continue
        extracted.append(subtitle_path)
        if subtitle_path not in worker._created_files:
            worker._created_files.append(subtitle_path)
        logger.info(
            f"Download ({worker.id}) Subtitle track retrieved: {subtitle_path.name}"
        )

    if extracted:
        logger.info(
            f"Download ({worker.id}) Subtitle retrieval complete: "
            f"{len(extracted)} track(s) saved."
        )
    return extracted


def _proxy_hls_playlist(playlist_text: str, playlist_url: str, proxy_url_for) -> str:
    absolute_playlist = _absolutize_hls_playlist(playlist_text, playlist_url)
    lines = []
    for line in absolute_playlist.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            stripped = re.sub(
                r'URI=(["\'])(https?://.*?)(\1)',
                lambda match: f'URI={match.group(1)}{proxy_url_for(match.group(2))}{match.group(1)}',
                stripped,
                flags=re.I,
            )
        elif stripped.lower().startswith(("http://", "https://")):
            stripped = proxy_url_for(stripped)
        lines.append(stripped)
    return "\n".join(lines) + "\n"


def _start_hls_http_bridge(worker, logger, playlist_url: str, playlist_text: str, headers: dict[str, str]):
    """Serve remote HLS resources locally while curl-cffi performs remote TLS."""
    token = secrets.token_urlsafe(18)
    state = {
        "base_url": "",
        "bytes": 0,
        "lock": threading.Lock(),
        "seed_url": playlist_url,
        "seed_text": playlist_text,
        "resource_urls": set(),
        "finite_resource_urls": set(),
        "completed_resource_urls": set(),
        "resource_bytes": {},
        "resource_lengths": {},
    }
    _register_hls_playlist_resources(state, playlist_text, playlist_url)
    allowed_headers = {
        "accept", "accept-language", "authorization", "cookie", "origin",
        "referer", "user-agent",
    }
    upstream_base_headers = {
        key: value
        for key, value in headers.items()
        if key.lower() in allowed_headers and value
    }
    upstream_base_headers["Accept-Encoding"] = "identity"

    def proxy_url_for(target_url: str) -> str:
        encoded = urllib.parse.quote(target_url, safe="")
        return f"{state['base_url']}/{token}?url={encoded}"

    class HlsBridgeHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format, *_args):
            return

        def do_HEAD(self):
            self._serve(send_body=False)

        def do_GET(self):
            self._serve(send_body=True)

        def _error(self, status: int, message: str) -> None:
            body = message.encode("utf-8", errors="replace")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def _serve(self, send_body: bool) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != f"/{token}":
                self._error(404, "Not found")
                return
            targets = urllib.parse.parse_qs(parsed.query).get("url") or []
            if not targets:
                self._error(400, "Missing target")
                return
            target_url = targets[0]
            if not target_url.lower().startswith(("http://", "https://")):
                self._error(400, "Unsupported target")
                return
            if worker._stop:
                self._error(503, "Download cancelled")
                return

            request_headers = dict(upstream_base_headers)
            range_header = self.headers.get("Range")
            target_is_playlist = ".m3u8" in urllib.parse.urlparse(target_url).path.lower()
            if range_header and not target_is_playlist:
                request_headers["Range"] = range_header
            try:
                if target_url == state["seed_url"]:
                    response = None
                    response_url = target_url
                    status = 200
                    content_type = "application/vnd.apple.mpegurl"
                    body = state["seed_text"].encode("utf-8")
                else:
                    response = chrome_session().get(
                        target_url,
                        headers=request_headers,
                        stream=True,
                        timeout=30,
                    )
                    status = int(response.status_code)
                    if status >= 400:
                        self._error(status, f"Upstream HTTP {status}")
                        return
                    response_url = str(response.url or target_url)
                    content_type = response.headers.get("Content-Type", "application/octet-stream")
                    body = None

                is_playlist = (
                    ".m3u8" in urllib.parse.urlparse(response_url).path.lower()
                    or "mpegurl" in content_type.lower()
                )
                if response is not None and is_playlist:
                    body = response.content
                if body is not None and (is_playlist or body.lstrip().startswith(b"#EXTM3U")):
                    decoded_playlist = body.decode("utf-8", errors="replace")
                    _register_hls_playlist_resources(state, decoded_playlist, response_url)
                    rewritten = _proxy_hls_playlist(
                        decoded_playlist,
                        response_url,
                        proxy_url_for,
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(rewritten)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if send_body:
                        self.wfile.write(rewritten)
                    return

                self.send_response(status)
                self.send_header("Content-Type", content_type)
                resource_length = 0
                if response is not None:
                    for header_name in ("Content-Length", "Content-Range", "Accept-Ranges"):
                        header_value = response.headers.get(header_name)
                        if header_value:
                            self.send_header(header_name, header_value)
                    content_range = response.headers.get("Content-Range", "")
                    range_total = re.search(r"/(\d+)$", content_range)
                    raw_length = range_total.group(1) if range_total else response.headers.get("Content-Length")
                    try:
                        resource_length = max(0, int(raw_length or 0))
                    except (TypeError, ValueError):
                        resource_length = 0
                elif body is not None:
                    self.send_header("Content-Length", str(len(body)))
                    resource_length = len(body)
                if resource_length:
                    with state["lock"]:
                        state["resource_lengths"][target_url] = max(
                            resource_length,
                            int(state["resource_lengths"].get(target_url) or 0),
                        )
                self.send_header("Connection", "close")
                self.end_headers()
                if not send_body:
                    return
                if body is not None:
                    self.wfile.write(body)
                    with state["lock"]:
                        previous = int(state["resource_bytes"].get(target_url) or 0)
                        current = max(previous, len(body))
                        state["resource_bytes"][target_url] = current
                        state["bytes"] += current - previous
                        state["completed_resource_urls"].add(target_url)
                    return
                request_bytes = 0
                for chunk in response.iter_content(chunk_size=1024 * 256):
                    if worker._stop:
                        break
                    if not chunk:
                        continue
                    self.wfile.write(chunk)
                    request_bytes += len(chunk)
                    with state["lock"]:
                        previous = int(state["resource_bytes"].get(target_url) or 0)
                        current = max(previous, request_bytes)
                        state["resource_bytes"][target_url] = current
                        state["bytes"] += current - previous
                if not worker._stop:
                    with state["lock"]:
                        state["completed_resource_urls"].add(target_url)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as exc:
                logger.debug(
                    f"Download ({worker.id}) HLS bridge request failed: "
                    f"{type(exc).__name__}: {exc}"
                )
                try:
                    self._error(502, "Upstream request failed")
                except Exception:
                    pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HlsBridgeHandler)
    server.daemon_threads = True
    host, port = server.server_address[:2]
    state["base_url"] = f"http://{host}:{port}"
    server_thread = threading.Thread(
        target=server.serve_forever,
        name=f"rbd-hls-bridge-{worker.id}",
        daemon=True,
    )
    server_thread.start()
    return server, server_thread, proxy_url_for(playlist_url), state


def _encoded_hls_video_links_from_page(page: str, base_url: str) -> list[str]:
    links = []
    for pattern in (
        r"""data-url=["']([^"']+/video/\d+)["']""",
        r"""href=["']([^"']+/video/\d+)["']""",
    ):
        for match in re.finditer(pattern, page, re.I):
            links.append(urllib.parse.urljoin(base_url, html.unescape(match.group(1))))
    return list(dict.fromkeys(links))


def _encoded_hls_stream_values_from_data_video(raw_value: str) -> list[str]:
    try:
        data = json.loads(html.unescape(raw_value))
    except Exception:
        return []
    values = []
    for value in iter_string_values(data):
        compact = re.sub(r"\s+", "", str(value))
        if "m3u8" in str(value).lower() or re.fullmatch(r"[A-Za-z0-9_+/=-]+", compact):
            values.append(str(value))
    return values


def _encoded_hls_stream_map_from_page(page: str, base_url: str) -> dict[str, list[str]]:
    streams: dict[str, list[str]] = {}
    for match in re.finditer(
        r"""data-url=["']([^"']+/video/\d+)["'][^>]*data-video=(["'])(.*?)\2""",
        page,
        re.I | re.S,
    ):
        video_link = urllib.parse.urljoin(base_url, html.unescape(match.group(1)))
        values = _encoded_hls_stream_values_from_data_video(match.group(3))
        if values:
            streams.setdefault(video_link, []).extend(values)
    return streams


def _encoded_hls_cache_streams(self, stream_map: dict[str, list[str]]) -> None:
    if not stream_map:
        return
    cached = getattr(self, "_encoded_hls_stream_map", None)
    if not isinstance(cached, dict):
        cached = {}
        setattr(self, "_encoded_hls_stream_map", cached)
    for link, values in stream_map.items():
        current = cached.setdefault(link.rstrip("/"), [])
        for value in values:
            if value not in current:
                current.append(value)


def _encoded_hls_expected_count(page: str) -> int | None:
    for pattern in (
        r">\s*Videos\s*\((\d+)\)",
        r"\bVideos\s*\((\d+)\)",
        r"\bvideo_count['\"]?\s*[:=]\s*['\"]?(\d+)",
    ):
        match = re.search(pattern, page, re.I)
        if match:
            try:
                return int(match.group(1))
            except Exception:
                pass
    return None


def _encoded_hls_page_urls(base_url: str, page_number: int) -> list[str]:
    parsed = urllib.parse.urlparse(base_url)
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    query["page"] = [str(page_number)]
    urls = [urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query, doseq=True)))]
    path_base = parsed.path.rstrip("/")
    for suffix in (f"{path_base}/{page_number}", f"{path_base}/{page_number}/"):
        urls.append(urllib.parse.urlunparse(parsed._replace(path=suffix, query="")))
    return list(dict.fromkeys(urls))


def _encoded_hls_channel_root(base_url: str) -> str:
    parsed = urllib.parse.urlparse(base_url)
    path = parsed.path.rstrip("/")
    path = re.sub(r"/video/\d+/?$", "", path, flags=re.I)
    path = re.sub(r"/(?:video|photo)/?$", "", path, flags=re.I)
    return urllib.parse.urlunparse(parsed._replace(path=path or "/", query="", fragment=""))


def _encoded_hls_order(page: str) -> str:
    match = re.search(r"""data-order=["']([^"']*)["']""", page, re.I)
    return html.unescape(match.group(1)).strip() if match else ""


def _fetch_encoded_hls_channel_api_links(self, logger, session, headers: dict, page: str, expected: int | None, current_count: int) -> list[str]:
    channel_root = _encoded_hls_channel_root(self.link)
    order = _encoded_hls_order(page)
    per_page = max(1, current_count)
    max_pages = min(50, max(1, (expected + per_page - 1) // per_page)) if expected else 1
    links: list[str] = []
    ajax_headers = dict(headers)
    ajax_headers.update({
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": self.link,
        "X-Requested-With": "XMLHttpRequest",
    })
    for page_number in range(2, max_pages + 1):
        if self._stop:
            break
        try:
            response = session.get(
                channel_root,
                params={"page": page_number, "type": "videos", "order": order},
                headers=ajax_headers,
                timeout=20,
            )
            if response.status_code >= 400:
                break
            items = response.json()
        except Exception:
            break
        if not isinstance(items, list) or not items:
            break
        before = len(links)
        for item in items:
            if not isinstance(item, dict):
                continue
            video_id = item.get("get_id") or item.get("id")
            if video_id:
                video_url = urllib.parse.urljoin(channel_root + "/", f"video/{video_id}")
                links.append(video_url)
                stream_values = [
                    str(value) for value in (item.get("stream_url_play"), item.get("stream_url"))
                    if isinstance(value, str) and value.strip()
                ]
                _encoded_hls_cache_streams(self, {video_url: stream_values})
        links = list(dict.fromkeys(links))
        if len(links) == before:
            break
        logger.info(f"Download ({self.id}) Encoded HLS channel API discovered {current_count + len(links)} video link(s).")
        if expected and current_count + len(links) >= expected:
            break
    return links


def _lookup_encoded_hls_direct_streams(self, logger, session, headers: dict) -> list[str]:
    parsed = urllib.parse.urlparse(self.link)
    match = re.search(r"/video/(\d+)/?$", parsed.path, re.I)
    if not match:
        return []
    target_id = match.group(1)
    channel_root = _encoded_hls_channel_root(self.link)
    ajax_headers = dict(headers)
    ajax_headers.update({
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": self.link,
        "X-Requested-With": "XMLHttpRequest",
    })
    logger.info(f"Download ({self.id}) Encoded HLS direct page did not expose a stream; checking channel API.")
    for page_number in range(1, 51):
        if self._stop:
            break
        try:
            response = session.get(
                channel_root,
                params={"page": page_number, "type": "videos", "order": ""},
                headers=ajax_headers,
                timeout=20,
            )
            if response.status_code >= 400:
                break
            items = response.json()
        except Exception:
            break
        if not isinstance(items, list) or not items:
            break
        for item in items:
            if not isinstance(item, dict):
                continue
            video_id = str(item.get("get_id") or item.get("id") or "")
            if video_id != target_id:
                continue
            stream_values = [
                str(value) for value in (item.get("stream_url_play"), item.get("stream_url"))
                if isinstance(value, str) and value.strip()
            ]
            if stream_values:
                _encoded_hls_cache_streams(self, {self.link: stream_values})
                logger.info(f"Download ({self.id}) Encoded HLS stream source found through channel API.")
                return stream_values
    return []


def _discover_encoded_hls_channel_links(self, logger, session, headers: dict, page: str) -> list[str]:
    first_page_links = _encoded_hls_video_links_from_page(page, self.link)
    _encoded_hls_cache_streams(self, _encoded_hls_stream_map_from_page(page, self.link))
    expected = _encoded_hls_expected_count(page)
    if expected:
        logger.info(f"Download ({self.id}) Encoded HLS channel reports {expected} video(s).")
    if not first_page_links:
        return []

    all_links = list(first_page_links)
    if expected and len(all_links) >= expected:
        return all_links[:expected]

    api_links = _fetch_encoded_hls_channel_api_links(self, logger, session, headers, page, expected, len(all_links))
    if api_links:
        all_links.extend(link for link in api_links if link not in all_links)
        if expected and len(all_links) >= expected:
            return all_links[:expected]

    per_page = max(1, len(first_page_links))
    max_pages = min(50, max(1, (expected + per_page - 1) // per_page)) if expected else 1
    for page_number in range(2, max_pages + 1):
        if self._stop:
            break
        page_links = []
        for page_url in _encoded_hls_page_urls(self.link, page_number):
            try:
                response = session.get(page_url, headers=headers, timeout=20)
                if response.status_code >= 400:
                    continue
                page_links = _encoded_hls_video_links_from_page(
                    html.unescape(response.text or "").replace("\\/", "/"),
                    page_url,
                )
            except Exception:
                continue
            if page_links:
                break
        if not page_links:
            break
        before = len(all_links)
        all_links.extend(link for link in page_links if link not in all_links)
        if len(all_links) == before:
            break
        logger.info(f"Download ({self.id}) Encoded HLS channel discovered {len(all_links)} video link(s).")
        if expected and len(all_links) >= expected:
            break

    if expected and len(all_links) < expected and not self._stop:
        runtime_links = _capture_runtime_channel_links(self, logger, self.link, expected)
        before = len(all_links)
        all_links.extend(link for link in runtime_links if link not in all_links)
        if len(all_links) > before:
            logger.info(f"Download ({self.id}) Encoded HLS channel browser pass discovered {len(all_links)} video link(s).")

    return all_links[:expected] if expected else all_links


def _capture_runtime_channel_links(self, logger, page_url: str, expected: int | None) -> list[str]:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        logger.info(f"Download ({self.id}) Encoded HLS channel browser pass unavailable ({type(e).__name__}: {e}).")
        return []

    captured: list[str] = []

    def record(value: str) -> None:
        if not value:
            return
        match = re.search(r"https?://[^\"'<> ]+/[^\"'<> ]+/video/\d+", value, re.I)
        if not match:
            return
        link = match.group(0).rstrip(").,;")
        if link not in captured:
            captured.append(link)

    def collect(page) -> None:
        try:
            links = page.evaluate(
                """
                () => Array.from(document.querySelectorAll('a[href*="/video/"], [data-url*="/video/"]'))
                    .map(el => el.getAttribute('href') || el.getAttribute('data-url') || '')
                """
            )
        except Exception:
            links = []
        for link in links or []:
            record(urllib.parse.urljoin(page_url, str(link)))

    logger.info(f"Download ({self.id}) Encoded HLS channel static page incomplete; scanning browser-loaded entries.")
    try:
        with sync_playwright() as p:
            context = None
            launch_error = None
            profile = LOCAL_DATA_DIR / "encoded_hls_channel_probe_profile"
            profile.mkdir(parents=True, exist_ok=True)
            for channel in ("chrome", "msedge"):
                try:
                    context = p.chromium.launch_persistent_context(
                        str(profile),
                        channel=channel,
                        headless=True,
                        viewport={"width": 1280, "height": 1600},
                        user_agent=chrome_html_headers(page_url).get("User-Agent"),
                        extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
                        args=[
                            "--disable-blink-features=AutomationControlled",
                            "--disable-background-timer-throttling",
                            "--disable-backgrounding-occluded-windows",
                            "--disable-renderer-backgrounding",
                        ],
                    )
                    break
                except Exception as e:
                    launch_error = e
            if context is None:
                logger.info(f"Download ({self.id}) Encoded HLS channel browser pass could not launch ({type(launch_error).__name__}: {launch_error}).")
                return []
            try:
                page = context.new_page()
                page.on("request", lambda request: record(request.url))
                page.on("response", lambda response: record(response.url))
                page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1000)
                stable_passes = 0
                last_count = 0
                for _ in range(30):
                    if self._stop:
                        break
                    collect(page)
                    if expected and len(captured) >= expected:
                        break
                    try:
                        page.evaluate(
                            """
                            () => {
                                window.scrollTo(0, document.body.scrollHeight);
                                for (const el of Array.from(document.querySelectorAll('button,a,[role=button]')).slice(-80)) {
                                    const text = (el.innerText || el.textContent || el.className || '').toString().toLowerCase();
                                    if (text.includes('load') || text.includes('more') || text.includes('next') || text.includes('show')) {
                                        try { el.click(); } catch (_) {}
                                    }
                                }
                            }
                            """
                        )
                    except Exception:
                        pass
                    page.wait_for_timeout(800)
                    if len(captured) == last_count:
                        stable_passes += 1
                    else:
                        stable_passes = 0
                        last_count = len(captured)
                    if stable_passes >= 5:
                        break
            finally:
                context.close()
    except Exception as e:
        logger.info(f"Download ({self.id}) Encoded HLS channel browser pass failed ({type(e).__name__}: {e}).")
        return []

    return captured


def _sleep_with_current_timer(self, logger) -> None:
    try:
        initial_delay = max(0.0, float(self.sleep_seconds))
    except Exception:
        initial_delay = 0.0
    if initial_delay <= 0:
        return
    logger.info(f"Download ({self.id}) Encoded HLS batch: waiting {initial_delay:g}s before next video.")
    start = time.monotonic()
    while True:
        try:
            current_delay = max(0.0, float(self.sleep_seconds))
        except Exception:
            current_delay = initial_delay
        remaining = current_delay - (time.monotonic() - start)
        if remaining <= 0:
            return
        sleep_interruptibly(self, min(0.1, remaining))


def _encoded_hls_batch_progress(self, item_percent: float = 0.0) -> str | None:
    total = getattr(self, "_encoded_hls_batch_total", None)
    index = getattr(self, "_encoded_hls_batch_index", None)
    if not total or not index:
        return None
    try:
        total = max(1, int(total))
        index = max(1, min(int(index), total))
        item_percent = max(0.0, min(float(item_percent), 100.0))
    except Exception:
        return None
    overall = ((index - 1) + item_percent / 100.0) / total * 100.0
    return f"{overall:.1f}%"


def _encoded_hls_existing_output_complete(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_size <= 0:
            return False
        ffprobe_exe = tool_or_name("ffprobe")
        result = subprocess.run(
            [
                ffprobe_exe,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if result.returncode != 0:
            return False
        return float((result.stdout or "0").strip() or 0) > 0
    except Exception:
        return False


def _capture_runtime_hls_candidate(self, logger, page_url: str) -> tuple[str, dict[str, str]] | None:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        logger.info(f"Download ({self.id}) Runtime HLS capture unavailable ({type(e).__name__}: {e}).")
        return None

    captured: list[tuple[str, dict[str, str]]] = []

    def record(value: str, request_headers: dict[str, str] | None = None) -> None:
        if not value:
            return
        lower = value.lower()
        if ".m3u8" not in lower:
            return
        if not _is_content_player_source(value):
            return
        normalized = normalize_hls_url(value)
        if not any(existing[0] == normalized for existing in captured):
            captured.append((normalized, dict(request_headers or {})))

    def collect_resources(page) -> None:
        try:
            for resource_url in page.evaluate("() => performance.getEntriesByType('resource').map(entry => entry.name)") or []:
                record(str(resource_url))
        except Exception:
            pass
        for frame in page.frames:
            try:
                for resource_url in frame.evaluate("() => performance.getEntriesByType('resource').map(entry => entry.name)") or []:
                    record(str(resource_url))
            except Exception:
                pass

    def activate_players(page) -> None:
        try:
            page.evaluate(
                """
                () => {
                    for (const video of Array.from(document.querySelectorAll('video'))) {
                        video.muted = true;
                        video.play().catch(() => {});
                    }
                    for (const el of Array.from(document.querySelectorAll('button,a,[role=button],.play,.play-button,.vjs-big-play-button,.fp-playbtn')).slice(0, 120)) {
                        const text = (el.innerText || el.textContent || el.getAttribute('aria-label') || el.className || '').toString().toLowerCase();
                        if (!text || text.includes('play') || text.includes('watch') || text.includes('continue')) {
                            try { el.click(); } catch (_) {}
                        }
                    }
                }
                """
            )
        except Exception:
            pass
        for frame in page.frames:
            try:
                frame.evaluate(
                    """
                    () => {
                        for (const video of Array.from(document.querySelectorAll('video'))) {
                            video.muted = true;
                            video.play().catch(() => {});
                        }
                        for (const el of Array.from(document.querySelectorAll('button,a,[role=button],.play,.play-button,.vjs-big-play-button,.fp-playbtn')).slice(0, 120)) {
                            const text = (el.innerText || el.textContent || el.getAttribute('aria-label') || el.className || '').toString().toLowerCase();
                            if (!text || text.includes('play') || text.includes('watch') || text.includes('continue')) {
                                try { el.click(); } catch (_) {}
                            }
                        }
                    }
                    """
                )
            except Exception:
                pass
        try:
            viewport = page.viewport_size or {"width": 1280, "height": 720}
            page.mouse.click(viewport["width"] / 2, viewport["height"] / 2)
            page.keyboard.press("Space")
        except Exception:
            pass

    logger.info(f"Download ({self.id}) Encoded HLS static decode failed; probing runtime player network.")
    try:
        with sync_playwright() as p:
            context = None
            launch_error = None
            profile = LOCAL_DATA_DIR / "encoded_hls_probe_profile"
            profile.mkdir(parents=True, exist_ok=True)
            for channel in ("chrome", "msedge"):
                try:
                    context = p.chromium.launch_persistent_context(
                        str(profile),
                        channel=channel,
                        headless=True,
                        viewport={"width": 1280, "height": 720},
                        user_agent=chrome_html_headers(page_url).get("User-Agent"),
                        extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
                        args=[
                            "--disable-blink-features=AutomationControlled",
                            "--autoplay-policy=no-user-gesture-required",
                            "--disable-background-timer-throttling",
                            "--disable-backgrounding-occluded-windows",
                            "--disable-renderer-backgrounding",
                        ],
                    )
                    break
                except Exception as e:
                    launch_error = e
            if context is None:
                logger.info(f"Download ({self.id}) Runtime HLS capture could not launch browser ({type(launch_error).__name__}: {launch_error}).")
                return None
            try:
                page = context.new_page()

                def record_request(request) -> None:
                    try:
                        record(request.url, request.all_headers())
                    except Exception:
                        try:
                            record(request.url)
                        except Exception:
                            pass

                def record_response(response) -> None:
                    try:
                        record(response.url, response.request.all_headers())
                    except Exception:
                        try:
                            record(response.url)
                        except Exception:
                            pass

                page.on("request", record_request)
                page.on("response", record_response)
                page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1000)
                try:
                    page.reload(wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(1000)
                except Exception:
                    pass
                activate_players(page)
                collect_resources(page)
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline and not self._stop:
                    activate_players(page)
                    collect_resources(page)
                    if captured:
                        break
                    page.wait_for_timeout(500)
            finally:
                context.close()
    except Exception as e:
        logger.info(f"Download ({self.id}) Runtime HLS capture failed ({type(e).__name__}: {e}).")
        return None

    if captured:
        logger.info(f"Download ({self.id}) Runtime HLS manifest captured.")
        return captured[0]
    logger.info(f"Download ({self.id}) Runtime HLS capture found no manifest.")
    return None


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
        add_browser_cookie_header(
            headers,
            self.config,
            self.link,
            worker_id=self.id,
            purpose="HLS fallback",
        )
        session = chrome_session()
        response = session.get(self.link, headers=headers, timeout=20)
        response.raise_for_status()
        page = response.text
        cookie_header = "; ".join(f"{cookie.name}={cookie.value}" for cookie in session.cookies.jar)
        if cookie_header:
            headers["Cookie"] = cookie_header

        parsed_self = urlparse(self.link)
        if re.search(r"/[^/]+/video/?$", parsed_self.path):
            video_links = _discover_encoded_hls_channel_links(self, logger, session, headers, page)
            if not video_links:
                if not silent_if_unavailable:
                    logger.error(f"Download ({self.id}) Encoded HLS batch found no video links.")
                return False

            logger.info(f"Download ({self.id}) Encoded HLS batch detected {len(video_links)} video link(s).")
            original_link = self.link
            completed = 0
            failed = 0
            old_had_error = getattr(self, "_had_error", False)
            old_batch_total = getattr(self, "_encoded_hls_batch_total", None)
            old_batch_index = getattr(self, "_encoded_hls_batch_index", None)
            try:
                self._encoded_hls_batch_total = len(video_links)
                for index, video_link in enumerate(video_links, start=1):
                    self._encoded_hls_batch_index = index
                    if self._stop:
                        break
                    if index > 1:
                        logger.info(f"Download ({self.id}) Encoded HLS batch preparing next video.")
                        self.signals.progress.emit(self.item, [
                            (TreeColumn.STATUS, "\u23f3"),
                            (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 0) or "0%"),
                            (TreeColumn.BATCH, f"Waiting {float(self.sleep_seconds):g}s"),
                        ])
                        _sleep_with_current_timer(self, logger)
                    logger.info(f"Download ({self.id}) Encoded HLS batch downloading {index}/{len(video_links)}: {video_link}")
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.STATUS, "\u23f3"),
                        (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 0) or "0%"),
                        (TreeColumn.BATCH, f"{index}/{len(video_links)}"),
                    ])
                    self.link = video_link
                    component_ok = self._download_encoded_hls(silent_if_unavailable=False)
                    if component_ok:
                        completed += 1
                    else:
                        failed += 1
                    if self._stop:
                        break
                    if component_ok:
                        self.signals.progress.emit(self.item, [
                            (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 100) or "100%"),
                            (TreeColumn.BATCH, f"{index}/{len(video_links)}"),
                        ])
                if completed > 0 and not self._stop:
                    self._had_error = old_had_error
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.STATUS, "✅"),
                        (TreeColumn.PROGRESS, "100%"),
                        (TreeColumn.BATCH, f"{len(video_links)}/{len(video_links)}"),
                    ])
                    if failed:
                        logger.info(
                            f"Download ({self.id}) Encoded HLS batch finished with "
                            f"{completed}/{len(video_links)} video(s); {failed} unavailable source link(s)."
                        )
                    else:
                        logger.info(
                            f"Download ({self.id}) Encoded HLS batch finished with "
                            f"{completed}/{len(video_links)} video(s)."
                        )
                return completed > 0
            finally:
                self.link = original_link
                if old_batch_total is None:
                    try:
                        delattr(self, "_encoded_hls_batch_total")
                    except AttributeError:
                        pass
                else:
                    self._encoded_hls_batch_total = old_batch_total
                if old_batch_index is None:
                    try:
                        delattr(self, "_encoded_hls_batch_index")
                    except AttributeError:
                        pass
                else:
                    self._encoded_hls_batch_index = old_batch_index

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
            self.signals.progress.emit(self.item, [
                (TreeColumn.TITLE, title),
                (TreeColumn.STATUS, "⏳"),
                (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 0) or "0%"),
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
                    batch_percent = (downloaded_size / total_size * 100) if total_size else 0
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.SIZE, self._format_file_size(downloaded_size)),
                        (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, batch_percent) or percent_str),
                    ])
            self._created_files.append(out_path)
            self._last_saved_path = out_path
            self.signals.progress.emit(self.item, [
                (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 100) or "100%"),
                (TreeColumn.STATUS, "✅"),
            ])
            logger.info(f"Download ({self.id}) Encoded HLS image fallback succeeded.")
            return True

        canonical_sources, player_documents = _structured_player_sources(page, self.link)
        structured_candidate_entries = [(source, {}) for source in canonical_sources]
        player_pages = []
        for player_document in player_documents[:4]:
            try:
                player_headers = chrome_html_headers(self.link)
                if headers.get("Cookie"):
                    player_headers["Cookie"] = headers["Cookie"]
                player_response = session.get(player_document, headers=player_headers, timeout=20)
                player_response.raise_for_status()
                player_pages.append((player_document, player_response.text))
                nested_sources, _ = _structured_player_sources(player_response.text, player_document)
                canonical_sources.extend(nested_sources)
                structured_candidate_entries.extend(
                    (source, {"Referer": player_document}) for source in nested_sources
                )
            except Exception as e:
                logger.debug(
                    f"Download ({self.id}) Structured player document unavailable: "
                    f"{type(e).__name__}: {e}"
                )
        canonical_sources = list(dict.fromkeys(canonical_sources))
        if canonical_sources:
            logger.info(f"Download ({self.id}) Structured video source found.")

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
            script_pool = [page]
            try:
                script_pool.extend(unpack_packed_js_blocks(page))
            except Exception:
                pass
            for script_text in script_pool:
                for match in re.finditer(
                    r"""(?:data-video|data-src|data-file|data-hls|source|file|url|src)\s*[:=]\s*['"]([^'"]{12,4000})['"]""",
                    script_text,
                    re.I,
                ):
                    value = html.unescape(match.group(1)).strip()
                    compact = re.sub(r"\s+", "", value)
                    if "m3u8" in value.lower() or re.fullmatch(r"[A-Za-z0-9_+/=-]+", compact):
                        encoded_values.append(value)

        cached_streams = getattr(self, "_encoded_hls_stream_map", {}).get(self.link.rstrip("/"), [])
        if cached_streams:
            encoded_values.extend(cached_streams)
        else:
            encoded_values.extend(_lookup_encoded_hls_direct_streams(self, logger, session, headers))

        hls_candidates = []
        for encoded_value in encoded_values:
            hls_candidates.extend(decode_media_url_candidates(encoded_value, ("m3u8",)))
        player_candidate_entries = []
        for player_document, player_page in player_pages:
            for encoded_value in _encoded_player_source_values(player_page):
                player_candidate_entries.extend(
                    (candidate, {"Referer": player_document})
                    for candidate in decode_media_url_candidates(encoded_value, ("m3u8",))
                )
        hls_source_texts = [page, *(player_page for _, player_page in player_pages)]
        try:
            hls_source_texts.extend(unpack_packed_js_blocks(page))
        except Exception:
            pass
        for source_text in hls_source_texts:
            for match in re.finditer(r"""https?://[^"'<> ]+?\.m3u8[^"'<> ]*""", source_text, re.I):
                candidate = match.group(0).rstrip(").,;")
                if _is_content_player_source(candidate):
                    hls_candidates.append(candidate)
            for match in re.finditer(r"""['"]([^'"]+?\.m3u8(?:\?[^'"]*)?)['"]""", source_text, re.I):
                candidate = urllib.parse.urljoin(self.link, html.unescape(match.group(1)).strip())
                if _is_content_player_source(candidate):
                    hls_candidates.append(candidate)
        hls_candidates = list(dict.fromkeys(hls_candidates))
        candidate_entries = [
            *structured_candidate_entries,
            *player_candidate_entries,
            *((candidate, {}) for candidate in hls_candidates),
        ]
        selected_headers = dict(headers)
        hls_url = None
        playlist_text = None

        def try_candidates(entries) -> None:
            nonlocal hls_url, playlist_text, selected_headers
            for raw_url, captured_headers in entries:
                if hls_url or self._stop:
                    return
                candidate_url = normalize_hls_url(raw_url)
                request_headers = dict(headers)
                for key, value in (captured_headers or {}).items():
                    if key.lower() in {
                        "accept", "accept-language", "authorization", "cookie",
                        "origin", "referer", "user-agent",
                    }:
                        request_headers[key] = value
                try:
                    playlist_check = session.get(candidate_url, headers=request_headers, timeout=20)
                    candidate_text = playlist_check.text.lstrip()
                    if playlist_check.status_code >= 400 or not candidate_text.startswith("#EXTM3U"):
                        logger.debug(
                            f"Download ({self.id}) Player manifest candidate rejected: "
                            f"HTTP {playlist_check.status_code}."
                        )
                        continue
                    hls_url = candidate_url
                    playlist_text = candidate_text
                    selected_headers = request_headers
                except Exception as e:
                    logger.debug(
                        f"Download ({self.id}) Player manifest candidate failed: "
                        f"{type(e).__name__}: {e}"
                    )

        try_candidates(candidate_entries)
        if not hls_url:
            captured_hls = _capture_runtime_hls_candidate(self, logger, self.link)
            if captured_hls:
                try_candidates([captured_hls])
        if not hls_url:
            if not silent_if_unavailable:
                logger.error(f"Download ({self.id}) HLS fallback unavailable: decoded playlist URL not found.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            return False
        logger.info(f"Download ({self.id}) Encoded HLS URL detected. Implementing base64-style media decode workaround.")
        assert playlist_text is not None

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
        base_out_path = out_dir / f"{filename_core}.mp4"
        in_batch = bool(getattr(self, "_encoded_hls_batch_total", None))
        if in_batch and base_out_path.exists():
            if _encoded_hls_existing_output_complete(base_out_path):
                logger.info(f'Download ({self.id}) Batch component already present: "{base_out_path.name}" Skipping...')
                self._created_files.append(base_out_path)
                self._last_saved_path = base_out_path
                self.signals.progress.emit(self.item, [
                    (TreeColumn.SIZE, self._format_file_size(base_out_path.stat().st_size)),
                    (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 100) or "100%"),
                    (TreeColumn.STATUS, "✅"),
                ])
                return True
            logger.info(f'Download ({self.id}) Incomplete batch component found: "{base_out_path.name}" Rebuilding...')
            out_path = base_out_path
        else:
            out_path = get_unique_path(out_dir, f"{filename_core}.mp4")
        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, title),
            (TreeColumn.STATUS, "⏳"),
            (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 0) or "0%"),
        ])

        bridge_server = None
        bridge_thread = None
        bridge_state = None
        try:
            ffmpeg_exe = tool_or_name("ffmpeg")
            session_cookie_header = "; ".join(
                f"{cookie.name}={cookie.value}" for cookie in session.cookies.jar
            )
            if session_cookie_header:
                selected_headers["Cookie"] = session_cookie_header
            bridge_server, bridge_thread, bridge_input_url, bridge_state = _start_hls_http_bridge(
                self,
                logger,
                hls_url,
                playlist_text,
                selected_headers,
            )

            cmd = [
                ffmpeg_exe,
                "-y",
                "-hide_banner",
                "-loglevel", "error",
                "-protocol_whitelist", "file,http,tcp,crypto",
                "-allowed_extensions", "ALL",
                "-rw_timeout", "15000000",
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5",
            ]
            cmd.extend([
                "-f", "hls",
                "-i", bridge_input_url,
            ])
            cmd.extend(_hls_mp4_copy_output_args(out_path))
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⏳"),
                (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 50) or "Assembling HLS..."),
            ])
            last_ui_update = [0.0]
            last_activity_log = [time.monotonic()]

            def report_hls_activity(_process) -> None:
                now = time.monotonic()
                if now - last_ui_update[0] < 1:
                    return
                last_ui_update[0] = now
                size = out_path.stat().st_size if out_path.exists() else 0
                percent = None
                transferred = 0
                estimated_total = None
                if bridge_state is not None:
                    percent, transferred, estimated_total = _hls_bridge_progress(bridge_state)
                updates = []
                if size:
                    updates.append((TreeColumn.SIZE, self._format_file_size(size)))
                if percent is not None:
                    updates.append((
                        TreeColumn.PROGRESS,
                        _encoded_hls_batch_progress(self, percent) or f"{percent:.1f}%",
                    ))
                if updates:
                    self.signals.progress.emit(self.item, updates)
                if now - last_activity_log[0] < 15:
                    return
                last_activity_log[0] = now
                if transferred:
                    progress_text = f" {percent:.1f}%;" if percent is not None else ""
                    estimate_text = (
                        f" Estimated final size: ~{self._format_file_size(estimated_total)}."
                        if estimated_total
                        else ""
                    )
                    logger.info(
                        f"Download ({self.id}) HLS assembly{progress_text} "
                        f"{self._format_file_size(transferred)} retrieved."
                        f"{estimate_text}"
                    )
                else:
                    logger.info(f"Download ({self.id}) HLS assembly still working.")

            result = self._run_tracked_process(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                on_wait=report_hls_activity,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            if result.returncode != 0:
                raise Exception(f"ffmpeg HLS assembly failed: {result.stderr.strip()}")

            _extract_hls_subtitle_sidecars(self, logger, bridge_input_url, out_path)
            self._created_files.append(out_path)
            self._last_saved_path = out_path
            self.signals.progress.emit(self.item, [
                (TreeColumn.SIZE, self._format_file_size(out_path.stat().st_size)),
                (TreeColumn.PROGRESS, _encoded_hls_batch_progress(self, 100) or "100%"),
                (TreeColumn.STATUS, "✅"),
            ])
            logger.info(f"Download ({self.id}) Encoded HLS fallback succeeded using authenticated HLS assembly.")
        except Exception as e:
            if self._stop:
                raise
            raise Exception(f"ffmpeg HLS assembly failed: {e}") from e
        finally:
            if bridge_server is not None:
                bridge_server.shutdown()
                bridge_server.server_close()
            if bridge_thread is not None:
                bridge_thread.join(timeout=2)

        return True

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⚠️"),
            ])
            return False
        self._note_403(e)
        logger.error(f"Download ({self.id}) HLS fallback download failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
        ])
        return False
