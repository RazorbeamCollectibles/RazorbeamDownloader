from pathlib import Path

from utils import COOKIES_DIR


def stored_cookie_file(browser: str) -> Path | None:
    if not browser or browser == "None":
        return None
    path = COOKIES_DIR / f"{browser}.txt"
    return path if path.is_file() else None


def looks_like_http_403(exc: Exception) -> bool:
    text = str(exc)
    return "403" in text and ("HTTP Error 403" in text or "status 403" in text or "403 Forbidden" in text)
