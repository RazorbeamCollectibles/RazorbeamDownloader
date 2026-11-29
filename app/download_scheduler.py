from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from urllib.parse import urlparse

from booru import is_booru_url
from fourchan import is_archive_url as is_4chan_archive_url
from url_rules import is_ehentai_url, is_profile_collection_url, normalize_mirror_url


@dataclass(frozen=True)
class DownloadLane:
    family: str
    key: str


FAMILY_LIMITS = {
    "collection": 1,
    "youtube": 1,
    "instagram": 1,
    "booru": 2,
    "4chan": 2,
    "twitter": 2,
    "imgur": 2,
    "gallery": 2,
    "generic": 4,
}

LANE_LIMITS = {
    "collection": 1,
    "youtube": 1,
    "instagram": 1,
    "booru": 1,
    "4chan": 1,
    "twitter": 1,
    "imgur": 1,
    "gallery": 1,
    "generic": 2,
}


def download_lane(link: str) -> DownloadLane:
    link = normalize_mirror_url(link)
    try:
        parsed = urlparse(link or "")
        host = parsed.netloc.lower().removeprefix("www.")
        path = parsed.path.lower()
    except Exception:
        return DownloadLane("generic", "generic:unknown")

    if is_profile_collection_url(link) or (
        host == "erome.com" and path.startswith("/a/")
    ):
        return DownloadLane("collection", "collection")
    if host in {"youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}:
        return DownloadLane("youtube", "youtube")
    if host.endswith("ytimg.com") or host.endswith("ggpht.com") or host.endswith("googleusercontent.com"):
        return DownloadLane("youtube", "youtube:thumbnail")
    if host.endswith("instagram.com") or host.endswith("cdninstagram.com") or host.endswith("fbcdn.net"):
        return DownloadLane("instagram", "instagram")
    if is_booru_url(link):
        return DownloadLane("booru", f"booru:{host}")
    if is_ehentai_url(link):
        return DownloadLane("gallery", f"gallery:{host}")
    if host.endswith("4chan.org") or host.endswith("4cdn.org") or is_4chan_archive_url(link):
        board = ""
        parts = [part for part in path.split("/") if part]
        if parts:
            board = parts[0]
        return DownloadLane("4chan", f"4chan:{board or host}")
    if host in {"x.com", "twitter.com", "t.co"}:
        return DownloadLane("twitter", f"twitter:{host}")
    if host.endswith("imgur.com"):
        return DownloadLane("imgur", "imgur")
    return DownloadLane("generic", f"generic:{host or 'unknown'}")


def can_start(link: str, active_links: list[str]) -> bool:
    lane = download_lane(link)
    family_counts = Counter()
    lane_counts = Counter()
    for active_link in active_links:
        active_lane = download_lane(active_link)
        family_counts[active_lane.family] += 1
        lane_counts[active_lane.key] += 1

    family_limit = FAMILY_LIMITS.get(lane.family, FAMILY_LIMITS["generic"])
    lane_limit = LANE_LIMITS.get(lane.family, LANE_LIMITS["generic"])
    return family_counts[lane.family] < family_limit and lane_counts[lane.key] < lane_limit
