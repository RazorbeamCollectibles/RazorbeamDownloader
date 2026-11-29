from __future__ import annotations

import html
import io
import json
import logging
import re
import subprocess
import time
import unicodedata
import urllib.parse
import zipfile
from dataclasses import asdict, dataclass, field, fields
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from downloaders.filename import get_unique_path, sanitize_filename_core
from subtitle_options import subtitle_language_name
from tool_paths import installed_or_system_tool
from utils import LOCAL_DATA_DIR, TV_MOVIES_DATA_DIR, migrate_local_data_file


logger = logging.getLogger(__name__)

TVMAZE_API_BASE = "https://api.tvmaze.com"
FMDB_API_BASE = "https://imdb.iamidiotareyoutoo.com"
WIKIPEDIA_API_URL = "https://en.wikipedia.org/w/api.php"
OPENSUBTITLES_API_BASE = "https://api.opensubtitles.com/api/v1"
SUBDIVX_BASE_URL = "https://www.subdivx.com"
SUBDIVX_SEARCH_URL = f"{SUBDIVX_BASE_URL}/index.php"
GESTDOWN_API_BASE = "https://api.gestdown.info"
LAST_METADATA_PATH = migrate_local_data_file(
    LOCAL_DATA_DIR / "tv_movies_last_metadata.json",
    TV_MOVIES_DATA_DIR / "last_metadata.json",
)


DEFAULT_TV_TOKEN_ORDER = [
    "series_name",
    "season_number",
    "episode_name",
    "episode_number",
    "year",
    "date",
]
DEFAULT_TV_ACTIVE = [
    "series_name",
    "season_number",
    "episode_name",
    "episode_number",
    "year",
]

DEFAULT_MOVIE_TOKEN_ORDER = ["movie_name", "series_name", "year", "date"]
DEFAULT_MOVIE_ACTIVE = ["movie_name", "series_name", "year"]

DEFAULT_ANIME_TOKEN_ORDER = [
    "series_name",
    "movie_name",
    "season_number",
    "episode_name",
    "episode_number",
    "series_collection",
    "media_type",
    "year",
    "date",
]
DEFAULT_ANIME_ACTIVE = [
    "series_name",
    "movie_name",
    "season_number",
    "episode_name",
    "episode_number",
    "series_collection",
    "media_type",
    "year",
]


TV_MOVIES_DEFAULTS = {
    "episode_detection": False,
    "retrieve_subtitles": False,
    "subtitle_language": "ask",
    "preferred_hls_height": 720,
    "tv_token_order": DEFAULT_TV_TOKEN_ORDER,
    "tv_active_tokens": DEFAULT_TV_ACTIVE,
    "movie_token_order": DEFAULT_MOVIE_TOKEN_ORDER,
    "movie_active_tokens": DEFAULT_MOVIE_ACTIVE,
    "anime_token_order": DEFAULT_ANIME_TOKEN_ORDER,
    "anime_active_tokens": DEFAULT_ANIME_ACTIVE,
    "anime_title_language": "english",
}


@dataclass
class MediaHint:
    source_url: str
    media_kind: str | None = None
    query: str = ""
    year: int | None = None
    season_number: int | None = None
    episode_number: int | None = None


@dataclass
class MediaMetadata:
    source_url: str
    media_kind: str
    title: str
    provider: str = ""
    provider_id: str = ""
    wikidata_id: str = ""
    title_english: str = ""
    title_japanese: str = ""
    series_name: str = ""
    series_name_english: str = ""
    series_name_japanese: str = ""
    collection_name: str = ""
    collection_name_english: str = ""
    collection_name_japanese: str = ""
    season_number: int | None = None
    episode_name: str = ""
    episode_name_english: str = ""
    episode_name_japanese: str = ""
    episode_number: int | None = None
    release_date: str = ""
    year: int | None = None
    overview: str = ""
    genres: list[str] = field(default_factory=list)
    original_language: str = ""
    original_title: str = ""
    imdb_id: str = ""
    tvdb_id: str = ""
    anime: bool = False
    anime_type: str = ""
    output_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def metadata_from_dict(data: dict[str, Any]) -> MediaMetadata | None:
    if not isinstance(data, dict):
        return None
    allowed = {item.name for item in fields(MediaMetadata)}
    filtered = {key: value for key, value in data.items() if key in allowed}
    try:
        return MediaMetadata(**filtered)
    except Exception:
        return None


@dataclass
class SubtitleResult:
    file_id: int
    subtitle_id: str
    language: str
    release: str
    downloads: int
    hearing_impaired: bool
    fps: float | None
    feature_title: str
    uploader: str
    format_hint: str = ""
    provider: str = "opensubtitles"
    download_url: str = ""
    score: float = 0.0


class MetadataLookupError(RuntimeError):
    pass


class OpenSubtitlesError(RuntimeError):
    pass


class OpenSubtitlesAuthenticationRequired(OpenSubtitlesError):
    pass


def ensure_tv_movies_config(config: dict) -> dict:
    table = config.get("tv_movies")
    if not isinstance(table, dict):
        try:
            import tomlkit

            table = tomlkit.table()
            config["tv_movies"] = table
        except Exception:
            table = {}
            config["tv_movies"] = table
    for key, value in TV_MOVIES_DEFAULTS.items():
        if key not in table:
            table[key] = list(value) if isinstance(value, list) else value
    for key in (
        "tv_token_order",
        "tv_active_tokens",
        "movie_token_order",
        "movie_active_tokens",
        "anime_token_order",
        "anime_active_tokens",
    ):
        current = table.get(key)
        if isinstance(current, (str, bytes)):
            current = []
        try:
            current = [str(value) for value in current]
        except TypeError:
            current = []
        current = [value for value in current if value != "season_name"]
        if key.startswith(("tv_", "anime_")) and "series_name" not in current:
            current = ["series_name", *current]
        table[key] = current
    return table


def _strip_accents(value: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch)
    )


def _norm_title(value: str) -> str:
    value = _strip_accents(str(value or "")).lower()
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def _slug_to_title(slug: str) -> tuple[str, int | None]:
    slug = urllib.parse.unquote(slug or "")
    slug = re.sub(r"\.(?:html?|php|aspx?)$", "", slug, flags=re.I)
    slug = re.sub(r"^\d{5,}[-_]+", "", slug)
    year = None
    match = re.search(r"(?:^|[-_])(19\d{2}|20\d{2})(?:$|[-_])", slug)
    if match:
        year = int(match.group(1))
        slug = slug[: match.start()] + slug[match.end() :]
    slug = re.sub(r"[-_]+", " ", slug)
    slug = re.sub(
        r"\b(?:watch|play|stream|free|online|hd|full|episode|episodes)\b",
        " ",
        slug,
        flags=re.I,
    )
    return " ".join(slug.split()).strip(), year


