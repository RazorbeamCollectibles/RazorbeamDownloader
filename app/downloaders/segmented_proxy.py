from __future__ import annotations

import html
import json
import logging
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp

from cancellation_runtime import run_ytdlp_download
from downloaders.filename import format_file_size, get_unique_path, release_reserved_output_path, reserve_unique_output_path, sanitize_filename_core, source_filename_core_from_url
from downloaders.segmented_proxy_capture import capture_runtime_media
from filename_rules import apply_date_format, basic_utc_filename
from http_client import add_browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session, curl_requests
from tool_paths import installed_or_system_tool
from utils import LOCAL_DATA_DIR, TreeColumn


class _QuietProbeLogger:
    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        pass


def is_init_segment_url(link: str) -> bool:
    try:
        path = urlparse(link).path.lower()
    except Exception:
        path = str(link or "").lower()
    filename = Path(path).name
    return (
        path.endswith("_init.mp4")
        or "/init.mp4" in path
        or filename.startswith("init.")
        or "_init." in filename
        or filename.endswith("_init")
    )


def _decoded_text(text: str) -> str:
    text = html.unescape(text or "").replace("\\/", "/").replace("\\u0026", "&")
    try:
        text = bytes(text, "utf-8").decode("unicode_escape")
    except Exception:
        pass
    return text


def _page_title(page: str, fallback: str) -> str:
    title_match = re.search(r"<title>\s*(.*?)\s*</title>", page, re.I | re.S)
    if title_match:
        title = html.unescape(title_match.group(1))
        title = re.sub(r"\s+", " ", title).strip()
        title = re.sub(r"\s*[-|]\s*[^-|]+$", "", title).strip()
        if title:
            return title
    return fallback


def _selected_result_info(page: str, selected_id: str) -> dict:
    decoded = _decoded_text(page)
    info = {"video_id": selected_id or "", "assets_version": "", "title": "", "duration_s": None}
    if not selected_id:
        return info
    id_match = re.search(rf'"video_id"\s*:\s*"{re.escape(selected_id)}"', decoded)
    selected_index = id_match.start() if id_match else decoded.find(selected_id)
    if selected_index < 0:
        return info
    window = decoded[max(0, selected_index - 1800): selected_index + 1800]

    assets_match = re.search(r'"assets_version"\s*:\s*"([^"]+)"', window)
    if assets_match:
        info["assets_version"] = assets_match.group(1)
    title_match = re.search(r'"title"\s*:\s*"([^"]+)"', window)
    if title_match:
        info["title"] = html.unescape(title_match.group(1)).strip()
    duration_match = re.search(r'"duration_s"\s*:\s*(\d+(?:\.\d+)?)', window)
    if duration_match:
        try:
            info["duration_s"] = float(duration_match.group(1))
        except Exception:
            pass
    return info


def _selected_manifest_urls(page: str, page_url: str, selected_info: dict) -> list[str]:
    decoded = _decoded_text(page)
    selected_id = selected_info.get("video_id") or ""
    assets_version = selected_info.get("assets_version") or ""
    manifests = []
    if selected_id:
        pattern = rf"https?://[^\"'\s<>\\]+/{re.escape(selected_id)}/[^\"'\s<>\\]+/manifest\.json"
        manifests.extend(match.group(0) for match in re.finditer(pattern, decoded, re.I))
        relative_pattern = rf"/[^\"'\s<>\\]+/{re.escape(selected_id)}/[^\"'\s<>\\]+/manifest\.json"
        manifests.extend(urllib.parse.urljoin(page_url, match.group(0)) for match in re.finditer(relative_pattern, decoded, re.I))
    if selected_id and assets_version and not manifests:
        thumb_pattern = rf"(https?://[^\"'\s<>\\]+/{re.escape(selected_id)}/{re.escape(assets_version)})/[^\"'\s<>\\]+"
        thumb_match = re.search(thumb_pattern, decoded, re.I)
        if thumb_match:
            manifests.append(f"{thumb_match.group(1)}/manifest.json")
    return _dedupe(manifests)


def _selected_asset_url_samples(page: str, page_url: str, selected_info: dict) -> list[str]:
    decoded = _decoded_text(page)
    selected_id = selected_info.get("video_id") or _selected_id(page_url)
    if not selected_id:
        return []
    values = []
    for match in re.finditer(r"https?://[^\"'\s<>\\]+", decoded, re.I):
        url = html.unescape(match.group(0)).rstrip("),;")
        if selected_id in url:
            values.append(url)
    for match in re.finditer(rf"/[^\"'\s<>\\]*{re.escape(selected_id)}[^\"'\s<>\\]*", decoded, re.I):
        values.append(urllib.parse.urljoin(page_url, html.unescape(match.group(0)).rstrip("),;")))
    return _dedupe(values)


def _is_signed_proxy_manifest(url: str, selected_info: dict) -> bool:
    if not url:
        return False
    selected_id = selected_info.get("video_id") or ""
    if not selected_id:
        return False
    parsed = urlparse(url)
    path = parsed.path
    if not parsed.netloc.lower().startswith("proxy."):
        return False
    return bool(re.search(rf"/\d+\.[^/]+/{re.escape(selected_id)}/[^/]+/playlist\.m3u8$", path, re.I))


def _prioritized_manifests(manifest_urls: list[str], selected_info: dict) -> list[str]:
    urls = _dedupe(manifest_urls)
    return sorted(urls, key=lambda value: (0 if _is_signed_proxy_manifest(value, selected_info) else 1, value))


def _log_text_snippet(logger, worker_id: int, label: str, text: str, limit: int = 3000) -> None:
    snippet = _decoded_text(text or "")[:limit]
    snippet = snippet.replace("\r", "\\r").replace("\n", "\\n")
    logger.info(f"Download ({worker_id}) {label} snippet ({min(len(text or ''), limit)} chars): {snippet}")


def _query_playback_sources(page: str) -> set[str]:
    decoded = _decoded_text(page)
    sources = set()
    for pattern in (
        r'"queryPlaybackSource"\s*:\s*"([^"]+)"',
        r'\\"queryPlaybackSource\\"\s*:\s*\\"([^"]+)\\"',
    ):
        for match in re.finditer(pattern, decoded):
            sources.add(_decoded_text(match.group(1)))
    return sources


def _drop_media_values(media: dict[str, list[str]], blocked_values: set[str]) -> None:
    if not blocked_values:
        return
    normalized = {value.rstrip("\\") for value in blocked_values}
    for key in ("manifests", "init_segments", "media_segments"):
        media[key] = [
            value for value in media.get(key, [])
            if value.rstrip("\\") not in normalized
        ]


