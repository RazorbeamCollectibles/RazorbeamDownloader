from __future__ import annotations

import datetime
import re
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from downloaders.filename import (
    get_unique_path,
    release_reserved_output_path,
    reserve_unique_output_path,
    sanitize_filename_core,
)
from downloaders.hls_fallbacks import (
    _extract_hls_subtitle_sidecars,
    _hls_bridge_progress,
    _hls_mp4_copy_output_args,
    _start_hls_http_bridge,
)
from http_client import browser_cookie_header, chrome_media_headers, chrome_session
from media_decode import normalize_hls_url
from tool_paths import tool_or_name
from utils import TreeColumn


_CAPTURE_SECONDS = 18.0
_CAPTURE_GRACE_SECONDS = 2.5

_ALLOWED_CAPTURED_HEADERS = {
    "accept",
    "accept-language",
    "authorization",
    "cookie",
    "origin",
    "referer",
    "user-agent",
}

_REJECTED_SOURCE_TOKENS = (
    "adserver",
    "doubleclick",
    "googlesyndication",
    "imasdk",
    "pagead",
    "vast",
    "vpaid",
    "/advert",
    "/ads/",
    "/preroll",
    "pre-roll",
)

_DRM_KEY_TOKENS = (
    "com.apple.streamingkeydelivery",
    "com.microsoft.playready",
    "com.widevine",
    "widevine",
    "playready",
    "skd://",
)


@dataclass
class _CapturedHls:
    url: str
    headers: dict[str, str]
    content_type: str = ""
    status: int | None = None
    playlist_text: str | None = None
    response: Any = None
    first_seen: float = 0.0
    observations: int = 1


@dataclass
class _ValidatedHls:
    url: str
    headers: dict[str, str]
    playlist_text: str
    score: float


