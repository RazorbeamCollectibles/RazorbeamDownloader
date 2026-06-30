import re
import threading
import urllib.parse
from pathlib import Path


_RESERVED_OUTPUT_PATHS: set[Path] = set()
_RESERVED_OUTPUT_PATHS_LOCK = threading.Lock()


def strip_emojis(text: str) -> str:
    # Remove regional indicator symbols (country flags: U+1F1E6 - U+1F1FF)
    text = re.sub(r'[\U0001f1e6-\U0001f1ff]', '', text)
    # Remove general emojis and symbols (BMP and extended emoji ranges)
    text = re.sub(r'[\U0001f000-\U0001ffff]', '', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def sanitize_filename_core(text: str, fallback: str = "video") -> str:
    text = strip_emojis(str(text or ""))
    text = re.sub(r"[|:]+", " - ", text)
    text = re.sub(r'[\\/*?"<>]+', " ", text)
    text = re.sub(r"\s+", " ", text).strip().rstrip(".")
    return text or fallback


def format_file_size(size_bytes: int | float | None, mode: str = "binary") -> str:
    if not size_bytes:
        return "-"
    size_bytes = float(size_bytes)
    if str(mode or "").lower() == "decimal":
        if size_bytes < 1_000_000:
            return f"{size_bytes / 1000:.2f} KB"
        return f"{size_bytes / 1_000_000:.2f} MB"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.2f} KiB"
    return f"{size_bytes / (1024 * 1024):.2f} MiB"


def source_filename_core_from_url(url: str, fallback: str = "") -> str:
    try:
        path = urllib.parse.urlsplit(str(url or "")).path
        name = urllib.parse.unquote(Path(path).name)
    except Exception:
        name = ""
    if "." in name:
        name = name.rsplit(".", 1)[0]
    return sanitize_filename_core(name, fallback=fallback or "video")


def original_filename_core(info_dict: dict, link: str) -> str:
    for key in ("filename", "url", "fragment_base_url", "webpage_url"):
        value = info_dict.get(key)
        if isinstance(value, str) and value:
            core = source_filename_core_from_url(value, "")
            if core and core.lower() not in {"watch", "playlist", "status", "video"}:
                return core
    for key in ("webpage_url_basename", "display_id", "id"):
        value = info_dict.get(key)
        if value:
            return sanitize_filename_core(str(value), fallback="video")
    return source_filename_core_from_url(link, fallback="video")


def get_unique_path(directory: Path, filename: str) -> Path:
    path = directory / filename
    if not path.exists():
        return path
    
    stem = path.stem
    suffix = path.suffix
    counter = 1
    while True:
        new_path = directory / f"{stem} ({counter}){suffix}"
        if not new_path.exists():
            return new_path
        counter += 1


def reserve_unique_output_path(directory: Path, filename: str) -> Path:
    directory = Path(directory)
    with _RESERVED_OUTPUT_PATHS_LOCK:
        path = directory / filename
        stem = path.stem
        suffix = path.suffix
        counter = 0
        while True:
            candidate = path if counter == 0 else directory / f"{stem} ({counter}){suffix}"
            resolved = candidate.resolve()
            if not candidate.exists() and resolved not in _RESERVED_OUTPUT_PATHS:
                _RESERVED_OUTPUT_PATHS.add(resolved)
                return candidate
            counter += 1


def release_reserved_output_path(path: Path | None) -> None:
    if not path:
        return
    with _RESERVED_OUTPUT_PATHS_LOCK:
        try:
            _RESERVED_OUTPUT_PATHS.discard(Path(path).resolve())
        except Exception:
            pass