def parse_media_hint(url: str) -> MediaHint:
    hint = MediaHint(source_url=url)
    try:
        parsed = urllib.parse.urlsplit(url)
    except Exception:
        return hint

    path = urllib.parse.unquote(parsed.path or "")
    fragment = urllib.parse.unquote(parsed.fragment or "")
    query_text = urllib.parse.unquote(parsed.query or "")
    combined = f"{path}#{fragment}?{query_text}"

    ep_match = re.search(
        r"(?i)(?:^|[^a-z0-9])s(\d{1,3})[-_. ]*e(\d{1,4})(?:[^a-z0-9]|$)",
        combined,
    )
    if not ep_match:
        ep_match = re.search(r"(?i)/season[/-]?(\d{1,3})/episode[/-]?(\d{1,4})", combined)
    if ep_match:
        hint.season_number = int(ep_match.group(1))
        hint.episode_number = int(ep_match.group(2))
        hint.media_kind = "tv"

    lower_path = path.lower()
    if hint.media_kind is None:
        if any(token in lower_path for token in ("/movies/", "/movie/")):
            hint.media_kind = "movie"
        elif any(token in lower_path for token in ("/shows/", "/show/", "/series/", "/tv/")):
            hint.media_kind = "tv"

    parts = [part for part in path.split("/") if part]
    candidate_parts: list[str] = []
    for part in reversed(parts):
        if part.lower() in {
            "play",
            "watch",
            "stream",
            "shows",
            "show",
            "movies",
            "movie",
            "series",
            "tv",
        }:
            continue
        if re.fullmatch(r"\d+", part):
            continue
        candidate_parts.append(part)
        if len(candidate_parts) >= 2:
            break

    if candidate_parts:
        title, year = _slug_to_title(candidate_parts[0])
        if not title and len(candidate_parts) > 1:
            title, year = _slug_to_title(candidate_parts[1])
        hint.query = title
        hint.year = year

    params = urllib.parse.parse_qs(parsed.query)
    for key in ("title", "show", "series", "movie", "q", "query"):
        if params.get(key):
            query = str(params[key][0]).strip()
            if len(query) >= 2:
                hint.query = query
                break
    if not hint.year:
        for key in ("year", "release_year"):
            try:
                if params.get(key):
                    value = int(params[key][0])
                    if 1900 <= value <= 2100:
                        hint.year = value
            except Exception:
                pass
    return hint


def _year_from_date(value: str) -> int | None:
    match = re.match(r"^(19\d{2}|20\d{2})", value or "")
    return int(match.group(1)) if match else None


class _KeylessMetadataClient:
    provider_name = ""

    def __init__(self, session=None, timeout: float = 20.0):
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        self.timeout = timeout

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        response = self.session.get(
            url,
            params=params or {},
            headers={"Accept": "application/json", "User-Agent": "RazorbeamDownloader/1.5 metadata"},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise MetadataLookupError(
                f"{self.provider_name} HTTP {response.status_code}: {response.text[:160]}"
            )
        return response.json()

    @staticmethod
    def _score(title: str, query: str, year: int | None = None, candidate_year: int | None = None) -> float:
        wanted = _norm_title(query)
        candidate = _norm_title(title)
        if not wanted or not candidate:
            return 0.0
        score = SequenceMatcher(None, wanted, candidate).ratio() * 100.0
        if wanted == candidate:
            score += 80.0
        elif wanted in candidate or candidate in wanted:
            score += 25.0
        if year and candidate_year:
            score += 30.0 if year == candidate_year else -min(30.0, abs(year - candidate_year) * 4.0)
        return score


class TVmazeClient(_KeylessMetadataClient):
    provider_name = "TVmaze"

    def resolve(self, hint: MediaHint) -> MediaMetadata:
        if hint.media_kind == "movie":
            raise MetadataLookupError("TVmaze handles television metadata only.")
        rows = self._get_json(f"{TVMAZE_API_BASE}/search/shows", {"q": hint.query})
        candidates: list[tuple[float, dict[str, Any]]] = []
        for row in rows if isinstance(rows, list) else []:
            show = row.get("show") if isinstance(row, dict) else None
            if not isinstance(show, dict) or not show.get("id"):
                continue
            premiered = str(show.get("premiered") or "")
            score = self._score(
                str(show.get("name") or ""), hint.query, hint.year, _year_from_date(premiered)
            )
            candidates.append((score, show))
        if not candidates:
            raise MetadataLookupError(f"TVmaze found no match for {hint.query!r}.")
        candidates.sort(key=lambda item: item[0], reverse=True)
        score, show = candidates[0]
        if score < 38.0:
            raise MetadataLookupError(f"TVmaze match for {hint.query!r} was too ambiguous.")

        episode: dict[str, Any] = {}
        if hint.season_number is not None and hint.episode_number is not None:
            try:
                payload = self._get_json(
                    f"{TVMAZE_API_BASE}/shows/{int(show['id'])}/episodebynumber",
                    {"season": hint.season_number, "number": hint.episode_number},
                )
                episode = payload if isinstance(payload, dict) else {}
            except MetadataLookupError:
                episode = {}

        externals = show.get("externals") if isinstance(show.get("externals"), dict) else {}
        genres = [str(value) for value in (show.get("genres") or []) if value]
        release_date = str(episode.get("airdate") or show.get("premiered") or "")
        series_name = str(show.get("name") or hint.query).strip()
        episode_name = str(episode.get("name") or "").strip()
        show_type = str(show.get("type") or "")
        anime = "anime" in show_type.lower() or "anime" in {value.lower() for value in genres}
        return MediaMetadata(
            source_url=hint.source_url,
            media_kind="tv",
            title=episode_name or series_name,
            provider=self.provider_name,
            provider_id=str(show.get("id") or ""),
            series_name=series_name,
            series_name_english=series_name,
            season_number=hint.season_number,
            episode_name=episode_name,
            episode_name_english=episode_name,
            episode_number=hint.episode_number,
            release_date=release_date,
            year=_year_from_date(release_date),
            overview=_plain_text(episode.get("summary") or show.get("summary") or ""),
            genres=genres,
            original_language=str(show.get("language") or ""),
            imdb_id=str(externals.get("imdb") or ""),
            tvdb_id=str(externals.get("thetvdb") or ""),
            anime=anime,
            anime_type="TV" if anime else "",
        )


class FMDBClient(_KeylessMetadataClient):
    provider_name = "FM-DB"

    @staticmethod
    def _rows(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        if not isinstance(payload, dict):
            return []
        for key in ("results", "description", "data", "titles", "items"):
            rows = payload.get(key)
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
        return [payload] if payload else []

    @staticmethod
    def _value(row: dict[str, Any], *keys: str) -> Any:
        for key in keys:
            value = row.get(key)
            if value not in (None, "", []):
                return value
        return ""

    def resolve(self, hint: MediaHint) -> MediaMetadata:
        payload = self._get_json(f"{FMDB_API_BASE}/search", {"q": hint.query})
        candidates: list[tuple[float, dict[str, Any], str, int | None]] = []
        for row in self._rows(payload):
            title = str(self._value(row, "title", "name", "#TITLE", "primaryTitle"))
            year_text = str(self._value(row, "year", "#YEAR", "release_year"))
            year_match = re.search(r"(?:19|20)\d{2}", year_text)
            year = int(year_match.group(0)) if year_match else None
            score = self._score(title, hint.query, hint.year, year)
            if title:
                candidates.append((score, row, title, year))
        if not candidates:
            raise MetadataLookupError(f"FM-DB found no match for {hint.query!r}.")
        candidates.sort(key=lambda item: item[0], reverse=True)
        score, row, title, year = candidates[0]
        if score < 38.0:
            raise MetadataLookupError(f"FM-DB match for {hint.query!r} was too ambiguous.")
        identifier = str(self._value(row, "id", "imdb_id", "imdbId", "#IMDB_ID", "imdbid"))
        media_type = str(self._value(row, "type", "titleType", "#TYPE")).lower()
        kind = "tv" if any(value in media_type for value in ("series", "episode", "tv")) else "movie"
        if hint.media_kind in {"tv", "movie"}:
            kind = hint.media_kind
        return MediaMetadata(
            source_url=hint.source_url,
            media_kind=kind,
            title=title,
            title_english=title,
            series_name=title if kind == "tv" else "",
            series_name_english=title if kind == "tv" else "",
            season_number=hint.season_number,
            episode_number=hint.episode_number,
            provider=self.provider_name,
            provider_id=identifier,
            year=year or hint.year,
            overview=str(self._value(row, "plot", "description", "overview", "#PLOT")),
            genres=_string_list(self._value(row, "genres", "genre", "#GENRES")),
            imdb_id=identifier if identifier.startswith("tt") else "",
        )


class WikimediaClient(_KeylessMetadataClient):
    provider_name = "Wikipedia/Wikidata"

    def resolve(self, hint: MediaHint) -> MediaMetadata:
        search = f"{hint.query} {hint.year or ''} {'television series' if hint.media_kind == 'tv' else 'film'}".strip()
        payload = self._get_json(
            WIKIPEDIA_API_URL,
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": search,
                "gsrnamespace": 0,
                "gsrlimit": 5,
                "prop": "extracts|pageprops",
                "exintro": 1,
                "explaintext": 1,
                "format": "json",
                "formatversion": 2,
            },
        )
        pages = ((payload or {}).get("query") or {}).get("pages") or []
        candidates: list[tuple[float, dict[str, Any]]] = []
        for page in pages if isinstance(pages, list) else []:
            if not isinstance(page, dict):
                continue
            title = str(page.get("title") or "")
            year_match = re.search(r"\b((?:19|20)\d{2})\b", title)
            year = int(year_match.group(1)) if year_match else None
            candidates.append((self._score(title, hint.query, hint.year, year), page))
        if not candidates:
            raise MetadataLookupError(f"Wikipedia/Wikidata found no match for {hint.query!r}.")
        candidates.sort(key=lambda item: item[0], reverse=True)
        score, page = candidates[0]
        if score < 30.0:
            raise MetadataLookupError(f"Wikipedia/Wikidata match for {hint.query!r} was too ambiguous.")
        title = re.sub(r"\s*\([^)]*\)\s*$", "", str(page.get("title") or hint.query)).strip()
        props = page.get("pageprops") if isinstance(page.get("pageprops"), dict) else {}
        kind = hint.media_kind or ("tv" if "television" in str(page.get("extract") or "").lower() else "movie")
        return MediaMetadata(
            source_url=hint.source_url,
            media_kind=kind,
            title=title,
            title_english=title,
            series_name=title if kind == "tv" else "",
            series_name_english=title if kind == "tv" else "",
            season_number=hint.season_number,
            episode_number=hint.episode_number,
            provider=self.provider_name,
            provider_id=str(page.get("pageid") or ""),
            wikidata_id=str(props.get("wikibase_item") or ""),
            year=hint.year,
            overview=str(page.get("extract") or "").strip(),
        )


def _plain_text(value: Any) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(value or ""))).strip()


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in re.split(r"[,|]", str(value or "")) if item.strip()]


