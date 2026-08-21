import logging
import datetime
from dataclasses import dataclass
from urllib.parse import urlparse

from booru import is_booru_url
from exhentai_passport import sync_exhentai_passport_cookie_file
from fourchan import is_thread_url as is_4chan_thread_url
from runtime_support import stored_cookie_file
from url_rules import is_ehentai_url, is_reddit_url, is_twitter_url


logger = logging.getLogger(__name__)



@dataclass(frozen=True)
class GallerySiteFlags:
    link_lower: str
    is_coomer: bool
    is_imgur: bool
    is_imgur_album: bool
    is_reddit: bool
    is_instagram: bool
    is_twitter: bool
    is_redgifs: bool
    is_4chan_thread: bool
    is_booru: bool
    is_ehentai: bool


def site_flags(link: str) -> GallerySiteFlags:
    link_lower = link.lower()
    is_imgur = "imgur.com" in link_lower
    return GallerySiteFlags(
        link_lower=link_lower,
        is_coomer="coomer." in link_lower,
        is_imgur=is_imgur,
        is_imgur_album=is_imgur and urlparse(link).path.lower().startswith("/a/"),
        is_reddit=is_reddit_url(link),
        is_instagram="instagram.com" in link_lower,
        is_twitter=is_twitter_url(link),
        is_redgifs="redgifs.com" in link_lower,
        is_4chan_thread=is_4chan_thread_url(link),
        is_booru=is_booru_url(link),
        is_ehentai=is_ehentai_url(link),
    )


def configure_base(gdl_config, output_path: str) -> None:
    gdl_config.clear()
    gdl_config.load(files=[], strict=False)
    gdl_config.set(("extractor",), "base-directory", output_path)
    gdl_config.set(("extractor",), "directory", [])
    gdl_config.set(("extractor",), "skip", True)
    gdl_config.set(("extractor",), "collision", "numerical")


def configure_cookies(gdl_config, config: dict, flags: GallerySiteFlags | None = None) -> None:
    cookie_browser = config["general"].get("cookies", "None")
    if cookie_browser == "None":
        return
    cookie_file = stored_cookie_file(cookie_browser)
    if cookie_file and flags and flags.is_ehentai:
        passport_result = sync_exhentai_passport_cookie_file(cookie_file)
        if passport_result.changed:
            logger.info(passport_result.message)
    cookie_source = str(cookie_file) if cookie_file else [cookie_browser]
    gdl_config.set(("extractor",), "cookies", cookie_source)
    gdl_config.set(("extractor", "instagram"), "cookies", cookie_source)
    gdl_config.set(("extractor", "twitter"), "cookies", cookie_source)
    gdl_config.set(("extractor", "exhentai"), "cookies", cookie_source)


def configure_twitter(gdl_config, flags: GallerySiteFlags) -> None:
    gdl_config.set(("extractor", "twitter"), "directory", [])
    gdl_config.set(("extractor", "twitter"), "quoted", False)
    gdl_config.set(("extractor", "twitter"), "retweets", False)
    gdl_config.set(("extractor", "twitter"), "previews", False)
    gdl_config.set(("extractor", "twitter"), "videos", True)
    if flags.is_twitter:
        gdl_config.set(("extractor", "twitter"), "cookies", None)


