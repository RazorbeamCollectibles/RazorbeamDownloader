from __future__ import annotations

import base64
import hashlib
import json
import logging
import mimetypes
from pathlib import Path
import re


_DATA_URI_RE = re.compile(
    r"data:([\w.+-]+/[\w.+-]+)(?:;charset=[^;,\"')\s]+)?;base64,([A-Za-z0-9+/=\r\n]+)",
    re.IGNORECASE,
)
_STYLE_RE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
_MIME_EXTENSIONS = {
    "application/font-woff": ".woff",
    "application/vnd.ms-fontobject": ".eot",
    "font/otf": ".otf",
    "font/ttf": ".ttf",
    "font/woff": ".woff",
    "font/woff2": ".woff2",
    "image/jpeg": ".jpg",
    "image/svg+xml": ".svg",
    "text/css": ".css",
    "video/mp4": ".mp4",
}


def _extension(mime: str) -> str:
    return _MIME_EXTENSIONS.get(mime.casefold()) or mimetypes.guess_extension(mime) or ".bin"


def extract_offline_webpage_assets(html_path: Path, logger: logging.Logger) -> tuple[Path, int]:
    source = Path(html_path)
    if not source.is_file() or source.suffix.casefold() not in {".html", ".htm"}:
        raise ValueError("completed webpage archive is unavailable")
    document = source.read_text(encoding="utf-8", errors="replace")
    output = source.with_name(f"{source.stem} - assets")
    output.mkdir(parents=True, exist_ok=True)

    manifest = []
    seen_payloads = set()
    counters: dict[str, int] = {}
    for match in _DATA_URI_RE.finditer(document):
        mime = match.group(1).casefold()
        try:
            payload = base64.b64decode(re.sub(r"\s+", "", match.group(2)), validate=True)
        except (ValueError, TypeError):
            continue
        if not payload:
            continue
        digest = hashlib.sha256(payload).hexdigest()
        if digest in seen_payloads:
            continue
        seen_payloads.add(digest)
        category = mime.split("/", 1)[0]
        counters[category] = counters.get(category, 0) + 1
        filename = f"{category}-{counters[category]:04d}-{digest[:10]}{_extension(mime)}"
        destination = output / filename
        if not destination.is_file() or destination.stat().st_size != len(payload):
            destination.write_bytes(payload)
        manifest.append({
            "file": filename,
            "mime_type": mime,
            "bytes": len(payload),
            "sha256": digest,
        })

    css_seen = set()
    for css in _STYLE_RE.findall(document):
        css = css.strip()
        if not css:
            continue
        payload = css.encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        if digest in css_seen:
            continue
        css_seen.add(digest)
        counters["stylesheet"] = counters.get("stylesheet", 0) + 1
        filename = f"stylesheet-{counters['stylesheet']:04d}-{digest[:10]}.css"
        destination = output / filename
        if not destination.is_file() or destination.stat().st_size != len(payload):
            destination.write_bytes(payload)
        manifest.append({
            "file": filename,
            "mime_type": "text/css",
            "bytes": len(payload),
            "sha256": digest,
        })

    manifest_path = output / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "source_html": source.name,
                "asset_count": len(manifest),
                "assets": manifest,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    logger.info(f'Extracted {len(manifest)} web page asset(s) to "{output}".')
    return output, len(manifest)
