from __future__ import annotations

import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from booru import media_mode as get_booru_media_mode
from cancellation_runtime import fixed_internal_sleep_context, gallery_download_context
from ehentai import count_gallery_pages as count_ehentai_gallery_pages
from ehentai import normalize_gallery_url as normalize_ehentai_gallery_url
from fourchan import count_thread_media as count_4chan_thread_media
from gallery_files import remove_duplicate_files as remove_duplicate_gallery_files
from gallery_files import remove_duplicate_files_against_directory as remove_duplicate_gallery_files_against_directory
from gallery_images import convert_webp_files_to_jpg
from gallery_files import rename_numbered_gallery_files
from gallery_job import GalleryTrackingContext, create_tracking_job
from gallery_results import final_updates as gallery_final_updates
from gallery_setup import configure_base as configure_gallery_base
from gallery_setup import configure_cookies as configure_gallery_cookies
from gallery_setup import configure_sleep as configure_gallery_sleep
from gallery_setup import configure_twitter as configure_gallery_twitter
from gallery_setup import catbox_filename_template as gallery_catbox_filename_template
from gallery_setup import filename_template as gallery_filename_template
from gallery_setup import site_flags as gallery_site_flags
from gallery_state import GalleryRunState
from gallery_runtime import GalleryQuietContext
from instagram import count_media_from_url as count_instagram_media_from_url
from instagram import discover_profile_highlight_urls as discover_instagram_profile_highlight_urls
from instagram import extraction_url as instagram_extraction_url
from instagram import is_highlight_url as is_instagram_highlight_url
from instagram import is_profile_url as is_instagram_profile_url
from instagram import privacy_status as instagram_privacy_status
from output_leases import CATBOX_TRANSFERS, catbox_url_key
from utils import TreeColumn


# ------------------------------------------------------------------
def _snapshot_existing_output_files(directory: str | Path) -> set[Path]:
    try:
        root = Path(directory)
        if not root.is_dir():
            return set()
        existing = set()
        for path in root.iterdir():
            try:
                if path.is_file() and not path.name.endswith(".part"):
                    existing.add(path.resolve())
            except OSError:
                existing.add(path.absolute())
        return existing
    except OSError:
        return set()


def _remove_untracked_duplicate_outputs(
    directory: str | Path,
    initial_files: set[Path],
    tracked_files: list[Path],
    *,
    worker_id: int,
) -> int:
    """Remove late gallery outputs only when an identical tracked or pre-existing file exists."""
    root = Path(directory)
    known = set(initial_files)
    for path in tracked_files:
        try:
            known.add(Path(path).resolve())
        except OSError:
            known.add(Path(path).absolute())

    candidates = []
    try:
        paths = list(root.iterdir())
    except OSError:
        return 0
    for path in paths:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path.absolute()
        if resolved in known or not path.is_file() or path.name.endswith(".part"):
            continue
        candidates.append(path)
    return remove_duplicate_gallery_files_against_directory(candidates, worker_id=worker_id)


def _normalize_windows_path(path_text: str) -> Path:
    path_text = str(path_text or "")
    if path_text.startswith("\\\\?\\"):
        path_text = path_text[4:]
    return Path(path_text)


def _recover_twitter_finalize_paths(worker, logger, part_path: Path | None, final_path: Path | None) -> bool:
    if not part_path or not final_path:
        return False

    logger.info(f"Download ({worker.id}) Twitter gallery finalize locked; recovering intended output filename.")
    worker._track_partial_file(part_path)
    for _attempt in range(12):
        if worker._stop:
            return False
        if final_path.is_file():
            worker._untrack_partial_file(part_path)
            worker._created_files.append(final_path)
            worker._last_saved_path = final_path
            logger.info(f"Download ({worker.id}) Twitter gallery output recovered: {final_path.name}")
            return True
        if part_path.is_file():
            try:
                os.replace(part_path, final_path)
                worker._untrack_partial_file(part_path)
                worker._created_files.append(final_path)
                worker._last_saved_path = final_path
                logger.info(f"Download ({worker.id}) Twitter gallery output recovered: {final_path.name}")
                return True
            except PermissionError:
                with fixed_internal_sleep_context():
                    time.sleep(0.25)
                continue
            except OSError:
                break
        with fixed_internal_sleep_context():
            time.sleep(0.25)

    worker._gallery_finalize_blocked = True
    logger.warning(
        f"Download ({worker.id}) Twitter gallery output is still locked; "
        "native fallback skipped to avoid duplicate files."
    )
    return False