def resolve_media_metadata(url: str, session=None) -> MediaMetadata:
    hint = parse_media_hint(url)
    if not hint.query:
        raise MetadataLookupError("Episode Detection could not infer a movie or TV title from the URL.")
    failures: list[str] = []
    for client_type in (TVmazeClient, FMDBClient, WikimediaClient):
        try:
            return client_type(session=session).resolve(hint)
        except MetadataLookupError as exc:
            failures.append(str(exc))
    raise MetadataLookupError("; ".join(failures))


def _safe_piece(value: str) -> str:
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    return sanitize_filename_core(value, fallback="") if value else ""


def _localized(metadata: MediaMetadata, english: str, japanese: str, generic: str, language: str) -> str:
    if language == "japanese":
        return japanese or generic or english
    return english or generic or japanese


def filename_token_value(metadata: MediaMetadata, token: str, language: str = "english") -> str:
    if token == "series_name":
        if metadata.media_kind == "movie":
            return _safe_piece(
                _localized(
                    metadata,
                    metadata.collection_name_english,
                    metadata.collection_name_japanese,
                    metadata.collection_name,
                    language,
                )
            )
        return _safe_piece(
            _localized(
                metadata,
                metadata.series_name_english,
                metadata.series_name_japanese,
                metadata.series_name,
                language,
            )
        )
    if token == "movie_name":
        if metadata.media_kind != "movie":
            return ""
        return _safe_piece(
            _localized(
                metadata,
                metadata.title_english,
                metadata.title_japanese,
                metadata.title,
                language,
            )
        )
    if token in {"series_collection", "movie_series"}:
        return _safe_piece(
            _localized(
                metadata,
                metadata.collection_name_english,
                metadata.collection_name_japanese,
                metadata.collection_name,
                language,
            )
        )
    if token == "season_number":
        return f"S{metadata.season_number:02d}" if metadata.season_number is not None else ""
    if token == "episode_name":
        return _safe_piece(
            _localized(
                metadata,
                metadata.episode_name_english,
                metadata.episode_name_japanese,
                metadata.episode_name,
                language,
            )
        )
    if token == "episode_number":
        return f"E{metadata.episode_number:02d}" if metadata.episode_number is not None else ""
    if token == "year":
        return str(metadata.year) if metadata.year else ""
    if token == "date":
        return metadata.release_date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", metadata.release_date or "") else ""
    if token == "media_type":
        return metadata.anime_type or ("Movie" if metadata.media_kind == "movie" else "TV")
    return ""


def compose_episodic_filename(metadata: MediaMetadata, tv_config: dict) -> str:
    if metadata.anime:
        order = list(tv_config.get("anime_token_order") or DEFAULT_ANIME_TOKEN_ORDER)
        active = set(tv_config.get("anime_active_tokens") or DEFAULT_ANIME_ACTIVE)
        language = str(tv_config.get("anime_title_language") or "english").lower()
    elif metadata.media_kind == "movie":
        order = list(tv_config.get("movie_token_order") or DEFAULT_MOVIE_TOKEN_ORDER)
        active = set(tv_config.get("movie_active_tokens") or DEFAULT_MOVIE_ACTIVE)
        language = "english"
    else:
        order = list(tv_config.get("tv_token_order") or DEFAULT_TV_TOKEN_ORDER)
        active = set(tv_config.get("tv_active_tokens") or DEFAULT_TV_ACTIVE)
        language = "english"

    parts: list[str] = []
    for token in order:
        if token not in active:
            continue
        if token == "year" and "date" in active:
            continue
        value = filename_token_value(metadata, token, language)
        if value and value not in parts:
            parts.append(value)
    return " - ".join(parts).strip(" -")


