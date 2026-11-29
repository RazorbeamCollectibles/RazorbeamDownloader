import re
import threading
import urllib.parse
from pathlib import Path


_RESERVED_OUTPUT_PATHS: set[Path] = set()
_RESERVED_OUTPUT_PATHS_LOCK = threading.Lock()
_EXPLORER_SAFE_PATH_UNITS = 240
_COLLISION_SUFFIX_RESERVE = 8
_TWITTER_SHORTLINK_RE = re.compile(
    r"(?i)(?<!\w)(?:https?://)?(?:www\.)?t\.co/[A-Za-z0-9_-]+(?:[/?#][^\s]*)?"
)


def strip_emojis(text: str) -> str:
    # Remove regional indicator symbols (country flags: U+1F1E6 - U+1F1FF)
    text = re.sub(r'[\U0001f1e6-\U0001f1ff]', '', text)
    # Remove general emojis and symbols (BMP and extended emoji ranges)
    text = re.sub(r'[\U0001f000-\U0001ffff]', '', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def filename_character_limit(general: dict) -> int:
    try:
        limit = int(general.get("filename_character_limit", 100))
    except (AttributeError, TypeError, ValueError):
        limit = 100
    return max(25, min(180, limit))


def sanitize_filename_core(text: str, fallback: str = "video") -> str:
    text = strip_emojis(str(text or ""))
    text = text.replace("?", "？")
    text = re.sub(r"[|:]+", " - ", text)
    text = re.sub(r'[\\/*"<>]+', " ", text)
    text = re.sub(r"\s+", " ", text).strip().rstrip(".")
    return text or fallback


_BATCH_ACCOUNT_PATH_MARKERS = {
    "c", "channel", "creator", "creators", "model", "models", "profile",
    "tag", "tags", "u", "user", "users",
}


def batch_download_folder_name(link: str, info_dict: dict | None = None) -> str:
    """Resolve a stable batch folder: channel, account, then search query."""
    info = info_dict or {}
    channel = next((
        str(info.get(key) or "").strip()
        for key in ("channel", "playlist_channel")
        if str(info.get(key) or "").strip()
    ), "")
    account = next((
        str(info.get(key) or "").strip()
        for key in ("uploader", "creator", "username", "uploader_id", "channel_id")
        if str(info.get(key) or "").strip()
    ), "")

    query = ""
    url_account = ""
    try:
        parsed = urllib.parse.urlsplit(str(link or ""))
        parts = [urllib.parse.unquote(part).strip() for part in parsed.path.split("/") if part.strip()]
        for index, part in enumerate(parts):
            if part.startswith("@") and len(part) > 1:
                url_account = part[1:]
                break
            if part.casefold() in _BATCH_ACCOUNT_PATH_MARKERS and index + 1 < len(parts):
                url_account = parts[index + 1]
                break
        parsed_query = urllib.parse.parse_qs(parsed.query)
        for key in ("q", "query", "search", "keyword"):
            values = parsed_query.get(key)
            if values and str(values[0]).strip():
                query = str(values[0]).strip()
                break
    except (TypeError, ValueError):
        pass

    selected = channel or account or url_account or query
    if not selected:
        return ""
    return truncate_filename_core(
        sanitize_filename_core(selected, fallback="").rstrip(" .-"),
        120,
    )


def strip_twitter_shortlinks(text: str) -> str:
    text = _TWITTER_SHORTLINK_RE.sub(" ", str(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def truncate_filename_core(text: str, max_utf16_units: int = 190) -> str:
    """Reserve room for extractor-added format IDs, extensions, and part suffixes."""
    text = str(text or "").rstrip(" .")
    if len(text.encode("utf-16-le")) // 2 <= max_utf16_units:
        return text
    suffix = "..."
    budget = max(1, max_utf16_units - len(suffix))
    kept = []
    used = 0
    for character in text:
        units = len(character.encode("utf-16-le")) // 2
        if used + units > budget:
            break
        kept.append(character)
        used += units
    return "".join(kept).rstrip(" .") + suffix


def output_filename_core_limit(
    directory: str | Path,
    general: dict,
    *,
    suffix: str = ".mp4",
    extra_reserve: int = 0,
) -> int:
    """Limit a complete stem by user preference and remaining Explorer path space."""
    configured = filename_character_limit(general)
    parent = str(Path(directory).absolute()).rstrip("\\/")
    parent_units = len(parent.encode("utf-16-le")) // 2
    suffix_units = len(str(suffix or "").encode("utf-16-le")) // 2
    available = (
        _EXPLORER_SAFE_PATH_UNITS
        - parent_units
        - 1
        - suffix_units
        - _COLLISION_SUFFIX_RESERVE
        - max(0, int(extra_reserve))
    )
    return max(1, min(configured, available))


def normalize_output_filename(path: str | Path, general: dict) -> Path:
    """Shorten completed output stems that exceed configured or path-aware limits."""
    path = Path(path)
    limit = output_filename_core_limit(path.parent, general, suffix=path.suffix)
    stem = truncate_filename_core(path.stem, limit)
    if stem == path.stem:
        return path
    target = get_unique_path(path.parent, f"{stem}{path.suffix}")
    path.replace(target)
    return target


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