def configure_sleep(gdl_config, flags: GallerySiteFlags, sleep_seconds: float, worker_id: int) -> None:
    suffix = "s" if sleep_seconds != 1 else ""
    if flags.is_4chan_thread or flags.is_booru:
        gdl_config.set(("extractor",), "sleep", sleep_seconds)
        gdl_config.set(("extractor",), "sleep-request", sleep_seconds)
        gdl_config.set(("extractor",), "sleep-extractor", sleep_seconds)
        gdl_config.set(("extractor",), "retries", 6)
        if flags.is_4chan_thread:
            logger.info(f"Download ({worker_id}) 4chan thread detected: Sleeping {sleep_seconds:g} second{suffix} between each download.")
        elif flags.is_booru:
            logger.info(f"Download ({worker_id}) Booru batch detected: Sleeping {sleep_seconds:g} second{suffix} between each download.")
    elif flags.is_ehentai:
        sleep_seconds = 1.25
        suffix = "s" if sleep_seconds != 1 else ""
        gdl_config.set(("extractor", "exhentai"), "sleep", sleep_seconds)
        gdl_config.set(("extractor", "exhentai"), "sleep-request", sleep_seconds)
        gdl_config.set(("extractor", "exhentai"), "sleep-extractor", sleep_seconds)
        gdl_config.set(("extractor", "exhentai"), "retries", 6)
        gdl_config.set(("extractor", "exhentai"), "original", True)
        logger.info(f"Download ({worker_id}) SadPanda gallery detected: Sleep timer locked to {sleep_seconds:g} second{suffix} by site timeout policy.")
    elif flags.is_imgur_album:
        gdl_config.set(("extractor", "imgur"), "sleep", sleep_seconds)
        logger.info(f"Download ({worker_id}) Imgur album detected: Sleeping {sleep_seconds:g} second{suffix} between each download.")
    elif flags.is_instagram:
        gdl_config.set(("extractor", "instagram"), "skip", False)
        gdl_config.set(("extractor", "instagram"), "collision", "numerical")
        gdl_config.set(("extractor", "instagram"), "sleep", sleep_seconds)
        gdl_config.set(("extractor", "instagram"), "sleep-request", sleep_seconds)
        gdl_config.set(("extractor", "instagram"), "sleep-extractor", sleep_seconds)
        logger.info(f"Download ({worker_id}) Instagram batch detected: Sleeping {sleep_seconds:g} second{suffix} between each download.")
    elif flags.is_redgifs:
        gdl_config.set(("extractor", "redgifs"), "sleep", sleep_seconds)
        gdl_config.set(("extractor", "redgifs"), "sleep-request", sleep_seconds)
        gdl_config.set(("extractor", "redgifs"), "sleep-extractor", sleep_seconds)
        logger.info(f"Download ({worker_id}) Redgifs batch detected: Sleeping {sleep_seconds:g} second{suffix} between each download.")


def _filename_character_limit(general: dict) -> int:
    try:
        limit = int(general.get("filename_character_limit", 100))
    except (TypeError, ValueError):
        limit = 100
    return max(25, min(180, limit))


