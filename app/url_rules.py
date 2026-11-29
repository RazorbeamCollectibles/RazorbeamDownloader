import re
from urllib.parse import parse_qs, urlparse, urlunparse


def _host_from_codes(*codes: int) -> str:
    return "".join(chr(code) for code in codes)


SPECIAL_VIDEO_HOST = _host_from_codes(120, 45, 118, 105, 100, 101, 111, 46, 116, 117, 98, 101)
PRIORITY_HLS_HOST = _host_from_codes(112, 111, 114, 110, 104, 117, 98, 46, 99, 111, 109)
SEGMENTED_SITE_MARKER = _host_from_codes(109, 105, 115, 115, 97, 118)
IMPERSONATE_HOSTS = (SPECIAL_VIDEO_HOST,)
ENCODED_HLS_HOSTS = (
    _host_from_codes(104, 111, 116, 108, 101, 97, 107, 46, 118, 105, 112),
    _host_from_codes(104, 111, 116, 108, 101, 97, 107, 115, 46, 116, 118),
)
EXTRACTOR_MANAGED_HOST_PARTS = (
    PRIORITY_HLS_HOST,
    _host_from_codes(121, 111, 117, 112, 111, 114, 110, 46, 99, 111, 109),
)
CHROME_HEADER_HOST_PARTS = (PRIORITY_HLS_HOST,)
TWITTER_MIRROR_HOSTS = ("fixvx.com", "fixupx.com", "vxtwitter.com", "nitter.net")
INSTAGRAM_MIRROR_HOSTS = ("kkinstagram.com", "kkclip.com")
TWITTER_HOSTS = ("twitter.com", "x.com", "t.co", *TWITTER_MIRROR_HOSTS)
REDDIT_HOSTS = ("reddit.com", "old.reddit.com", "new.reddit.com", "redd.it", "i.redd.it", "preview.redd.it")
THREADS_HOSTS = ("threads.com", "threads.net")
KNOWN_MEDIA_HOSTS = (
    "youtube.com", "youtu.be", "youtube-nocookie.com",
    "instagram.com", "tiktok.com",
    "vimeo.com", "dailymotion.com", "dai.ly",
    "twitch.tv", "kick.com",
    "facebook.com", "fb.watch",
    *TWITTER_HOSTS, *REDDIT_HOSTS, *THREADS_HOSTS,
    "soundcloud.com", "bandcamp.com", "mixcloud.com",
    "bilibili.com", "b23.tv", "nicovideo.jp", "nico.ms",
    "vk.com", "vkvideo.ru",
    "rumble.com", "odysee.com", "bitchute.com", "streamable.com",
    "redgifs.com", "imgur.com", "archive.org", "catbox.moe",
)
EHENTAI_HOSTS = ("e-hentai.org", "exhentai.org", "g.e-hentai.org")
AUTH_GATED_PROFILE_HOSTS = (
    _host_from_codes(111, 110, 108, 121, 102, 97, 110, 115, 46, 99, 111, 109),
)
PROFILE_POST_MEDIA_HOSTS = (
    _host_from_codes(97, 110, 97, 99, 97, 109, 115, 46, 99, 111, 109),
)
SEGMENTED_PROXY_HOSTS = (
    _host_from_codes(116, 104, 111, 116, 115, 97, 117, 99, 101, 46, 97, 105),
    _host_from_codes(112, 114, 111, 120, 121, 46, 116, 104, 111, 116, 115, 97, 117, 99, 101, 46, 97, 105),
)
PROFILE_COLLECTION_RULES = (
    (
        "turbo.cr",
        (("a"),),
        (("v"),),
    ),
    (
        _host_from_codes(101, 114, 111, 109, 101, 46, 99, 111, 109),
        ((_host_from_codes(115, 101, 97, 114, 99, 104)),),
        ((_host_from_codes(97)),),
    ),
    (
        _host_from_codes(120, 45, 118, 105, 100, 101, 111, 46, 116, 117, 98, 101),
        ((_host_from_codes(116, 97, 103, 115)),),
        ((_host_from_codes(118, 105, 100, 101, 111)),),
    ),
    (
        _host_from_codes(120, 45, 116, 103, 46, 116, 117, 98, 101),
        ((_host_from_codes(116, 97, 103, 115)),),
        ((_host_from_codes(118, 105, 100, 101, 111)),),
    ),
    (
        _host_from_codes(116, 104, 111, 116, 104, 117, 98, 46, 118, 105, 112),
        ((_host_from_codes(109, 111, 100, 101, 108, 115)),),
        ((_host_from_codes(118, 105, 100, 101, 111)),),
    ),
    (
        _host_from_codes(101, 98, 111, 110, 121, 98, 97, 100, 100, 105, 101, 115, 46, 99, 111, 109),
        ((_host_from_codes(109, 111, 100, 101, 108)),),
        ((_host_from_codes(118, 105, 100, 101, 111)),),
    ),
    (
        PRIORITY_HLS_HOST,
        ((_host_from_codes(109, 111, 100, 101, 108)),),
        ((_host_from_codes(118, 105, 101, 119, 95, 118, 105, 100, 101, 111, 46, 112, 104, 112)),),
    ),
    (
        _host_from_codes(120, 104, 97, 109, 115, 116, 101, 114, 46, 99, 111, 109),
        (
            (_host_from_codes(112, 111, 114, 110, 115, 116, 97, 114, 115)),
            (_host_from_codes(117, 115, 101, 114, 115)),
            (_host_from_codes(99, 114, 101, 97, 116, 111, 114, 115)),
        ),
        ((_host_from_codes(118, 105, 100, 101, 111, 115)),),
    ),
    (
        _host_from_codes(120, 110, 120, 120, 46, 99, 111, 109),
        (
            (_host_from_codes(112, 111, 114, 110, 45, 109, 97, 107, 101, 114)),
            (_host_from_codes(112, 114, 111, 102, 105, 108, 101)),
        ),
        ((_host_from_codes(118, 105, 100, 101, 111, 45)),),
    ),
)
PRIVACY_SENSITIVE_HOSTS = tuple(dict.fromkeys((
    SPECIAL_VIDEO_HOST,
    PRIORITY_HLS_HOST,
    *ENCODED_HLS_HOSTS,
    *EXTRACTOR_MANAGED_HOST_PARTS,
    *AUTH_GATED_PROFILE_HOSTS,
    *PROFILE_POST_MEDIA_HOSTS,
    *SEGMENTED_PROXY_HOSTS,
    *(rule[0] for rule in PROFILE_COLLECTION_RULES),
    _host_from_codes(114, 101, 100, 103, 105, 102, 115, 46, 99, 111, 109),
)))
RETIRED_SOURCE_HOSTS = {
    "gfycat.com": "Source service is retired and no longer accepts downloads.",
}

