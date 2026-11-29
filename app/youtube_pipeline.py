import datetime
import logging
import mimetypes
import re
import shlex
import tempfile
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from direct_media import youtube_video_id
from downloaders.youtube_thumbnail import youtube_url_timestamp
from subtitle_options import ASK_SUBTITLE_LANGUAGE, prompt_subtitle_language
from downloaders.filename import (
    batch_download_folder_name,
    filename_character_limit,
    original_filename_core,
    output_filename_core_limit,
    sanitize_filename_core,
    strip_emojis,
    strip_twitter_shortlinks,
    truncate_filename_core,
)
from filename_rules import filename_duplicates_title
from sponsorblock import categories_from_config as sponsorblock_categories_from_config
from sponsorblock import segment_count as sponsorblock_segment_count

logger = logging.getLogger(__name__)

_SEGMENT_COUNT_CACHE: dict[tuple[str, tuple[str, ...]], int] = {}
_INCOMPLETE_DOWNLOAD_SUFFIXES = (".part", ".ytdl", ".tmp", ".temp")
_NATIVE_COMPONENT_SUFFIX_RE = re.compile(r"\.f\d+\.(?:m4a|m4v|mp4|webm|mov|mkv|aac|opus)$", re.IGNORECASE)
_COMPLETED_MEDIA_EXTENSIONS = {
    ".aac", ".flac", ".gif", ".jpeg", ".jpg", ".m4a", ".m4v", ".mkv",
    ".mov", ".mp3", ".mp4", ".ogg", ".opus", ".png", ".wav", ".webm", ".webp",
}

_TWITTER_COMPATIBLE_YOUTUBE_FORMAT = (
    "bv*[ext=mp4][vcodec^=avc]+ba[ext=m4a][acodec^=mp4a]/"
    "b[ext=mp4][vcodec^=avc][acodec^=mp4a]/"
    "bv*[ext=mp4][vcodec^=avc]+ba[ext=m4a]/"
    "b[ext=mp4][vcodec^=avc]/"
    "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
)


def configure_twitter_compatible_youtube_format(ydl_opts: dict, preset_name: str) -> None:
    if str(preset_name or "").casefold() not in {"best", "mp4"}:
        return
    ydl_opts["format"] = _TWITTER_COMPATIBLE_YOUTUBE_FORMAT
    ydl_opts["merge_output_format"] = "mp4"


def _yt_dlp():
    import yt_dlp

    return yt_dlp


def is_youtube_url(link: str) -> bool:
    link_lower = (link or "").lower()
    return "youtube.com" in link_lower or "youtu.be" in link_lower


_YOUTUBE_OUTPUT_EXTENSIONS = {".m4v", ".mkv", ".mov", ".mp4", ".webm"}
_YTDLP_TEMPLATE_TOKEN_RE = re.compile(r"%\([^)]+\)[#0 +\-.0-9]*[A-Za-z]")


def _clean_youtube_info(info: dict, link: str) -> dict:
    """Prevent unresolved yt-dlp output-template tokens from becoming filenames."""
    cleaned = dict(info or {})
    video_id = youtube_video_id(link) or str(cleaned.get("id") or "youtube-video")
    for key in ("id", "title", "fulltitle", "alt_title"):
        value = str(cleaned.get(key) or "").strip()
        if value and not _YTDLP_TEMPLATE_TOKEN_RE.search(value):
            cleaned[key] = value
        elif key in cleaned:
            cleaned.pop(key, None)
    cleaned.setdefault("id", video_id)
    cleaned.setdefault("title", f"YouTube video {video_id}")
    cleaned.setdefault("extractor_key", "Youtube")
    return cleaned


