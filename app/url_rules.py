from urllib.parse import parse_qs, urlparse, urlunparse


def _host_from_codes(*codes: int) -> str:
    return "".join(chr(code) for code in codes)


SPECIAL_VIDEO_HOST = _host_from_codes(120, 45, 118, 105, 100, 101, 111, 46, 116, 117, 98, 101)
PRIORITY_HLS_HOST = _host_from_codes(112, 111, 114, 110, 104, 117, 98, 46, 99, 111, 109)
SEGMENTED_SITE_MARKER = _host_from_codes(109, 105, 115, 115, 97, 118)
IMPERSONATE_HOSTS = (SPECIAL_VIDEO_HOST,)
ENCODED_HLS_HOSTS = ("hotleak.vip",)
EXTRACTOR_MANAGED_HOST_PARTS = (
    PRIORITY_HLS_HOST,
    _host_from_codes(121, 111, 117, 112, 111, 114, 110, 46, 99, 111, 109),
)
CHROME_HEADER_HOST_PARTS = (PRIORITY_HLS_HOST,)
TWITTER_MIRROR_HOSTS = ("fixvx.com", "fixupx.com", "vxtwitter.com", "nitter.net")
INSTAGRAM_MIRROR_HOSTS = ("kkinstagram.com",)
TWITTER_HOSTS = ("twitter.com", "x.com", "t.co", *TWITTER_MIRROR_HOSTS)
EHENTAI_HOSTS = ("e-hentai.org", "exhentai.org", "g.e-hentai.org")
AUTH_GATED_PROFILE_HOSTS = (
    _host_from_codes(111, 110, 108, 121, 102, 97, 110, 115, 46, 99, 111, 109),
)
SEGMENTED_PROXY_HOSTS = (
    _host_from_codes(116, 104, 111, 116, 115, 97, 117, 99, 101, 46, 97, 105),
    _host_from_codes(112, 114, 111, 120, 121, 46, 116, 104, 111, 116, 115, 97, 117, 99, 101, 46, 97, 105),
)


def _host(link: str) -> str:
    return urlparse(link).netloc.lower().lstrip("www.")


def normalize_mirror_url(link: str) -> str:
    try:
        parsed = urlparse(str(link or "").strip())
        host = parsed.netloc.lower().lstrip("www.")
        if host in TWITTER_MIRROR_HOSTS:
            return urlunparse(parsed._replace(scheme=parsed.scheme or "https", netloc="x.com"))
        if host in INSTAGRAM_MIRROR_HOSTS:
            return urlunparse(parsed._replace(scheme=parsed.scheme or "https", netloc="www.instagram.com"))
    except Exception:
        pass
    return link


def _host_matches(link: str, host_parts: tuple[str, ...]) -> bool:
    try:
        host = _host(link)
        return any(host == part or host.endswith(f".{part}") for part in host_parts)
    except Exception:
        return False


def is_youtube_collection_url(link: str) -> bool:
    try:
        parsed = urlparse(link)
        host = parsed.netloc.lower().lstrip("www.")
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
            or ("list" in query and path in ("/playlist", "/watch"))
        )
    except Exception:
        return False


def is_twitter_url(link: str) -> bool:
    try:
        return _host(link) in TWITTER_HOSTS
    except Exception:
        return False


def is_ehentai_url(link: str) -> bool:
    try:
        return _host(link) in EHENTAI_HOSTS
    except Exception:
        return False


def is_auth_gated_profile_host_url(link: str) -> bool:
    return _host_matches(link, AUTH_GATED_PROFILE_HOSTS)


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
