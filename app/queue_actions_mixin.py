from __future__ import annotations

import logging
import os

from PySide6 import QtCore, QtWidgets
from app_ui_builder import DownloadTreeItem
from color_theme import progress_bar_stylesheet

from utils import ROOT, ItemRoles, save_toml

logger = logging.getLogger(__name__)


def normalized_output_directory(path: str) -> str:
    value = str(path or "").strip()
    return os.path.normpath(value).replace("/", "\\") if value else ""


def _output_directory_identity(path: str) -> str:
    return normalized_output_directory(path).casefold()


def updated_output_directory_history(history, path: str, limit: int = 10) -> list[str]:
    entries = history if isinstance(history, (list, tuple)) else ()
    value = normalized_output_directory(path)
    result = [value] if value else []
    seen = {_output_directory_identity(value)} if value else set()
    for entry in entries:
        entry = normalized_output_directory(entry)
        key = _output_directory_identity(entry)
        if not key or key in seen:
            continue
        result.append(entry)
        seen.add(key)
        if len(result) >= limit:
            break
    return result


def removed_output_directory_history(history, path: str) -> list[str]:
    entries = history if isinstance(history, (list, tuple)) else ()
    wanted = _output_directory_identity(path)
    return [
        entry
        for raw_entry in entries
        if (entry := normalized_output_directory(raw_entry))
        and _output_directory_identity(entry) != wanted
    ][:10]


class QueueActionsMixin:
    def remember_output_directory(self, path: str) -> None:
        general = self.config.setdefault("general", {})
        path = normalized_output_directory(path)
        if path:
            general["path"] = path
            if self.le_path.text() != path:
                self.le_path.setText(path)
        general["output_directory_history"] = updated_output_directory_history(
            general.get("output_directory_history", []),
            path,
        )
        self.refresh_output_directory_history_menu()

    def refresh_output_directory_history_menu(self) -> None:
        menu = self.output_directory_history_menu
        menu.clear()
        history = self.config.get("general", {}).get("output_directory_history", [])
        for path in history[:10] if isinstance(history, list) else ():
            action = menu.addAction(str(path))
            action.setData(str(path))
            action.setToolTip(str(path))
            action.triggered.connect(
                lambda _checked=False, selected=str(path): self.select_output_directory_history(
                    selected
                )
            )
        self.pb_path_history.setEnabled(bool(menu.actions()))

    def show_output_directory_history_context_menu(self, position) -> None:
        source_action = self.output_directory_history_menu.actionAt(position)
        if source_action is None:
            return
        path = str(source_action.data() or source_action.text())
        context_menu = QtWidgets.QMenu(self.output_directory_history_menu)
        delete_action = context_menu.addAction("Delete")
        chosen_action = context_menu.exec(
            self.output_directory_history_menu.mapToGlobal(position)
        )
        if chosen_action is delete_action:
            self.remove_output_directory_history_entry(path)

    def remove_output_directory_history_entry(self, path: str) -> None:
        general = self.config.setdefault("general", {})
        general["output_directory_history"] = removed_output_directory_history(
            general.get("output_directory_history", []),
            path,
        )
        save_toml(ROOT / "config.toml", self.config)
        self.refresh_output_directory_history_menu()

    def commit_output_directory(self) -> None:
        path = normalized_output_directory(self.le_path.text())
        if not path:
            return
        self.le_path.setText(path)
        self.config.setdefault("general", {})["path"] = path
        self.remember_output_directory(path)
        save_toml(ROOT / "config.toml", self.config)

    def select_output_directory_history(self, path: str) -> None:
        self.le_path.setText(path)
        self.commit_output_directory()

    def button_path(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            self,
            "Select a folder",
            self.le_path.text() or QtCore.QDir.homePath(),
            QtWidgets.QFileDialog.Option.ShowDirsOnly,
        )

        if path:
            self.le_path.setText(path)
            self.commit_output_directory()

    def button_add(self):
        missing = []
        preset = self.dd_preset.currentText()
        links = self.te_link.toPlainText().strip()
        path = self.le_path.text()
        if path:
            self.commit_output_directory()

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
            if self.is_archive_catalog_link(link):
                config = self.prepare_archive_config(link)
                if config is None:
                    logger.info(f"Cancelled Archive.org selection: {link}")
                    continue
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