def download_article_youtube_media(worker, link: str, event_logger) -> tuple[list[tuple[str, bytes, str]], dict]:
    """Download article-embedded YouTube media through the YouTube pipeline."""
    from cancellation_runtime import native_download_context
    from filename_rules import basic_utc_filename
    from runtime_support import apply_yt_dlp_resume_policy, stored_cookie_file
    from tool_paths import installed_or_system_tool

    yt_dlp = _yt_dlp()
    config = worker.config
    with tempfile.TemporaryDirectory(prefix="rbd-article-youtube-") as temp_dir:
        args = ["-P", temp_dir]
        preset_args = config.get("presets", {}).get(getattr(worker, "preset", "best"), "")
        global_args = config.get("general", {}).get("global_args", "")
        args += preset_args if isinstance(preset_args, list) else shlex.split(str(preset_args or ""))
        args += global_args if isinstance(global_args, list) else shlex.split(str(global_args or ""))
        deno_exe = installed_or_system_tool("deno")
        if deno_exe:
            args += ["--js-runtimes", f"deno:{deno_exe}"]
        args += ["--remote-components", "ejs:github"]

        options = yt_dlp.parse_options(args).ydl_opts
        configure_twitter_compatible_youtube_format(
            options,
            getattr(worker, "preset", "best"),
        )
        options.update({
            "noplaylist": True,
            "noprogress": True,
            "quiet": True,
            "warn_when_outdated": False,
            "age_limit": 18,
        })
        apply_yt_dlp_resume_policy(options)
        ffmpeg_exe = installed_or_system_tool("ffmpeg")
        if ffmpeg_exe:
            options["ffmpeg_location"] = ffmpeg_exe
        configure_youtube_postprocessors(
            options,
            link,
            config,
            getattr(worker, "_logged_sponsorblock_ids", set()),
        )

        attempts = [options]
        cookie_browser = config.get("general", {}).get("cookies", "None")
        if cookie_browser != "None":
            authenticated = dict(options)
            cookie_file = stored_cookie_file(cookie_browser)
            if cookie_file:
                authenticated["cookiefile"] = str(cookie_file)
            else:
                authenticated["cookiesfrombrowser"] = (cookie_browser, None, None, None)
            attempts.append(authenticated)

        extracted: dict = {}
        last_error: Exception | None = None
        for attempt_index, attempt in enumerate(attempts):
            try:
                with yt_dlp.YoutubeDL(attempt) as ydl:
                    install_prepare_filename_hook(
                        ydl,
                        link,
                        config,
                        basic_utc_filename(),
                        output_directory=worker.path,
                    )
                    with native_download_context(worker):
                        result = ydl.extract_info(link, download=True)
                    if isinstance(result, dict):
                        extracted = result
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                if attempt_index + 1 < len(attempts):
                    event_logger.info(
                        f"Download ({worker.id}) Embedded YouTube public retrieval failed; "
                        f"retrying with {cookie_browser} browser cookies."
                    )

        candidates = [
            path
            for path in Path(temp_dir).rglob("*")
            if path.is_file()
            and path.suffix.lower() in _YOUTUBE_OUTPUT_EXTENSIONS
            and not path.name.lower().endswith((".part", ".ytdl"))
        ]
        if not candidates:
            if last_error is not None:
                event_logger.debug(
                    f"Download ({worker.id}) Embedded YouTube retrieval detail for {link}: {last_error!r}"
                )
            return [], {}

        preferred = sorted(
            candidates,
            key=lambda path: (path.suffix.lower() == ".mp4", path.stat().st_size),
            reverse=True,
        )[0]
        info = _clean_youtube_info(extracted, link)
        mime = mimetypes.guess_type(preferred.name)[0] or "video/mp4"
        return [(mime, preferred.read_bytes(), preferred.suffix.lower())], info


YOUTUBE_DEFAULTS = {
    "download_full_playlist_from_url": False,
    "retrieve_subtitles": False,
    "subtitle_language": ASK_SUBTITLE_LANGUAGE,
}
YOUTUBE_SUBTITLE_EXTENSIONS = {".ass", ".lrc", ".srt", ".ssa", ".ttml", ".vtt"}


