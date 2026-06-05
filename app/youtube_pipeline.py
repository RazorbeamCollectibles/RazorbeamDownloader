import datetime
import logging
import re
from urllib.parse import urlparse, urlunparse

from direct_media import youtube_video_id
from downloaders.filename import original_filename_core, strip_emojis
from filename_rules import filename_duplicates_title
from sponsorblock import categories_from_config as sponsorblock_categories_from_config
from sponsorblock import segment_count as sponsorblock_segment_count

logger = logging.getLogger(__name__)

_SEGMENT_COUNT_CACHE: dict[tuple[str, tuple[str, ...]], int] = {}


def _yt_dlp():
    import yt_dlp

    return yt_dlp


def is_youtube_url(link: str) -> bool:
    link_lower = (link or "").lower()
    return "youtube.com" in link_lower or "youtu.be" in link_lower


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

    if thumbnail_mode == "uploader":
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
    if segment_count > 0:
        noun = "chapter" if segment_count == 1 else "chapters"
        logger.info(f"SponsorBlock: {segment_count} {noun} detected. Processing via ffmpeg...")
        if video_id:
            logged_video_ids.add(video_id)
    else:
        logger.info(f"SponsorBlock: {action} (Want the raw file? Check Options > YouTube)")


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


def install_prepare_filename_hook(ydl, link: str, config: dict, global_utc_core: str) -> None:
    original_prepare = ydl.prepare_filename

    def custom_prepare(info_dict, *args, **kwargs):
        core = _filename_core(info_dict, link, config, global_utc_core)
        ext = info_dict.get("ext", "")
        if ext == "gif" or link.rstrip("/").lower().endswith(".gif"):
            ydl.params["outtmpl"]["default"] = f"{core}.gif"
        else:
            ydl.params["outtmpl"]["default"] = f"{core}.%(ext)s"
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
    if extractor_lower in ("twitter", "x", "twitterbroadcast", "twittercard"):
        handle = (
            info_dict.get("uploader_id", "")
            or info_dict.get("uploader_url", "").rstrip("/").split("/")[-1]
            or link.rstrip("/").split("/")[-3]
        )
        handle = strip_emojis(handle).lstrip("@")
        return f"{handle} - {vid_id}" if handle else vid_id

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


def _date_for_filename(info_dict: dict, link: str, extractor: str, general: dict, is_4chan: bool, chan_print_date: bool) -> str | None:
    date_format = general.get("date_format", 0)
    if date_format == 2:
        return None
    if is_4chan and not chan_print_date:
        return None
    extractor_lower = extractor.lower()
    if extractor_lower in ("twitter", "x", "twitterbroadcast", "twittercard"):
        return None
    is_youtube = "youtube" in extractor_lower or "youtu.be" in link.lower()
    if general.get("use_today_date", True) and is_youtube:
        return datetime.date.today().strftime("%Y-%m-%d")
    if is_youtube:
        date_str = info_dict.get("upload_date") or info_dict.get("date")
        if date_str and len(date_str) == 8:
            date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
        return date_str
    return datetime.date.today().strftime("%Y-%m-%d")