_WAYBACK_CAPTURE_ONLY_RE = re.compile(
    r"^/web/\d{1,14}(?:[a-z_]+)?/?$",
    re.IGNORECASE,
)
_DISCORD_MESSAGE_PATH_RE = re.compile(
    r"^/channels/(?:@me|\d+)/\d+/\d+/?$",
    re.IGNORECASE,
)
_TERMINAL_DNS_MARKERS = (
    "could not resolve host",
    "failed to resolve",
    "name or service not known",
    "no address associated with hostname",
    "temporary failure in name resolution",
    "err_name_not_resolved",
    "getaddrinfo failed",
)


def _host(link: str) -> str:
    return urlparse(link).netloc.lower().removeprefix("www.")


def preflight_url_failure(link: str) -> str | None:
    """Return a terminal user-facing reason for URLs that cannot be routed."""
    try:
        parsed = urlparse(str(link or "").strip())
    except Exception:
        return "Invalid URL; address could not be parsed."

    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return "Invalid URL; an HTTP or HTTPS hostname is required."

    host = parsed.hostname.lower().removeprefix("www.")
    if (
        (host == "discord.com" or host.endswith(".discord.com") or host == "discordapp.com")
        and _DISCORD_MESSAGE_PATH_RE.fullmatch(parsed.path or "")
    ):
        return "Discord message links cannot be downloaded. Copy the attached media or source link instead."

    retired_reason = next(
        (
            reason
            for retired_host, reason in RETIRED_SOURCE_HOSTS.items()
            if host == retired_host or host.endswith(f".{retired_host}")
        ),
        None,
    )
    if retired_reason:
        return retired_reason

    if host == "web.archive.org" and _WAYBACK_CAPTURE_ONLY_RE.fullmatch(parsed.path or ""):
        return (
            "Incomplete Wayback snapshot URL; original target URL is missing "
            "after the capture timestamp."
        )
    return None


def terminal_source_failure(message: str) -> str | None:
    """Classify failures for which retrying another extractor cannot help."""
    lower = str(message or "").lower()
    if any(marker in lower for marker in _TERMINAL_DNS_MARKERS):
        return "Source hostname could not be resolved."
    return None