def ensure_youtube_config(config: dict) -> dict:
    table = config.get("youtube")
    if not isinstance(table, dict):
        try:
            import tomlkit

            table = tomlkit.table()
        except Exception:
            table = {}
        config["youtube"] = table

        # Preserve the old global subtitle behavior during the one-time split.
        legacy = config.get("tv_movies")
        if isinstance(legacy, dict) and bool(legacy.get("retrieve_subtitles", False)):
            table["retrieve_subtitles"] = True
            languages = legacy.get("preferred_subtitle_languages") or []
            if languages:
                table["subtitle_language"] = str(languages[0])

    for key, value in YOUTUBE_DEFAULTS.items():
        table.setdefault(key, value)
    return table


def apply_youtube_subtitle_options(ydl_opts: dict, config: dict, link: str) -> bool:
    if not is_youtube_url(link):
        return False
    table = ensure_youtube_config(config)
    if not bool(table.get("retrieve_subtitles", False)):
        return False
    language = str(table.get("subtitle_language") or "en").strip()
    if language == ASK_SUBTITLE_LANGUAGE:
        language = "en"
    ydl_opts["writesubtitles"] = True
    ydl_opts["writeautomaticsub"] = True
    ydl_opts["subtitleslangs"] = [language]
    return True


def youtube_subtitle_files(output_dir) -> set[Path]:
    try:
        return {
            path.resolve()
            for path in Path(output_dir).iterdir()
            if path.is_file() and path.suffix.casefold() in YOUTUBE_SUBTITLE_EXTENSIONS
        }
    except OSError:
        return set()


def rollback_youtube_subtitles(output_dir, baseline: set[Path], logger, worker_id: int) -> None:
    for path in youtube_subtitle_files(output_dir) - baseline:
        try:
            path.unlink()
        except OSError:
            logger.warning(f"Download ({worker_id}) Could not remove failed subtitle output: {path.name}")


def prepare_youtube_subtitle_config(parent, link: str, config: dict) -> dict | None:
    if not is_youtube_url(link):
        return config
    table = ensure_youtube_config(config)
    if not bool(table.get("retrieve_subtitles", False)):
        return config
    configured = str(table.get("subtitle_language") or ASK_SUBTITLE_LANGUAGE)
    if configured != ASK_SUBTITLE_LANGUAGE:
        return config

    answer = prompt_subtitle_language(
        parent,
        title="YouTube subtitle language",
        prompt="Choose the subtitle language for this YouTube download:",
    )
    if answer is None:
        return None
    language, remember = answer
    if remember:
        parent.dd_youtube_subtitle_language.setCurrentIndex(
            parent.dd_youtube_subtitle_language.findData(language)
        )
        parent.save_config()
        return parent.config

    prepared = config.copy()
    prepared["youtube"] = table.copy()
    prepared["youtube"]["subtitle_language"] = language
    return prepared


def collection_has_completed_output(paths, last_saved_path=None, output_dir=None, baseline_paths=None) -> bool:
    """Return true only when a collection produced at least one final media file."""
    candidates = list(paths or [])
    if last_saved_path:
        candidates.append(last_saved_path)
    baseline = {str(value) for value in (baseline_paths or ())}
    if output_dir:
        try:
            for path in Path(output_dir).iterdir():
                if path.is_file() and str(path.resolve()) not in baseline:
                    candidates.append(path)
        except OSError:
            pass
    seen = set()
    for candidate in candidates:
        try:
            path = Path(candidate)
            resolved = str(path.resolve())
        except (OSError, TypeError, ValueError):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        lower_name = path.name.lower()
        if lower_name.endswith(_INCOMPLETE_DOWNLOAD_SUFFIXES):
            continue
        if _NATIVE_COMPONENT_SUFFIX_RE.search(lower_name):
            continue
        if path.suffix.lower() not in _COMPLETED_MEDIA_EXTENSIONS:
            continue
        try:
            if path.is_file() and path.stat().st_size > 0:
                return True
        except OSError:
            continue
    return False


