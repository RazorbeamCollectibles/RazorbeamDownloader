from __future__ import annotations

import logging
import shlex
import urllib.parse
from pathlib import Path

from booru import is_booru_url, is_gelbooru_list_url, is_gelbooru_post_url
from cancellation_runtime import run_ytdlp_download
from filename_rules import basic_utc_filename
from fourchan import is_archive_url as is_4chan_archive_url, is_thread_url as is_4chan_thread_url
from http_client import chrome_html_headers, chrome_media_headers
from instagram import is_reel_url as is_instagram_reel_url
from instagram import privacy_status as instagram_privacy_status
from output_leases import CATBOX_TRANSFERS, catbox_url_from_info, catbox_url_key, resolve_tco_catbox_url
from runtime_support import apply_yt_dlp_resume_policy, stored_cookie_file
from tool_paths import installed_or_system_tool
from downloaders.tiktok_audio import ensure_tiktok_audio
from downloaders.tiktok_profile import is_tiktok_profile_url, resolve_tiktok_profile_input
from downloaders.filename import batch_download_folder_name
from downloaders.intro_trim import configure_xhamster_format
from url_rules import SEGMENTED_SITE_MARKER
from url_rules import is_auth_gated_profile_host_url, is_ehentai_url, is_encoded_hls_url, is_extractor_managed_url, is_feed_url, is_priority_hls_host_url, is_profile_collection_url, is_profile_post_media_url
from url_rules import is_known_media_host_url, is_reddit_url, is_threads_post_url
from url_rules import is_segmented_proxy_url, is_special_video_host_url, is_twitter_url, is_vidara_url, is_youtube_collection_url
from url_rules import is_turbo_album_url, is_turbo_video_url
from url_rules import is_youtube_playlist_context_url
from url_rules import needs_browser_impersonation, needs_chrome_headers, preflight_url_failure
from utils import ItemRoles, TreeColumn
from youtube_pipeline import (
    apply_youtube_subtitle_options,
    collection_has_completed_output,
    configure_youtube_postprocessors,
    install_prepare_filename_hook,
    configure_twitter_compatible_youtube_format,
    is_youtube_url,
    rollback_youtube_subtitles,
    youtube_subtitle_files,
)

_NATIVE_RUNTIME_LOGGED = False


def _log_native_runtime_once(logger, yt_dlp, deno_exe):
    global _NATIVE_RUNTIME_LOGGED
    if _NATIVE_RUNTIME_LOGGED:
        return
    _NATIVE_RUNTIME_LOGGED = True
    try:
        import requests

        requests_version = getattr(requests, "__version__", "unknown")
        requests_origin = getattr(requests, "__file__", "unknown")
    except Exception as exc:
        requests_version = f"unavailable ({exc})"
        requests_origin = "unknown"
    logger.info(
        "Native runtime: "
        f"Python {__import__('sys').version.split()[0]}; "
        f"yt-dlp {getattr(getattr(yt_dlp, 'version', None), '__version__', 'unknown')} "
        f"from {getattr(yt_dlp, '__file__', 'unknown')}; "
        f"requests {requests_version} from {requests_origin}; "
        f"Deno {deno_exe or 'not found'}."
    )


def _is_catbox_url(link: str) -> bool:
    try:
        return (urllib.parse.urlparse(str(link or "")).hostname or "").lower().endswith("catbox.moe")
    except Exception:
        return False


def _is_redgifs_user_url(link: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(link or ""))
        return (parsed.hostname or "").lower().endswith("redgifs.com") and parsed.path.lower().startswith("/users/")
    except Exception:
        return False


