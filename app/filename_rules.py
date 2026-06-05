import datetime
import re

from downloaders.filename import strip_emojis


def basic_utc_filename() -> str:
    return datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%S%f")


def apply_date_format(core: str, date_format: int) -> str:
    if date_format == 2:
        return core
    date_str = datetime.date.today().strftime("%Y-%m-%d")
    if date_format == 1:
        return f"{date_str} - {core}"
    return f"{core} - {date_str}"


def filename_duplicates_title(filename: str, title: str) -> bool:
    file_norm = _slug_text(filename)
    title_norm = _slug_text(title)
    return bool(
        file_norm
        and title_norm
        and (file_norm == title_norm or file_norm in title_norm or title_norm in file_norm)
    )


def _slug_text(text: str) -> str:
    text = strip_emojis(str(text or "")).lower()
    text = re.sub(r"\.[a-z0-9]{2,5}$", "", text)
    text = re.sub(r"[-_]+", " ", text)
    text = re.sub(r"\s*\(\d+\)\s*$", "", text)
    text = re.sub(r"\s+-\s+\d+$", "", text)
    text = re.sub(r"\b\d{6,}\b", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()