def _page_expected_duration_s(page: str, selected_id: str = "") -> float | None:
    selected_info = _selected_result_info(page, selected_id)
    if selected_info.get("duration_s"):
        return selected_info["duration_s"]
    decoded = _decoded_text(page)
    if selected_id:
        id_match = re.search(rf'"video_id"\s*:\s*"{re.escape(selected_id)}"', decoded)
        selected_index = id_match.start() if id_match else decoded.find(selected_id)
        if selected_index >= 0:
            selected_window = decoded[max(0, selected_index - 2500): selected_index + 2500]
            selected_values = []
            for pattern in (
                r'"duration_s"\s*:\s*(\d+(?:\.\d+)?)',
                r'\\"duration_s\\"\s*:\s*(\d+(?:\.\d+)?)',
            ):
                for match in re.finditer(pattern, selected_window):
                    try:
                        selected_values.append((abs(match.start() - min(2500, selected_index)), float(match.group(1))))
                    except Exception:
                        pass
            if selected_values:
                selected_values.sort(key=lambda item: item[0])
                return selected_values[0][1]

    patterns = (
        r'"duration_s"\s*:\s*(\d+(?:\.\d+)?)',
        r'\\"duration_s\\"\s*:\s*(\d+(?:\.\d+)?)',
    )
    values = []
    for pattern in patterns:
        for match in re.finditer(pattern, decoded):
            try:
                values.append(float(match.group(1)))
            except Exception:
                pass
    if values:
        return max(values)
    iso_match = re.search(r'"duration"\s*:\s*"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?"', decoded)
    if iso_match:
        hours = int(iso_match.group(1) or 0)
        minutes = int(iso_match.group(2) or 0)
        seconds = int(iso_match.group(3) or 0)
        total = hours * 3600 + minutes * 60 + seconds
        return float(total) if total else None
    return None


def _selected_id(link: str) -> str:
    try:
        parsed = urlparse(link)
        query = urllib.parse.parse_qs(parsed.query)
        selected = (query.get("selected") or [""])[0]
        if selected:
            return selected
        parts = [part for part in parsed.path.split("/") if part]
        return parts[-1] if parts else "segmented-media"
    except Exception:
        return "segmented-media"


def _title_from_segment_url(link: str) -> str:
    parsed = urlparse(link)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 3:
        return parts[-3]
    return Path(parsed.path).stem or "segmented-media"


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _sample(values: list[str], limit: int = 5) -> str:
    values = [str(value) for value in values if value]
    if not values:
        return "none"
    shown = values[:limit]
    suffix = f"; +{len(values) - limit} more" if len(values) > limit else ""
    return "; ".join(shown) + suffix


def _merge_media(target: dict[str, list[str]], source: dict[str, list[str]]) -> None:
    for key in ("manifests", "init_segments", "media_segments"):
        target[key] = _dedupe([*target.get(key, []), *source.get(key, [])])


def _linked_asset_urls(page: str, base_url: str) -> list[str]:
    decoded = _decoded_text(page)
    assets = []
    for pattern in (
        r"<script[^>]+src=['\"]([^'\"]+)['\"]",
        r"<link[^>]+href=['\"]([^'\"]+\.(?:js|json)(?:\?[^'\"]*)?)['\"]",
    ):
        for match in re.finditer(pattern, decoded, re.I):
            value = html.unescape(match.group(1)).strip()
            if value:
                assets.append(urllib.parse.urljoin(base_url, value))
    base_host = urlparse(base_url).netloc.lower()
    filtered = []
    for asset in _dedupe(assets):
        parsed = urlparse(asset)
        if parsed.scheme in ("http", "https") and parsed.netloc.lower() == base_host:
            filtered.append(asset)
    return filtered[:24]


def _classify_media_reference(
    value: str,
    base_url: str,
    manifests: list[str],
    init_segments: list[str],
    media_segments: list[str],
    media_type: str = "",
) -> None:
    if not value:
        return
    url = urllib.parse.urljoin(base_url, _decoded_text(html.unescape(value.strip())))
    lower = url.lower()
    media_type = (media_type or "").lower()
    if ".m3u8" in lower or ".mpd" in lower or "mpegurl" in media_type or "dash+xml" in media_type:
        manifests.append(url)
    elif lower.endswith(".m4s") or ".m4s?" in lower:
        media_segments.append(url)
    elif lower.endswith(".mp4") or ".mp4?" in lower:
        if is_init_segment_url(url):
            init_segments.append(url)


def _discover_fluid_player_media(decoded: str, base_url: str) -> dict[str, list[str]]:
    manifests = []
    init_segments = []
    media_segments = []

    for tag_match in re.finditer(r"<source\b([^>]+)>", decoded, re.I | re.S):
        attrs = tag_match.group(1)
        src_match = re.search(r"\bsrc\s*=\s*['\"]([^'\"]+)['\"]", attrs, re.I)
        if not src_match:
            continue
        type_match = re.search(r"\btype\s*=\s*['\"]([^'\"]+)['\"]", attrs, re.I)
        _classify_media_reference(
            src_match.group(1),
            base_url,
            manifests,
            init_segments,
            media_segments,
            type_match.group(1) if type_match else "",
        )

    key_pattern = (
        r"(?:(?:src|source|file|url)\s*[:=]\s*|"
        r"['\"](?:src|source|file|url)['\"]\s*:\s*)['\"]([^'\"]+)['\"]"
    )
    for match in re.finditer(key_pattern, decoded, re.I):
        _classify_media_reference(match.group(1), base_url, manifests, init_segments, media_segments)

    return {
        "manifests": _dedupe(manifests),
        "init_segments": _dedupe(init_segments),
        "media_segments": _dedupe(media_segments),
    }


def _discover_media(page: str, base_url: str) -> dict[str, list[str]]:
    decoded = _decoded_text(page)
    manifests = []
    init_segments = []
    media_segments = []

    if "fluidplayer" in decoded.lower() or "fluid-player" in decoded.lower():
        fluid_media = _discover_fluid_player_media(decoded, base_url)
        manifests.extend(fluid_media["manifests"])
        init_segments.extend(fluid_media["init_segments"])
        media_segments.extend(fluid_media["media_segments"])

    url_pattern = r"https?://[^\"'<>\\\s]+"
    relative_pattern = r"(?<![A-Za-z0-9_./-])(?:\./|/)?[^\"'<>\\\s]+?\.(?:m3u8|mpd|mp4|m4s)(?:\?[^\"'<>\\\s]*)?"
    for match in re.finditer(url_pattern, decoded, re.I):
        url = html.unescape(match.group(0)).rstrip("),;")
        lower = url.lower()
        if ".m3u8" in lower or ".mpd" in lower:
            manifests.append(url)
        elif lower.endswith(".mp4") or ".mp4?" in lower:
            if is_init_segment_url(url):
                init_segments.append(url)
        elif lower.endswith(".m4s") or ".m4s?" in lower:
            media_segments.append(url)

    for match in re.finditer(relative_pattern, decoded, re.I):
        value = html.unescape(match.group(0)).rstrip("),;")
        url = urllib.parse.urljoin(base_url, value)
        lower = url.lower()
        if ".m3u8" in lower or ".mpd" in lower:
            manifests.append(url)
        elif lower.endswith(".mp4") or ".mp4?" in lower:
            if is_init_segment_url(url):
                init_segments.append(url)
        elif lower.endswith(".m4s") or ".m4s?" in lower:
            media_segments.append(url)

    for script_match in re.finditer(r"<script[^>]+type=['\"]application/json['\"][^>]*>(.*?)</script>", decoded, re.I | re.S):
        try:
            payload = json.loads(html.unescape(script_match.group(1)))
        except Exception:
            continue
        stack = [payload]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, str):
                value = urllib.parse.urljoin(base_url, _decoded_text(item))
                lower = value.lower()
                if ".m3u8" in lower or ".mpd" in lower:
                    manifests.append(value)
                elif lower.endswith(".mp4") or ".mp4?" in lower:
                    if is_init_segment_url(value):
                        init_segments.append(value)
                elif lower.endswith(".m4s") or ".m4s?" in lower:
                    media_segments.append(value)

    return {
        "manifests": _dedupe(manifests),
        "init_segments": _dedupe(init_segments),
        "media_segments": _dedupe(media_segments),
    }


