import logging

from exhentai_passport import sync_exhentai_passport_cookie_file
from url_rules import is_ehentai_url

logger = logging.getLogger(__name__)

CHROME_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"
)

_COOKIE_JAR_CACHE = {}
_COOKIE_FILE_JAR_CACHE = {}
_COOKIE_WARNING_CACHE = set()
_CURL_REQUESTS = None


def curl_requests():
    global _CURL_REQUESTS
    if _CURL_REQUESTS is not None:
        return _CURL_REQUESTS

    from curl_cffi import requests

    _CURL_REQUESTS = requests
    return _CURL_REQUESTS


def chrome_session():
    return curl_requests().Session(impersonate="chrome")


def chrome_html_headers(referer: str | None = None) -> dict:
    headers = {
        "User-Agent": CHROME_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    return headers


def chrome_media_headers(referer: str | None = None) -> dict:
    headers = {
        "User-Agent": CHROME_USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    return headers


def browser_cookie_header(config: dict, url: str, *, worker_id: int | None = None, purpose: str = "request") -> tuple[str | None, object | None]:
    cookie_browser = (config.get("general", {}) if isinstance(config, dict) else {}).get("cookies", "None")
    if cookie_browser == "None":
        return None, None
    try:
        cookie_jar = _stored_cookie_file_jar(cookie_browser, url)
        if cookie_jar is not None:
            cookie_header = _cookie_header_from_jar(cookie_jar, url)
            return cookie_header or None, cookie_jar
        cookie_jar = _browser_cookie_jar(cookie_browser)
        cookie_header = cookie_jar.get_cookie_header(url)
        return cookie_header or None, cookie_jar
    except Exception as e:
        warning_key = (cookie_browser, purpose, str(e))
        if warning_key not in _COOKIE_WARNING_CACHE:
            _COOKIE_WARNING_CACHE.add(warning_key)
            prefix = f"Download ({worker_id}) " if worker_id is not None else ""
            logger.warning(f"{prefix}Could not load browser cookies for {purpose}: {e}")
        return None, None


def add_browser_cookie_header(headers: dict, config: dict, url: str, *, worker_id: int | None = None, purpose: str = "request") -> object | None:
    cookie_header, cookie_jar = browser_cookie_header(config, url, worker_id=worker_id, purpose=purpose)
    if cookie_header:
        headers["Cookie"] = cookie_header
    return cookie_jar


def _browser_cookie_jar(cookie_browser: str):
    if cookie_browser not in _COOKIE_JAR_CACHE:
        from yt_dlp.cookies import extract_cookies_from_browser

        _COOKIE_JAR_CACHE[cookie_browser] = extract_cookies_from_browser(cookie_browser)
    return _COOKIE_JAR_CACHE[cookie_browser]


def _stored_cookie_file_jar(cookie_browser: str, url: str):
    try:
        from http.cookiejar import MozillaCookieJar
        from runtime_support import stored_cookie_file

        cookie_file = stored_cookie_file(cookie_browser)
        if not cookie_file:
            return None
        if is_ehentai_url(url):
            passport_result = sync_exhentai_passport_cookie_file(cookie_file)
            if passport_result.changed:
                logger.info(passport_result.message)
        stat = cookie_file.stat()
        cache_key = (str(cookie_file), stat.st_mtime_ns, stat.st_size)
        if cache_key not in _COOKIE_FILE_JAR_CACHE:
            jar = MozillaCookieJar(str(cookie_file))
            jar.load(ignore_discard=True, ignore_expires=True)
            _COOKIE_FILE_JAR_CACHE.clear()
            _COOKIE_FILE_JAR_CACHE[cache_key] = jar
        return _COOKIE_FILE_JAR_CACHE[cache_key]
    except Exception:
        return None


def _cookie_header_from_jar(cookie_jar, url: str) -> str | None:
    try:
        from urllib.request import Request

        request = Request(url)
        cookie_jar.add_cookie_header(request)
        return request.get_header("Cookie")
    except Exception:
        return None