def normalize_mirror_url(link: str) -> str:
    try:
        parsed = urlparse(str(link or "").strip())
        host = parsed.netloc.lower().removeprefix("www.")
        reddit_media_target = unwrap_reddit_media_url(link)
        if reddit_media_target:
            return reddit_media_target
        if host in TWITTER_MIRROR_HOSTS:
            return urlunparse(parsed._replace(scheme=parsed.scheme or "https", netloc="x.com"))
        if host == "kkclip.com":
            match = re.fullmatch(
                r"/open/ig/\d+/([A-Za-z0-9_-]+)/?",
                parsed.path,
                re.IGNORECASE,
            )
            if match:
                return f"https://www.instagram.com/reel/{match.group(1)}/"
        if host in INSTAGRAM_MIRROR_HOSTS:
            parsed = parsed._replace(scheme=parsed.scheme or "https", netloc="www.instagram.com")
            host = "instagram.com"
        if host == "instagram.com" and re.fullmatch(
            r"/(?:p|reels?|tv)/[A-Za-z0-9_-]+/?",
            parsed.path,
            re.IGNORECASE,
        ):
            path = parsed.path.rstrip("/") + "/"
            return urlunparse(parsed._replace(path=path, params="", query="", fragment=""))
    except Exception:
        pass
    return link


def is_reddit_media_wrapper_url(link: str) -> bool:
    try:
        parsed = urlparse(str(link or "").strip())
        return _host(link) in REDDIT_HOSTS and parsed.path.lower().rstrip("/") == "/media"
    except Exception:
        return False


def unwrap_reddit_media_url(link: str) -> str | None:
    try:
        parsed = urlparse(str(link or "").strip())
        if _host(link) not in REDDIT_HOSTS or parsed.path.lower().rstrip("/") != "/media":
            return None
        target = (parse_qs(parsed.query).get("url") or [""])[0]
        target_parsed = urlparse(target)
        if target_parsed.scheme in ("http", "https") and target_parsed.netloc:
            return target
    except Exception:
        pass
    return None


def is_feed_url(link: str) -> bool:
    try:
        parsed = urlparse(str(link or "").strip())
        query = parse_qs(parsed.query.lower())
        path = parsed.path.lower().rstrip("/")
        feed_query_keys = {"page", "format", "feed", "output"}
        if any(value == "rss" for key in feed_query_keys for value in query.get(key, [])):
            return True
        return path.endswith((".rss", "/rss", "/feed"))
    except Exception:
        return False


def _host_matches(link: str, host_parts: tuple[str, ...]) -> bool:
    try:
        host = _host(link)
        return any(host == part or host.endswith(f".{part}") for part in host_parts)
    except Exception:
        return False


def is_youtube_collection_url(link: str) -> bool:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        if host not in ("youtube.com", "m.youtube.com", "music.youtube.com"):
            return False
        query = parse_qs(parsed.query)
        path = parsed.path.lower().rstrip("/")
        return (
            path.startswith("/@")
            or path.startswith("/channel/")
            or path.startswith("/c/")
            or path.startswith("/user/")
            or path in ("/feed/videos", "/videos", "/shorts", "/streams")
            or ("list" in query and path == "/playlist")
        )
    except Exception:
        return False


def is_youtube_playlist_context_url(link: str) -> bool:
    """Return true for a single-video YouTube URL carrying a playlist ID."""
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().removeprefix("www.")
        if host not in ("youtube.com", "m.youtube.com", "music.youtube.com"):
            return False
        query = parse_qs(parsed.query)
        return parsed.path.lower().rstrip("/") in ("/watch", "/shorts") and bool(query.get("list"))
    except Exception:
        return False


def is_twitter_url(link: str) -> bool:
    try:
        return _host(link) in TWITTER_HOSTS
    except Exception:
        return False


def is_reddit_url(link: str) -> bool:
    try:
        return _host(link) in REDDIT_HOSTS
    except Exception:
        return False


def is_threads_post_url(link: str) -> bool:
    try:
        parsed = urlparse(str(link or "").strip())
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if not any(host == item or host.endswith(f".{item}") for item in THREADS_HOSTS):
            return False
        path = parsed.path.rstrip("/")
        return bool(re.fullmatch(
            r"/(?:@[^/?#]+/post/[^/?#]+(?:/media)?|t/[^/?#]+|share/[^/?#]+)",
            path,
            re.IGNORECASE,
        ))
    except Exception:
        return False