def _discover_linked_assets(worker, logger, session, page: str, page_url: str, cookie_jar) -> dict[str, list[str]]:
    media = {"manifests": [], "init_segments": [], "media_segments": []}
    asset_urls = _linked_asset_urls(page, page_url)
    if not asset_urls:
        return media

    logger.info(f"Download ({worker.id}) Segmented proxy discovery scanning {len(asset_urls)} linked asset(s).")
    for asset_url in asset_urls:
        if worker._stop:
            break
        headers = chrome_html_headers(page_url)
        headers.update({
            "Accept": "*/*",
            "Sec-Fetch-Dest": "script",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "same-origin",
        })
        headers = _add_cookie_header(headers, cookie_jar, asset_url)
        try:
            response = session.get(asset_url, headers=headers, timeout=15)
            if response.status_code not in (200, 304):
                continue
            text = response.text
            if len(text) > 3_000_000:
                text = text[:3_000_000]
            discovered = _discover_media(text, asset_url)
            before = sum(len(media[key]) for key in media)
            _merge_media(media, discovered)
            after = sum(len(media[key]) for key in media)
            if after > before:
                logger.info(
                    f"Download ({worker.id}) Segmented proxy linked asset exposed "
                    f"{after - before} additional media reference(s)."
                )
                logger.info(
                    f"Download ({worker.id}) Segmented proxy linked asset references from {asset_url}: "
                    f"manifests={_sample(discovered['manifests'], 3)}; "
                    f"init={_sample(discovered['init_segments'], 3)}; "
                    f"media={_sample(discovered['media_segments'], 3)}."
                )
        except Exception:
            continue
    return media


def _discover_selected_asset_manifests(
    worker,
    logger,
    session,
    page: str,
    page_url: str,
    selected_info: dict,
    cookie_jar,
) -> dict[str, list[str]]:
    media = {"manifests": [], "init_segments": [], "media_segments": []}
    manifest_urls = _selected_manifest_urls(page, page_url, selected_info)
    if not manifest_urls:
        return media
    logger.info(
        f"Download ({worker.id}) Segmented proxy selected asset manifest found. "
        f"Scanning {len(manifest_urls)} manifest file(s)."
    )
    for manifest_url in manifest_urls:
        if worker._stop:
            break
        logger.info(f"Download ({worker.id}) Segmented proxy probing selected manifest URL: {manifest_url}")
        headers = chrome_html_headers(page_url)
        headers.update({
            "Accept": "application/json,text/plain,*/*",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "cross-site",
        })
        headers = _add_cookie_header(headers, cookie_jar, manifest_url)
        try:
            response = session.get(manifest_url, headers=headers, timeout=20)
            if response.status_code != 200:
                logger.info(
                    f"Download ({worker.id}) Segmented proxy selected asset manifest rejected "
                    f"(HTTP status {response.status_code}) at {response.url}."
                )
                continue
            text = response.text
            _log_text_snippet(logger, worker.id, "Segmented proxy selected manifest body", text)
            discovered = _discover_media(text, manifest_url)
            before = sum(len(media[key]) for key in media)
            _merge_media(media, discovered)
            after = sum(len(media[key]) for key in media)
            logger.info(
                f"Download ({worker.id}) Segmented proxy selected asset manifest exposed "
                f"{after - before} media reference(s)."
            )
            logger.info(
                f"Download ({worker.id}) Segmented proxy selected manifest references: "
                f"manifests={_sample(discovered['manifests'], 5)}; "
                f"init={_sample(discovered['init_segments'], 5)}; "
                f"media={_sample(discovered['media_segments'], 5)}."
            )
        except Exception as e:
            logger.info(
                f"Download ({worker.id}) Segmented proxy selected asset manifest rejected "
                f"({type(e).__name__}: {e})."
            )
    return media


def _capture_helpers() -> dict[str, object]:
    return {
        "classify_media_reference": _classify_media_reference,
        "discover_media": _discover_media,
        "is_signed_proxy_manifest": _is_signed_proxy_manifest,
        "merge_media": _merge_media,
        "m4s_sequence_info": _m4s_sequence_info,
        "selected_id": _selected_id,
    }


def _origin_for(link: str) -> str:
    parsed = urlparse(link)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""


def _headers_for(link: str, referer: str) -> dict:
    origin = _origin_for(referer) or _origin_for(link) or referer
    headers = chrome_media_headers(referer)
    headers.update({
        "Origin": origin,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
    })
    return headers


def _manifest_header_variants(manifest_url: str, page_url: str) -> list[tuple[str, dict]]:
    page_origin = _origin_for(page_url)
    manifest_origin = _origin_for(manifest_url)
    same_origin = page_origin and manifest_origin and page_origin == manifest_origin
    sec_fetch_site = "same-origin" if same_origin else "same-site"

    base = chrome_media_headers(page_url)
    base.update({
        "Accept": "application/vnd.apple.mpegurl,application/dash+xml,application/json,text/plain,*/*",
        "Origin": page_origin or manifest_origin,
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": sec_fetch_site,
    })

    no_origin = dict(base)
    no_origin.pop("Origin", None)

    direct = chrome_media_headers(None)
    direct.update({
        "Accept": "application/vnd.apple.mpegurl,application/dash+xml,application/json,text/plain,*/*",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "none",
    })

    direct_origin = dict(direct)
    direct_origin["Origin"] = manifest_origin

    document = chrome_html_headers(page_url)
    document.update({
        "Accept": "application/vnd.apple.mpegurl,application/dash+xml,application/json,text/plain,*/*",
        "Origin": page_origin or manifest_origin,
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": sec_fetch_site,
    })

    return [
        ("manifest cors", base),
        ("manifest cors without origin", no_origin),
        ("manifest direct without referer", direct),
        ("manifest direct with media origin", direct_origin),
        ("manifest document", document),
    ]


