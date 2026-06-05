DEFAULT_CATEGORIES = [
    "sponsor",
    "selfpromo",
    "interaction",
    "intro",
    "outro",
    "preview",
    "music_offtopic",
]

ALL_CATEGORIES = [
    "sponsor",
    "selfpromo",
    "interaction",
    "intro",
    "outro",
    "preview",
    "poi_highlight",
    "filler",
    "music_offtopic",
    "exclusive_access",
    "chapter",
]

CATEGORY_DEFS = [
    ("sponsor", "Sponsor", "#00d400"),
    ("selfpromo", "Unpaid/Self Promotion", "#ffff00"),
    ("interaction", "Interaction Reminder", "#cc00ff"),
    ("intro", "Intermission/Intro Animation", "#00ffff"),
    ("outro", "Endcards/Credits", "#0202ed"),
    ("preview", "Preview/Recap", "#008fd6"),
    ("poi_highlight", "Highlight", "#ff1684"),
    ("filler", "Tangents/Jokes", "#7300ff"),
    ("music_offtopic", "Music: Non-Music Section", "#ff9900"),
    ("exclusive_access", "Exclusive Access", "#008a5c"),
    ("chapter", "Chapter", "#ffd500"),
]


def categories_from_config(config: dict, fallback_all: bool = False) -> list[str]:
    general = config.get("general", {}) if isinstance(config, dict) else {}
    categories = general.get("sponsorblock_categories")
    if not isinstance(categories, list):
        categories = ALL_CATEGORIES if fallback_all else DEFAULT_CATEGORIES
    valid = set(ALL_CATEGORIES)
    selected = []
    for category in categories:
        category = str(category)
        if category in valid and category not in selected:
            selected.append(category)
    if not selected and fallback_all:
        return ALL_CATEGORIES[:]
    return selected


def segment_count(video_id: str | None, categories: list[str]) -> int:
    if not video_id or not categories:
        return 0
    import json
    import urllib.error
    import urllib.parse
    import urllib.request

    query = urllib.parse.urlencode({
        "videoID": video_id,
        "categories": json.dumps(categories),
    })
    request = urllib.request.Request(
        f"https://sponsor.ajay.app/api/skipSegments?{query}",
        headers={"User-Agent": "Razorbeam Downloader/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = response.read(65536).decode("utf-8", errors="replace")
        data = json.loads(payload)
        return len(data) if isinstance(data, list) else 0
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 0
        return 0
    except Exception:
        return 0


def segments_exist(video_id: str | None, categories: list[str]) -> bool:
    return segment_count(video_id, categories) > 0