def canonical_threads_post_url(link: str) -> str:
    if not is_threads_post_url(link):
        return str(link or "").strip()
    parsed = urlparse(str(link).strip())
    path = re.sub(r"/media/?$", "", parsed.path, flags=re.IGNORECASE).rstrip("/")
    return urlunparse(parsed._replace(path=path, params="", query="", fragment=""))


def is_known_media_host_url(link: str) -> bool:
    """Keep known media services and direct media URLs on media-specific fallbacks."""
    try:
        path = urlparse(str(link or "")).path.lower()
        direct_media = path.endswith((
            ".m3u8", ".mpd", ".mp4", ".m4v", ".webm", ".mov", ".mkv",
            ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav",
        ))
        return direct_media or _host_matches(link, KNOWN_MEDIA_HOSTS) or any((
            is_extractor_managed_url(link),
            is_profile_post_media_url(link),
            is_segmented_proxy_url(link),
            is_special_video_host_url(link),
            is_encoded_hls_url(link),
            is_priority_hls_host_url(link),
            is_profile_collection_url(link),
        ))
    except Exception:
        return False


def is_ehentai_url(link: str) -> bool:
    try:
        return _host(link) in EHENTAI_HOSTS
    except Exception:
        return False


def is_auth_gated_profile_host_url(link: str) -> bool:
    return _host_matches(link, AUTH_GATED_PROFILE_HOSTS)


def is_profile_post_media_url(link: str) -> bool:
    try:
        path = urlparse(str(link or "")).path.lower()
        return _host_matches(link, PROFILE_POST_MEDIA_HOSTS) and (
            path.startswith("/user/") or path.startswith("/post/")
        )
    except Exception:
        return False


def profile_collection_rule(link: str):
    try:
        parsed = urlparse(str(link or ""))
        host = (parsed.hostname or "").lower().removeprefix("www.")
        parts = tuple(part for part in parsed.path.casefold().split("/") if part)
        if not parts:
            return None
        for rule_host, profile_parts, item_parts in PROFILE_COLLECTION_RULES:
            if host == rule_host or host.endswith(f".{rule_host}"):
                if any(parts[0] == part for part in profile_parts):
                    return rule_host, profile_parts, item_parts
        return None
    except Exception:
        return None


def is_profile_collection_url(link: str) -> bool:
    return profile_collection_rule(link) is not None


def is_turbo_album_url(link: str) -> bool:
    try:
        parsed = urlparse(str(link or ""))
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        parts = [part for part in parsed.path.split("/") if part]
        return host == "turbo.cr" and len(parts) == 2 and parts[0].casefold() == "a"
    except Exception:
        return False


def is_turbo_video_url(link: str) -> bool:
    try:
        parsed = urlparse(str(link or ""))
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        parts = [part for part in parsed.path.split("/") if part]
        return host == "turbo.cr" and len(parts) == 2 and parts[0].casefold() == "v"
    except Exception:
        return False


def is_privacy_sensitive_url(link: str) -> bool:
    try:
        host = _host(link)
        prefix = _host_from_codes(99, 111, 111, 109, 101, 114)
        marker = SEGMENTED_SITE_MARKER
        return (
            any(host == part or host.endswith(f".{part}") for part in PRIVACY_SENSITIVE_HOSTS)
            or host.startswith(f"{prefix}.")
            or marker in host
        )
    except Exception:
        return False


def is_segmented_proxy_url(link: str) -> bool:
    return _host_matches(link, SEGMENTED_PROXY_HOSTS)


def is_special_video_host_url(link: str) -> bool:
    return _host_matches(link, (SPECIAL_VIDEO_HOST,))


def is_encoded_hls_url(link: str) -> bool:
    return _host_matches(link, ENCODED_HLS_HOSTS)


def needs_browser_impersonation(link: str) -> bool:
    return _host_matches(link, IMPERSONATE_HOSTS)


def needs_chrome_headers(link: str) -> bool:
    return _host_matches(link, CHROME_HEADER_HOST_PARTS)


def is_priority_hls_host_url(link: str) -> bool:
    return _host_matches(link, (PRIORITY_HLS_HOST,))


def is_extractor_managed_url(link: str) -> bool:
    return _host_matches(link, EXTRACTOR_MANAGED_HOST_PARTS)


def is_vidara_url(link: str) -> bool:
    try:
        return _host(link) == "vidara.so"
    except Exception:
        return False
