from pathlib import Path
import re

from utils import COOKIES_DIR

BROWSE_COOKIE_BROWSER_VALUE = "__browse__"
COOKIE_BROWSER_CHOICES = [
    ("None", "None"),
    ("Firefox", "firefox"),
    ("Waterfox", "waterfox"),
    ("Chrome", "chrome"),
    ("Chromium", "chromium"),
    ("Edge", "edge"),
    ("Brave", "brave"),
    ("Opera", "opera"),
    ("Vivaldi", "vivaldi"),
    ("Safari", "safari"),
]


def infer_cookie_browser_from_exe(exe_path: str) -> str | None:
    name = Path(exe_path or "").name.lower()
    stem = re.sub(r"[^a-z0-9]+", "", Path(name).stem.lower())
    if not stem:
        return None
    if "waterfox" in stem:
        return "waterfox"
    if "firefox" in stem:
        return "firefox"
    if "librewolf" in stem:
        return "firefox"
    if "brave" in stem:
        return "brave"
    if "msedge" in stem or stem == "edge":
        return "edge"
    if "vivaldi" in stem:
        return "vivaldi"
    if "opera" in stem:
        return "opera"
    if "chromium" in stem:
        return "chromium"
    if "chrome" in stem:
        return "chrome"
    if "safari" in stem:
        return "safari"
    return None


def stored_cookie_file(browser: str) -> Path | None:
    if not browser or browser == "None":
        return None
    path = COOKIES_DIR / f"{browser}.txt"
    return path if path.is_file() else None


def apply_yt_dlp_resume_policy(options: dict) -> dict:
    """Keep interrupted downloads resumable and never fork completed files into duplicates."""
    options["overwrites"] = False
    options["continuedl"] = True
    options["nopart"] = False
    return options


def looks_like_http_403(exc: Exception) -> bool:
    text = str(exc)
    return "403" in text and ("HTTP Error 403" in text or "status 403" in text or "403 Forbidden" in text)


def looks_like_certificate_failure(exc: Exception | str) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "ssl certificate problem",
            "unable to get local issuer certificate",
            "certificate verify failed",
            "sslcertproblem",
            "cert_verify_failed",
        )
    )


def looks_like_http2_stream_failure(exc: Exception | str) -> bool:
    text = str(exc).lower()
    return "http/2" in text and ("internal_error" in text or "stream" in text or "closed cleanly" in text)