def sponsorblock_mode_and_categories(config: dict) -> tuple[str, list[str]]:
    general_config = config.get("general", {})
    sponsor_mode = general_config.get("sponsorblock_mode")
    if not sponsor_mode:
        if general_config.get("sponsorblock_remove", False):
            sponsor_mode = "remove"
        elif general_config.get("sponsorblock_chapters", False):
            sponsor_mode = "chapters"
        else:
            sponsor_mode = "disabled"
    return sponsor_mode, sponsorblock_categories_from_config(config)


def maybe_log_sponsorblock_processing(link: str, info_dict: dict, config: dict, logged_video_ids: set) -> None:
    video_id = info_dict.get("id")
    if not video_id or video_id in logged_video_ids:
        return
    if "youtube" not in (info_dict.get("extractor_key", "") or "").lower() and "youtu" not in link.lower():
        return
    logged_video_ids.add(video_id)
    sponsor_mode, selected_categories = sponsorblock_mode_and_categories(config)
    categories = selected_categories or sponsorblock_categories_from_config(config, fallback_all=True)
    count = _segment_count(video_id, categories)
    if count <= 0:
        return
    if sponsor_mode == "disabled":
        logger.info(
            "SponsorBlock: Downloading file as-is. "
            "(Want to cut out or skip sponsors? Check Options > YouTube)"
        )
    else:
        noun = "chapter" if count == 1 else "chapters"
        logger.info(f"SponsorBlock: {count} {noun} detected. Processing via ffmpeg...")


def configure_youtube_postprocessors(ydl_opts: dict, link: str, config: dict, logged_video_ids: set) -> None:
    general_config = config.get("general", {})
    thumbnail_mode = general_config.get("youtube_thumbnail_option", "uploader")
    sponsor_mode, selected_categories = sponsorblock_mode_and_categories(config)

    if sponsor_mode == "disabled":
        video_id = youtube_video_id(link)
        if _segment_count(
            video_id,
            selected_categories or sponsorblock_categories_from_config(config, fallback_all=True),
        ) > 0:
            logger.info(
                "SponsorBlock: Downloading file as-is. "
                "(Want to cut out or skip sponsors? Check Options > YouTube)"
            )
            if video_id:
                logged_video_ids.add(video_id)
    elif selected_categories:
        _configure_sponsorblock_postprocessor(ydl_opts, link, sponsor_mode, selected_categories, logged_video_ids)

    timestamp_override = bool(
        general_config.get("youtube_timestamp_thumbnail", False)
        and youtube_url_timestamp(link) is not None
    )
    if thumbnail_mode == "uploader" and not timestamp_override:
        yt_dlp = _yt_dlp()
        thumbnail_opts = yt_dlp.parse_options(["--embed-thumbnail"]).ydl_opts
        if thumbnail_opts.get("writethumbnail"):
            ydl_opts["writethumbnail"] = True
        ydl_opts.setdefault("postprocessors", [])
        ydl_opts["postprocessors"].extend(thumbnail_opts.get("postprocessors") or [])


def _configure_sponsorblock_postprocessor(
    ydl_opts: dict,
    link: str,
    sponsor_mode: str,
    selected_categories: list[str],
    logged_video_ids: set,
) -> None:
    categories = ",".join(selected_categories)
    sponsor_args = []
    video_id = youtube_video_id(link)
    segment_count = _segment_count(video_id, selected_categories)
    if segment_count <= 0:
        return
    if sponsor_mode == "chapters":
        _log_sponsorblock_mode(video_id, segment_count, logged_video_ids, "Adding skip chapters to final video via ffmpeg")
        sponsor_args.extend(["--sponsorblock-mark", categories])
    elif sponsor_mode == "remove":
        _log_sponsorblock_mode(video_id, segment_count, logged_video_ids, "Cutting out unwanted segments via ffmpeg")
        sponsor_args.extend(["--sponsorblock-remove", categories])
    if sponsor_args:
        yt_dlp = _yt_dlp()
        sponsor_opts = yt_dlp.parse_options(sponsor_args).ydl_opts
        ydl_opts.setdefault("postprocessors", [])
        ydl_opts["postprocessors"].extend(sponsor_opts.get("postprocessors") or [])