def run_worker_impl(self, logger: logging.Logger, worker_logger_cls, yt_dlp_factory):
    from resolver_memory import (
        looks_like_streaming_player_url,
        should_try_browser_hls_early,
    )

    self._browser_hls_handoff_expected = bool(
        should_try_browser_hls_early(self.link)
        and not is_twitter_url(self.link)
        and not is_reddit_url(self.link)
        and not is_extractor_managed_url(self.link)
    )
    self._browser_hls_nonstandard_media_link = looks_like_streaming_player_url(self.link)
    preflight_failure = preflight_url_failure(self.link)
    if preflight_failure:
        logger.error(f"Download ({self.id}) {preflight_failure}")
        self._had_error = True
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
            (TreeColumn.BATCH_AMOUNT, "-"),
        ])
        self.emit_finished()
        return

    if not is_profile_collection_url(self.link):
        from catalog import catalog_item_is_downloaded, destination_contains_catalog_item

        catalog_duplicate = catalog_item_is_downloaded(self.link)
        destination_duplicate = destination_contains_catalog_item(self.link, self.path)
        if catalog_duplicate or destination_duplicate:
            locations = []
            if catalog_duplicate:
                locations.append("catalog")
            if destination_duplicate:
                locations.append("destination folder")
            logger.info(
                f"Download ({self.id}) Skipped: stable media ID already exists in "
                f"{' and '.join(locations)}."
            )
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "\u2705"),
                (TreeColumn.BATCH_AMOUNT, "-"),
            ])
            self.emit_finished()
            return

    if self.config.get("general", {}).get("archive_selected_files"):
        self._download_archive_selection()
        self.emit_finished()
        return

    if self._webpage_retry:
        from downloaders.product_page import is_product_page_url
        from downloaders.webpage import save_webpage

        save_webpage(
            self,
            logger,
            prefer_rendered=True,
            article_mode=not is_product_page_url(self.link),
            product_mode=is_product_page_url(self.link),
        )
        self.emit_finished()
        return

    from downloaders.suno import download_suno_song, is_suno_song_url

    if is_suno_song_url(self.link):
        download_suno_song(self, logger)
        self.emit_finished()
        return

    from downloaders.scribd import download_scribd_document, is_scribd_document_url

    if is_scribd_document_url(self.link):
        download_scribd_document(self, logger)
        self.emit_finished()
        return

    if is_turbo_album_url(self.link) or is_turbo_video_url(self.link):
        from downloaders.turbo import download_turbo

        download_turbo(self, logger)
        self.emit_finished()
        return

    from downloaders.product_page import is_product_page_url, shopping_platform
    from downloaders.webpage import is_known_article_publisher_url, looks_like_document_page, save_webpage

    if is_product_page_url(self.link):
        platform = shopping_platform(self.link) or "Shopping"
        path = urllib.parse.urlsplit(self.link).path.lower()
        if platform == "Bambu Lab Store" and path.startswith(("/collections/", "/pages/promotions/")):
            logger.info(
                f"Download ({self.id}) {platform} storefront page detected. "
                "Capturing storefront content conservatively."
            )
        else:
            logger.info(
                f"Download ({self.id}) {platform} product page detected. "
                "Capturing product details and purchase options."
            )
        save_webpage(self, logger, prefer_rendered=True, product_mode=True)
        self.emit_finished()
        return

    known_article_publisher = is_known_article_publisher_url(self.link)
    probe_for_article = not any((
        is_known_media_host_url(self.link),
        is_extractor_managed_url(self.link),
        is_feed_url(self.link),
        is_booru_url(self.link),
        is_4chan_archive_url(self.link),
        is_4chan_thread_url(self.link),
    ))
    document_page = bool(probe_for_article and not known_article_publisher and looks_like_document_page(self))
    if known_article_publisher or document_page:
        reason = "Known article publisher" if known_article_publisher else "Document webpage"
        logger.info(f"Download ({self.id}) {reason} detected. Using offline webpage archive path.")
        save_webpage(self, logger, prefer_rendered=True, article_mode=True)
        self.emit_finished()
        return

    if is_threads_post_url(self.link):
        from downloaders.threads import download_threads_post

        logger.info(f"Download ({self.id}) Threads post detected. Using exact-post media resolver.")
        download_threads_post(self, logger)
        self.emit_finished()
        return

    if is_profile_post_media_url(self.link):
        from downloaders.profile_post_media import download_profile_post_media

        logger.info(f"Download ({self.id}) Profile/post media page detected. Using content-only resolver.")
        download_profile_post_media(self, logger)
        self.emit_finished()
        return

    # ------------------------------------------------------------------
    # Custom direct CDN / file intercept branch
    # ------------------------------------------------------------------
    if is_feed_url(self.link):
        logger.error(
            f"Download ({self.id}) RSS/feed URL detected; RBD will not download feed entries as media."
        )
        self._had_error = True
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
            (TreeColumn.BATCH_AMOUNT, "-"),
        ])
        self.emit_finished()
        return

    resolved_catbox_url = resolve_tco_catbox_url(self.link)
    if resolved_catbox_url:
        logger.info(f"Download ({self.id}) t.co redirect resolved to Catbox media: {resolved_catbox_url}")
        self.link = resolved_catbox_url
        self._set_catbox_display_title(resolved_catbox_url)

    link_lower = self.link.lower()
    is_catbox = _is_catbox_url(self.link)
    is_instagram = "instagram.com" in link_lower
    is_profile_collection = is_profile_collection_url(self.link)
    is_tiktok_profile = is_tiktok_profile_url(self.link)
    self._batch_output_folder_applied = False
    if (
        self.config.get("general", {}).get("batch_download_folders", False)
        and (is_profile_collection or is_tiktok_profile)
    ):
        batch_folder = batch_download_folder_name(self.link)
        if batch_folder:
            self.path = str(Path(self.path) / batch_folder)
            Path(self.path).mkdir(parents=True, exist_ok=True)
            self._batch_output_folder_applied = True
            logger.info(
                f"Download ({self.id}) Batch output folder: {batch_folder}"
            )
    instagram_private = instagram_privacy_status(self.link) is True if is_instagram else False
    if is_segmented_proxy_url(self.link):
        self._download_segmented_proxy()
        self.emit_finished()
        return
    if is_auth_gated_profile_host_url(self.link):
        logger.info(
            f"Download ({self.id}) Auth-gated profile host detected. "
            "Skipping generic fallbacks; no public media endpoint was exposed."
        )
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        self.emit_finished()
        return
    is_direct = (
        "cdninstagram.com" in link_lower or 
        any(link_lower.split("?")[0].endswith(ext) for ext in (".webp", ".jpg", ".jpeg", ".png", ".gif", ".mp4", ".mp3", ".webm", ".pdf", ".css", ".js", ".ico"))
    )
    if is_direct and not is_catbox:
        self._download_direct()
        self.emit_finished()
        return

    if is_gelbooru_post_url(self.link):
        self._download_gelbooru_post()
        self.emit_finished()
        return

    if is_gelbooru_list_url(self.link):
        self._download_gelbooru_list()
        self.emit_finished()
        return

    if is_4chan_archive_url(self.link) and is_4chan_thread_url(self.link):
        self._download_4chan_archive_thread()
        self.emit_finished()
        return

    if is_reddit_url(self.link):
        from downloaders.reddit import download_reddit_post_media

        if download_reddit_post_media(self, logger):
            self.emit_finished()
            return

    # ------------------------------------------------------------------
    # Custom gallery-dl primary intercept branch
    # ------------------------------------------------------------------
    use_direct_gdl = False
    if (
        "coomer." in link_lower
        or "imgur.com" in link_lower
        or is_reddit_url(self.link)
        or ("instagram.com" in link_lower and not is_instagram_reel_url(self.link))
        or is_catbox
        or is_twitter_url(self.link)
        or is_booru_url(self.link)
        or is_ehentai_url(self.link)
        or ("boards.4chan.org" in link_lower and "/thread/" in link_lower)
        or is_4chan_archive_url(self.link)
        or is_tiktok_profile
    ):
        use_direct_gdl = True

    if use_direct_gdl:
        gdl_ok = self._fallback_gallery_dl()
        if self._catbox_duplicate:
            self.emit_finished()
            return
        if gdl_ok:
            if self._validate_created_media():
                logger.info(f"Download ({self.id}) gallery-dl download path succeeded.")
                self.signals.progress.emit(self.item, [
                    (TreeColumn.PROGRESS, "100%"),
                    (TreeColumn.STATUS, "✅"),
                ])
                self.emit_finished()
                return
            if is_twitter_url(self.link):
                logger.info(f"Download ({self.id}) gallery-dl Twitter output was not usable; trying native fallback.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])
            elif is_instagram:
                logger.info(f"Download ({self.id}) gallery-dl Instagram output was not usable; trying native fallback.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u23f3")])
            elif is_ehentai_url(self.link):
                logger.info(f"Download ({self.id}) gallery-dl gallery output was not usable.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
                self.emit_finished()
                return
            elif is_reddit_url(self.link):
                logger.info(
                    f"Download ({self.id}) Reddit media extraction returned no usable output; "
                    "use the right-click webpage action to archive the full post."
                )
                self._had_error = True
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
                self.emit_finished()
                return
            elif is_profile_collection:
                logger.info(
                    f"Download ({self.id}) Collection extractor output was not usable; "
                    "enumerating the profile page."
                )
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u23f3")])
            elif is_tiktok_profile:
                logger.info(
                    f"Download ({self.id}) gallery-dl profile output was not usable; "
                    "trying the native profile resolver."
                )
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u23f3")])
            else:
                logger.info(f"Download ({self.id}) gallery-dl output was not usable.")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
                self.emit_finished()
                return
        elif self._stop:
            self.signals.progress.emit(self.item, [
                (TreeColumn.STATUS, "⚠️"),
            ])
            self.emit_finished()
            return
        elif is_instagram:
            from instagram import profile_username

            if profile_username(self.link):
                logger.error(
                    f"Download ({self.id}) Instagram profile extraction exhausted REST, GraphQL, "
                    "and browser discovery. Skipping unsupported native profile fallback."
                )
                self._had_error = True
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
                self.emit_finished()
                return
            logger.info(f"Download ({self.id}) gallery-dl Instagram extractor failed; trying native fallback.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u23f3")])
        elif is_ehentai_url(self.link):
            if self._cookie_auth_required and self._request_cookie_import("E-Hentai/ExHentai"):
                self.emit_finished()
                return
            logger.info(f"Download ({self.id}) gallery-dl gallery extractor failed; skipping generic fallbacks.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
            self.emit_finished()
            return
        elif is_twitter_url(self.link):
            if self._gallery_finalize_blocked:
                self.signals.progress.emit(self.item, [
                    (TreeColumn.STATUS, "\u26a0\ufe0f"),
                ])
                self.emit_finished()
                return
            logger.info(f"Download ({self.id}) gallery-dl Twitter extractor failed; trying native fallback.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])
        elif is_reddit_url(self.link):
            logger.info(
                f"Download ({self.id}) Reddit media API was blocked; "
                "use the right-click webpage action to archive the full post."
            )
            self._had_error = True
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
            self.emit_finished()
            return
        elif is_profile_collection:
            logger.info(
                f"Download ({self.id}) Collection extractor unavailable; "
                "enumerating the profile page."
            )
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u23f3")])
        elif is_tiktok_profile:
            logger.info(
                f"Download ({self.id}) gallery-dl profile extractor unavailable; "
                "trying the native profile resolver."
            )
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u23f3")])
        else:
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            self.emit_finished()
            return

    # ------------------------------------------------------------------
    # Fast path for known KVS hosts with obfuscated MP4 URLs.
    # ------------------------------------------------------------------
    if is_special_video_host_url(self.link):
        if self._download_kvs_obfuscated():
            self.emit_finished()
            return
        if self._stop:
            self.emit_finished()
            return
        logger.info(f"Download ({self.id}) KVS fast path failed; trying native fallback.")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])

    # ------------------------------------------------------------------
    # Fast path for known encoded HLS pages.
    # ------------------------------------------------------------------
    if is_encoded_hls_url(self.link):
        if self._download_encoded_hls():
            self.emit_finished()
            return
        if self._stop:
            self.emit_finished()
            return
        logger.info(f"Download ({self.id}) Encoded HLS fast path failed; trying native fallback.")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])

    # ------------------------------------------------------------------
    # Fast path for Vidara pages that expose HLS through /api/stream.
    # ------------------------------------------------------------------
    if is_vidara_url(self.link):
        if self._download_vidara_stream():
            self.emit_finished()
            return
        if self._stop:
            self.emit_finished()
            return
        logger.info(f"Download ({self.id}) Vidara fast path failed; trying native fallback.")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])

    if is_priority_hls_host_url(self.link) and not is_profile_collection:
        logger.info(f"Download ({self.id}) Priority HLS host detected. Using signed HLS extractor.")
        self._wait_for_priority_hls_slot()
        self._try_prefetch_page_title()
        success = self._download_page_mp4(silent_if_unavailable=True, require_title_match=True)
        if success and self._validate_created_media():
            self.signals.progress.emit(self.item, [
                (TreeColumn.PROGRESS, "100%"),
                (TreeColumn.STATUS, "✅"),
            ])
            self.emit_finished()
            return
        else:
            if self._stop:
                self.emit_finished()
                return
            logger.info(f"Download ({self.id}) Priority HLS fast path failed; trying native fallback.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])

    if is_extractor_managed_url(self.link):
        self._try_prefetch_page_title()

    # ------------------------------------------------------------------
    # Custom Segmented site handling branch
    # ------------------------------------------------------------------
    if SEGMENTED_SITE_MARKER in self.link.lower():
        self._download_segmented_site()
        return

    native_urls = None
    if is_profile_collection:
        logger.info(f"Download ({self.id}) Profile collection detected. Retrieving media links.")
        try:
            from downloaders.profile_collections import discover_profile_collection_urls

            discovered_urls = discover_profile_collection_urls(
                self.link,
                self.config,
                logger,
                self.id,
                cancelled=lambda: self._stop,
            )
        except Exception as exc:
            discovered_urls = []
            logger.info(f"Download ({self.id}) Profile page enumeration failed: {exc!r}")
        if self._stop:
            self.emit_finished()
            return
        if discovered_urls:
            native_urls = discovered_urls
            self._native_collection_urls = list(discovered_urls)
            self._configure_native_collection_progress(len(discovered_urls))
            logger.info(
                f"Download ({self.id}) Profile collection resolved: "
                f"{len(discovered_urls)} media link(s)."
            )
            try:
                from catalog import record_profile_collection_discovery

                record_profile_collection_discovery(self, discovered_urls, logger)
            except Exception as exc:
                logger.debug(
                    f"Download ({self.id}) Collection Catalog registration skipped: {exc!r}"
                )
            if (urllib.parse.urlparse(self.link).hostname or "").removeprefix("www.") in {
                "x-video.tube",
                "x-tg.tube",
            }:
                from downloaders.profile_collections import download_kvs_collection

                completed, failed_urls = download_kvs_collection(self, discovered_urls, logger)
                logger.info(
                    f"Download ({self.id}) Collection leaf downloads: "
                    f"{completed}/{len(discovered_urls)} completed."
                )
                if self._stop:
                    self.emit_finished()
                    return
                if not failed_urls:
                    self._had_error = False
                    self.emit_finished()
                    return
                native_urls = failed_urls
                logger.info(
                    f"Download ({self.id}) Retrying {len(failed_urls)} unresolved "
                    "collection item(s) with the native extractor."
                )
        else:
            logger.info(
                f"Download ({self.id}) Profile page exposed no direct media links; "
                "trying the native collection extractor."
            )
    if is_tiktok_profile:
        logger.info(f"Download ({self.id}) TikTok profile detected. Resolving public profile identifier.")
        try:
            resolved_tiktok_input = resolve_tiktok_profile_input(self.link, self.config, self.id)
        except Exception as exc:
            resolved_tiktok_input = None
            logger.info(f"Download ({self.id}) TikTok profile identifier lookup failed: {exc!r}")
        if resolved_tiktok_input:
            native_urls = [resolved_tiktok_input]
            logger.info(f"Download ({self.id}) TikTok public profile identifier resolved. Starting batch download.")
        else:
            logger.info(f"Download ({self.id}) TikTok profile identifier unavailable; trying native profile extraction.")

    if native_urls:
        logger.info(
            f"Download ({self.id}) Starting native execution for "
            f"{len(native_urls)} discovered collection link(s); the listing page itself is excluded."
        )
    else:
        logger.info(f"Download ({self.id}) starting native execution: {self.link}")
    self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "⏳")])

    args = []
    p_args = self.config["presets"][self.preset]
    g_args = self.config["general"].get("global_args")

    args += ["-P", self.path]
    args += p_args if isinstance(p_args, list) else shlex.split(p_args)
    args += g_args if isinstance(g_args, list) else shlex.split(g_args)
    if not is_youtube_url(self.link):
        args += ["--extractor-args", "generic:impersonate"]
    deno_exe = installed_or_system_tool("deno")
    if deno_exe:
        args += ["--js-runtimes", f"deno:{deno_exe}"]
    args += ["--remote-components", "ejs:github"]

    try:
        yt_dlp = yt_dlp_factory()
        _log_native_runtime_once(logger, yt_dlp, deno_exe)
        ydl_opts = yt_dlp.parse_options(args).ydl_opts
    except Exception as e:
        logger.error(f"Download ({self.id}) arg parsing error: {e}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        self.signals.finished.emit(self.id)
        return

    ydl_opts['logger'] = worker_logger_cls(self.signals, self.item, self.id, self)
    ydl_opts['progress_hooks'] = [self.progress_hook]
    ydl_opts['postprocessor_hooks'] = [self.postprocessor_hook]
    ydl_opts['noprogress'] = True
    ydl_opts['quiet'] = True
    ydl_opts['warn_when_outdated'] = False
    ydl_opts['age_limit'] = 18
    apply_yt_dlp_resume_policy(ydl_opts)
    subtitle_retrieval_enabled = apply_youtube_subtitle_options(
        ydl_opts, self.config, self.link
    )
    if subtitle_retrieval_enabled:
        logger.info(
            f"Download ({self.id}) YouTube subtitle retrieval enabled; "
            "requesting the selected language."
        )
    youtube_config = self.config.get("youtube", {})
    playlist_context_enabled = bool(youtube_config.get("download_full_playlist_from_url", False))
    is_youtube_collection = is_youtube_collection_url(self.link) or (
        playlist_context_enabled and is_youtube_playlist_context_url(self.link)
    )
    is_redgifs_user = _is_redgifs_user_url(self.link)
    is_native_collection = (
        is_youtube_collection or is_redgifs_user or is_tiktok_profile or is_profile_collection
    )
    ydl_opts['noplaylist'] = not is_native_collection
    if is_youtube_collection:
        ydl_opts['sleep_interval'] = self.sleep_seconds
        ydl_opts['max_sleep_interval'] = self.sleep_seconds
        self._native_playlist_sleep_seconds = self.sleep_seconds
        logger.info(f"Download ({self.id}) YouTube batch detected: Sleeping {self.sleep_seconds:g} seconds between each download.")
    elif is_redgifs_user:
        plural = "s" if self.sleep_seconds != 1 else ""
        logger.info(f"Download ({self.id}) Redgifs batch detected: Sleeping {self.sleep_seconds:g} second{plural} between each download.")
    elif is_tiktok_profile:
        ydl_opts['sleep_interval'] = self.sleep_seconds
        ydl_opts['max_sleep_interval'] = self.sleep_seconds
        plural = "s" if self.sleep_seconds != 1 else ""
        logger.info(f"Download ({self.id}) TikTok batch detected: Sleeping {self.sleep_seconds:g} second{plural} between each download.")
    elif is_profile_collection:
        ydl_opts['sleep_interval'] = self.sleep_seconds
        ydl_opts['max_sleep_interval'] = self.sleep_seconds
        plural = "s" if self.sleep_seconds != 1 else ""
        logger.info(
            f"Download ({self.id}) Profile batch detected: Sleeping "
            f"{self.sleep_seconds:g} second{plural} between each download."
        )
    ydl_opts['extract_flat'] = False
    if needs_browser_impersonation(self.link):
        ydl_opts['impersonate'] = 'chrome'
        headers = ydl_opts.get('http_headers') or {}
        headers['Referer'] = self.link
        ydl_opts['http_headers'] = headers
    elif needs_chrome_headers(self.link):
        headers = ydl_opts.get('http_headers') or {}
        headers.update(chrome_html_headers(self.link))
        headers.update({
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
            "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not(A)Brand";v="99"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        })
        ydl_opts['http_headers'] = headers

    # GIF preservation
    is_gif_url = (
        self.link.rstrip('/').lower().endswith('.gif') or
        'tenor.com' in self.link or
        'giphy.com' in self.link
    )
    if is_gif_url:
        ydl_opts['keepvideo'] = True
        ydl_opts.pop('postprocessors', None)

    ffmpeg_exe = installed_or_system_tool("ffmpeg")
    if ffmpeg_exe:
        ydl_opts['ffmpeg_location'] = ffmpeg_exe
    configure_xhamster_format(ydl_opts, self.link)

    is_youtube = is_youtube_url(self.link)
    if is_youtube:
        configure_twitter_compatible_youtube_format(ydl_opts, self.preset)
        configure_youtube_postprocessors(ydl_opts, self.link, self.config, self._logged_sponsorblock_ids)

    cookie_browser = self.config["general"].get("cookies", "None")
    if cookie_browser != "None" and (not is_instagram or instagram_private or self._cookie_retry_allowed or is_instagram):
        cookie_file = stored_cookie_file(cookie_browser)
        if cookie_file:
            ydl_opts['cookiefile'] = str(cookie_file)
        else:
            ydl_opts['cookiesfrombrowser'] = (cookie_browser, None, None, None)

    native_catbox_leases = {}
    original_match_filter = ydl_opts.get("match_filter")
    known_profile_media_ids = set()
    if is_profile_collection:
        from catalog import destination_profile_media_identities, profile_media_downloaded_identities

        known_profile_media_ids = profile_media_downloaded_identities()
        known_profile_media_ids.update(destination_profile_media_identities(self.path))

    def collision_match_filter(info_dict, *args, **kwargs):
        if callable(original_match_filter):
            reason = original_match_filter(info_dict, *args, **kwargs)
            if reason:
                return reason
        if known_profile_media_ids:
            from catalog import _profile_media_item_identity

            identity = _profile_media_item_identity(info_dict)
            if identity in known_profile_media_ids:
                return "Stable media ID already exists in the catalog or destination folder."
        catbox_url = catbox_url_from_info(info_dict)
        key = catbox_url_key(catbox_url)
        if not key:
            return None
        self._set_catbox_display_title(catbox_url)
        if key not in native_catbox_leases:
            lease = CATBOX_TRANSFERS.claim(self, catbox_url)
            if lease:
                native_catbox_leases[key] = lease
        if self._stop:
            raise yt_dlp.utils.DownloadCancelled("User cancelled download.")
        lease = native_catbox_leases.get(key)
        if lease and lease.skip:
            return "Catbox transfer already handled."
        return None

    ydl_opts["match_filter"] = collision_match_filter

    collection_baseline_paths = set()
    if is_youtube_collection:
        try:
            collection_baseline_paths = {
                str(path.resolve())
                for path in Path(self.path).iterdir()
                if path.is_file()
            }
        except OSError:
            collection_baseline_paths = set()

    success = True
    stopped_logged = False
    try:
        yt_dlp = yt_dlp_factory()
        authenticated_ydl_opts = dict(ydl_opts)
        youtube_auth_available = is_youtube and any(
            authenticated_ydl_opts.get(key)
            for key in ("cookiefile", "cookiesfrombrowser")
        )
        live_browser_ydl_opts = None
        if is_youtube and cookie_browser != "None":
            live_browser_ydl_opts = dict(authenticated_ydl_opts)
            live_browser_ydl_opts.pop("cookiefile", None)
            live_browser_ydl_opts["cookiesfrombrowser"] = (cookie_browser, None, None, None)
        prefer_authenticated_youtube = live_browser_ydl_opts is not None and self._cookie_retry_allowed
        if youtube_auth_available and not prefer_authenticated_youtube:
            # Public YouTube extraction is more reliable without exported browser
            # cookies. yt-dlp changes its client selection for authenticated runs.
            ydl_opts.pop("cookiefile", None)
            ydl_opts.pop("cookiesfrombrowser", None)

        def with_youtube_extractor_args(options, youtube_args):
            fallback_options = dict(options)
            parsed_args = yt_dlp.parse_options([
                "--extractor-args",
                f"youtube:{youtube_args}",
            ]).ydl_opts
            extractor_args = {
                extractor: dict(values)
                for extractor, values in (fallback_options.get("extractor_args") or {}).items()
            }
            for extractor, values in parsed_args["extractor_args"].items():
                extractor_args.setdefault(extractor, {}).update(values)
            fallback_options["extractor_args"] = extractor_args
            return fallback_options

        def without_web_safari(options):
            return with_youtube_extractor_args(
                options,
                "player_client=default,-web_safari;webpage_client=web",
            )

        def youtube_non_pot_rescue(options):
            rescue_options = dict(options)
            rescue_options.pop("cookiefile", None)
            rescue_options.pop("cookiesfrombrowser", None)
            return with_youtube_extractor_args(
                rescue_options,
                "player_client=android_vr,web_embedded;player_skip=webpage,configs",
            )

        def execute_native_download(options, urls=None, filename_link=None, source_metadata=None):
            self._had_error = False
            self._file_exists_path = None
            subtitle_baseline = (
                youtube_subtitle_files(self.path) if subtitle_retrieval_enabled else set()
            )

            def rollback_failed_subtitles() -> None:
                if subtitle_retrieval_enabled:
                    rollback_youtube_subtitles(
                        self.path, subtitle_baseline, logger, self.id
                    )

            def accept_partial_collection_success(*, allow_existing: bool = False) -> bool:
                if not is_youtube_collection or not self._native_playlist_seen:
                    return False
                has_new_output = collection_has_completed_output(
                    self._created_files,
                    self._last_saved_path,
                    self.path,
                    collection_baseline_paths,
                )
                if not has_new_output and not (
                    allow_existing and self._native_existing_output_seen
                ):
                    return False
                self._had_error = False
                if not self._native_playlist_recovery_logged:
                    if has_new_output:
                        message = "YouTube playlist completed; unavailable entries were skipped."
                    else:
                        message = (
                            "YouTube playlist checked; existing downloads were retained and "
                            "unavailable entries were skipped."
                        )
                    logger.info(f"Download ({self.id}) {message}")
                    self._native_playlist_recovery_logged = True
                return True

            effective_metadata = source_metadata if source_metadata is not None else self._try_prefetch_reddit_media_metadata()
            effective_filename_link = filename_link or (self.source_link if effective_metadata else self.link)
            with yt_dlp.YoutubeDL(options) as ydl:
                from downloaders.intro_trim import trim_xhamster_file

                def finalize_native_collection_entry(filepath):
                    try:
                        if not trim_xhamster_file(self, filepath, logger):
                            raise RuntimeError("Required video finalization failed.")
                        source_url = self._native_collection_url_for_path(filepath)
                        if source_url:
                            from catalog import record_profile_collection_item_downloaded

                            record_profile_collection_item_downloaded(
                                self, source_url, logger
                            )
                    finally:
                        self._mark_native_collection_component_finalized(filepath)

                ydl.add_post_hook(finalize_native_collection_entry)
                install_prepare_filename_hook(
                    ydl,
                    effective_filename_link,
                    self.config,
                    basic_utc_filename(),
                    effective_metadata,
                    batch_folder_enabled=(
                        bool(self.config.get("general", {}).get("batch_download_folders", False))
                        and is_native_collection
                        and not self._batch_output_folder_applied
                    ),
                    output_directory=self.path,
                )
                try:
                    run_ytdlp_download(self, ydl, urls or [self.link])
                except Exception:
                    rollback_failed_subtitles()
                    if self._file_exists_path:
                        raise FileExistsError(self._file_exists_path)
                    if accept_partial_collection_success():
                        return
                    raise
            if self._file_exists_path:
                raise FileExistsError(self._file_exists_path)
            if self._had_error and not accept_partial_collection_success(allow_existing=True):
                rollback_failed_subtitles()
                raise yt_dlp.utils.DownloadError("Native extractor reported errors.")

        def try_twitter_mirror_recovery() -> bool:
            reason = "rate-limit" if getattr(self, "_twitter_rate_limited", False) else "extractor"
            logger.info(f"Download ({self.id}) Twitter/X {reason} recovery: checking mirror API.")
            result = self._fetch_twitter_mirror_media()
            if not result:
                return False
            logger.info(f"Download ({self.id}) Twitter/X mirror API found media. Downloading direct media.")
            fallback_options = dict(ydl_opts)
            fallback_options["noplaylist"] = True
            headers = dict(fallback_options.get("http_headers") or {})
            headers.update(chrome_media_headers(self.link))
            fallback_options["http_headers"] = headers
            try:
                self._had_error = False
                execute_native_download(
                    fallback_options,
                    urls=[result.url],
                    filename_link=self.link,
                    source_metadata=result.metadata,
                )
            except FileExistsError:
                raise
            except yt_dlp.utils.DownloadCancelled:
                raise
            except Exception as exc:
                if self._stop:
                    raise
                logger.info(f"Download ({self.id}) Twitter/X mirror media download failed: {exc!r}")
                self._had_error = True
                return False
            return self._validate_created_media()

        try:
            execute_native_download(
                live_browser_ydl_opts if prefer_authenticated_youtube else ydl_opts,
                urls=native_urls,
            )
        except yt_dlp.utils.DownloadCancelled:
            raise
        except FileExistsError:
            success = False
        except Exception:
            if self._stop:
                raise
            if self._terminal_source_failure:
                raise
            recovered_with_live_cookies = False
            if is_youtube and live_browser_ydl_opts is not None and not prefer_authenticated_youtube:
                logger.info(
                    f"Download ({self.id}) YouTube anonymous extraction failed; "
                    f"retrying with live {cookie_browser} browser cookies."
                )
                try:
                    self._had_error = False
                    execute_native_download(live_browser_ydl_opts)
                except yt_dlp.utils.DownloadCancelled:
                    raise
                except FileExistsError:
                    raise
                except Exception:
                    if self._stop:
                        raise
                    if self._terminal_source_failure:
                        raise
                else:
                    recovered_with_live_cookies = True
            if recovered_with_live_cookies:
                self._had_error = False
            elif is_youtube:
                retry_options = live_browser_ydl_opts or ydl_opts
                logger.info(
                    f"Download ({self.id}) YouTube player response extraction failed; "
                    "retrying without the web_safari client."
                )
                try:
                    self._had_error = False
                    execute_native_download(without_web_safari(retry_options))
                except yt_dlp.utils.DownloadCancelled:
                    raise
                except FileExistsError:
                    raise
                except Exception:
                    if self._stop:
                        raise
                    if self._terminal_source_failure:
                        raise
                    logger.info(
                        f"Download ({self.id}) YouTube webpage extraction failed; "
                        "retrying anonymous non-PO-token clients without webpage requests."
                    )
                    self._had_error = False
                    execute_native_download(youtube_non_pot_rescue(ydl_opts))
            else:
                raise
        else:
            self._had_error = False

    except FileExistsError as e:
        if not self._file_exists_logged:
            logger.info(f"Download ({self.id}) File already exists @ {e}")
            self._file_exists_logged = True
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u26a0\ufe0f"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        success = False
    except yt_dlp.utils.DownloadCancelled:
        logger.info(f"Download ({self.id}) stopped.")
        stopped_logged = True
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u26a0\ufe0f"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        success = False
    except Exception as e:
        if (
            is_youtube_collection
            and self._native_playlist_seen
            and collection_has_completed_output(
                self._created_files,
                self._last_saved_path,
                self.path,
                collection_baseline_paths,
            )
            and not self._stop
        ):
            if not self._native_playlist_recovery_logged:
                logger.info(
                    f"Download ({self.id}) YouTube playlist completed; "
                    "unavailable entries were skipped."
                )
                self._native_playlist_recovery_logged = True
            self._had_error = False
            success = True
        else:
            if self._browser_hls_handoff_expected:
                self._had_error = True
            else:
                logger.error(f"Download ({self.id}) failed: {e!r}")
                self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
            success = False

    finally:
        completed_path = self._final_video_candidate()
        for lease in native_catbox_leases.values():
            lease.release(completed_path)

    if self._stop:
        self._cleanup_partial_files()
        if not stopped_logged:
            logger.info(f"Download ({self.id}) stopped.")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u26a0\ufe0f"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        self.emit_finished()
        return

    if self._catbox_duplicate:
        self.emit_finished()
        return

    if self._file_exists_path:
        self.signals.finished.emit(self.id)
        return

    if (not success or self._had_error) and self._terminal_source_failure:
        logger.info(
            f"Download ({self.id}) Remaining fallbacks skipped: "
            "source host is unavailable."
        )
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
        self.emit_finished()
        return

    if success and not self._had_error and not self._validate_created_media():
        success = False
        self._had_error = True

    used_fallback = False
    def log_saved_after_fallback():
        return None

    certificate_abort_logged = False

    def abort_fallback_if_stopped() -> bool:
        if not self._stop:
            return False
        self._cleanup_partial_files()
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u26a0\ufe0f"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        self.emit_finished()
        return True

    def abort_after_certificate_failure() -> bool:
        nonlocal certificate_abort_logged
        if not self._certificate_failure_seen:
            return False
        if not certificate_abort_logged:
            logger.info(
                f"Download ({self.id}) Certificate verification failed. "
                "Skipping remaining generic fallbacks for this site."
            )
            certificate_abort_logged = True
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "\u274c"),
        ])
        return True

    if (
        (not success or self._had_error)
        and not self._stop
        and is_instagram
        and not self._cookie_retry_allowed
        and cookie_browser != "None"
        and stored_cookie_file(cookie_browser)
    ):
        logger.info(f"Download ({self.id}) Instagram anonymous extraction failed; retrying with imported browser cookies.")
        self._cookie_retry_allowed = True
        gdl_ok = self._fallback_gallery_dl()
        if gdl_ok and self._validate_created_media():
            logger.info(f"Download ({self.id}) Instagram browser-cookie extraction succeeded.")
            used_fallback = True
            success = True
            self._had_error = False

    if (not success or self._had_error) and not self._stop:
        site_name = None
        if is_instagram:
            site_name = "Instagram"
        elif is_youtube and self._cookie_auth_required:
            site_name = "YouTube"
        if site_name and self._request_cookie_import(site_name):
            self.emit_finished()
            return

    if (not success or self._had_error) and not self._stop and (is_instagram or is_youtube):
        logger.info(f"Download ({self.id}) {('Instagram' if is_instagram else 'YouTube')} extractor paths exhausted.")
        self.emit_finished()
        return

    if (not success or self._had_error) and not self._stop and is_tiktok_profile:
        logger.info(
            f"Download ({self.id}) TikTok profile extractor paths exhausted; "
            "skipping unrelated webpage and player fallbacks."
        )
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
        self.emit_finished()
        return

    if (not success or self._had_error) and not self._stop and is_profile_collection:
        logger.info(
            f"Download ({self.id}) Profile collection extractor paths exhausted; "
            "skipping unrelated webpage fallbacks."
        )
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u274c")])
        self.emit_finished()
        return

    if (not success or self._had_error) and not self._stop and is_twitter_url(self.link):
        if try_twitter_mirror_recovery():
            logger.info(f"Download ({self.id}) Fallback result: Twitter/X mirror API recovery succeeded.")
            used_fallback = True
            success = True
            self._had_error = False
        else:
            logger.info(
                f"Download ({self.id}) Twitter extractor paths exhausted; "
                "skipping generic page fallbacks to avoid unrelated embedded media."
            )

    if (not success or self._had_error) and not self._stop and is_reddit_url(self.link):
        logger.info(
            f"Download ({self.id}) Reddit extractor paths exhausted; "
            "skipping generic page fallbacks to avoid unrelated embedded media."
        )
        self.emit_finished()
        return

    if (
        (not success or self._had_error)
        and not used_fallback
        and not self._stop
        and not is_twitter_url(self.link)
        and not is_reddit_url(self.link)
        and not is_extractor_managed_url(self.link)
    ):
        if self._browser_hls_handoff_expected:
            from downloaders.browser_hls_capture import download_browser_hls_capture

            self._browser_hls_early_attempted = True
            if self._browser_hls_nonstandard_media_link:
                logger.info(
                    f"Download ({self.id}) Nonstandard TV, movie, or anime streaming "
                    "link detected; attempting a browser-assisted Mockttp stream capture."
                )
            else:
                logger.info(
                    f"Download ({self.id}) Known streaming-player host detected; "
                    "attempting a browser-assisted Mockttp stream capture."
                )
            browser_hls_ok = download_browser_hls_capture(
                self,
                logger,
                silent_if_unavailable=True,
            )
            if browser_hls_ok and self._validate_created_media():
                logger.info(
                    f"Download ({self.id}) Fast-path result: browser network HLS capture succeeded."
                )
                log_saved_after_fallback()
                used_fallback = True
                success = True
                self._had_error = False
            elif getattr(self, "_browser_hls_manifest_found", False):
                logger.error(
                    f"Download ({self.id}) Browser network HLS fast-path found a playable manifest, "
                    "but MP4 assembly failed."
                )
                used_fallback = True

    if (
        (not success or self._had_error)
        and not used_fallback
        and not self._stop
        and not is_twitter_url(self.link)
    ):
        if abort_after_certificate_failure():
            self.emit_finished()
            return
        success = False
        extractor_managed = is_extractor_managed_url(self.link)
        if not extractor_managed:
            from downloaders.webpage import looks_like_document_page, save_webpage
            from resolver_memory import looks_like_streaming_player_url

            document_page = looks_like_document_page(self)
            media_host = is_known_media_host_url(self.link) or looks_like_streaming_player_url(self.link)
            if document_page or not media_host:
                reason = "Document webpage detected" if document_page else "Generic non-media host detected"
                logger.info(
                    f"Download ({self.id}) {reason}. Trying webpage archive before media fallbacks."
                )
                webpage_ok = save_webpage(
                    self,
                    logger,
                    prefer_rendered=True,
                    article_mode=True,
                )
                if abort_fallback_if_stopped():
                    return
                if webpage_ok:
                    logger.info(f"Download ({self.id}) Early webpage fallback succeeded.")
                    self.emit_finished()
                    return
                logger.info(
                    f"Download ({self.id}) Early webpage fallback failed; continuing media fallbacks."
                )
                self._had_error = False
        plain_last_allowed = not extractor_managed or bool(self._prefetched_title)
        plain_mp4_ok = False
        if extractor_managed:
            logger.info(f"Download ({self.id}) Plain MP4 method restricted to title-matched candidates for extractor-managed site.")
        else:
            logger.info(f"Download ({self.id}) Plain MP4 method deferred until other fallbacks finish.")
        if plain_mp4_ok:
            logger.info(f"Download ({self.id}) Fallback result: plain MP4 page scan succeeded.")
            log_saved_after_fallback()
            used_fallback = True
            success = True
            self._had_error = False
        else:
            if extractor_managed:
                logger.info(f"Download ({self.id}) Checking for gallery-dl fallback.")
                gdl_ok = self._fallback_gallery_dl()
                if abort_fallback_if_stopped():
                    return
                if abort_after_certificate_failure():
                    self.emit_finished()
                    return
                if gdl_ok and self._validate_created_media():
                    logger.info(f"Download ({self.id}) Fallback result: gallery-dl extractor fallback succeeded.")
                    log_saved_after_fallback()
                    used_fallback = True
                    success = True
                    self._had_error = False
                else:
                    logger.info(f"Download ({self.id}) gallery-dl extractor method failed.")
            if not success:
                logger.info(f"Download ({self.id}) Checking for DPlayer/ArtPlayer source fallback.")
                modern_player_ok = self._download_dplayer_artplayer_sources(silent_if_unavailable=True)
                if abort_fallback_if_stopped():
                    return
                if abort_after_certificate_failure():
                    self.emit_finished()
                    return
                if modern_player_ok:
                    logger.info(f"Download ({self.id}) Fallback result: DPlayer/ArtPlayer source extraction succeeded.")
                    log_saved_after_fallback()
                    used_fallback = True
                    success = True
                    self._had_error = False
                else:
                    logger.info(f"Download ({self.id}) DPlayer/ArtPlayer source method failed.")
            if success:
                pass
            else:
                logger.info(f"Download ({self.id}) Checking for video host unwrap fallback.")
                host_unwrap_ok = self._download_video_host_link(silent_if_unavailable=True)
                if abort_fallback_if_stopped():
                    return
                if abort_after_certificate_failure():
                    self.emit_finished()
                    return
                if host_unwrap_ok:
                    logger.info(f"Download ({self.id}) Fallback result: video host unwrap succeeded.")
                    log_saved_after_fallback()
                    used_fallback = True
                    success = True
                    self._had_error = False
                else:
                    logger.info(f"Download ({self.id}) Video host unwrap method failed.")
                    logger.info(f"Download ({self.id}) Checking for hidden video map fallback.")
                    video_map_ok = self._download_video_map(silent_if_unavailable=True)
                    if abort_fallback_if_stopped():
                        return
                    if abort_after_certificate_failure():
                        self.emit_finished()
                        return
                    if video_map_ok:
                        logger.info(f"Download ({self.id}) Fallback result: hidden video map succeeded.")
                        log_saved_after_fallback()
                        used_fallback = True
                        success = True
                        self._had_error = False
                    else:
                        logger.info(f"Download ({self.id}) Hidden video map method failed.")
                        logger.info(f"Download ({self.id}) Checking for JWPlayer source fallback.")
                        jwplayer_ok = self._download_jwplayer_sources(silent_if_unavailable=True)
                        if abort_fallback_if_stopped():
                            return
                        if abort_after_certificate_failure():
                            self.emit_finished()
                            return
                        if jwplayer_ok:
                            logger.info(f"Download ({self.id}) Fallback result: JWPlayer source extraction succeeded.")
                            log_saved_after_fallback()
                            used_fallback = True
                            success = True
                            self._had_error = False
                        else:
                            logger.info(f"Download ({self.id}) JWPlayer source method failed.")
                            logger.info(f"Download ({self.id}) Checking for KVS license-code fallback.")
                            kvs_ok = self._download_kvs_obfuscated(silent_if_unavailable=True)
                            if abort_fallback_if_stopped():
                                return
                            if abort_after_certificate_failure():
                                self.emit_finished()
                                return
                            if kvs_ok:
                                logger.info(f"Download ({self.id}) Fallback result: KVS license-code workaround succeeded.")
                                log_saved_after_fallback()
                                used_fallback = True
                                success = True
                                self._had_error = False
                            else:
                                logger.info(f"Download ({self.id}) KVS license-code method failed.")
                                logger.info(f"Download ({self.id}) Checking for encoded HLS fallback.")
                                hls_ok = self._download_encoded_hls(silent_if_unavailable=True)
                                if abort_fallback_if_stopped():
                                    return
                                if abort_after_certificate_failure():
                                    self.emit_finished()
                                    return
                                if hls_ok:
                                    logger.info(f"Download ({self.id}) Fallback result: encoded HLS workaround succeeded.")
                                    log_saved_after_fallback()
                                    used_fallback = True
                                    success = True
                                    self._had_error = False
                                else:
                                    logger.info(f"Download ({self.id}) Encoded HLS method failed.")
                                    logger.info(f"Download ({self.id}) Checking for AJAX reversebuffer fallback.")
                                    reversebuffer_ok = self._download_ajax_reversebuffer(silent_if_unavailable=True)
                                    if abort_fallback_if_stopped():
                                        return
                                    if abort_after_certificate_failure():
                                        self.emit_finished()
                                        return
                                    if reversebuffer_ok:
                                        logger.info(f"Download ({self.id}) Fallback result: AJAX reversebuffer workaround succeeded.")
                                        log_saved_after_fallback()
                                        used_fallback = True
                                        success = True
                                        self._had_error = False
                                    else:
                                        logger.info(f"Download ({self.id}) AJAX reversebuffer method failed.")
                                        logger.info(f"Download ({self.id}) Checking for iframe hash fallback.")
                                        hash_embed_ok = self._download_hash_embed(silent_if_unavailable=True)
                                        if abort_fallback_if_stopped():
                                            return
                                        if abort_after_certificate_failure():
                                            self.emit_finished()
                                            return
                                        if hash_embed_ok:
                                            logger.info(f"Download ({self.id}) Fallback result: iframe hash unwrap succeeded.")
                                            log_saved_after_fallback()
                                            used_fallback = True
                                            success = True
                                            self._had_error = False
                                        else:
                                            logger.info(f"Download ({self.id}) Iframe hash method failed.")
                                            if plain_last_allowed:
                                                if extractor_managed:
                                                    logger.info(f"Download ({self.id}) Checking for title-matched plain MP4 fallback.")
                                                else:
                                                    logger.info(f"Download ({self.id}) Checking for plain MP4 fallback.")
                                                plain_mp4_ok = self._download_page_mp4(
                                                    silent_if_unavailable=True,
                                                    require_title_match=extractor_managed,
                                                )
                                                if abort_fallback_if_stopped():
                                                    return
                                                if abort_after_certificate_failure():
                                                    self.emit_finished()
                                                    return
                                                if plain_mp4_ok:
                                                    logger.info(f"Download ({self.id}) Fallback result: plain MP4 page scan succeeded.")
                                                    log_saved_after_fallback()
                                                    used_fallback = True
                                                    success = True
                                                    self._had_error = False
                                                else:
                                                    logger.info(f"Download ({self.id}) Plain MP4 method failed.")
                                            else:
                                                logger.info(f"Download ({self.id}) Plain MP4 method skipped for extractor-managed site.")

    # --- gallery-dl fallback for any image-only posts ---
    if self._no_video_found:
        gdl_ok = self._fallback_gallery_dl()
        if gdl_ok:
            logger.info(f"Download ({self.id}) Fallback result: gallery-dl image/media fallback succeeded.")
            log_saved_after_fallback()
            used_fallback = True
            success = True
            self._had_error = False
        else:
            success = False
            self._had_error = True

    if (
        (not success or self._had_error)
        and not used_fallback
        and self._site_403_seen
        and not self._stop
        and not is_segmented_proxy_url(self.link)
        and not is_reddit_url(self.link)
    ):
        logger.info(f"Download ({self.id}) Checking segmented proxy countermeasure before wrapper alert.")
        segmented_ok = self._download_segmented_proxy()
        if segmented_ok and self._validate_created_media():
            logger.info(f"Download ({self.id}) Fallback result: segmented proxy countermeasure succeeded.")
            log_saved_after_fallback()
            used_fallback = True
            success = True
            self._had_error = False
        else:
            logger.info(f"Download ({self.id}) Segmented proxy countermeasure did not find a playable stream.")

    if (
        (not success or self._had_error)
        and not used_fallback
        and not self._stop
        and not getattr(self, "_browser_hls_early_attempted", False)
        and not is_twitter_url(self.link)
        and not is_reddit_url(self.link)
        and not is_extractor_managed_url(self.link)
    ):
        from downloaders.browser_hls_capture import download_browser_hls_capture

        logger.info(
            f"Download ({self.id}) Media methods exhausted; scanning hidden browser network for HLS."
        )
        browser_hls_ok = download_browser_hls_capture(
            self,
            logger,
            silent_if_unavailable=True,
        )
        if browser_hls_ok and self._validate_created_media():
            logger.info(
                f"Download ({self.id}) Fallback result: browser network HLS capture succeeded."
            )
            log_saved_after_fallback()
            used_fallback = True
            success = True
            self._had_error = False
        else:
            if getattr(self, "_browser_hls_manifest_found", False):
                logger.error(
                    f"Download ({self.id}) Browser network HLS capture found a playable manifest, "
                    "but MP4 assembly failed."
                )
                # Confirmed media page. Do not send it into the article archiver.
                used_fallback = True
            else:
                logger.info(
                    f"Download ({self.id}) Browser network HLS capture found no playable manifest."
                )
    if (
        (not success or self._had_error)
        and not used_fallback
        and not self._site_403_seen
        and not self._stop
        and not is_twitter_url(self.link)
        and not is_reddit_url(self.link)
        and not is_extractor_managed_url(self.link)
    ):
        from downloaders.webpage import save_webpage

        logger.info(f"Download ({self.id}) Media methods exhausted; checking final webpage fallback.")
        webpage_ok = save_webpage(
            self,
            logger,
            prefer_rendered=True,
            article_mode=True,
            javascript_disabled_only=True,
        )
        if webpage_ok:
            logger.info(f"Download ({self.id}) Final webpage fallback succeeded.")
            used_fallback = True
            success = True
            self._had_error = False

    if (not success or self._had_error) and not used_fallback and self._site_403_seen and not self._stop:
        logger.info(
            f"Download ({self.id}) ALERT: Requested site is a wrapper for the video you want. "
            "You will need to dig it out so it can be downloaded directly."
        )
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "⛔"),
        ])

    if (not success or self._had_error) and not used_fallback and not self._site_403_seen and not self._stop:
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
        ])

    if success and not self._had_error:
        success = self._validate_created_media()

    if success and not self._had_error:
        success = ensure_tiktok_audio(self, logger, yt_dlp, ydl_opts)
        if not success:
            self._had_error = True
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "âŒ")])

    if success and not self._had_error:
        if is_youtube:
            self._apply_youtube_generated_thumbnail()
        from tv_movies import apply_worker_tv_movie_metadata

        apply_worker_tv_movie_metadata(self, logger)
        if not used_fallback:
            logger.info(f"Download ({self.id}) Native rbdownloader download path succeeded.")
        self.signals.progress.emit(self.item, [
            (TreeColumn.PROGRESS, "100%"),
            (
                TreeColumn.STATUS,
                "⏳" if self.config.get("general", {}).get("experimental_intro_trim", False) else "✅",
            ),
        ])

    self.emit_finished()
