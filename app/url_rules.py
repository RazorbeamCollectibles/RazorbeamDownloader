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
INSTAGRAM_MIRROR_HOSTS = ("kkinstagram.com",)
TWITTER_HOSTS = ("twitter.com", "x.com", "t.co", *TWITTER_MIRROR_HOSTS)
REDDIT_HOSTS = ("reddit.com", "old.reddit.com", "new.reddit.com", "redd.it", "i.redd.it", "preview.redd.it")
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
RETIRED_SOURCE_HOSTS = {
    "gfycat.com": "Source service is retired and no longer accepts downloads.",
}

_WAYBACK_CAPTURE_ONLY_RE = re.compile(
    r"^/web/\d{1,14}(?:[a-z_]+)?/?$",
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
        if host in INSTAGRAM_MIRROR_HOSTS:
            return urlunparse(parsed._replace(scheme=parsed.scheme or "https", netloc="www.instagram.com"))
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