def _log_sponsorblock_mode(video_id: str | None, segment_count: int, logged_video_ids: set, action: str) -> None:
    if segment_count <= 0:
        return
    noun = "chapter" if segment_count == 1 else "chapters"
    logger.info(f"SponsorBlock: {segment_count} {noun} detected. Processing via ffmpeg...")
    if video_id:
        logged_video_ids.add(video_id)


def _segment_count(video_id: str | None, categories: list[str]) -> int:
    if not video_id or not categories:
        return 0
    key = (str(video_id), tuple(categories))
    if key not in _SEGMENT_COUNT_CACHE:
        _SEGMENT_COUNT_CACHE[key] = sponsorblock_segment_count(video_id, categories)
    return _SEGMENT_COUNT_CACHE[key]


def resolve_batch_display_title(link: str, info_dict: dict, cached_title: str | None = None) -> str | None:
    if cached_title:
        return cached_title
    parsed = urlparse(link)
    path = parsed.path.rstrip("/")
    title = None
    if path.startswith("/@"):
        handle = path.split("/", 2)[1]
        title = f"{parsed.scheme}://{parsed.netloc}/{handle}" if parsed.scheme and parsed.netloc else link
    elif path == "/playlist" or "list=" in parsed.query:
        title = info_dict.get("playlist_title") or info_dict.get("playlist")
    elif path.startswith(("/channel/", "/c/", "/user/")):
        title = urlunparse(parsed._replace(query="", fragment="")) or link
    return str(title) if title else None


def install_prepare_filename_hook(
    ydl,
    link: str,
    config: dict,
    global_utc_core: str,
    source_metadata: dict | None = None,
    batch_folder_enabled: bool = False,
    output_directory: str | Path | None = None,
) -> None:
    original_prepare = ydl.prepare_filename
    ydl.params["trim_file_name"] = 190

    def custom_prepare(info_dict, *args, **kwargs):
        effective_info = dict(info_dict or {})
        if source_metadata:
            for key, value in source_metadata.items():
                if value and (key in {"title", "id"} or not effective_info.get(key)):
                    effective_info[key] = value
        folder = batch_download_folder_name(link, effective_info) if batch_folder_enabled else ""
        directory = Path(output_directory or ".") / folder if folder else Path(output_directory or ".")
        core_limit = output_filename_core_limit(
            directory,
            config.get("general", {}),
            suffix=".mp4",
            extra_reserve=16,
        )
        core = truncate_filename_core(
            _filename_core(effective_info, link, config, global_utc_core),
            core_limit,
        )
        output_core = f"{folder}/{core}" if folder else core
        ext = info_dict.get("ext", "")
        if ext == "gif" or link.rstrip("/").lower().endswith(".gif"):
            ydl.params["outtmpl"]["default"] = f"{output_core}.gif"
        else:
            ydl.params["outtmpl"]["default"] = f"{output_core}.%(ext)s"
        return original_prepare(info_dict, *args, **kwargs)

    ydl.prepare_filename = custom_prepare