def _media_header_variants(media_url: str, page_url: str) -> list[tuple[str, dict]]:
    page_origin = _origin_for(page_url)
    media_origin = _origin_for(media_url)
    media_host = urlparse(media_url).netloc.lower()
    same_origin = page_origin and media_origin and page_origin == media_origin
    sec_fetch_site = "same-origin" if same_origin else "same-site"

    base = chrome_media_headers(page_url)
    base.update({
        "Accept": "video/mp4,video/*;q=0.9,*/*;q=0.8",
        "Origin": page_origin or media_origin,
        "Range": "bytes=0-",
        "Sec-Fetch-Dest": "video",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": sec_fetch_site,
    })

    no_origin = dict(base)
    no_origin.pop("Origin", None)

    empty_dest = dict(base)
    empty_dest["Sec-Fetch-Dest"] = "empty"

    no_range = dict(base)
    no_range.pop("Range", None)

    direct = chrome_media_headers(None)
    direct.update({
        "Accept": "video/mp4,video/*;q=0.9,*/*;q=0.8",
        "Range": "bytes=0-",
        "Sec-Fetch-Dest": "video",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "none",
    })

    direct_origin = dict(direct)
    direct_origin["Origin"] = media_origin

    variants = [
        ("video range", base),
        ("video range without origin", no_origin),
        ("empty-dest range", empty_dest),
        ("video no-range", no_range),
        ("direct range without referer", direct),
        ("direct range with media origin", direct_origin),
    ]

    if media_host == "i.4cdn.org":
        fourchan = chrome_media_headers("https://boards.4chan.org/")
        fourchan.update({
            "Accept": "video/mp4,video/*;q=0.9,*/*;q=0.8",
            "Range": "bytes=0-",
            "Sec-Fetch-Dest": "video",
            "Sec-Fetch-Mode": "no-cors",
            "Sec-Fetch-Site": "cross-site",
        })
        variants.append(("4chan CDN range", fourchan))

    return variants


def _same_m4s_sequence(left_url: str, right_url: str) -> bool:
    left = _m4s_sequence_info(left_url) or (_m4s_sequence_info(_m4s_first_chunk_from_init(left_url) or ""))
    right = _m4s_sequence_info(right_url) or (_m4s_sequence_info(_m4s_first_chunk_from_init(right_url) or ""))
    if not left or not right:
        return False
    return (
        left["parsed"].netloc.lower() == right["parsed"].netloc.lower()
        and left["prefix_path"] == right["prefix_path"]
        and left["quality"].lower() == right["quality"].lower()
    )


def _same_manifest(left_url: str, right_url: str) -> bool:
    left = urlparse(left_url)
    right = urlparse(right_url)
    return left.netloc.lower() == right.netloc.lower() and left.path == right.path


def _captured_header_variants(worker, url: str) -> list[tuple[str, dict]]:
    general = worker.config.get("general", {}) if isinstance(worker.config, dict) else {}
    captured = general.get("segmented_capture_headers") or {}
    if not isinstance(captured, dict):
        return []
    variants = []
    for captured_url, headers in captured.items():
        if not isinstance(headers, dict):
            continue
        if captured_url == url or _same_manifest(captured_url, url) or _same_m4s_sequence(captured_url, url):
            clean = {str(k): str(v) for k, v in headers.items() if k and v}
            if clean:
                variants.append(("captured browser request", clean))
    return variants


def _captured_headers_missing_cookie(worker, url: str) -> bool:
    variants = _captured_header_variants(worker, url)
    return bool(variants) and all("cookie" not in {str(name).lower() for name in headers} for _, headers in variants)


def _content_length_from_headers(headers: dict) -> int:
    content_range = headers.get("Content-Range") or headers.get("content-range") or ""
    match = re.search(r"/(\d+)\s*$", content_range)
    if match:
        try:
            return int(match.group(1))
        except Exception:
            pass
    try:
        return int(headers.get("Content-Length") or headers.get("content-length") or 0)
    except Exception:
        return 0


def _response_rejection_reason(response) -> str | None:
    content_type = (response.headers.get("Content-Type") or "").lower()
    if response.status_code in (403, 404, 410):
        return f"HTTP status {response.status_code}"
    if response.status_code not in (200, 206):
        return f"HTTP status {response.status_code}"
    if "html" in content_type or "image" in content_type or "json" in content_type:
        return content_type or "unexpected content type"
    return None


def _add_cookie_header(headers: dict, cookie_jar, url: str) -> dict:
    headers = dict(headers)
    if cookie_jar is not None:
        try:
            cookie_header = cookie_jar.get_cookie_header(url)
            if cookie_header:
                headers["Cookie"] = cookie_header
        except Exception:
            pass
    return headers


def _download_manifest(worker, logger, worker_logger_cls, manifest_url: str, page_url: str, title: str, cookie_jar) -> bool:
    self = worker
    out_dir = Path(self.path)
    out_dir.mkdir(parents=True, exist_ok=True)
    filename_core = _filename_core(self, title, page_url)
    reserved_output_path = reserve_unique_output_path(out_dir, f"{filename_core}.mp4")
    try:
        outtmpl = str(out_dir / f"{reserved_output_path.stem}.%(ext)s")
        before_files = set(out_dir.glob(f"{reserved_output_path.stem}.*"))
        headers = _headers_for(manifest_url, page_url)
        headers = _add_cookie_header(headers, cookie_jar, manifest_url)
        ydl_opts = {
            "outtmpl": {"default": outtmpl},
            "logger": _QuietProbeLogger(),
            "progress_hooks": [self.progress_hook],
            "noprogress": True,
            "quiet": True,
            "warn_when_outdated": False,
            "overwrites": True,
            "http_headers": headers,
            "external_downloader": {"default": "ffmpeg"},
            "hls_prefer_native": False,
        }
        ffmpeg_exe = installed_or_system_tool("ffmpeg")
        if ffmpeg_exe:
            ydl_opts["ffmpeg_location"] = ffmpeg_exe

        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, page_url),
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
        ])
        last_error = None
        rejected_profiles = []
        for variant_name, variant_headers in [
            *_captured_header_variants(self, manifest_url),
            *_manifest_header_variants(manifest_url, page_url),
        ]:
            if self._stop:
                raise Exception("User cancelled download.")
            headers = _add_cookie_header(variant_headers, cookie_jar, manifest_url)
            ydl_opts["http_headers"] = headers
            logger.info(
                f"Download ({self.id}) Segmented proxy manifest detected. "
                f"Testing {variant_name} request."
            )
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    run_ytdlp_download(self, ydl, [manifest_url])
                last_error = None
                break
            except Exception as e:
                if self._stop:
                    raise
                last_error = e
                message = str(e)
                status_match = re.search(r"HTTP Error\s+(\d+)", message)
                status = status_match.group(1) if status_match else type(e).__name__
                rejected_profiles.append(f"{variant_name}: {status}")
        if last_error is not None:
            summary = "; ".join(rejected_profiles) if rejected_profiles else type(last_error).__name__
            logger.info(
                f"Download ({self.id}) Segmented proxy manifest candidate rejected "
                f"after {len(rejected_profiles)} request profile(s): {summary}."
            )
            return False

        new_files = [
            path for path in out_dir.glob(f"{reserved_output_path.stem}.*")
            if path not in before_files and path.is_file()
        ]
        if not new_files:
            new_files = [path for path in out_dir.glob(f"{reserved_output_path.stem}.*") if path.is_file()]
        if not new_files:
            logger.error(f"Download ({self.id}) Segmented proxy manifest download produced no output file.")
            return False
        self._last_saved_path = max(new_files, key=lambda path: path.stat().st_mtime)
        self._created_files.append(self._last_saved_path)
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "\u2705"),
        ])
        logger.info(f"Download ({self.id}) Segmented proxy manifest download succeeded.")
        return True
    finally:
        release_reserved_output_path(reserved_output_path)