def _tag_mp4_with_mutagen(path: Path, metadata: MediaMetadata) -> bool:
    from mutagen.mp4 import MP4

    media = MP4(str(path))
    if media.tags is None:
        media.add_tags()
    tags = media.tags
    assert tags is not None

    display_title = metadata.episode_name or metadata.title or metadata.series_name
    subtitle = metadata.episode_name
    parent_name = metadata.series_name or metadata.collection_name
    if display_title:
        tags["\xa9nam"] = [display_title]
    if subtitle:
        tags["----:com.apple.iTunes:SUBTITLE"] = [subtitle.encode("utf-8")]
    if parent_name:
        tags["\xa9alb"] = [parent_name]
        tags["aART"] = [parent_name]
        tags["\xa9ART"] = [parent_name]
    if metadata.series_name:
        tags["tvsh"] = [metadata.series_name]
    if metadata.season_number is not None:
        tags["tvsn"] = [int(metadata.season_number)]
    if metadata.episode_number is not None:
        tags["tves"] = [int(metadata.episode_number)]
        tags["tven"] = [f"S{(metadata.season_number or 0):02d}E{metadata.episode_number:02d}"]
    if metadata.release_date:
        tags["\xa9day"] = [metadata.release_date]
    if metadata.overview:
        tags["desc"] = [metadata.overview]
        tags["ldes"] = [metadata.overview]
        tags["\xa9cmt"] = [metadata.overview]
    if metadata.genres:
        tags["\xa9gen"] = [", ".join(metadata.genres)]
    tags["stik"] = [9 if metadata.media_kind == "movie" else 10]

    def freeform(name: str, value: Any) -> None:
        if value in (None, "", []):
            return
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        tags[f"----:com.apple.iTunes:{name}"] = [str(value).encode("utf-8")]

    freeform("METADATA_PROVIDER", metadata.provider)
    freeform("METADATA_PROVIDER_ID", metadata.provider_id)
    freeform("WIKIDATA_ID", metadata.wikidata_id)
    freeform("MEDIA_TYPE", metadata.anime_type if metadata.anime else metadata.media_kind)
    freeform("ENGLISH_TITLE", metadata.title_english or metadata.series_name_english)
    freeform("JAPANESE_TITLE", metadata.title_japanese or metadata.series_name_japanese)
    freeform("IMDB_ID", metadata.imdb_id)
    freeform("TVDB_ID", metadata.tvdb_id)
    media.save()
    return True


def _update_worker_paths(worker, old_path: Path, new_path: Path) -> None:
    updated: list[Path] = []
    for existing in worker._created_files:
        existing_path = Path(existing)
        updated.append(new_path if existing_path == old_path else existing_path)
    worker._created_files = list(dict.fromkeys(updated))
    if worker._last_saved_path and Path(worker._last_saved_path) == old_path:
        worker._last_saved_path = new_path