def _filename_core(info_dict: dict, link: str, config: dict, global_utc_core: str) -> str:
    general = config["general"]
    if general.get("utc_filenames_only", False):
        return global_utc_core

    is_4chan = "4cdn.org" in link or "4chan.org" in link
    chan_print_date = general.get("4chan_print_date", False)
    if is_4chan and general.get("4chan_utc_filenames", False):
        core = original_filename_core(info_dict, link)
        return _apply_optional_4chan_date(core, general, chan_print_date)

    if is_4chan and general.get("4chan_only_filename", False):
        url_filename = link.rstrip("/").split("/")[-1]
        core = url_filename.rsplit(".", 1)[0] if "." in url_filename else url_filename
        return _apply_optional_4chan_date(core, general, chan_print_date)

    vid_id = info_dict.get("id", "")
    title = info_dict.get("title", "")
    extractor = info_dict.get("extractor_key", "") or info_dict.get("ie_key", "")
    core = _standard_filename_core(info_dict, link, extractor, vid_id, title, general)
    date_str = _date_for_filename(info_dict, link, extractor, general, is_4chan, chan_print_date)
    if date_str:
        if general.get("date_format", 0) == 0:
            core = f"{core} - {date_str}"
        elif general.get("date_format", 0) == 1:
            core = f"{date_str} - {core}"
    return core


def _apply_optional_4chan_date(core: str, general: dict, chan_print_date: bool) -> str:
    if not chan_print_date:
        return core
    date_format = general.get("date_format", 0)
    if date_format == 2:
        return core
    today = datetime.date.today().strftime("%Y-%m-%d")
    if date_format == 0:
        return f"{core} - {today}"
    if date_format == 1:
        return f"{today} - {core}"
    return core


def _standard_filename_core(info_dict: dict, link: str, extractor: str, vid_id: str, title: str, general: dict) -> str:
    extractor_lower = extractor.lower()
    link_lower = (link or "").lower()
    if "reddit.com/media" in link_lower:
        return _concrete_dropdown_filename_core(vid_id, title, general)
    if extractor_lower in ("twitter", "x", "twitterbroadcast", "twittercard") or "x.com/" in link_lower or "twitter.com/" in link_lower:
        if general.get("twitter_social_filename", False):
            return _twitter_filename_core(info_dict, link, vid_id, title, general)
        return _dropdown_filename_core(vid_id, title, general)
    if "instagram" in extractor_lower or "instagram.com" in link_lower:
        if general.get("instagram_social_filename", False):
            return _instagram_filename_core(info_dict, link, vid_id, title, general)
        return _dropdown_filename_core(vid_id, title, general)

    return _dropdown_filename_core(vid_id, title, general)


def _dropdown_filename_core(vid_id: str, title: str, general: dict) -> str:
    if vid_id == title or vid_id in title or title in vid_id or filename_duplicates_title(vid_id, title):
        clean_title = re.sub(r"\s*\(\d+\)\s*$", "", title).strip()
        return re.sub(r'[\\/*?:"<>|]', "", clean_title).strip() if clean_title else "%(title)s"

    fn_format = general.get("filename_format", 0)
    return {
        0: "%(id)s",
        1: "%(title)s",
        2: "%(id)s - %(title)s",
        3: "%(title)s - %(id)s",
    }.get(fn_format, "%(id)s")


def _concrete_dropdown_filename_core(vid_id: str, title: str, general: dict) -> str:
    clean_id = sanitize_filename_core(str(vid_id or ""), fallback="reddit")
    clean_title = sanitize_filename_core(str(title or ""), fallback=clean_id)
    if filename_duplicates_title(clean_id, clean_title):
        return clean_title

    fn_format = general.get("filename_format", 0)
    return {
        0: clean_id,
        1: clean_title,
        2: f"{clean_id} - {clean_title}",
        3: f"{clean_title} - {clean_id}",
    }.get(fn_format, clean_id)


def _social_content_filename(value: str, limit: int, fallback: str) -> str:
    text = sanitize_filename_core(strip_emojis(str(value or "")).strip(), fallback=fallback)
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 3)].rstrip(" .") + "..."


def _social_handle_from_url(value: str) -> str:
    try:
        parsed = urlparse(str(value or ""))
        parts = [part for part in parsed.path.split("/") if part]
        if parts and parts[0].lower() not in {"p", "reel", "reels", "tv", "stories", "status", "i"}:
            return parts[0]
    except Exception:
        pass
    return ""