def _filename_core(worker, title: str, source_url: str = "") -> str:
    general = worker.config.get("general", {}) if isinstance(worker.config, dict) else {}
    if general.get("utc_filenames_only", False):
        return basic_utc_filename()
    source_id = _selected_id(source_url) or source_filename_core_from_url(source_url, "")
    source_id = sanitize_filename_core(source_id, fallback="segmented-media")
    clean_title = sanitize_filename_core(title, fallback="")
    fn_format = int(general.get("filename_format", 0) or 0)
    if fn_format == 0:
        filename_core = source_id
    elif fn_format == 1:
        filename_core = clean_title or source_id
    elif fn_format == 2:
        filename_core = f"{source_id} - {clean_title}" if clean_title else source_id
    else:
        filename_core = f"{clean_title} - {source_id}" if clean_title else source_id
    return apply_date_format(filename_core, int(general.get("date_format", 0) or 0))


def _m4s_sequence_info(media_url: str) -> dict | None:
    parsed = urlparse(media_url)
    filename = Path(parsed.path).name
    match = re.match(r"^(?P<quality>\d{3,4}p)_(?P<number>\d+)\.m4s$", filename, re.I)
    if not match:
        return None
    prefix_path = parsed.path[: -len(filename)]
    return {
        "url": media_url,
        "parsed": parsed,
        "prefix_path": prefix_path,
        "quality": match.group("quality"),
        "digits": len(match.group("number")),
        "start": int(match.group("number")),
    }


def _m4s_first_chunk_from_init(init_url: str) -> str | None:
    parsed = urlparse(init_url)
    filename = Path(parsed.path).name
    match = re.match(r"^(?P<quality>\d{3,4}p)_init\.mp4$", filename, re.I)
    if not match:
        return None
    prefix_path = parsed.path[: -len(filename)]
    return _build_url_like(parsed, f"{prefix_path}{match.group('quality')}_00000.m4s")


def _build_url_like(parsed, path: str) -> str:
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, "", parsed.query, ""))


def _m4s_url_from_info(info: dict, index: int) -> str:
    filename = f"{info['quality']}_{index:0{info['digits']}d}.m4s"
    return _build_url_like(info["parsed"], f"{info['prefix_path']}{filename}")


def _init_url_from_info(info: dict) -> str:
    return _build_url_like(info["parsed"], f"{info['prefix_path']}{info['quality']}_init.mp4")


def _sequence_infos(media_urls: list[str]) -> list[dict]:
    infos = []
    for url in media_urls:
        info = _m4s_sequence_info(url)
        if info:
            infos.append(info)
    if not infos:
        return []
    by_key = {}
    for info in infos:
        key = (info["parsed"].scheme, info["parsed"].netloc, info["prefix_path"], info["quality"])
        current = by_key.get(key)
        if current is None or info["start"] < current["start"]:
            by_key[key] = info
    return sorted(
        by_key.values(),
        key=lambda item: int(re.match(r"(\d+)", item["quality"]).group(1) or 0),
        reverse=True,
    )


def _download_response_bytes(worker, logger, session, url: str, page_url: str, cookie_jar, label: str) -> bytes | None:
    self = worker
    rejections = []
    variants = [*_captured_header_variants(self, url), *_media_header_variants(url, page_url)]
    for variant_name, variant_headers in variants:
        if self._stop:
            raise Exception("User cancelled download.")
        headers = _add_cookie_header(variant_headers, cookie_jar, url)
        try:
            response = session.get(url, headers=headers, stream=True, timeout=30)
        except Exception as e:
            rejections.append(f"{variant_name}: {type(e).__name__} {e}")
            continue
        reason = _response_rejection_reason(response)
        if reason is not None:
            content_type = response.headers.get("Content-Type") or response.headers.get("content-type") or "no content-type"
            rejections.append(f"{variant_name}: {reason}, {content_type}, final URL {response.url}")
            response.close()
            continue
        self._set_active_response(response)
        try:
            chunks = []
            for chunk in response.iter_content(chunk_size=1024 * 256):
                if self._stop:
                    raise Exception("User cancelled download.")
                if chunk:
                    chunks.append(chunk)
            logger.info(f"Download ({self.id}) Segmented proxy {label} accepted by {variant_name}: {url}")
            return b"".join(chunks)
        finally:
            self._clear_active_response()
            response.close()
    logger.info(
        f"Download ({self.id}) Segmented proxy {label} unavailable at {url}. "
        f"Attempts: {'; '.join(rejections) if rejections else 'no attempts'}."
    )
    return None