def _save_last_metadata(metadata: MediaMetadata) -> None:
    try:
        LAST_METADATA_PATH.parent.mkdir(parents=True, exist_ok=True)
        temp = LAST_METADATA_PATH.with_suffix(".tmp")
        temp.write_text(json.dumps(metadata.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(LAST_METADATA_PATH)
    except Exception:
        pass


def load_last_metadata() -> dict[str, Any] | None:
    try:
        data = json.loads(LAST_METADATA_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def apply_worker_tv_movie_metadata(worker, log: logging.Logger) -> MediaMetadata | None:
    table = ensure_tv_movies_config(worker.config)
    if not bool(table.get("episode_detection", False)):
        return None
    hint = parse_media_hint(worker.source_link)
    if not hint.query or (hint.media_kind is None and hint.season_number is None):
        return None

    try:
        metadata = resolve_media_metadata(worker.source_link)
    except MetadataLookupError as exc:
        log.warning(f"Download ({worker.id}) Episode Detection skipped: {exc}")
        return None
    except Exception as exc:
        log.warning(
            f"Download ({worker.id}) Episode Detection failed: {type(exc).__name__}: {exc}"
        )
        return None

    videos = [
        Path(path)
        for path in dict.fromkeys(Path(value) for value in worker._created_files)
        if Path(path).is_file()
        and Path(path).suffix.lower() in {".mp4", ".m4v", ".mov", ".mkv", ".webm"}
    ]
    if worker._last_saved_path:
        candidate = Path(worker._last_saved_path)
        if (
            candidate.is_file()
            and candidate not in videos
            and candidate.suffix.lower() in {".mp4", ".m4v", ".mov", ".mkv", ".webm"}
        ):
            videos.append(candidate)

    if len(videos) == 1:
        path = videos[0]
        filename_core = compose_episodic_filename(metadata, table)
        if filename_core:
            filename_core = sanitize_filename_core(filename_core, fallback=path.stem)
            try:
                limit = max(
                    25,
                    min(
                        180,
                        int(worker.config.get("general", {}).get("filename_character_limit", 100)),
                    ),
                )
            except Exception:
                limit = 100
            filename_core = filename_core[:limit].rstrip(" .") or path.stem
            desired = path.with_name(filename_core + path.suffix.lower())
            if desired != path:
                target = desired if not desired.exists() else get_unique_path(path.parent, desired.name)
                try:
                    path.replace(target)
                    _update_worker_paths(worker, path, target)
                    path = target
                    videos[0] = target
                    log.info(f"Download ({worker.id}) Episodic filename applied: {target.name}")
                except OSError as exc:
                    log.warning(f"Download ({worker.id}) Episodic filename rename failed: {exc}")

    for path in videos:
        if path.suffix.lower() not in {".mp4", ".m4v", ".mov"}:
            continue
        try:
            _tag_mp4_with_mutagen(path, metadata)
            log.info(f"Download ({worker.id}) Embedded TV/movie metadata into {path.name}.")
        except Exception as exc:
            log.warning(
                f"Download ({worker.id}) MP4 metadata embedding failed for {path.name}: {exc}"
            )

    if videos:
        metadata.output_path = str(videos[-1])
    _save_last_metadata(metadata)
    suffix = ""
    if metadata.season_number is not None and metadata.episode_number is not None:
        suffix = f" S{metadata.season_number:02d}E{metadata.episode_number:02d}"
    log.info(
        f"Download ({worker.id}) Episode Detection matched {metadata.provider} "
        f"{metadata.provider_id}: "
        f"{metadata.series_name or metadata.title}{suffix}"
    )
    if videos and bool(table.get("retrieve_subtitles", False)):
        try:
            retrieve_and_embed_subtitle_for_worker(worker, metadata, videos[-1], log)
        except Exception as exc:
            logger.debug("External subtitle fallback failed", exc_info=True)
            log.info(
                f"Download ({worker.id}) Subtitle retrieval: "
                f"matching external subtitle not found ({type(exc).__name__})."
            )
    return metadata


_SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub"}
_SUBDIVX_TITLE_RE = re.compile(
    r"<a\b(?P<attrs>[^>]*\bclass\s*=\s*['\"][^'\"]*titulo_menu_izq[^'\"]*['\"][^>]*)>"
    r"(?P<title>.*?)</a>",
    re.IGNORECASE | re.DOTALL,
)
_SUBDIVX_DESCRIPTION_RE = re.compile(
    r"<div\b[^>]*\bid\s*=\s*['\"]buscador_detalle_sub['\"][^>]*>(?P<body>.*?)</div>",
    re.IGNORECASE | re.DOTALL,
)
_ANCHOR_RE = re.compile(
    r"<a\b(?P<attrs>[^>]*)>(?P<label>.*?)</a>", re.IGNORECASE | re.DOTALL
)
_HREF_RE = re.compile(r"\bhref\s*=\s*(['\"])(?P<href>.*?)\1", re.IGNORECASE | re.DOTALL)


def _html_text(value: str) -> str:
    value = re.sub(r"<(?:br|p|div|li)\b[^>]*>", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def _match_text(value: str) -> str:
    folded = unicodedata.normalize("NFKD", str(value or ""))
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", folded.lower()).strip()


def _episode_markers(metadata: MediaMetadata) -> set[str]:
    if metadata.season_number is None or metadata.episode_number is None:
        return set()
    season = int(metadata.season_number)
    episode = int(metadata.episode_number)
    return {
        f"s{season:02d}e{episode:02d}",
        f"s{season}e{episode}",
        f"{season:02d}x{episode:02d}",
        f"{season}x{episode}",
    }


def _subtitle_candidate_score(metadata: MediaMetadata, candidate: str) -> float:
    normalized = _match_text(candidate)
    compact = normalized.replace(" ", "")
    if metadata.media_kind == "tv":
        markers = _episode_markers(metadata)
        if markers and not any(marker in compact for marker in markers):
            return 0.0
        expected = _match_text(metadata.series_name or metadata.title)
    else:
        expected = _match_text(metadata.title or metadata.series_name)
        years = {int(value) for value in re.findall(r"\b(?:19|20)\d{2}\b", normalized)}
        if metadata.year and years and int(metadata.year) not in years:
            return 0.0
    if not expected:
        return 0.0
    ratio = SequenceMatcher(None, expected, normalized).ratio()
    words = [word for word in expected.split() if len(word) > 2]
    coverage = sum(word in normalized for word in words) / max(1, len(words))
    marker_bonus = 0.3 if metadata.media_kind == "tv" and _episode_markers(metadata) else 0.0
    return min(1.0, ratio * 0.45 + coverage * 0.55 + marker_bonus)


def parse_subdivx_search_results(document: str, metadata: MediaMetadata) -> list[SubtitleResult]:
    """Parse current and legacy Subdivx result markup without external parser packages."""
    document = str(document or "")
    title_matches = list(_SUBDIVX_TITLE_RE.finditer(document))
    rows: list[SubtitleResult] = []
    if title_matches:
        blocks = [
            (match, document[match.start() : title_matches[index + 1].start()])
            for index, match in enumerate(title_matches)
            if index + 1 < len(title_matches)
        ]
        blocks.append((title_matches[-1], document[title_matches[-1].start() :]))
    else:
        description_matches = list(_SUBDIVX_DESCRIPTION_RE.finditer(document))
        blocks = []
        for index, match in enumerate(description_matches):
            end = description_matches[index + 1].start() if index + 1 < len(description_matches) else len(document)
            blocks.append((match, document[max(0, match.start() - 900) : end]))

    for match, block in blocks:
        title = _html_text(match.groupdict().get("title") or "")
        description_match = _SUBDIVX_DESCRIPTION_RE.search(block)
        description = _html_text(description_match.group("body")) if description_match else ""
        if not title:
            prefix = block[: max(0, (description_match.start() if description_match else 0))]
            labels = [_html_text(item.group("label")) for item in _ANCHOR_RE.finditer(prefix)]
            title = next((value for value in reversed(labels) if value), "")

        download_url = ""
        fallback_url = ""
        for anchor in _ANCHOR_RE.finditer(block):
            attrs = anchor.group("attrs")
            href_match = _HREF_RE.search(attrs)
            if not href_match:
                continue
            href = html.unescape(href_match.group("href")).strip()
            if not href or href.startswith(("#", "javascript:")):
                continue
            absolute = urllib.parse.urljoin(SUBDIVX_BASE_URL + "/", href)
            label = _html_text(anchor.group("label")).lower()
            lowered_attrs = attrs.lower()
            if "nofollow" in lowered_attrs or "bajar" in href.lower() or label in {"bajar", "descargar", "download"}:
                download_url = absolute
                break
            if not fallback_url and "subdivx.com" in urllib.parse.urlparse(absolute).netloc.lower():
                fallback_url = absolute
        download_url = download_url or fallback_url
        combined = " ".join(value for value in (title, description) if value)
        score = _subtitle_candidate_score(metadata, combined)
        if not download_url or score < 0.42:
            continue
        downloads_match = re.search(r"(?:descargas?|downloads?)\D{0,12}(\d+)", block, re.IGNORECASE)
        downloads = int(downloads_match.group(1)) if downloads_match else 0
        subtitle_id = Path(urllib.parse.urlparse(download_url).path).stem or str(len(rows) + 1)
        rows.append(
            SubtitleResult(
                file_id=0,
                subtitle_id=subtitle_id,
                language="es",
                release=title or description[:120] or subtitle_id,
                downloads=downloads,
                hearing_impaired=False,
                fps=None,
                feature_title=metadata.series_name or metadata.title,
                uploader="",
                provider="subdivx",
                download_url=download_url,
                score=score,
            )
        )
    rows.sort(key=lambda row: (-row.score, -row.downloads, row.release.lower()))
    return rows


def _subtitle_from_payload(payload: bytes, source_name: str = "") -> tuple[bytes, str] | None:
    if not payload:
        return None
    stream = io.BytesIO(payload)
    if zipfile.is_zipfile(stream):
        with zipfile.ZipFile(stream) as archive:
            candidates = [
                item
                for item in archive.infolist()
                if not item.is_dir()
                and "__macosx" not in item.filename.lower()
                and Path(item.filename).suffix.lower() in _SUBTITLE_EXTENSIONS
            ]
            if not candidates:
                return None
            priority = {".srt": 0, ".ass": 1, ".ssa": 2, ".vtt": 3, ".sub": 4}
            candidates.sort(
                key=lambda item: (priority.get(Path(item.filename).suffix.lower(), 9), -item.file_size)
            )
            selected = candidates[0]
            payload = archive.read(selected)
            source_name = selected.filename
    elif payload.startswith(b"Rar!\x1a\x07"):
        return None

    extension = Path(urllib.parse.urlparse(source_name).path).suffix.lower()
    if extension not in _SUBTITLE_EXTENSIONS:
        extension = ".srt"
    text = None
    for encoding in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = payload.decode(encoding)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None or not text.strip():
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8"), extension


class SubdivxSubtitleClient:
    """Keyless subtitle fallback adapted from mpeterson's Subdivx retriever."""

    def __init__(self, config: dict | None = None, worker_id: int | None = None, timeout: float = 25.0):
        from http_client import chrome_session

        self.config = config if isinstance(config, dict) else {}
        self.worker_id = worker_id
        self.timeout = timeout
        self.session = chrome_session()

    def _headers(self, url: str, referer: str = "") -> dict[str, str]:
        from http_client import add_browser_cookie_header, chrome_html_headers

        headers = chrome_html_headers(referer or None)
        add_browser_cookie_header(
            headers,
            self.config,
            url,
            worker_id=self.worker_id,
            purpose="subtitle retrieval",
        )
        return headers

    @staticmethod
    def _blocked(status: int, body: bytes) -> bool:
        sample = body[:16000].decode("utf-8", errors="ignore").lower()
        return status in {401, 403, 429, 503} or "cf-chl-" in sample or "just a moment" in sample

    def _browser_fetch(self, url: str, referer: str = "") -> tuple[int, bytes, str, str] | None:
        try:
            from http.cookies import SimpleCookie
            from http_client import CHROME_USER_AGENT, browser_cookie_header
            from playwright.sync_api import sync_playwright
        except Exception:
            return None

        with sync_playwright() as playwright:
            browser = None
            for channel in ("chrome", "msedge", None):
                try:
                    options = {"headless": True}
                    if channel:
                        options["channel"] = channel
                    browser = playwright.chromium.launch(**options)
                    break
                except Exception:
                    continue
            if browser is None:
                return None
            try:
                context = browser.new_context(user_agent=CHROME_USER_AGENT, locale="en-US")
                cookie_header, _jar = browser_cookie_header(
                    self.config,
                    url,
                    worker_id=self.worker_id,
                    purpose="subtitle browser fallback",
                )
                if cookie_header:
                    parsed = SimpleCookie()
                    parsed.load(cookie_header)
                    context.add_cookies(
                        [
                            {"name": name, "value": morsel.value, "url": SUBDIVX_BASE_URL + "/"}
                            for name, morsel in parsed.items()
                        ]
                    )
                page = context.new_page()
                if referer:
                    try:
                        page.goto(referer, wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                    except Exception:
                        pass
                response = page.goto(url, wait_until="domcontentloaded", timeout=int(self.timeout * 1000))
                page.wait_for_timeout(1800)
                body = page.content().encode("utf-8")
                status = response.status if response is not None else 200
                return status, body, page.url, "text/html"
            except Exception:
                return None
            finally:
                browser.close()

    def _get(self, url: str, referer: str = "") -> tuple[int, bytes, str, str]:
        response = self.session.get(
            url,
            headers=self._headers(url, referer),
            timeout=self.timeout,
            allow_redirects=True,
        )
        body = bytes(response.content or b"")
        status = int(response.status_code)
        final_url = str(response.url or url)
        content_type = str(response.headers.get("content-type") or "")
        if not self._blocked(status, body):
            return status, body, final_url, content_type
        browser_result = self._browser_fetch(url, referer)
        return browser_result or (status, body, final_url, content_type)

    def search(self, metadata: MediaMetadata) -> list[SubtitleResult]:
        query = metadata.series_name or metadata.title
        if metadata.media_kind == "tv" and metadata.season_number is not None and metadata.episode_number is not None:
            query = f"{query} S{metadata.season_number:02d}E{metadata.episode_number:02d}"
        elif metadata.year:
            query = f"{query} {metadata.year}"
        params = {
            "buscar": query,
            "buscar2": query,
            "accion": "5",
            "masdesc": "",
            "subtitulos": "1",
            "realiza_b": "1",
            "oxdown": "1",
        }
        url = SUBDIVX_SEARCH_URL + "?" + urllib.parse.urlencode(params)
        status, body, _final_url, _content_type = self._get(url, SUBDIVX_BASE_URL + "/")
        if status >= 400 or self._blocked(status, body):
            return []
        return parse_subdivx_search_results(body.decode("utf-8", errors="replace"), metadata)

    def download_to_path(self, result: SubtitleResult, video_path: Path) -> Path | None:
        url = result.download_url
        referer = SUBDIVX_BASE_URL + "/"
        visited: set[str] = set()
        for _attempt in range(6):
            if not url or url in visited:
                return None
            visited.add(url)
            status, body, final_url, content_type = self._get(url, referer)
            if status >= 400:
                return None
            extracted = _subtitle_from_payload(body, final_url)
            if extracted is not None and ("html" not in content_type.lower() or zipfile.is_zipfile(io.BytesIO(body))):
                subtitle_bytes, extension = extracted
                output = video_path.with_name(f"{video_path.stem}.es{extension}")
                if output.exists():
                    return output
                output.write_bytes(subtitle_bytes)
                return output
            page = body.decode("utf-8", errors="replace")
            links: list[tuple[int, str]] = []
            for anchor in _ANCHOR_RE.finditer(page):
                href_match = _HREF_RE.search(anchor.group("attrs"))
                if not href_match:
                    continue
                href = html.unescape(href_match.group("href")).strip()
                if not href or href.startswith(("#", "javascript:")):
                    continue
                label = _html_text(anchor.group("label")).lower()
                attrs = anchor.group("attrs").lower()
                lowered = href.lower()
                priority = 9
                if "bajar.php" in lowered:
                    priority = 0
                elif "nofollow" in attrs and "new" in attrs:
                    priority = 1
                elif any(word in label for word in ("bajar", "descargar", "download")):
                    priority = 2
                elif any(lowered.endswith(ext) for ext in (".zip", ".rar", ".srt")):
                    priority = 3
                if priority < 9:
                    links.append((priority, urllib.parse.urljoin(final_url, href)))
            if not links:
                return None
            links.sort(key=lambda item: item[0])
            referer, url = final_url, links[0][1]
        return None


def _existing_subtitle_sidecar(worker, video_path: Path) -> Path | None:
    candidates = [Path(value) for value in getattr(worker, "_created_files", [])]
    candidates.extend(video_path.parent.glob(f"{video_path.stem}.*"))
    for candidate in candidates:
        if candidate.is_file() and candidate.suffix.lower() in _SUBTITLE_EXTENSIONS:
            return candidate
    return None


def _selected_subtitle_language(config: dict) -> str:
    table = ensure_tv_movies_config(config)
    language = str(table.get("subtitle_language") or "en").strip().lower()
    return "en" if language == "ask" else language


def _subtitle_output_path(video_path: Path, language: str, extension: str) -> Path:
    clean_language = re.sub(r"[^a-z0-9-]+", "", language.lower()) or "und"
    desired = video_path.with_name(f"{video_path.stem}.{clean_language}{extension}")
    return desired if not desired.exists() else get_unique_path(desired.parent, desired.name)


class GestdownSubtitleClient:
    """Keyless client for the public, open-source Gestdown API."""

    def __init__(self, session=None, timeout: float = 20.0):
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        self.timeout = timeout

    def _get_json(self, path: str):
        response = self.session.get(
            GESTDOWN_API_BASE + path,
            headers={"Accept": "application/json", "User-Agent": "RazorbeamDownloader v1.5"},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            return None
        return response.json()

    @staticmethod
    def _rows(payload, *keys: str) -> list[dict]:
        if isinstance(payload, list):
            return [row for row in payload if isinstance(row, dict)]
        if not isinstance(payload, dict):
            return []
        for key in keys:
            rows = payload.get(key)
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
        return []

    def search(self, metadata: MediaMetadata, language: str) -> list[SubtitleResult]:
        if (
            metadata.media_kind != "tv"
            or metadata.season_number is None
            or metadata.episode_number is None
        ):
            return []
        title = metadata.series_name or metadata.title
        payload = self._get_json("/shows/search/" + urllib.parse.quote(title, safe=""))
        shows = self._rows(payload, "shows", "results", "data")
        if not shows:
            return []
        shows.sort(
            key=lambda row: SequenceMatcher(
                None,
                title.casefold(),
                str(row.get("name") or row.get("title") or "").casefold(),
            ).ratio(),
            reverse=True,
        )
        show_id = str(
            shows[0].get("id")
            or shows[0].get("uniqueId")
            or shows[0].get("unique_id")
            or ""
        ).strip()
        if not show_id:
            return []
        path = (
            f"/subtitles/get/{urllib.parse.quote(show_id, safe='')}/"
            f"{metadata.season_number}/{metadata.episode_number}/"
            f"{urllib.parse.quote(language, safe='')}"
        )
        payload = self._get_json(path)
        rows = self._rows(payload, "matchingSubtitles", "matching_subtitles", "subtitles", "data")
        results: list[SubtitleResult] = []
        for row in rows:
            download_url = str(
                row.get("downloadUri")
                or row.get("download_uri")
                or row.get("url")
                or ""
            ).strip()
            subtitle_id = str(
                row.get("subtitleId")
                or row.get("subtitle_id")
                or row.get("uniqueId")
                or row.get("id")
                or ""
            ).strip()
            if not download_url and subtitle_id:
                download_url = f"/subtitles/download/{subtitle_id}"
            if not download_url:
                continue
            if download_url.startswith("/"):
                download_url = GESTDOWN_API_BASE + download_url
            results.append(
                SubtitleResult(
                    file_id=0,
                    subtitle_id=subtitle_id,
                    language=str(row.get("language") or language).lower(),
                    release=str(row.get("scene") or row.get("version") or title),
                    downloads=int(row.get("downloadCount") or row.get("download_count") or 0),
                    hearing_impaired=bool(
                        row.get("hearingImpaired") or row.get("hearing_impaired")
                    ),
                    fps=None,
                    feature_title=title,
                    uploader="",
                    format_hint="srt",
                    provider="gestdown",
                    download_url=download_url,
                )
            )
        results.sort(key=lambda row: -row.downloads)
        return results

    def download_to_path(
        self, result: SubtitleResult, video_path: Path, language: str
    ) -> Path | None:
        response = self.session.get(result.download_url, timeout=self.timeout)
        if response.status_code >= 400:
            return None
        extracted = _subtitle_from_payload(bytes(response.content or b""), result.download_url)
        if extracted is None:
            return None
        subtitle_bytes, extension = extracted
        output = _subtitle_output_path(video_path, language, extension)
        output.write_bytes(subtitle_bytes)
        return output


def _retrieve_opensubtitles(
    worker, metadata: MediaMetadata, video_path: Path, language: str
) -> Path | None:
    table = ensure_tv_movies_config(worker.config)
    api_key = str(table.get("opensubtitles_api_key") or "").strip()
    if not api_key:
        return None
    client = OpenSubtitlesClient(api_key)
    for result in client.search(metadata, [language])[:5]:
        try:
            return client.download_to_path(result, video_path, "")
        except OpenSubtitlesError:
            continue
    return None


def _retrieve_gestdown(
    metadata: MediaMetadata, video_path: Path, language: str
) -> Path | None:
    client = GestdownSubtitleClient()
    for result in client.search(metadata, language)[:5]:
        output = client.download_to_path(result, video_path, language)
        if output is not None:
            return output
    return None


def _retrieve_subdivx(
    worker, metadata: MediaMetadata, video_path: Path, language: str
) -> Path | None:
    if language not in {"es", "spa"}:
        return None
    client = SubdivxSubtitleClient(worker.config, worker.id)
    for result in client.search(metadata)[:5]:
        output = client.download_to_path(result, video_path)
        if output is not None:
            return output
    return None


_MP4_LANGUAGE_CODES = {
    "ar": "ara", "de": "deu", "en": "eng", "es": "spa", "fr": "fra",
    "hi": "hin", "it": "ita", "ja": "jpn", "ko": "kor", "nl": "nld",
    "pl": "pol", "pt": "por", "ru": "rus", "tr": "tur", "zh": "zho",
}


def embed_subtitle_into_mp4(
    worker,
    video_path: Path,
    subtitle_path: Path,
    language: str,
    log: logging.Logger,
) -> bool:
    if video_path.suffix.lower() != ".mp4":
        log.info(
            f"Download ({worker.id}) Subtitle found, but embedding requires an MP4 output."
        )
        return False
    ffmpeg = installed_or_system_tool("ffmpeg")
    if not ffmpeg:
        log.warning(f"Download ({worker.id}) Subtitle embedding skipped: ffmpeg unavailable.")
        return False

    temporary = video_path.with_name(
        f".{video_path.stem}.subtitle-embed-{time.time_ns()}.mp4"
    )
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", str(video_path),
        "-i", str(subtitle_path),
        "-map", "0:v?",
        "-map", "0:a?",
        "-map", "1:0",
        "-map_metadata", "0",
        "-map_chapters", "0",
        "-c:v", "copy",
        "-c:a", "copy",
        "-c:s", "mov_text",
        "-metadata:s:s:0", f"language={_MP4_LANGUAGE_CODES.get(language, 'und')}",
        "-disposition:s:0", "default",
        "-movflags", "+faststart",
        str(temporary),
    ]
    creationflags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    try:
        result = worker._process_tracker.run(
            command,
            should_cancel=lambda: bool(worker._stop),
            cancellation_exception_factory=lambda: RuntimeError("Subtitle embedding cancelled."),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size <= 0:
            detail = (result.stderr or "ffmpeg returned no output").strip()[-300:]
            log.warning(f"Download ({worker.id}) Subtitle embedding failed: {detail}")
            return False
        temporary.replace(video_path)
        try:
            subtitle_path.unlink()
        except OSError:
            pass
        worker._created_files = [
            Path(value)
            for value in worker._created_files
            if Path(value) != subtitle_path
        ]
        log.info(
            f"Download ({worker.id}) Subtitle retrieval complete: embedded "
            f"{subtitle_language_name(language)} subtitles into {video_path.name}."
        )
        return True
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def retrieve_and_embed_subtitle_for_worker(
    worker,
    metadata: MediaMetadata,
    video_path: Path,
    log: logging.Logger,
) -> bool:
    language = _selected_subtitle_language(worker.config)
    existing = _existing_subtitle_sidecar(worker, video_path)
    if existing is not None:
        log.info(f"Download ({worker.id}) Subtitle retrieval: source subtitle found.")
        return embed_subtitle_into_mp4(worker, video_path, existing, language, log)

    providers = [
        ("OpenSubtitles", lambda: _retrieve_opensubtitles(worker, metadata, video_path, language)),
        ("Gestdown", lambda: _retrieve_gestdown(metadata, video_path, language)),
        ("Subdivx", lambda: _retrieve_subdivx(worker, metadata, video_path, language)),
    ]
    log.info(
        f"Download ({worker.id}) Subtitle retrieval: checking providers for "
        f"{subtitle_language_name(language)}."
    )
    for provider_name, retrieve in providers:
        try:
            output = retrieve()
        except Exception as exc:
            logger.debug("%s subtitle provider failed", provider_name, exc_info=True)
            log.info(
                f"Download ({worker.id}) Subtitle provider {provider_name} unavailable "
                f"({type(exc).__name__}); trying the next provider."
            )
            continue
        if output is None:
            continue
        worker._created_files = list(dict.fromkeys([*worker._created_files, output]))
        log.info(f"Download ({worker.id}) Subtitle provider matched: {provider_name}.")
        return embed_subtitle_into_mp4(worker, video_path, output, language, log)
    log.info(f"Download ({worker.id}) Subtitle retrieval: matching external subtitle not found.")
    return False


class OpenSubtitlesClient:
    """Small OpenSubtitles REST client following Subloader's current API workflow."""

    def __init__(self, api_key: str, session=None, timeout: float = 20.0):
        api_key = str(api_key or "").strip()
        if not api_key:
            raise OpenSubtitlesError("OpenSubtitles API Consumer key is not configured.")
        self.api_key = api_key
        self.timeout = timeout
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        self.base_url = OPENSUBTITLES_API_BASE

    def _headers(self, token: str = "") -> dict[str, str]:
        headers = {
            "Api-Key": self.api_key,
            "User-Agent": "RazorbeamDownloader v1.5",
            "Accept": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def search(self, metadata: MediaMetadata, languages: list[str] | None = None) -> list[SubtitleResult]:
        params: dict[str, Any] = {}
        clean_languages = sorted(
            {str(value).strip().lower() for value in (languages or []) if str(value).strip()}
        )
        if clean_languages:
            params["languages"] = ",".join(clean_languages)
        if metadata.media_kind == "tv":
            if metadata.season_number is not None:
                params["season_number"] = metadata.season_number
            if metadata.episode_number is not None:
                params["episode_number"] = metadata.episode_number
            params["type"] = "episode"
            if metadata.series_name:
                params["query"] = metadata.series_name.lower()
        else:
            params["type"] = "movie"
            if metadata.title:
                params["query"] = metadata.title.lower()
            if metadata.year:
                params["year"] = metadata.year

        response = self.session.get(
            f"{self.base_url}/subtitles",
            params=params,
            headers=self._headers(),
            timeout=self.timeout,
        )
        if response.status_code in {401, 403}:
            raise OpenSubtitlesError("OpenSubtitles rejected the configured API Consumer key.")
        if response.status_code >= 400:
            raise OpenSubtitlesError(
                f"OpenSubtitles search HTTP {response.status_code}: {response.text[:240]}"
            )
        payload = response.json()
        rows: list[SubtitleResult] = []
        for entry in payload.get("data") or []:
            if not isinstance(entry, dict):
                continue
            attrs = entry.get("attributes") or {}
            files_data = attrs.get("files") or []
            if not files_data:
                continue
            feature = attrs.get("feature_details") or {}
            uploader = attrs.get("uploader") or {}
            release = str(attrs.get("release") or "").strip()
            language = str(attrs.get("language") or "und").strip().lower()
            fps = attrs.get("fps")
            try:
                fps_value = float(fps) if fps not in (None, "") else None
            except Exception:
                fps_value = None
            for file_row in files_data:
                if not isinstance(file_row, dict) or not file_row.get("file_id"):
                    continue
                file_name = str(file_row.get("file_name") or "")
                ext = Path(file_name).suffix.lower().lstrip(".")
                rows.append(
                    SubtitleResult(
                        file_id=int(file_row["file_id"]),
                        subtitle_id=str(entry.get("id") or attrs.get("subtitle_id") or ""),
                        language=language,
                        release=release or file_name,
                        downloads=int(attrs.get("download_count") or 0),
                        hearing_impaired=bool(attrs.get("hearing_impaired", False)),
                        fps=fps_value,
                        feature_title=str(feature.get("title") or "").strip(),
                        uploader=str(uploader.get("name") or "").strip(),
                        format_hint=ext,
                    )
                )
        rows.sort(key=lambda row: (row.language, -row.downloads, row.release.lower()))
        return rows

    def login(self, username: str, password: str) -> str:
        response = self.session.post(
            f"{self.base_url}/login",
            json={"username": username, "password": password},
            headers={**self._headers(), "Content-Type": "application/json"},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            raise OpenSubtitlesError(
                f"OpenSubtitles login failed (HTTP {response.status_code})."
            )
        payload = response.json()
        token = str(payload.get("token") or "").strip()
        if not token:
            raise OpenSubtitlesError("OpenSubtitles login returned no session token.")
        base_url = str(payload.get("base_url") or "").strip().rstrip("/")
        if base_url:
            if not base_url.startswith("http"):
                base_url = "https://" + base_url
            if not base_url.endswith("/api/v1"):
                base_url += "/api/v1"
            self.base_url = base_url
        return token

    def download_ticket(self, file_id: int, token: str = "", preferred_format: str = "srt") -> dict[str, Any]:
        response = self.session.post(
            f"{self.base_url}/download",
            json={"file_id": int(file_id), "sub_format": preferred_format},
            headers={**self._headers(token), "Content-Type": "application/json"},
            timeout=self.timeout,
        )
        if response.status_code in {401, 403}:
            raise OpenSubtitlesAuthenticationRequired(
                "OpenSubtitles authorization failed or the download quota was reached."
            )
        if response.status_code >= 400:
            raise OpenSubtitlesError(
                f"OpenSubtitles download HTTP {response.status_code}: {response.text[:240]}"
            )
        payload = response.json()
        if not payload.get("link"):
            raise OpenSubtitlesError("OpenSubtitles returned no subtitle download link.")
        return payload

    def download_to_path(
        self,
        result: SubtitleResult,
        destination_base: Path,
        token: str,
    ) -> Path:
        ticket = self.download_ticket(result.file_id, token, preferred_format="srt")
        response = self.session.get(str(ticket["link"]), timeout=self.timeout)
        if response.status_code >= 400:
            raise OpenSubtitlesError(f"Subtitle file HTTP {response.status_code}.")
        server_name = str(ticket.get("file_name") or "")
        extension = Path(server_name).suffix.lower() or ".srt"
        if extension not in {".srt", ".ass", ".ssa", ".vtt", ".sub"}:
            extension = ".srt"
        language = re.sub(r"[^a-z0-9-]+", "", result.language.lower()) or "und"
        desired = destination_base.with_name(f"{destination_base.stem}.{language}{extension}")
        output = desired if not desired.exists() else get_unique_path(desired.parent, desired.name)
        output.write_bytes(response.content)
        return output