def _clean_social_handle(value: str) -> str:
    text = strip_emojis(str(value or "")).strip().lstrip("@").rstrip("/")
    if "/" in text:
        text = text.rstrip("/").split("/")[-1]
    if not text or text.isdigit() or text.lower() in {"p", "reel", "reels", "tv", "stories", "status", "i"}:
        return ""
    return sanitize_filename_core(text, fallback="")


def _twitter_filename_core(info_dict: dict, link: str, vid_id: str, title: str, general: dict) -> str:
    limit = filename_character_limit(general)
    handle = (
        _social_handle_from_url(info_dict.get("uploader_url", ""))
        or _social_handle_from_url(info_dict.get("channel_url", ""))
        or _twitter_handle_from_link(link)
        or _clean_social_handle(info_dict.get("uploader_id"))
        or _clean_social_handle(info_dict.get("channel_id"))
        or _clean_social_handle(info_dict.get("creator"))
    )
    handle = _clean_social_handle(handle)
    display_name = (
        info_dict.get("uploader")
        or info_dict.get("channel")
        or info_dict.get("creator")
        or handle
        or "Twitter"
    )
    display_name = sanitize_filename_core(strip_emojis(str(display_name)), fallback=handle or "Twitter")
    content = info_dict.get("description") or info_dict.get("alt_title") or title or vid_id
    content = strip_twitter_shortlinks(content)
    content = _social_content_filename(content, limit, vid_id or "twitter")
    return f"{display_name} - @{handle} - {content}" if handle else f"{display_name} - {content}"


def _twitter_handle_from_link(link: str) -> str:
    try:
        parts = [part for part in urlparse(link).path.split("/") if part]
        if len(parts) >= 3 and parts[1] == "status":
            return parts[0]
    except Exception:
        pass
    return ""


def _instagram_filename_core(info_dict: dict, link: str, vid_id: str, title: str, general: dict) -> str:
    limit = filename_character_limit(general)
    handle = (
        _social_handle_from_url(info_dict.get("uploader_url", ""))
        or _social_handle_from_url(info_dict.get("channel_url", ""))
        or _clean_social_handle(info_dict.get("username"))
        or _clean_social_handle(info_dict.get("uploader_id"))
        or _clean_social_handle(info_dict.get("channel_id"))
        or _clean_social_handle(info_dict.get("creator"))
    )
    display_name = (
        info_dict.get("uploader")
        or info_dict.get("channel")
        or info_dict.get("creator")
        or handle
        or "Instagram"
    )
    display_name = sanitize_filename_core(strip_emojis(str(display_name)), fallback=handle or "Instagram")
    if display_name.lower().startswith("video by "):
        display_name = sanitize_filename_core(display_name[9:], fallback=handle or "Instagram")
    content = info_dict.get("description") or info_dict.get("alt_title") or title or vid_id
    if isinstance(content, str) and content.lower().startswith("video by "):
        content = vid_id
    content = _social_content_filename(content, limit, vid_id or "instagram")
    return f"{display_name} - @{handle} - {content}" if handle else f"{display_name} - {content}"


def _date_for_filename(info_dict: dict, link: str, extractor: str, general: dict, is_4chan: bool, chan_print_date: bool) -> str | None:
    date_format = general.get("date_format", 0)
    if date_format == 2:
        return None
    if is_4chan and not chan_print_date:
        return None
    extractor_lower = extractor.lower()
    is_youtube = "youtube" in extractor_lower or "youtu.be" in link.lower()
    if general.get("use_today_date", True) and is_youtube:
        return datetime.date.today().strftime("%Y-%m-%d")
    if is_youtube:
        date_str = info_dict.get("upload_date") or info_dict.get("date")
        if date_str and len(date_str) == 8:
            date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
        return date_str
    return datetime.date.today().strftime("%Y-%m-%d")
