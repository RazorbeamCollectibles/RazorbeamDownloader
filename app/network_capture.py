from __future__ import annotations

from dataclasses import dataclass
import json
import re
from pathlib import Path
from urllib.parse import urlparse, urlunparse


MEDIA_RE = re.compile(
    r"^(?P<base>https?://[^?#]+/(?P<token>\d{9,}\.[a-f0-9]{16,})/"
    r"(?P<asset>[A-Za-z0-9_-]+)/(?P<version>[^/]+)/)"
    r"(?P<quality>\d{3,4}p)_(?P<kind>init|(?P<number>\d+))\.(?P<ext>mp4|m4s)(?P<query>\?[^#]*)?",
    re.I,
)
MANIFEST_RE = re.compile(
    r"^(?P<base>https?://[^?#]+/(?P<token>\d{9,}\.[a-f0-9]{16,})/"
    r"(?P<asset>[A-Za-z0-9_-]+)/(?P<version>[^/]+)/)"
    r"(?P<name>[^/?#]+?\.(?:m3u8|mpd))(?P<query>\?[^#]*)?",
    re.I,
)


@dataclass(frozen=True)
class CaptureStreamCandidate:
    first_chunk_url: str
    quality: str
    asset_id: str
    headers: dict[str, str]


def _header_dict(headers: object) -> dict[str, str]:
    result: dict[str, str] = {}
    if not isinstance(headers, list):
        return result
    blocked = {
        "accept-encoding",
        "connection",
        "content-length",
        "host",
        "if-modified-since",
        "if-none-match",
    }
    for item in headers:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "").strip()
        if not name or not value or name.lower() in blocked:
            continue
        result[name] = value
    return result


def _first_chunk_url(url: str) -> str | None:
    match = MEDIA_RE.match(url)
    if not match:
        return None
    parsed = urlparse(url)
    filename = f"{match.group('quality')}_00000.m4s"
    path = f"{urlparse(match.group('base')).path}{filename}"
    return urlunparse((parsed.scheme, parsed.netloc, path, "", parsed.query, ""))


def _manifest_match(url: str):
    return MANIFEST_RE.match(url)


def _stream_url(url: str) -> str | None:
    first = _first_chunk_url(url)
    if first:
        return first
    if MANIFEST_RE.match(url):
        return url
    return None


def _quality_rank(quality: str) -> int:
    match = re.match(r"(\d+)", quality or "")
    return int(match.group(1)) if match else 0


def _iter_har_requests(data: object):
    entries = (((data or {}).get("log") or {}).get("entries") or []) if isinstance(data, dict) else []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        request = entry.get("request") or {}
        if isinstance(request, dict):
            yield str(request.get("url") or ""), _header_dict(request.get("headers"))


def _iter_plain_urls(text: str):
    for match in re.finditer(r"https?://[^\s\"'<>]+", text or "", re.I):
        yield match.group(0).rstrip("),;"), {}


def _decode_windows_curl(text: str) -> str:
    text = re.sub(r"\^\s*[\r\n]+\s*", " ", text or "")
    text = re.sub(r"\\\s*[\r\n]+\s*", " ", text)
    return re.sub(r"\^(.)", r"\1", text)


def _iter_curl_requests(text: str):
    decoded = _decode_windows_curl(text)
    if not re.search(r"(^|\s)curl(\.exe)?\s", decoded, re.I):
        return
    url_match = re.search(r"(^|\s)curl(?:\.exe)?\s+(?:--[^\s]+\s+)*[\"'](?P<url>https?://[^\"']+)[\"']", decoded, re.I)
    if not url_match:
        url_match = re.search(r"(^|\s)curl(?:\.exe)?\s+(?P<url>https?://[^\s]+)", decoded, re.I)
    if not url_match:
        return

    headers: dict[str, str] = {}
    blocked = {"accept-encoding", "connection", "content-length", "host", "if-modified-since", "if-none-match"}
    for header_match in re.finditer(r"(?:^|\s)-(?:H|-header)\s+[\"'](?P<header>.*?)[\"'](?=\s+-|$)", decoded, re.I):
        raw_header = header_match.group("header").replace(r"\"", '"').strip()
        if ":" not in raw_header:
            continue
        name, value = raw_header.split(":", 1)
        name = name.strip()
        value = value.strip()
        if name and value and name.lower() not in blocked:
            headers[name] = value
    cookie_match = re.search(r"(?:^|\s)-(?:b|-cookie)\s+[\"'](?P<cookie>.*?)[\"'](?=\s+-|$)", decoded, re.I)
    if cookie_match:
        headers["Cookie"] = cookie_match.group("cookie").strip()
    yield url_match.group("url").strip(), headers


def _header_dict_from_text(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    blocked = {
        "accept-encoding",
        "connection",
        "content-length",
        "host",
        "if-modified-since",
        "if-none-match",
    }
    current_name = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if line.startswith("+"):
            line = line[1:].strip()
        if not line:
            current_name = None
            continue
        match = re.match(r"^([A-Za-z][A-Za-z0-9_-]{1,60})\s*:\s*(.*)$", line)
        if match:
            name = match.group(1).strip()
            value = match.group(2).strip()
            current_name = None
            if name.lower() not in blocked and value:
                result[name] = value
                current_name = name
            elif name.lower() not in blocked and not value:
                current_name = name
            continue
        if current_name and current_name in result:
            result[current_name] = f"{result[current_name]} {line}".strip()
        elif current_name:
            result[current_name] = line
    return result


def _iter_plain_requests(text: str):
    for match in re.finditer(r"https?://[^\s\"'<>]+", text or "", re.I):
        url = match.group(0).rstrip("),;")
        window = text[match.end(): match.end() + 5000]
        yield url, _header_dict_from_text(window)


def extract_segmented_streams_from_capture(path: str | Path) -> list[CaptureStreamCandidate]:
    capture_path = Path(path)
    text = capture_path.read_text(encoding="utf-8", errors="replace")
    requests = []
    try:
        requests.extend(_iter_har_requests(json.loads(text)))
    except Exception:
        pass
    if not requests:
        requests.extend(_iter_curl_requests(text))
    if not requests:
        requests.extend(_iter_plain_requests(text))
    if not requests:
        requests.extend(_iter_plain_urls(text))

    groups: dict[tuple[str, str, str, str, str], dict] = {}
    for url, headers in requests:
        match = MEDIA_RE.match(url) or MANIFEST_RE.match(url)
        if not match:
            continue
        first_url = _stream_url(url)
        if not first_url:
            continue
        parsed = urlparse(first_url)
        quality = match.groupdict().get("quality") or "manifest"
        key = (
            parsed.netloc.lower(),
            match.group("token"),
            match.group("asset"),
            match.group("version"),
            quality,
        )
        group = groups.setdefault(
            key,
            {
                "first_chunk_url": first_url,
                "quality": quality,
                "asset_id": match.group("asset"),
                "headers": {},
                "hits": 0,
                "has_zero": False,
            },
        )
        group["hits"] += 1
        if match.groupdict().get("number") == "0" or MANIFEST_RE.match(url):
            group["has_zero"] = True
            group["headers"] = headers or group["headers"]
        elif headers and not group["headers"]:
            group["headers"] = headers

    candidates = [
        CaptureStreamCandidate(
            first_chunk_url=value["first_chunk_url"],
            quality=value["quality"],
            asset_id=value["asset_id"],
            headers=value["headers"],
        )
        for value in groups.values()
    ]
    candidates.sort(key=lambda item: (_quality_rank(item.quality), item.first_chunk_url), reverse=True)
    return candidates
