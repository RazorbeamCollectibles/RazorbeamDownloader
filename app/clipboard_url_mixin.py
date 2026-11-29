from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from urllib.parse import parse_qs, urlparse

from PySide6 import QtCore, QtWidgets
from color_theme import progress_bar_stylesheet
from app_ui_builder import DownloadTreeItem

from url_rules import (
    canonical_threads_post_url,
    is_reddit_media_wrapper_url,
    is_threads_post_url,
    normalize_mirror_url,
)
from utils import ItemRoles

logger = logging.getLogger(__name__)


class ClipboardUrlMixin:
    def on_clipboard_changed(self):
        if not self.config["general"].get("extract_clipboard_urls", False):
            self.clipboard_timer.stop()
            return
        if getattr(self, "_ignore_next_clipboard_change", False):
            self.clipboard_timer.stop()
            return
        if self.clipboard.ownsClipboard():
            self.clipboard_timer.stop()
            return
        self.clipboard_timer.start(250)

    def process_clipboard_change(self):
        if not self.config["general"].get("extract_clipboard_urls", False):
            return
        if self.clipboard.ownsClipboard():
            return
        raw_text = self.clipboard.text().strip()
        if self.is_instagram_source_blob(raw_text):
            source_key = raw_text[:2048]
            if getattr(self, "_last_ignored_instagram_source", None) != source_key:
                logger.info(
                    "Instagram page source detected on clipboard; browser cookies are required for private Instagram media."
                )
                self._last_ignored_instagram_source = source_key
            return
        urls = self.extract_input_urls(raw_text)
        if not urls:
            return

        existing_lines = [line.strip() for line in self.te_link.toPlainText().splitlines()]
        existing_keys = self.active_or_queued_download_keys(include_input=True)

        new_urls = []
        seen_urls = set()
        seen_keys = set()
        for url in urls:
            if url in seen_urls:
                continue
            seen_urls.add(url)
            key = self.canonical_download_key(url)
            if key in seen_keys:
                self.log_duplicate_youtube_skip(url)
                continue
            seen_keys.add(key)
            if self.is_internal_log_url(url):
                continue
            if self.is_page_chrome_url(url):
                self._last_clipboard_url = url
                continue
            if self.block_razorbeam_site_url(url):
                self._last_clipboard_url = url
                continue
            if url in existing_lines:
                continue
            if key in existing_keys:
                self.log_duplicate_youtube_skip(url)
                continue
            if self.is_blacklisted_url(url):
                self._last_clipboard_url = url
                continue
            if url == self._last_clipboard_url and key in existing_keys:
                continue
            new_urls.append(url)
            existing_keys.add(key)

        if not new_urls:
            return
        self._last_clipboard_url = new_urls[-1]

        # Block signals while we modify te_link so textChanged
        # never triggers any side effects
        self.te_link.blockSignals(True)
        current = self.te_link.toPlainText().rstrip()
        appended = "\n".join(new_urls)
        new_text = f"{current}\n{appended}" if current else appended
        self.te_link.setPlainText(new_text)
        self.te_link.blockSignals(False)

        # Autostart: queue and immediately start ONLY this URL
        if self.cb_autostart.isChecked():
            if not self.dependencies_ready:
                self.pending_autostart_links.extend(new_urls)
                logger.info(f"Link detected before dependency check; queueing after checks: {appended}")
                return
            for url in new_urls:
                self._autostart_url(url)

    def _autostart_url(self, link):
        """Queue and immediately start a single URL without touching te_link."""
        path = self.le_path.text()
        if not path:
            return
        self.commit_output_directory()
        if self.canonical_download_key(link) in self.active_or_queued_download_keys(include_input=False):
            self.log_duplicate_youtube_skip(link)
            return
        if self.block_razorbeam_site_url(link):
            return
        if self.is_blacklisted_url(link):
            return
        preset = self.dd_preset.currentText()
        config = self.config
        key = self.canonical_download_key(link)
        if key in self.active_or_queued_download_keys(include_input=False):
            self.log_duplicate_youtube_skip(link)
            return
        if self.is_youtube_thumbnail_url(link):
            context_id = None
            for row in range(self.tw.topLevelItemCount()):
                item_link = self.tw.topLevelItem(row).data(0, ItemRoles.LinkRole)
                context_id = self.youtube_video_id_from_url(item_link)
                if context_id:
                    break
            if context_id:
                config = config.copy()
                config["general"] = config["general"].copy()
                config["general"]["direct_youtube_thumbnail_video_id"] = context_id
        if self.is_restricted_site_link(link):
            self.show_restricted_site_block_dialog()
            logger.info(f"Blocked restricted-site download: {link}")
            return
        if self.is_booru_link(link):
            config = self.prepare_booru_config(link)
            if config is None:
                logger.info(f"Cancelled booru operation: {link}")
                return
        if self.is_4chan_thread_link(link):
            media_choice = self.ask_4chan_thread_mode()
            if media_choice is None:
                logger.info(f"Cancelled 4chan thread operation: {link}")
                return
            config = config.copy()
            config["general"] = config["general"].copy()
            config["general"]["4chan_thread_media"] = media_choice
        if self.is_archive_catalog_link(link):
            config = self.prepare_archive_config(link)
            if config is None:
                logger.info(f"Cancelled Archive.org selection: {link}")
                return
        config_signature = self.download_config_signature(config, preset)
        if self.completed_download_blocks_requeue(key, config_signature):
            self.log_duplicate_youtube_skip(link)
            return
        idx = self.index
        item = DownloadTreeItem(
            self.tw, [link, "-", "", "⏳", "-", "-"]
        )
        pb = QtWidgets.QProgressBar()
        pb.setStyleSheet(progress_bar_stylesheet())
        pb.setTextVisible(False)
        self.tw.setItemWidget(item, 2, pb)
        for i in range(self.tw.columnCount()):
            item.setTextAlignment(i, QtCore.Qt.AlignmentFlag.AlignCenter)
        item.setData(0, ItemRoles.IdRole, idx)
        item.setData(0, ItemRoles.LinkRole, link)
        item.setData(0, ItemRoles.PathRole, path)
        item.setData(0, ItemRoles.PresetRole, preset)
        item.setData(0, ItemRoles.ConfigRole, config)
        item.setData(0, ItemRoles.ConfigSignatureRole, config_signature)
        worker = self.create_download_worker(item, config, link, path, preset)
        self.index += 1
        logger.info(f"Queued download ({idx}) added {link}")
        self.queue_worker(idx, worker, autostart=True)

    def on_te_link_changed(self):
        # Intentionally empty: autostart is triggered from on_clipboard_changed only.
        # Manual downloads go through Send to queue.
        pass

    def reset_last_clipboard(self):
        self._last_clipboard_url = None

    def extract_input_urls(self, text):
        urls = []
        for candidate in re.findall(r"https?://[^\s<>'\"]+", text or "", flags=re.IGNORECASE):
            for part in re.split(r"(?=https?://)", candidate, flags=re.IGNORECASE):
                part = part.strip()
                if not part:
                    continue
                part = part.rstrip(".,;")
                if part:
                    urls.append(part if is_reddit_media_wrapper_url(part) else normalize_mirror_url(part))
        return urls

    def youtube_video_id_from_url(self, link):
        try:
            parsed = urlparse(link)
            host = parsed.netloc.lower().removeprefix("www.")
            if host == "youtu.be":
                return parsed.path.strip("/").split("/")[0] or None
            if host.endswith("youtube.com"):
                if parsed.path == "/watch":
                    values = parse_qs(parsed.query).get("v") or []
                    return values[0] if values else None
                parts = [part for part in parsed.path.split("/") if part]
                if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live"}:
                    return parts[1]
            return None
        except Exception:
            return None

    def is_youtube_thumbnail_url(self, link):
        try:
            host = urlparse(link).netloc.lower().removeprefix("www.")
            return host.endswith("ytimg.com") or host.endswith("ggpht.com") or host.endswith("googleusercontent.com")
        except Exception:
            return False

    def canonical_download_key(self, link):
        link = normalize_mirror_url(link)
        if is_threads_post_url(link):
            link = canonical_threads_post_url(link)
        video_id = self.youtube_video_id_from_url(link)
        if video_id:
            return f"youtube:{video_id}"
        return (link or "").strip().rstrip("/").lower()

    def download_config_signature(self, config, preset):
        general = dict(config.get("general", {}))
        archive_files = general.pop("archive_selected_files", None)
        if archive_files:
            compact_selection = [
                (
                    entry.get("identifier"),
                    entry.get("name"),
                    entry.get("size"),
                )
                for entry in archive_files
                if isinstance(entry, dict)
            ]
            encoded_selection = json.dumps(
                compact_selection,
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("utf-8")
            general["archive_selected_files_digest"] = hashlib.sha256(
                encoded_selection
            ).hexdigest()
        for ignored in (
            "geometry",
            "col_ratios",
            "col_widths",
            "last_browser_dir",
            "current_preset",
            "run_on_startup",
        ):
            general.pop(ignored, None)
        payload = {
            "general": general,
            "preset": preset,
            "preset_args": config.get("presets", {}).get(preset, ""),
        }
        return json.dumps(payload, sort_keys=True, default=str)

    def active_or_queued_download_keys(self, include_input=False):
        keys = set()
        if include_input:
            for link in self.extract_input_urls(self.te_link.toPlainText()):
                keys.add(self.canonical_download_key(link))
        for item_id in set(self.workers) | set(self.to_dl):
            for row in range(self.tw.topLevelItemCount()):
                item = self.tw.topLevelItem(row)
                if item.data(0, ItemRoles.IdRole) == item_id:
                    link = item.data(0, ItemRoles.LinkRole)
                    if link:
                        keys.add(self.canonical_download_key(link))
                    break
        for link in getattr(self, "pending_autostart_links", []):
            keys.add(self.canonical_download_key(link))
        return keys

    def is_instagram_source_blob(self, text):
        lowered = (text or "").lower()
        if not lowered:
            return False
        has_instagram = "instagram.com" in lowered or "cdninstagram.com" in lowered
        if not has_instagram:
            return False
        source_markers = (
            "<!doctype",
            "<html",
            "<script",
            "</script>",
            "<meta",
            "static.cdninstagram.com/rsrc.php",
            "application/ld+json",
            "instagram://",
        )
        if any(marker in lowered for marker in source_markers):
            return True
        # Copied page source from Instagram can be fragment-like but still contains
        # enough page chrome to be dangerous for the global clipboard watcher.
        return lowered.count("https://") >= 10 and (
            "about.meta.com" in lowered
            or "help.instagram.com" in lowered
            or "developers.facebook.com/docs/instagram" in lowered
            or "static.cdninstagram.com" in lowered
        )

    def is_page_chrome_url(self, url):
        try:
            parsed = urlparse(url)
            host = parsed.netloc.lower().removeprefix("www.").split(":", 1)[0]
            path = parsed.path.lower()
            query = parse_qs(parsed.query)
            if host == "static.cdninstagram.com":
                return True
            if host.endswith("cdninstagram.com"):
                if "rsrc.php" in path:
                    return True
                if not path or path == "/":
                    return True
                if any(token in path for token in ("/t51.2885-19/", "/t51.82787-19/")):
                    return True
                if any(size in url.lower() for size in ("150x150", "s150x150", "s206x206", "s100x100", "s320x320")):
                    return True
            if host in {
                "about.meta.com",
                "about.instagram.com",
                "help.instagram.com",
                "developers.facebook.com",
                "facebook.com",
                "meta.com",
            }:
                return True
            if host in {"threads.com", "threads.net"} or host.endswith((".threads.com", ".threads.net")):
                return not is_threads_post_url(url)
            if host.endswith("instagram.com"):
                if path.startswith("/_u/"):
                    return True
                if "hl" in query and not any(path.startswith(prefix) for prefix in ("/p/", "/reel/", "/tv/")):
                    return True
                if path.rstrip("/") in {"/about", "/accounts/login", "/accounts/signup"}:
                    return True
            return False
        except Exception:
            return False

    def completed_download_blocks_requeue(self, key, config_signature):
        for row in range(self.tw.topLevelItemCount()):
            item = self.tw.topLevelItem(row)
            link = item.data(0, ItemRoles.LinkRole)
            if not link or self.canonical_download_key(link) != key:
                continue
            item_id = item.data(0, ItemRoles.IdRole)
            if item_id in self.workers or item_id in self.to_dl:
                return True
            saved_files = item.data(0, ItemRoles.SavedFilesRole) or []
            if isinstance(saved_files, str):
                saved_files = [saved_files]
            output_exists = any(path and os.path.exists(path) for path in saved_files)
            same_options = item.data(0, ItemRoles.ConfigSignatureRole) == config_signature
            if output_exists and same_options:
                return True
        return False

    def log_duplicate_youtube_skip(self, url):
        video_id = self.youtube_video_id_from_url(url)
        if video_id:
            logger.info(
                f"YouTube: Skipping duplicate video URL ({video_id}); alternate link is already queued or downloading."
            )

    def is_internal_log_url(self, url):
        try:
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(url)
            host = parsed.netloc.lower().removeprefix("www.").split(":")[0]
            query = parse_qs(parsed.query)
            if host.endswith("instagram.com") and ("__a" in query or "__d" in query or "/posts/" in parsed.path):
                return True
            if "googlevideo.com" in host or host.startswith("manifest.googlevideo.com"):
                return True
            if host == "danbooru.donmai.us" and parsed.path.rstrip("/") == "/counts/posts.json":
                return True
            return False
        except Exception:
            return False

    def clear_url_list(self):
        self.te_link.clear()
        self.reset_last_clipboard()
