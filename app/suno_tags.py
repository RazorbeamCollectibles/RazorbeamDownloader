"""Windows-visible Suno MP3 property mappings."""

from datetime import datetime, timezone


SOURCE_LABELS = {
    "none": "(empty)",
    "title": "Song title",
    "artist": "Creator",
    "style_labels": "Style labels",
    "style_prompt": "Full style prompt",
    "lyrics": "Lyrics",
    "song_id": "Song ID",
    "model": "Model",
    "source_url": "Suno URL",
    "watermark": "Suno watermark",
    "suno": "Suno",
}

WINDOWS_FIELDS = (
    ("Description", "Title", "title"),
    ("Description", "Subtitle", "subtitle"),
    ("Description", "Rating", None),
    ("Description", "Comments", "comments"),
    ("Media", "Contributing artists", "artist"),
    ("Media", "Year", None),
    ("Media", "#", None),
    ("Media", "Genre", "genre"),
    ("Audio", "Length", None),
    ("Audio", "Bit rate", None),
    ("Origin", "Recording time", None),
)

DEFAULT_SOURCES = {
    "title": "title",
    "subtitle": "lyrics",
    "comments": "style_prompt",
    "artist": "artist",
    "genre": "style_labels",
}

WIPE_DISABLED_SOURCES = frozenset({"watermark", "source_url", "song_id"})


def property_sources(config: dict | None) -> dict[str, str]:
    general = (config or {}).get("general", {})
    saved = general.get("suno_property_sources", {})
    if not isinstance(saved, dict):
        saved = {}
    wipe = bool(general.get("suno_watermark", True))
    mapping = {}
    for field, default in DEFAULT_SOURCES.items():
        value = saved.get(field, default)
        mapping[field] = (
            value if isinstance(value, str) and value in SOURCE_LABELS
            and not (wipe and value in WIPE_DISABLED_SOURCES) else default
        )
    return mapping


def generation_time(clip: dict) -> str:
    raw = str(clip.get("created_at") or "").strip()
    if not raw:
        return ""
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return raw
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def source_values(clip: dict, source_url: str) -> dict[str, str]:
    metadata = clip.get("metadata") or {}
    generated = generation_time(clip)
    song_id = str(clip.get("id") or "")
    return {
        "none": "",
        "title": str(clip.get("title") or "").strip(),
        "artist": str(clip.get("display_name") or clip.get("handle") or "").strip(),
        "style_labels": str(clip.get("display_tags") or "").strip(),
        "style_prompt": str(metadata.get("tags") or "").strip(),
        "lyrics": str(metadata.get("prompt") or "").strip(),
        "song_id": song_id,
        "model": str(clip.get("major_model_version") or ""),
        "source_url": source_url,
        "watermark": f"Made with Suno; generated={generated}; id={song_id}",
        "suno": "Suno",
    }