def filename_template(config: dict, flags: GallerySiteFlags) -> str:
    general = config["general"]
    content_limit = _filename_character_limit(general)
    global_utc_filenames = general.get("utc_filenames_only", False)
    chan_only_filename = flags.is_4chan_thread and general.get("4chan_only_filename", False)
    chan_cdn_identifier = flags.is_4chan_thread and general.get("4chan_utc_filenames", False)
    booru_md5_filename = flags.is_booru and general.get("booru_md5_filename", False)
    booru_cdn_identifier = flags.is_booru and general.get("booru_utc_filenames", False)
    utc_filenames_only = global_utc_filenames or (chan_cdn_identifier and not chan_only_filename)

    if flags.is_4chan_thread:
        date_prefix = ""
        date_suffix = ""
        if general.get("4chan_print_date", False):
            date_format = general.get("date_format", 0)
            if date_format != 2:
                today = datetime.date.today().strftime("%Y-%m-%d")
                date_prefix = f"{today} - " if date_format == 1 else ""
                date_suffix = f" - {today}" if date_format == 0 else ""
        if global_utc_filenames or (chan_cdn_identifier and not chan_only_filename):
            name_tpl = "{tim}"
        elif chan_only_filename:
            name_tpl = "{filename}"
        else:
            name_tpl = "{filename[:30]|filename}"
    elif utc_filenames_only:
        name_tpl = "{razorbeam_global_utc}"
        date_prefix = ""
        date_suffix = ""
    elif flags.is_instagram:
        if general.get("instagram_social_filename", False):
            name_tpl = f"{{fullname|username}} - @{{username}} - {{description[:{content_limit}]|title[:{content_limit}]|filename:R?/?/}}{{razorbeam_instagram_suffix}}"
        else:
            fn_format = general.get("filename_format", 0)
            if fn_format == 0:
                name_tpl = "{shortcode|id|filename}{razorbeam_instagram_suffix}"
            elif fn_format == 1:
                name_tpl = "{title|description[:45]|filename:R?/?/}{razorbeam_instagram_suffix}"
            elif fn_format == 2:
                name_tpl = "{shortcode|id|filename} - {title|description[:45]|filename:R?/?/}{razorbeam_instagram_suffix}"
            else:
                name_tpl = "{title|description[:45]|filename:R?/?/} - {shortcode|id|filename}{razorbeam_instagram_suffix}"
        date_format = general.get("date_format", 0)
        today = datetime.date.today().strftime("%Y-%m-%d")
        date_prefix = f"{today} - " if date_format == 1 else ""
        date_suffix = f" - {today}" if date_format == 0 else ""
    elif flags.is_twitter:
        if general.get("twitter_social_filename", False):
            name_tpl = "{razorbeam_twitter_display} - @{razorbeam_twitter_handle} - {razorbeam_twitter_content}"
        else:
            fn_format = general.get("filename_format", 0)
            if fn_format == 0:
                name_tpl = "{filename}"
            elif fn_format == 1:
                name_tpl = "{content[:35]|title|filename}"
            elif fn_format == 2:
                name_tpl = "{filename} - {content[:35]|title|filename}"
            else:
                name_tpl = "{content[:35]|title|filename} - {filename}"
        date_format = general.get("date_format", 0)
        today = datetime.date.today().strftime("%Y-%m-%d")
        date_prefix = f"{today} - " if date_format == 1 else ""
        date_suffix = f" - {today}" if date_format == 0 else ""
    elif flags.is_coomer or flags.is_imgur or flags.is_reddit or flags.is_booru or flags.is_ehentai:
        if booru_md5_filename:
            name_tpl = "{md5|hash|filename}"
            date_prefix = ""
            date_suffix = ""
        elif flags.is_booru:
            name_tpl = "{filename}" if not (global_utc_filenames or booru_cdn_identifier) else "{razorbeam_booru_media_id|id|filename}"
            date_format = general.get("date_format", 0)
            today = datetime.date.today().strftime("%Y-%m-%d")
            should_print_date = general.get("booru_print_date", True)
            if should_print_date and not global_utc_filenames:
                date_prefix = f"{today} - " if date_format == 1 else ""
                date_suffix = f" - {today}" if date_format == 0 else ""
            else:
                date_prefix = ""
                date_suffix = ""
        elif flags.is_imgur:
            name_tpl = "{filename}"
            date_format = general.get("date_format", 0)
            today = datetime.date.today().strftime("%Y-%m-%d")
            date_prefix = f"{today} - " if date_format == 1 else ""
            date_suffix = f" - {today}" if date_format == 0 else ""
        elif flags.is_reddit:
            fn_format = general.get("filename_format", 0)
            title_tpl = "{title|content|subreddit|reddit}"
            file_tpl = "{filename|id}"
            if fn_format == 0:
                name_tpl = file_tpl
            elif fn_format == 1:
                name_tpl = title_tpl
            elif fn_format == 2:
                name_tpl = f"{file_tpl} - {title_tpl}"
            else:
                name_tpl = f"{title_tpl} - {file_tpl}"
            date_format = general.get("date_format", 0)
            today = datetime.date.today().strftime("%Y-%m-%d")
            date_prefix = f"{today} - " if date_format == 1 else ""
            date_suffix = f" - {today}" if date_format == 0 else ""
        elif flags.is_ehentai:
            fn_format = general.get("filename_format", 0)
            if fn_format == 0:
                name_tpl = "{gid}-{num}"
            elif fn_format == 1:
                name_tpl = "{title_jpn|title}"
            elif fn_format == 2:
                name_tpl = "{gid}-{num} - {title_jpn|title}"
            else:
                name_tpl = "{title_jpn|title} - {gid}-{num}"
            date_format = 2 if general.get("sadpanda_disable_date", False) else general.get("date_format", 0)
            today = datetime.date.today().strftime("%Y-%m-%d")
            date_prefix = f"{today} - " if date_format == 1 else ""
            date_suffix = f" - {today}" if date_format == 0 else ""
        else:
            name_tpl = "{filename}"
            date_prefix = ""
            date_suffix = ""
    else:
        fn_format = general.get("filename_format", 0)
        date_format = general.get("date_format", 0)
        today = datetime.date.today().strftime("%Y-%m-%d")
        date_prefix = f"{today} - " if date_format == 1 else ""
        date_suffix = f" - {today}" if date_format == 0 else ""

        if fn_format == 0:
            name_tpl = "{filename}"
        elif fn_format == 1:
            name_tpl = "{author[name]} - {content[:35]}"
        elif fn_format == 2:
            name_tpl = "{filename} - {author[name]}"
        else:
            name_tpl = "{author[name]} - {filename}"

    return f"{date_prefix}{name_tpl}{date_suffix}.{{extension}}"


def catbox_filename_template(config: dict) -> str:
    """Catbox has no useful title or author metadata. Preserve its file stem."""
    general = config["general"]
    if general.get("utc_filenames_only", False):
        return "{razorbeam_global_utc}.{extension}"

    date_format = general.get("date_format", 0)
    today = datetime.date.today().strftime("%Y-%m-%d")
    date_prefix = f"{today} - " if date_format == 1 else ""
    date_suffix = f" - {today}" if date_format == 0 else ""
    return f"{date_prefix}{{filename}}{date_suffix}.{{extension}}"