def _ffmpeg_remux_fragmented_mp4(worker, logger, source_path: Path, final_path: Path, expected_duration_s: float | None) -> bool:
    self = worker
    ffmpeg_exe = installed_or_system_tool("ffmpeg")
    if not ffmpeg_exe:
        logger.info(f"Download ({self.id}) Segmented proxy ffmpeg unavailable; keeping fragmented MP4 container.")
        shutil.move(str(source_path), str(final_path))
        return True

    temp_output = final_path.with_suffix(".remuxing.mp4")
    if temp_output.exists():
        try:
            temp_output.unlink()
        except Exception:
            pass
    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(source_path),
        "-map",
        "0",
        "-map_metadata",
        "0",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(temp_output),
    ]
    logger.info(f"Download ({self.id}) Segmented proxy: Remuxing fragments via ffmpeg.")
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    last_bucket = -1
    try:
        while True:
            if self._stop:
                process.terminate()
                raise Exception("User cancelled download.")
            line = process.stdout.readline() if process.stdout else ""
            if not line and process.poll() is not None:
                break
            if not line:
                time.sleep(0.05)
                continue
            line = line.strip()
            if expected_duration_s and line.startswith("out_time_ms="):
                try:
                    out_s = int(line.split("=", 1)[1]) / 1_000_000
                    bucket = min(100, int((out_s / expected_duration_s * 100) // 5) * 5)
                    if bucket > last_bucket:
                        last_bucket = bucket
                        logger.info(f"Download ({self.id}) Segmented proxy ffmpeg {bucket}% processed.")
                except Exception:
                    pass
        if process.wait(timeout=2) != 0 or not temp_output.exists() or temp_output.stat().st_size <= 0:
            return False
        shutil.move(str(temp_output), str(final_path))
        return True
    finally:
        if process.poll() is None:
            try:
                process.kill()
            except Exception:
                pass
        if temp_output.exists() and not final_path.exists():
            try:
                temp_output.unlink()
            except Exception:
                pass


def _download_m4s_sequence(
    worker,
    logger,
    media_urls: list[str],
    page_url: str,
    title: str,
    session,
    cookie_jar,
    expected_duration_s: float | None = None,
) -> bool:
    self = worker
    infos = _sequence_infos(media_urls)
    if not infos:
        return False

    out_dir = Path(self.path)
    out_dir.mkdir(parents=True, exist_ok=True)

    for info in infos:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False
        init_url = _init_url_from_info(info)
        logger.info(
            f"Download ({self.id}) Segmented proxy chunk sequence detected "
            f"({info['quality']}). Fetching init and media fragments."
        )
        logger.info(f"Download ({self.id}) Segmented proxy chunk init URL: {init_url}")
        logger.info(f"Download ({self.id}) Segmented proxy first chunk URL: {_m4s_url_from_info(info, 0)}")
        init_bytes = _download_response_bytes(self, logger, session, init_url, page_url, cookie_jar, "init segment")
        if not init_bytes:
            if _captured_headers_missing_cookie(self, init_url):
                logger.info(
                    f"Download ({self.id}) Segmented proxy imported capture is missing Cookie headers; "
                    "sanitized HAR export likely removed required signed session data."
                )
            logger.info(f"Download ({self.id}) Segmented proxy chunk sequence rejected: init segment unavailable.")
            continue

        filename_core = _filename_core(self, title, page_url)
        final_path = get_unique_path(out_dir, f"{filename_core}.mp4")
        temp_path = final_path.with_suffix(".fragmented.mp4.part")
        if temp_path.exists():
            try:
                temp_path.unlink()
            except Exception:
                pass
        downloaded_segments = 0
        consecutive_misses = 0
        last_bucket = -1
        max_segments = 2500
        estimated_segments = None
        if expected_duration_s:
            estimated_segments = max(1, int(round(expected_duration_s / 4)))

        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, page_url),
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
            (TreeColumn.SIZE, "-"),
        ])
        try:
            with open(temp_path, "wb") as out_file:
                self._track_partial_file(temp_path)
                out_file.write(init_bytes)
                index = 0
                while index < max_segments:
                    if self._stop:
                        raise Exception("User cancelled download.")
                    segment_url = _m4s_url_from_info(info, index)
                    segment_bytes = _download_response_bytes(self, logger, session, segment_url, page_url, cookie_jar, f"segment {index}")
                    if not segment_bytes:
                        consecutive_misses += 1
                        if downloaded_segments > 0 or consecutive_misses >= 3:
                            break
                        index += 1
                        continue
                    consecutive_misses = 0
                    out_file.write(segment_bytes)
                    downloaded_segments += 1
                    if estimated_segments:
                        percent = min(99, downloaded_segments / estimated_segments * 100)
                        bucket = int(percent // 5) * 5
                        self.signals.progress.emit(self.item, [(TreeColumn.PROGRESS, f"{percent:.1f}%")])
                        if bucket > last_bucket:
                            last_bucket = bucket
                            if bucket > 0:
                                logger.info(f"Download ({self.id}) Segmented proxy chunks {bucket}% downloaded.")
                    elif downloaded_segments % 25 == 0:
                        logger.info(f"Download ({self.id}) Segmented proxy downloaded {downloaded_segments} chunk(s).")
                    index += 1
                self._untrack_partial_file(temp_path)

            if downloaded_segments <= 0:
                logger.info(f"Download ({self.id}) Segmented proxy chunk sequence rejected: no media fragments downloaded.")
                try:
                    temp_path.unlink()
                except Exception:
                    pass
                continue

            logger.info(f"Download ({self.id}) Segmented proxy downloaded {downloaded_segments} chunk(s).")
            if not _ffmpeg_remux_fragmented_mp4(self, logger, temp_path, final_path, expected_duration_s):
                logger.info(f"Download ({self.id}) Segmented proxy ffmpeg remux failed; keeping fragmented MP4 container.")
                shutil.move(str(temp_path), str(final_path))

            duration = self._probe_video_duration(final_path)
            if expected_duration_s and duration is not None and duration < expected_duration_s * 0.5:
                logger.info(
                    f"Download ({self.id}) Segmented proxy chunk sequence rejected: "
                    f"assembled duration {duration:.1f}s is shorter than expected {expected_duration_s:.1f}s."
                )
                try:
                    final_path.unlink()
                except Exception:
                    pass
                continue

            self._created_files.append(final_path)
            self._last_saved_path = final_path
            self.signals.progress.emit(self.item, [
                (TreeColumn.PROGRESS, "100%"),
                (TreeColumn.STATUS, "\u2705"),
                (TreeColumn.SIZE, self._format_file_size(final_path.stat().st_size)),
            ])
            logger.info(f"Download ({self.id}) Segmented proxy chunk assembly succeeded.")
            return True
        except Exception:
            try:
                self._untrack_partial_file(temp_path)
            except Exception:
                pass
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except Exception:
                pass
            raise
    return False


def _download_media_candidate(
    worker,
    logger,
    media_url: str,
    page_url: str,
    title: str,
    session,
    cookie_jar,
    expected_duration_s: float | None = None,
) -> bool:
    self = worker
    out_dir = Path(self.path)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(urlparse(media_url).path).suffix or ".mp4"

    logger.info(f"Download ({self.id}) Segmented proxy media candidate detected. Testing direct media access.")
    response = None
    accepted_variant = ""
    variants = [*_captured_header_variants(self, media_url), *_media_header_variants(media_url, page_url)]
    for variant_name, variant_headers in variants:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False
        headers = _add_cookie_header(variant_headers, cookie_jar, media_url)
        response = session.get(media_url, headers=headers, stream=True, timeout=30)
        reason = _response_rejection_reason(response)
        if reason is None:
            accepted_variant = variant_name
            break
        logger.info(
            f"Download ({self.id}) Segmented proxy media candidate rejected by "
            f"{variant_name} request ({reason})."
        )
        response.close()
        response = None

    if response is None:
        return False

    self._set_active_response(response)
    out_path = get_unique_path(out_dir, f"{_filename_core(self, title, page_url)}{suffix}")
    try:
        logger.info(
            f"Download ({self.id}) Segmented proxy media candidate accepted by "
            f"{accepted_variant} request."
        )
        total_size = _content_length_from_headers(response.headers)
        downloaded_size = 0
        last_bucket = -1
        start_time = time.time()
        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, page_url),
            (TreeColumn.STATUS, "\u23f3"),
            (TreeColumn.PROGRESS, "0%"),
            (TreeColumn.SIZE, self._format_file_size(total_size)),
        ])

        with open(out_path, "wb") as out_file:
            self._track_partial_file(out_path)
            for chunk in response.iter_content(chunk_size=1024 * 256):
                if self._stop:
                    raise Exception("User cancelled download.")
                if not chunk:
                    continue
                out_file.write(chunk)
                downloaded_size += len(chunk)
                percent = downloaded_size / total_size * 100 if total_size else 0
                bucket = int(percent // 5) * 5 if total_size else 0
                elapsed = time.time() - start_time
                speed = downloaded_size / elapsed if elapsed > 0 else 0
                self.signals.progress.emit(self.item, [
                    (TreeColumn.PROGRESS, f"{percent:.1f}%" if total_size else "N/A"),
                    (TreeColumn.SIZE, self._format_file_size(downloaded_size)),
                ])
                if total_size and bucket > last_bucket:
                    last_bucket = bucket
                    if bucket > 0:
                        logger.info(f"Download ({self.id}) Segmented proxy media {bucket}% downloaded.")
            self._untrack_partial_file(out_path)

        if total_size and downloaded_size < total_size:
            raise Exception("Incomplete media response.")
        duration = self._probe_video_duration(out_path)
        if (
            expected_duration_s
            and expected_duration_s >= 60
            and duration is not None
            and duration < expected_duration_s * 0.5
        ):
            try:
                out_path.unlink()
            except Exception:
                pass
            logger.info(
                f"Download ({self.id}) Segmented proxy media candidate rejected: "
                f"component duration {duration:.1f}s is shorter than expected {expected_duration_s:.1f}s."
            )
            return False
        if duration is not None and duration <= 1:
            try:
                out_path.unlink()
            except Exception:
                pass
            logger.info(f"Download ({self.id}) Segmented proxy media candidate rejected: init/short fragment only.")
            return False
        if not self._is_playable_video_file(out_path):
            try:
                out_path.unlink()
            except Exception:
                pass
            logger.info(f"Download ({self.id}) Segmented proxy media candidate rejected: not a playable final video.")
            return False

        self._created_files.append(out_path)
        self._last_saved_path = out_path
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "\u2705"),
        ])
        logger.info(f"Download ({self.id}) Segmented proxy media candidate download succeeded.")
        return True
    finally:
        self._clear_active_response()
        response.close()


