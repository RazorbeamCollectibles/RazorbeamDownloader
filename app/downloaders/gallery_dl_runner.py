from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from booru import media_mode as get_booru_media_mode
from cancellation_runtime import gallery_download_context
from fourchan import count_thread_media as count_4chan_thread_media
from gallery_files import remove_duplicate_files as remove_duplicate_gallery_files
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
from instagram import extraction_url as instagram_extraction_url
from instagram import is_reel_url as is_instagram_reel_url
from instagram import privacy_status as instagram_privacy_status
from output_leases import CATBOX_TRANSFERS, catbox_url_key
from utils import TreeColumn


# ------------------------------------------------------------------
def fallback_gallery_dl(worker, logger, gallery_lock) -> bool:
    self = worker
    """Download images/videos via gallery-dl."""
    try:
        import gallery_dl
        from gallery_dl import config as gdl_config, job as gdl_job
    except ImportError:
        logger.error(
            f"Download ({self.id}) gallery-dl is not installed. "
            "Run: pip install gallery-dl"
        )
        return False

    preclaimed_catbox_lease = CATBOX_TRANSFERS.claim(self, self.link) if catbox_url_key(self.link) else None
    if preclaimed_catbox_lease and preclaimed_catbox_lease.skip:
        return not self._stop

    while not gallery_lock.acquire(timeout=0.1):
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            if preclaimed_catbox_lease:
                preclaimed_catbox_lease.release()
            return False
    try:
        configure_gallery_base(gdl_config, self.path)
        flags = gallery_site_flags(self.link)
        is_instagram = flags.is_instagram
        instagram_private = instagram_privacy_status(self.link) is True if is_instagram else False
        if not is_instagram or instagram_private or self._cookie_retry_allowed:
            configure_gallery_cookies(gdl_config, self.config)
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
        elif is_instagram:
            total_expected = count_instagram_media_from_url(self.link)
        else:
            total_expected = None
        gallery_state = GalleryRunState()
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
        with GalleryQuietContext(suppress_twitter_chatter=is_twitter), gallery_download_context(self):
            dl.run()

        if self._catbox_duplicate:
            return False
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False

        if gallery_state.downloaded:
            new_files = gallery_state.current_created_files()
            if not is_instagram:
                removed = remove_duplicate_gallery_files(new_files, worker_id=self.id)
                if removed:
                    self._created_files = [path for path in self._created_files if Path(path).exists()]
            successful_files = [path for path in new_files if path.is_file()]
            count = len(successful_files)
            if count <= 0:
                logger.error(f"Download ({self.id}) gallery-dl did not create a downloadable file.")
                self.signals.progress.emit(self.item, [
                    (TreeColumn.STATUS, "❌"),
                    (TreeColumn.SPEED, "-"),
                ])
                return False

            if is_twitter and tracking_context.twitter_type == "GIF":
                successful_files = self._convert_twitter_gif_files(successful_files)
                count = len([path for path in successful_files if path.is_file()])
                if count <= 0:
                    logger.error(f"Download ({self.id}) Twitter GIF conversion did not create a downloadable file.")
                    self.signals.progress.emit(self.item, [
                        (TreeColumn.STATUS, "❌"),
                        (TreeColumn.SPEED, "-"),
                    ])
                    return False
            if is_instagram and count > 1:
                successful_files = rename_numbered_gallery_files(successful_files)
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
            logger.info(f"Download ({self.id}) gallery-dl extractor method failed; no downloadable media returned.")
            return False

    except Exception as e:
        if self._catbox_duplicate:
            return False
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            return False
        detail = str(e) if str(e) and str(e) != "None" else "no downloadable media returned"
        logger.error(f"Download ({self.id}) gallery-dl failed: {detail}")
        return False
    finally:
        gallery_lock.release()
        if preclaimed_catbox_lease:
            preclaimed_catbox_lease.release(self._last_saved_path)
        if self._stop:
            self._cleanup_partial_files()

