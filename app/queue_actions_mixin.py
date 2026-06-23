from __future__ import annotations

import logging

from PySide6 import QtCore, QtWidgets
from app_ui_builder import DownloadTreeItem
from color_theme import progress_bar_stylesheet
from network_capture import extract_segmented_streams_from_capture

from utils import ItemRoles

logger = logging.getLogger(__name__)


class QueueActionsMixin:
    def import_network_capture(self):
        capture_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Import network capture",
            self.le_path.text() or QtCore.QDir.homePath(),
            "Network captures (*.har *.json *.txt);;All files (*.*)",
        )
        if not capture_path:
            return
        try:
            candidates = extract_segmented_streams_from_capture(capture_path)
        except Exception as e:
            logger.error(f"Network capture import failed: {e}")
            return QtWidgets.QMessageBox.warning(self, "Network Capture", f"Could not import capture:\n{e}")
        if not candidates:
            logger.info("Network capture import found no segmented stream candidates.")
            return QtWidgets.QMessageBox.information(
                self,
                "Network Capture",
                "No segmented stream candidates found in this capture.",
            )

        path = self.le_path.text()
        if not path:
            return QtWidgets.QMessageBox.information(self, "Application Message", "Required field (Output directory) missing.")

        queued = 0
        existing_keys = self.active_or_queued_download_keys(include_input=False)
        for candidate in candidates[:1]:
            link = candidate.first_chunk_url
            key = self.canonical_download_key(link)
            if key in existing_keys:
                continue
            if not any(str(name).lower() == "cookie" for name in candidate.headers):
                logger.info(
                    "Network capture import warning: Cookie header missing. "
                    "Sanitized HAR exports may omit the signed session data needed for protected segmented streams."
                )
            config = self.config.copy()
            config["general"] = config["general"].copy()
            config["general"]["segmented_capture_headers"] = {link: candidate.headers}
            config_signature = self.download_config_signature(config, self.dd_preset.currentText())
            item = DownloadTreeItem(self.tw, [link, "-", "", "\u23f3", "-"])
            pb = QtWidgets.QProgressBar()
            pb.setStyleSheet(progress_bar_stylesheet())
            pb.setTextVisible(False)
            self.tw.setItemWidget(item, 2, pb)
            [item.setTextAlignment(i, QtCore.Qt.AlignmentFlag.AlignCenter) for i in range(self.tw.columnCount())]
            item.setData(0, ItemRoles.IdRole, self.index)
            item.setData(0, ItemRoles.LinkRole, link)
            item.setData(0, ItemRoles.PathRole, path)
            item.setData(0, ItemRoles.PresetRole, self.dd_preset.currentText())
            item.setData(0, ItemRoles.ConfigRole, config)
            item.setData(0, ItemRoles.ConfigSignatureRole, config_signature)
            worker = self.create_download_worker(item, config, link, path, self.dd_preset.currentText())
            kind = "manifest" if candidate.quality == "manifest" else f"{candidate.quality} segmented stream"
            logger.info(
                f"Network capture import queued {kind} "
                f"for selected id {candidate.asset_id}."
            )
            logger.info(f"Queued download ({self.index}) added {link}")
            self.queue_worker(self.index, worker, autostart=True)
            existing_keys.add(key)
            self.index += 1
            queued += 1
        if queued:
            if self.dependencies_ready:
                self.schedule_pending_downloads()
            else:
                logger.info("Dependency checks still running; capture import queued download(s) will start when checks finish.")
        else:
            logger.info("Network capture import found only duplicate stream candidates.")

    def button_path(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self,
            "Select a folder",
            self.le_path.text() or QtCore.QDir.homePath(),
            QtWidgets.QFileDialog.Option.ShowDirsOnly,
        )

        if path:
            self.le_path.setText(path)

    def button_add(self):
        missing = []
        preset = self.dd_preset.currentText()
        links = self.te_link.toPlainText().strip()
        path = self.le_path.text()

        if self.is_instagram_source_blob(links):
            logger.info("Instagram page source was pasted. Browser cookies are required for private Instagram media.")
            return QtWidgets.QMessageBox.warning(
                self,
                "Instagram Cookies Required",
                "Instagram page source import has been removed. Import browser cookies and queue the Instagram URL instead.",
            )

        queued_links = self.extract_input_urls(links)
        if not queued_links:
            missing.append("URL")
        if not path:
            missing.append("Output directory")

        if missing:
            missing_fields = ", ".join(missing)
            return QtWidgets.QMessageBox.information(
                self,
                "Application Message",
                f"Required field{'s' if len(missing) > 1 else ''} ({missing_fields}) missing.",
            )

        existing_keys = self.active_or_queued_download_keys(include_input=False)
        seen_keys = set()
        queued_count = 0
        youtube_context_id = None
        for candidate in queued_links:
            if video_id := self.youtube_video_id_from_url(candidate):
                youtube_context_id = video_id
                break

        for link in queued_links:
            if self.is_internal_log_url(link):
                continue
            if self.is_page_chrome_url(link):
                continue
            if self.block_razorbeam_site_url(link):
                continue
            key = self.canonical_download_key(link)
            if key in seen_keys or key in existing_keys:
                self.log_duplicate_youtube_skip(link)
                continue
            if self.is_blacklisted_url(link):
                continue
            if self.is_restricted_site_link(link):
                self.show_restricted_site_block_dialog()
                logger.info(f"Blocked restricted-site download: {link}")
                continue
            config = self.config
            if self.is_youtube_thumbnail_url(link) and youtube_context_id:
                config = config.copy()
                config["general"] = config["general"].copy()
                config["general"]["direct_youtube_thumbnail_video_id"] = youtube_context_id
            if self.is_booru_link(link):
                config = self.prepare_booru_config(link)
                if config is None:
                    logger.info(f"Cancelled booru operation: {link}")
                    continue
            if self.is_4chan_thread_link(link):
                media_choice = self.ask_4chan_thread_mode()
                if media_choice is None:
                    logger.info(f"Cancelled 4chan thread operation: {link}")
                    continue
                config = config.copy()
                config["general"] = config["general"].copy()
                config["general"]["4chan_thread_media"] = media_choice
            config_signature = self.download_config_signature(config, preset)
            if self.completed_download_blocks_requeue(key, config_signature):
                self.log_duplicate_youtube_skip(link)
                continue
            seen_keys.add(key)
            item = DownloadTreeItem(
                self.tw, [link, "-", "", "⏳", "-", "-"]
            )
            pb = QtWidgets.QProgressBar()
            pb.setStyleSheet(progress_bar_stylesheet())
            pb.setTextVisible(False)
            self.tw.setItemWidget(item, 2, pb)
            [
                item.setTextAlignment(i, QtCore.Qt.AlignmentFlag.AlignCenter)
                for i in range(self.tw.columnCount())
            ]
            item.setData(0, ItemRoles.IdRole, self.index)
            item.setData(0, ItemRoles.LinkRole, link)
            item.setData(0, ItemRoles.PathRole, path)
            item.setData(0, ItemRoles.PresetRole, preset)
            item.setData(0, ItemRoles.ConfigRole, config)
            item.setData(0, ItemRoles.ConfigSignatureRole, config_signature)

            worker = self.create_download_worker(item, config, link, path, preset)
            if self.cb_autostart.isChecked():
                logger.info(f"Queued download ({self.index}) added {link}")
                self.queue_worker(self.index, worker, autostart=True)
            else:
                self.queue_worker(self.index, worker, autostart=False)
                logger.info(f"Queued download ({self.index}) added {link}")
            existing_keys.add(key)
            self.index += 1
            queued_count += 1
        return queued_count

    def button_clear(self):
        self.delete_selected_items()

    def button_download(self):
        queued_count = None
        has_input_text = bool(self.te_link.toPlainText().strip())
        if has_input_text:
            queued_count = self.button_add()

        if not self.dependencies_ready:
            if queued_count:
                logger.info("Dependency checks still running; queued download(s) will start when checks finish.")
            return

        if not self.to_dl:
            if self.workers:
                return
            if has_input_text and queued_count == 0:
                return
            return QtWidgets.QMessageBox.information(
                self,
                "Application Message",
                "Unable to download because there are no links in the list.",
            )

        self.schedule_pending_downloads()