def _recover_twitter_finalize_lock(worker, logger, detail: str) -> bool:
    if "WinError 32" not in detail or ".part" not in detail:
        return False
    paths = [_normalize_windows_path(path) for path in re.findall(r"'([^']+)'", detail)]
    part_path = next((path for path in paths if path.name.endswith(".part")), None)
    final_path = next((path for path in paths if not path.name.endswith(".part")), None)
    return _recover_twitter_finalize_paths(worker, logger, part_path, final_path)


# ------------------------------------------------------------------
def fallback_gallery_dl(worker, logger, gallery_lock) -> bool:
    self = worker
    """Download images/videos via gallery-dl."""
    try:
        from gallery_dl import config as gdl_config, job as gdl_job
    except ImportError:
        logger.error(
            f"Download ({self.id}) gallery-dl is not installed. "
            "Run dependency update from Options > General."
        )
        return False

    preclaimed_catbox_lease = CATBOX_TRANSFERS.claim(self, self.link) if catbox_url_key(self.link) else None
    if preclaimed_catbox_lease and preclaimed_catbox_lease.skip:
        return not self._stop

    flags = None
    while not gallery_lock.acquire(timeout=0.1):
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            if preclaimed_catbox_lease:
                preclaimed_catbox_lease.release()
            return False
    try:
        configure_gallery_base(gdl_config, self.path)
        flags = gallery_site_flags(self.link)
        if flags.is_ehentai:
            normalized_link = normalize_ehentai_gallery_url(self.link, self.config, worker_id=self.id)
            if normalized_link != self.link:
                logger.info(f"Download ({self.id}) Gallery image page resolved to gallery URL: {normalized_link}")
                self.link = normalized_link
                flags = gallery_site_flags(self.link)
        link_lower = self.link.lower()
        is_instagram = flags.is_instagram
        instagram_private = instagram_privacy_status(self.link) is True if is_instagram else False
        cookie_browser = self.config["general"].get("cookies", "None")
        if flags.is_ehentai and "exhentai.org" in link_lower and cookie_browser == "None" and not self._cookie_retry_allowed:
            logger.info(f"Download ({self.id}) ExHentai gallery requires browser cookies.")
            self._cookie_auth_required = True
            return False
        if not is_instagram or instagram_private or self._cookie_retry_allowed or cookie_browser != "None":
            configure_gallery_cookies(gdl_config, self.config, flags)
        configure_gallery_twitter(gdl_config, flags)

        is_twitter = flags.is_twitter
        is_4chan_thread = flags.is_4chan_thread
        is_booru = flags.is_booru
        media_mode = self.config["general"].get("4chan_thread_media", "all")
        booru_media_mode = get_booru_media_mode(self.config)
        global_utc_filenames = self.config["general"].get("utc_filenames_only", False)
        booru_md5_filename = is_booru and self.config["general"].get("booru_md5_filename", False)
        booru_cdn_identifier = is_booru and self.config["general"].get("booru_utc_filenames", False)

        configure_gallery_sleep(gdl_config, flags, self.sleep_seconds, self.id)

        gdl_config.set(
            ("extractor",), "filename",
            gallery_filename_template(self.config, flags)
        )
        gdl_config.set(
            ("extractor", "catbox"), "filename",
            gallery_catbox_filename_template(self.config)
        )

        if is_4chan_thread:
            total_expected = count_4chan_thread_media(self.link, media_mode)
        elif is_booru:
            total_expected = None
        elif flags.is_ehentai:
            total_expected = count_ehentai_gallery_pages(self.link, self.config, worker_id=self.id)
            if total_expected:
                logger.info(f"Download ({self.id}) Gallery page count detected: {total_expected}.")
        elif is_instagram:
            total_expected = count_instagram_media_from_url(self.link)
        else:
            total_expected = None
        initial_output_files = _snapshot_existing_output_files(self.path)
        gallery_state = GalleryRunState(initial_output_files)
        instagram_path = urlparse(instagram_extraction_url(self.link)).path.lower().rstrip("/")
        is_instagram_collection = is_instagram and not (
            instagram_path.startswith("/p/")
            or instagram_path.startswith("/reel/")
            or instagram_path.startswith("/tv/")
        )
        tracking_context = GalleryTrackingContext(
            worker=self,
            flags=flags,
            state=gallery_state,
            total_expected=total_expected,
            media_mode=media_mode,
            booru_media_mode=booru_media_mode,
            global_utc_filenames=global_utc_filenames,
            booru_md5_filename=booru_md5_filename,
            booru_cdn_identifier=booru_cdn_identifier,
            is_instagram_collection=is_instagram_collection,
        )

        logger.info(f"Download ({self.id}) Attempting gallery-dl extraction...")
        self.signals.progress.emit(self.item, [
            (TreeColumn.TITLE, self.link),
            (TreeColumn.STATUS, "⏳"),
        ])

        extraction_link = instagram_extraction_url(self.link) if is_instagram else self.link
        dl = create_tracking_job(gdl_job.DownloadJob, extraction_link, tracking_context)
        primary_error = None
        with GalleryQuietContext(suppress_twitter_chatter=is_twitter), gallery_download_context(self):
            instagram_profile = (
                is_instagram
                and is_instagram_profile_url(self.link)
                and not is_instagram_highlight_url(self.link)
            )
            try:
                dl.run()
            except Exception as e:
                if not instagram_profile:
                    raise
                primary_error = e
                logger.info(f"Download ({self.id}) Instagram profile extraction did not complete; checking highlights.")

            if instagram_profile and not gallery_state.downloaded and not self._stop:
                logger.info(f"Download ({self.id}) Instagram REST feed returned no media; trying GraphQL profile extraction.")
                gdl_config.set(("extractor", "instagram"), "api", "graphql")
                try:
                    graphql_job = create_tracking_job(gdl_job.DownloadJob, extraction_link, tracking_context)
                    graphql_job.run()
                except Exception as exc:
                    if not self._stop:
                        logger.info(f"Download ({self.id}) Instagram GraphQL extraction failed: {exc}")
                finally:
                    gdl_config.set(("extractor", "instagram"), "api", "rest")

            if instagram_profile and not gallery_state.downloaded and not self._stop:
                from instagram import discover_profile_post_urls

                logger.info(f"Download ({self.id}) Instagram profile lookup failed; discovering posts in Chromium.")
                try:
                    post_urls = discover_profile_post_urls(self)
                    logger.info(f"Download ({self.id}) Instagram browser discovery returned {len(post_urls)} post(s).")
                    for post_url in post_urls:
                        if self._stop:
                            break
                        post_job = create_tracking_job(gdl_job.DownloadJob, post_url, tracking_context)
                        post_job.run()
                except Exception as exc:
                    logger.info(f"Download ({self.id}) Instagram browser discovery unavailable: {exc}")

            if instagram_profile and not self._stop:
                logger.info(f"Download ({self.id}) Checking Instagram profile highlights.")
                highlight_urls = discover_instagram_profile_highlight_urls(
                    self.link,
                    self.config,
                    worker_id=self.id,
                )
                if highlight_urls:
                    logger.info(f"Download ({self.id}) Instagram profile highlights detected: {len(highlight_urls)}.")
                    for highlight_url in highlight_urls:
                        if self._stop:
                            break
                        logger.info(f"Download ({self.id}) Attempting Instagram highlight extraction: {highlight_url}")
                        highlight_job = create_tracking_job(gdl_job.DownloadJob, highlight_url, tracking_context)
                        try:
                            highlight_job.run()
                        except Exception as e:
                            if self._stop:
                                break
                            logger.info(f"Download ({self.id}) Instagram highlight extraction failed: {e}")
                else:
                    logger.info(f"Download ({self.id}) Instagram profile highlights detected: 0.")

        if is_twitter:
            _remove_untracked_duplicate_outputs(
                self.path,
                initial_output_files,
                gallery_state.current_created_files(),
                worker_id=self.id,
            )

        if primary_error and not gallery_state.downloaded and not self._stop:
            raise primary_error

        if self._catbox_duplicate:
            return False
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False

        if gallery_state.downloaded:
            new_files = gallery_state.current_created_files()
            if is_instagram:
                removed = remove_duplicate_gallery_files_against_directory(
                    gallery_state.newly_created_files(),
                    worker_id=self.id,
                )
                if removed:
                    self._created_files = [path for path in self._created_files if Path(path).exists()]
            else:
                removed = remove_duplicate_gallery_files(new_files, worker_id=self.id)
                if removed:
                    self._created_files = [path for path in self._created_files if Path(path).exists()]
            successful_files = [path for path in new_files if path.is_file()]
            count = len(successful_files)
            if count <= 0:
                logger.error(f"Download ({self.id}) gallery-dl did not create a downloadable file.")
                self.signals.progress.emit(self.item, [
                    (TreeColumn.STATUS, "❌"),
                ])
                return False

            if is_twitter and tracking_context.twitter_type == "GIF":
                successful_files = self._convert_twitter_gif_files(successful_files)
                count = len([path for path in successful_files if path.is_file()])
                if count <= 0:
                    logger.error(f"Download ({self.id}) Twitter/X GIF conversion did not create a downloadable file.")
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.STATUS, "❌"),
                    ])
                    return False
            if is_instagram and count > 1:
                successful_files = rename_numbered_gallery_files(successful_files)
                count = len([path for path in successful_files if path.is_file()])
            successful_files = convert_webp_files_to_jpg(successful_files, worker_id=self.id, enabled=flags.is_ehentai)
            count = len([path for path in successful_files if path.is_file()])

            self._created_files.extend(successful_files)
            self._last_saved_path = successful_files[-1]
            logger.info(f"Download ({self.id}) gallery-dl saved {count} media file(s).")
            self.signals.progress.emit(self.item, gallery_final_updates(
                tracking_context.to_metadata(self.link),
                successful_files,
                total_expected,
            ))
            return True
        else:
            if self._gallery_finalize_blocked and _recover_twitter_finalize_paths(
                self,
                logger,
                self._gallery_finalize_part_path,
                self._gallery_finalize_final_path,
            ):
                return True
            logger.info(f"Download ({self.id}) gallery-dl extractor method failed; no downloadable media returned.")
            return False

    except Exception as e:
        if self._catbox_duplicate:
            return False
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False
        detail = str(e) if str(e) and str(e) != "None" else "no downloadable media returned"
        if flags and flags.is_twitter and _recover_twitter_finalize_lock(self, logger, detail):
            return True
        if flags and flags.is_ehentai and any(
            marker in detail.lower()
            for marker in (
                "authorization",
                "authentication",
                "cookies",
                "login",
                "blank page",
            )
        ):
            self._cookie_auth_required = True
        logger.error(f"Download ({self.id}) gallery-dl failed: {detail}")
        return False
    finally:
        gallery_lock.release()
        if preclaimed_catbox_lease:
            preclaimed_catbox_lease.release(self._last_saved_path)
        if self._stop:
            self._cleanup_partial_files()