def download_segmented_proxy(worker, logger, worker_logger_cls) -> bool:
    self = worker
    try:
        curl_requests()
    except Exception as e:
        logger.error(f"Download ({self.id}) curl-cffi unavailable for segmented proxy discovery: {e}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
        return False

    session = chrome_session()

    if ".m3u8" in self.link.lower() or ".mpd" in self.link.lower():
        logger.info(f"Download ({self.id}) Segmented proxy manifest URL detected. Downloading playable stream.")
        title = _title_from_segment_url(self.link)
        if _download_manifest(self, logger, worker_logger_cls, self.link, self.link, title, None):
            return True
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False

    direct_chunk = None
    if _m4s_sequence_info(self.link):
        direct_chunk = self.link
    elif is_init_segment_url(self.link):
        direct_chunk = _m4s_first_chunk_from_init(self.link)
    if direct_chunk:
        logger.info(f"Download ({self.id}) Segmented proxy signed media URL detected. Assembling chunk sequence.")
        title = _title_from_segment_url(direct_chunk)
        if _download_m4s_sequence(self, logger, [direct_chunk], self.link, title, session, None, None):
            return True
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False
    if is_init_segment_url(self.link):
        logger.info(f"Download ({self.id}) Segmented MP4 init file detected; media chunks are required.")
        logger.info(f"Download ({self.id}) ALERT: Segmented protected media detected; RBD cannot download an init segment by itself.")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False

    headers = chrome_html_headers(self.link)
    headers.update({
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
    })
    cookie_jar = add_browser_cookie_header(headers, self.config, self.link, worker_id=self.id, purpose="segmented proxy discovery")

    try:
        logger.info(f"Download ({self.id}) Segmented proxy page detected. Searching for manifests and media segments.")
        response = session.get(self.link, headers=headers, timeout=25)
        if response.status_code == 403:
            logger.error(
                f"Download ({self.id}) Segmented proxy page returned HTTP 403. "
                "Fresh browser cookies or a non-expired page session may be required."
            )
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
            return False
        response.raise_for_status()
        page = response.text
        if "fluidplayer" in page.lower() or "fluid-player" in page.lower():
            logger.info(f"Download ({self.id}) Fluid Player markup detected. Scanning player sources.")
        selected_id = _selected_id(self.link)
        selected_info = _selected_result_info(page, selected_id)
        if selected_info.get("video_id"):
            parts = [f"selected id {selected_info['video_id']}"]
            if selected_info.get("assets_version"):
                parts.append(f"asset version {selected_info['assets_version']}")
            if selected_info.get("duration_s"):
                parts.append(f"duration {selected_info['duration_s']:.1f}s")
            logger.info(f"Download ({self.id}) Segmented proxy selected result: {', '.join(parts)}.")
            logger.info(
                f"Download ({self.id}) Segmented proxy page selected-id URL samples: "
                f"{_sample(_selected_asset_url_samples(page, self.link, selected_info), 10)}"
            )

        media = {"manifests": [], "init_segments": [], "media_segments": []}
        selected_media = _discover_selected_asset_manifests(self, logger, session, page, self.link, selected_info, cookie_jar)
        _merge_media(media, selected_media)
        page_media = _discover_media(page, self.link)
        _drop_media_values(page_media, _query_playback_sources(page))
        _merge_media(media, page_media)
        linked_media = _discover_linked_assets(self, logger, session, page, self.link, cookie_jar)
        _drop_media_values(linked_media, _query_playback_sources(page))
        _merge_media(media, linked_media)
        exact_chunk_urls = [
            chunk_url for chunk_url in (_m4s_first_chunk_from_init(url) for url in media["init_segments"])
            if chunk_url
        ]
        if exact_chunk_urls:
            media["media_segments"] = _dedupe([*media["media_segments"], *exact_chunk_urls])
            logger.info(
                f"Download ({self.id}) Segmented proxy inferred "
                f"{len(exact_chunk_urls)} exact chunk sequence candidate(s) from init segment metadata."
            )
            logger.info(f"Download ({self.id}) Segmented proxy exact chunk candidates: {_sample(exact_chunk_urls, 6)}")
        if media["init_segments"]:
            logger.info(f"Download ({self.id}) Segmented proxy discovered init segment URL(s): {_sample(media['init_segments'], 8)}")
        logger.info(
            f"Download ({self.id}) Segmented proxy discovery found "
            f"{len(media['manifests'])} manifest(s), "
            f"{len(media['init_segments'])} init segment(s), "
            f"{len(media['media_segments'])} media segment candidate(s)."
        )

        title = selected_info.get("title") or _page_title(page, selected_id)
        expected_duration_s = _page_expected_duration_s(page, selected_id)
        if expected_duration_s:
            logger.info(f"Download ({self.id}) Segmented proxy expected duration: {expected_duration_s:.1f}s.")

        for manifest_url in _prioritized_manifests(media["manifests"], selected_info):
            if self._stop:
                logger.info(f"Download ({self.id}) stopped.")
                return False
            if _download_manifest(self, logger, worker_logger_cls, manifest_url, self.link, title, cookie_jar):
                return True

        if _download_m4s_sequence(self, logger, media["media_segments"], self.link, title, session, cookie_jar, expected_duration_s):
            return True

        standalone_media_urls = [url for url in media["media_segments"] if not _m4s_sequence_info(url)]
        for media_url in standalone_media_urls:
            if self._stop:
                logger.info(f"Download ({self.id}) stopped.")
                return False
            if _download_media_candidate(self, logger, media_url, self.link, title, session, cookie_jar, expected_duration_s):
                return True

        logger.info(f"Download ({self.id}) Segmented proxy automatic network capture starting.")
        runtime_media = capture_runtime_media(
            self,
            logger,
            self.link,
            selected_info,
            cookie_jar,
            visible=False,
            known_manifest_urls=media["manifests"],
            helpers=_capture_helpers(),
        )
        if any(runtime_media.values()):
            logger.info(f"Download ({self.id}) Segmented proxy automatic network capture produced candidates. Retrying.")
            for manifest_url in _prioritized_manifests(runtime_media["manifests"], selected_info):
                if self._stop:
                    logger.info(f"Download ({self.id}) stopped.")
                    return False
                if _download_manifest(self, logger, worker_logger_cls, manifest_url, self.link, title, cookie_jar):
                    return True
            if _download_m4s_sequence(self, logger, runtime_media["media_segments"], self.link, title, session, cookie_jar, expected_duration_s):
                return True
            standalone_runtime_urls = [url for url in runtime_media["media_segments"] if not _m4s_sequence_info(url)]
            for media_url in standalone_runtime_urls:
                if self._stop:
                    logger.info(f"Download ({self.id}) stopped.")
                    return False
                if _download_media_candidate(self, logger, media_url, self.link, title, session, cookie_jar, expected_duration_s):
                    return True
            if standalone_runtime_urls and not self._stop:
                logger.info(
                    f"Download ({self.id}) Segmented proxy component candidate rejected; "
                    "continuing network capture for the next stream candidate."
                )
                logger.info(f"Download ({self.id}) Segmented proxy: Retrying with refined parameters...")
                retry_media = capture_runtime_media(
                    self,
                    logger,
                    self.link,
                    selected_info,
                    cookie_jar,
                    visible=False,
                    known_manifest_urls=runtime_media["manifests"] or media["manifests"],
                    helpers=_capture_helpers(),
                )
                if any(retry_media.values()):
                    before = {key: set(runtime_media[key]) for key in runtime_media}
                    _merge_media(runtime_media, retry_media)
                    new_m4s_urls = [url for url in runtime_media["media_segments"] if url not in before["media_segments"]]
                    new_manifest_urls = [url for url in runtime_media["manifests"] if url not in before["manifests"]]
                    for manifest_url in _prioritized_manifests(new_manifest_urls, selected_info):
                        if self._stop:
                            logger.info(f"Download ({self.id}) stopped.")
                            return False
                        if _download_manifest(self, logger, worker_logger_cls, manifest_url, self.link, title, cookie_jar):
                            return True
                    if _download_m4s_sequence(self, logger, new_m4s_urls, self.link, title, session, cookie_jar, expected_duration_s):
                        return True
                    for media_url in [url for url in new_m4s_urls if not _m4s_sequence_info(url)]:
                        if self._stop:
                            logger.info(f"Download ({self.id}) stopped.")
                            return False
                        if _download_media_candidate(self, logger, media_url, self.link, title, session, cookie_jar, expected_duration_s):
                            return True
        else:
            logger.info(f"Download ({self.id}) Segmented proxy automatic network capture found no playable candidates.")

        if not self._stop:
            logger.info(f"Download ({self.id}) Segmented proxy offscreen browser capture starting.")
            logger.info(
                f"Download ({self.id}) Segmented proxy offscreen capture probing the player network automatically."
            )
            supervised_media = capture_runtime_media(
                self,
                logger,
                self.link,
                selected_info,
                cookie_jar,
                visible=True,
                known_manifest_urls=runtime_media["manifests"] or media["manifests"],
                helpers=_capture_helpers(),
            )
            if any(supervised_media.values()):
                logger.info(f"Download ({self.id}) Segmented proxy supervised capture produced candidates. Retrying.")
                for manifest_url in _prioritized_manifests(supervised_media["manifests"], selected_info):
                    if self._stop:
                        logger.info(f"Download ({self.id}) stopped.")
                        return False
                    if _download_manifest(self, logger, worker_logger_cls, manifest_url, self.link, title, cookie_jar):
                        return True
                if _download_m4s_sequence(self, logger, supervised_media["media_segments"], self.link, title, session, cookie_jar, expected_duration_s):
                    return True
                for media_url in [url for url in supervised_media["media_segments"] if not _m4s_sequence_info(url)]:
                    if self._stop:
                        logger.info(f"Download ({self.id}) stopped.")
                        return False
                    if _download_media_candidate(self, logger, media_url, self.link, title, session, cookie_jar, expected_duration_s):
                        return True
            else:
                logger.info(f"Download ({self.id}) Segmented proxy supervised capture found no playable candidates.")

        if media["init_segments"]:
            logger.info(f"Download ({self.id}) Segmented proxy init segment candidate detected.")
            if media["media_segments"]:
                logger.info(f"Download ({self.id}) Segmented proxy media segment candidate detected.")
            logger.info(
                f"Download ({self.id}) ALERT: Segmented protected media detected; "
                "RBD could not locate a playable manifest for the media chunks."
            )
        else:
            logger.info(
                f"Download ({self.id}) ALERT: Segmented proxy page did not expose a playable manifest, "
                "and discovered media candidates were not directly downloadable."
            )
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False
    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u26a0\ufe0f")])
            return False
        logger.error(f"Download ({self.id}) Segmented proxy discovery failed: {e!r}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return False