def _clean_candidate_url(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        raw = normalize_hls_url(raw)
    except Exception:
        pass
    try:
        split = urllib.parse.urlsplit(raw)
        if split.scheme.lower() not in {"http", "https"}:
            return ""
        return urllib.parse.urlunsplit((split.scheme, split.netloc, split.path, split.query, ""))
    except Exception:
        return ""


def _is_rejected_source(url: str) -> bool:
    lower = str(url or "").lower()
    return not lower.startswith(("http://", "https://")) or any(
        token in lower for token in _REJECTED_SOURCE_TOKENS
    )


def _is_drm_playlist(playlist_text: str) -> bool:
    upper = playlist_text.upper()
    if "METHOD=SAMPLE-AES" in upper:
        return True
    lower = playlist_text.lower()
    if any(token in lower for token in _DRM_KEY_TOKENS):
        return True
    # AES-128 with the default identity key format is ordinary HLS encryption
    # and remains supported by ffmpeg through the existing RBD HLS bridge.
    return False


def _playlist_duration_seconds(playlist_text: str) -> float:
    total = 0.0
    for match in re.finditer(r"(?mi)^#EXTINF:([0-9]+(?:\.[0-9]+)?)", playlist_text):
        try:
            total += float(match.group(1))
        except Exception:
            pass
    return total


def _playlist_segment_count(playlist_text: str) -> int:
    count = 0
    next_uri_is_variant = False
    for raw_line in playlist_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.upper().startswith("#EXT-X-STREAM-INF"):
                next_uri_is_variant = True
            continue
        if next_uri_is_variant:
            next_uri_is_variant = False
            continue
        count += 1
    return count


def _playlist_score(candidate: _CapturedHls, playlist_text: str) -> float:
    score = 0.0
    lower_url = candidate.url.lower()
    lower_type = candidate.content_type.lower()

    if candidate.playlist_text:
        score += 45.0
    if "mpegurl" in lower_type:
        score += 25.0
    if ".m3u8" in lower_url:
        score += 10.0
    if "#EXT-X-ENDLIST" in playlist_text.upper():
        score += 10.0
    if "#EXT-X-STREAM-INF" in playlist_text.upper():
        score += 12.0

    duration = _playlist_duration_seconds(playlist_text)
    segments = _playlist_segment_count(playlist_text)
    if duration > 0:
        score += min(90.0, duration / 30.0)
        if duration < 60.0:
            score -= 35.0
    score += min(25.0, segments / 4.0)
    score += min(10.0, max(0, candidate.observations - 1) * 1.5)
    return score


def _parse_hls_attribute_list(value: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for match in re.finditer(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', value, flags=re.I):
        key = match.group(1).upper()
        raw = match.group(2).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            raw = raw[1:-1]
        result[key] = raw
    return result


def _master_variants(playlist_text: str) -> list[dict[str, Any]]:
    lines = playlist_text.splitlines()
    variants: list[dict[str, Any]] = []
    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line.upper().startswith("#EXT-X-STREAM-INF:"):
            continue
        attributes = _parse_hls_attribute_list(line.split(":", 1)[1])
        uri_index = index + 1
        while uri_index < len(lines) and not lines[uri_index].strip():
            uri_index += 1
        if uri_index >= len(lines) or lines[uri_index].lstrip().startswith("#"):
            continue
        width = height = 0
        resolution = attributes.get("RESOLUTION", "")
        match = re.fullmatch(r"(\d+)x(\d+)", resolution, flags=re.I)
        if match:
            width = int(match.group(1))
            height = int(match.group(2))
        try:
            bandwidth = int(attributes.get("AVERAGE-BANDWIDTH") or attributes.get("BANDWIDTH") or 0)
        except Exception:
            bandwidth = 0
        variants.append(
            {
                "stream_index": index,
                "uri_index": uri_index,
                "uri": lines[uri_index].strip(),
                "width": width,
                "height": height,
                "bandwidth": bandwidth,
                "attributes": attributes,
            }
        )
    return variants


def _preferred_hls_height(worker) -> int:
    try:
        table = worker.config.get("tv_movies", {})
        return max(0, int(table.get("preferred_hls_height", 720)))
    except Exception:
        return 720


def _select_master_variant(variants: list[dict[str, Any]], preferred_height: int) -> dict[str, Any] | None:
    if not variants:
        return None
    with_height = [row for row in variants if int(row.get("height") or 0) > 0]
    if not with_height:
        return max(variants, key=lambda row: int(row.get("bandwidth") or 0))
    if preferred_height <= 0:
        return max(with_height, key=lambda row: (int(row["height"]), int(row.get("bandwidth") or 0)))
    exact = [row for row in with_height if int(row["height"]) == preferred_height]
    if exact:
        return max(exact, key=lambda row: int(row.get("bandwidth") or 0))
    return min(
        with_height,
        key=lambda row: (
            abs(int(row["height"]) - preferred_height),
            0 if int(row["height"]) <= preferred_height else 1,
            -int(row.get("bandwidth") or 0),
        ),
    )


def _filter_master_playlist(playlist_text: str, selected: dict[str, Any]) -> str:
    lines = playlist_text.splitlines()
    selected_stream = int(selected["stream_index"])
    selected_uri = int(selected["uri_index"])
    skip_indexes: set[int] = set()
    for variant in _master_variants(playlist_text):
        stream_index = int(variant["stream_index"])
        uri_index = int(variant["uri_index"])
        if stream_index == selected_stream and uri_index == selected_uri:
            continue
        skip_indexes.add(stream_index)
        skip_indexes.add(uri_index)
    filtered = [line for index, line in enumerate(lines) if index not in skip_indexes]
    return "\n".join(filtered).rstrip() + "\n"


def _safe_request_headers(headers: dict[str, str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in (headers or {}).items():
        if key.lower() in _ALLOWED_CAPTURED_HEADERS and value:
            result[key] = str(value)
    return result


def _activate_players(context) -> None:
    # Direct play() catches ordinary HTML5 players without clicking unrelated page UI.
    direct_play_js = """
        () => {
            for (const video of Array.from(document.querySelectorAll('video'))) {
                try {
                    video.muted = true;
                    video.autoplay = true;
                    const p = video.play();
                    if (p && p.catch) p.catch(() => {});
                } catch (_) {}
            }
        }
    """
    selectors = (
        ".vjs-big-play-button",
        ".jw-display-icon-container",
        ".jw-icon-playback",
        ".fp-playbtn",
        ".plyr__control--overlaid",
        "[data-plyr='play']",
        "[aria-label*='play' i]",
        "button[title*='play' i]",
        "button:has-text('Play')",
        "button:has-text('Watch')",
        "button:has-text('Start')",
    )

    for page in list(context.pages):
        for frame in list(page.frames):
            try:
                frame.evaluate(direct_play_js)
            except Exception:
                pass
            for selector in selectors:
                try:
                    locator = frame.locator(selector)
                    count = min(locator.count(), 3)
                except Exception:
                    continue
                for index in range(count):
                    try:
                        item = locator.nth(index)
                        if item.is_visible():
                            item.click(timeout=700)
                    except Exception:
                        pass


def _capture_browser_hls(worker, logger, page_url: str) -> tuple[list[_CapturedHls], str]:
    from downloaders.http_toolkit_proxy_capture import capture_browser_hls_via_mockttp

    logger.info(
        f"Download ({worker.id}) Starting full HTTP Toolkit/Mockttp browser traffic capture."
    )
    raw_candidates, title = capture_browser_hls_via_mockttp(worker, logger, page_url)
    captured: list[_CapturedHls] = []
    for item in raw_candidates:
        try:
            url = _clean_candidate_url(str(item.get("url") or ""))
            if not url or _is_rejected_source(url):
                continue
            captured.append(
                _CapturedHls(
                    url=url,
                    headers=_safe_request_headers(item.get("headers") or {}),
                    content_type=str(item.get("content_type") or ""),
                    status=item.get("status"),
                    playlist_text=item.get("playlist_text") or None,
                    response=None,
                    first_seen=time.monotonic(),
                    observations=max(1, int(item.get("observations") or 1)),
                )
            )
        except Exception as exc:
            logger.debug(
                f"Download ({worker.id}) Ignoring malformed Mockttp HLS candidate: "
                f"{type(exc).__name__}: {exc}"
            )
    if captured:
        logger.info(
            f"Download ({worker.id}) HTTP Toolkit/Mockttp capture returned "
            f"{len(captured)} HLS candidate(s)."
        )
    else:
        logger.info(
            f"Download ({worker.id}) HTTP Toolkit/Mockttp capture found no HLS manifest."
        )
    return captured, title


def _validate_candidates(
    worker,
    logger,
    page_url: str,
    candidates: list[_CapturedHls],
) -> _ValidatedHls | None:
    if not candidates:
        return None

    try:
        session = chrome_session()
    except Exception as exc:
        logger.info(
            f"Download ({worker.id}) Browser HLS validation unavailable "
            f"({type(exc).__name__}: {exc})."
        )
        return None

    try:
        return _validate_candidates_in_session(worker, logger, page_url, candidates, session)
    finally:
        session.close()


def _validate_candidates_in_session(worker, logger, page_url, candidates, session) -> _ValidatedHls | None:

    base_headers = chrome_media_headers(page_url)
    cookie_header, _ = browser_cookie_header(
        worker.config,
        page_url,
        worker_id=worker.id,
        purpose="browser HLS manifest validation",
    )
    if cookie_header:
        base_headers["Cookie"] = cookie_header

    validated: list[_ValidatedHls] = []
    for candidate in candidates:
        if worker._stop:
            return None
        if candidate.status is not None and candidate.status >= 400:
            continue

        request_headers = dict(base_headers)
        request_headers.update(_safe_request_headers(candidate.headers))
        request_headers.setdefault("Referer", page_url)

        playlist_text = (candidate.playlist_text or "").lstrip("\ufeff \t\r\n")
        final_url = candidate.url
        if not playlist_text.startswith("#EXTM3U"):
            try:
                response = session.get(candidate.url, headers=request_headers, timeout=20)
                try:
                    if response.status_code >= 400:
                        logger.debug(
                            f"Download ({worker.id}) Browser HLS candidate rejected: "
                            f"HTTP {response.status_code}."
                        )
                        continue
                    playlist_text = response.text.lstrip("\ufeff \t\r\n")
                    final_url = str(response.url or candidate.url)
                finally:
                    response.close()
            except Exception as exc:
                logger.debug(
                    f"Download ({worker.id}) Browser HLS candidate validation failed: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue

        if not playlist_text.startswith("#EXTM3U"):
            continue
        if _is_drm_playlist(playlist_text):
            logger.debug(
                f"Download ({worker.id}) Browser HLS candidate uses unsupported DRM; skipped."
            )
            continue

        validated.append(
            _ValidatedHls(
                url=final_url,
                headers=request_headers,
                playlist_text=playlist_text,
                score=_playlist_score(candidate, playlist_text),
            )
        )

    if not validated:
        return None

    preferred_height = _preferred_hls_height(worker)
    for item in validated:
        if "#EXT-X-STREAM-INF" not in item.playlist_text.upper():
            continue
        variants = _master_variants(item.playlist_text)
        selected_variant = _select_master_variant(variants, preferred_height)
        if selected_variant is None:
            continue
        available = sorted({int(row.get("height") or 0) for row in variants if int(row.get("height") or 0)})
        selected_height = int(selected_variant.get("height") or 0)
        if selected_height:
            logger.info(
                f"Download ({worker.id}) HLS master qualities: "
                f"{', '.join(f'{height}p' for height in available)}; selecting {selected_height}p."
            )
        item.playlist_text = _filter_master_playlist(item.playlist_text, selected_variant)
        item.score += 300.0

    validated.sort(key=lambda item: item.score, reverse=True)
    return validated[0]


def _fallback_title(worker, browser_title: str) -> str:
    title = str(browser_title or "").strip()
    if not title:
        title = str(getattr(worker, "_prefetched_title", "") or "").strip()
    if not title:
        title = str(getattr(worker, "_display_title_override", "") or "").strip()
    if not title:
        try:
            parsed = urllib.parse.urlsplit(worker.link)
            leaf = urllib.parse.unquote(Path(parsed.path).name).strip()
            title = leaf or parsed.hostname or "video"
        except Exception:
            title = "video"
    return re.sub(r"\s+", " ", title).strip() or "video"


def _filename_core(worker, title: str) -> str:
    core = sanitize_filename_core(title, fallback="video")
    general = worker.config.get("general", {}) if isinstance(worker.config, dict) else {}
    try:
        limit = max(25, int(general.get("filename_character_limit", 100)))
    except Exception:
        limit = 100
    core = core[:limit].rstrip(" .") or "video"

    date_format = general.get("date_format", 0)
    if date_format != 2:
        date_text = datetime.date.today().strftime("%Y-%m-%d")
        if date_format == 0:
            core = f"{core} - {date_text}"
        elif date_format == 1:
            core = f"{date_text} - {core}"
    return core


def _assemble_hls_to_mp4(
    worker,
    logger,
    selected: _ValidatedHls,
    title: str,
) -> bool:
    out_dir = Path(worker.path)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = reserve_unique_output_path(out_dir, f"{_filename_core(worker, title)}.mp4")
    temp_path = get_unique_path(
        out_dir,
        f".{out_path.stem}.rbd-{worker.id}.part.mp4",
    )

    bridge_server = None
    bridge_thread = None
    bridge_state = None
    try:
        worker.signals.progress.emit(
            worker.item,
            [
                (TreeColumn.TITLE, title),
                (TreeColumn.STATUS, "\u23f3"),
                (TreeColumn.PROGRESS, "HLS found; assembling..."),
            ],
        )

        bridge_server, bridge_thread, bridge_input_url, bridge_state = _start_hls_http_bridge(
            worker,
            logger,
            selected.url,
            selected.playlist_text,
            selected.headers,
        )

        ffmpeg_exe = tool_or_name("ffmpeg")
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
            "-f", "hls",
            "-i", bridge_input_url,
        ]
        cmd.extend(_hls_mp4_copy_output_args(temp_path))

        last_ui_update = 0.0
        last_activity_log = time.monotonic()

        def report_hls_activity(_process) -> None:
            nonlocal last_ui_update, last_activity_log
            now = time.monotonic()
            if now - last_ui_update >= 1.0:
                last_ui_update = now
                size = temp_path.stat().st_size if temp_path.exists() else 0
                percent = None
                transferred = 0
                estimated_total = None
                if bridge_state is not None:
                    percent, transferred, estimated_total = _hls_bridge_progress(bridge_state)
                updates = []
                if size:
                    updates.append((TreeColumn.SIZE, worker._format_file_size(size)))
                if percent is not None:
                    updates.append((TreeColumn.PROGRESS, f"{percent:.1f}%"))
                if updates:
                    worker.signals.progress.emit(worker.item, updates)

                if now - last_activity_log >= 15.0:
                    last_activity_log = now
                    if transferred:
                        progress_text = f" {percent:.1f}%;" if percent is not None else ""
                        estimate_text = (
                            f" Estimated final size: ~{worker._format_file_size(estimated_total)}."
                            if estimated_total
                            else ""
                        )
                        logger.info(
                            f"Download ({worker.id}) Browser-captured HLS assembly{progress_text} "
                            f"{worker._format_file_size(transferred)} retrieved."
                            f"{estimate_text}"
                        )
                    else:
                        logger.info(
                            f"Download ({worker.id}) Browser-captured HLS assembly still working."
                        )

        result = worker._run_tracked_process(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            on_wait=report_hls_activity,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if worker._stop:
            return False
        if result.returncode != 0:
            detail = (result.stderr or "").strip()
            raise RuntimeError(f"ffmpeg HLS assembly failed: {detail}")

        if not temp_path.is_file() or temp_path.stat().st_size <= 0:
            raise RuntimeError("ffmpeg returned success but produced no output file.")

        temp_path.replace(out_path)
        _extract_hls_subtitle_sidecars(worker, logger, bridge_input_url, out_path)
        worker._created_files.append(out_path)
        worker._last_saved_path = out_path
        worker.signals.progress.emit(
            worker.item,
            [
                (TreeColumn.SIZE, worker._format_file_size(out_path.stat().st_size)),
                (TreeColumn.PROGRESS, "100%"),
                (TreeColumn.STATUS, "\u2705"),
            ],
        )
        logger.info(
            f"Download ({worker.id}) Browser network HLS fallback succeeded."
        )
        return True
    except Exception as exc:
        if worker._stop:
            logger.info(f"Download ({worker.id}) Browser network HLS fallback stopped.")
            worker.signals.progress.emit(
                worker.item, [(TreeColumn.STATUS, "\u26a0\ufe0f")]
            )
        else:
            logger.error(
                f"Download ({worker.id}) Browser network HLS download failed: {exc!r}"
            )
            worker.signals.progress.emit(
                worker.item, [(TreeColumn.STATUS, "\u274c")]
            )
        return False
    finally:
        if bridge_server is not None:
            try:
                bridge_server.shutdown()
                bridge_server.server_close()
            except Exception:
                pass
        if bridge_thread is not None:
            try:
                bridge_thread.join(timeout=2)
            except Exception:
                pass
        if temp_path.exists():
            try:
                temp_path.unlink()
            except Exception:
                pass
        release_reserved_output_path(out_path)


def download_browser_hls_capture(
    worker,
    logger,
    silent_if_unavailable: bool = False,
) -> bool:
    """Terminal generic fallback: observe Chromium traffic, find HLS, remux to MP4."""
    if worker._stop:
        return False

    worker._browser_hls_manifest_found = False
    candidates, browser_title = _capture_browser_hls(worker, logger, worker.link)
    if worker._stop:
        return False
    selected = _validate_candidates(worker, logger, worker.link, candidates)
    if selected is None:
        if not silent_if_unavailable:
            logger.error(
                f"Download ({worker.id}) Browser network fallback found no playable HLS manifest."
            )
            worker.signals.progress.emit(
                worker.item, [(TreeColumn.STATUS, "\u274c")]
            )
        return False

    worker._browser_hls_manifest_found = True
    title = _fallback_title(worker, browser_title)
    logger.info(
        f"Download ({worker.id}) Playable HLS manifest selected from browser network traffic."
    )
    success = _assemble_hls_to_mp4(worker, logger, selected, title)
    if success:
        try:
            from resolver_memory import record_browser_hls_success

            record_browser_hls_success(worker.link)
        except Exception:
            pass
    return success
