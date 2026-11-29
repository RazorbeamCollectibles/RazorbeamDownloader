from __future__ import annotations

import logging

from PySide6 import QtCore, QtWidgets
from color_theme import ui_color

from booru import is_booru_batch_url, is_booru_url
from fourchan import is_thread_url as is_4chan_thread_url
from ui.option_widgets import CollapsibleSection, NoWheelComboBox
from utils import ItemRoles

logger = logging.getLogger(__name__)


def cookies_required_dialog_cls():
    from ui.dialogs import CookiesRequiredDialog

    return CookiesRequiredDialog


class SiteDialogsMixin:
    def handle_cookies_required(self, item, link, site_name):
        item.setData(0, ItemRoles.CookiePromptedRole, True)
        waiting = getattr(self, "_cookie_import_waiting", None)
        if waiting is None:
            waiting = self._cookie_import_waiting = []
        if not any(entry[0] is item for entry in waiting):
            waiting.append((item, site_name))
        if getattr(self, "_cookie_import_active", False):
            return

        def resume_waiting(browser):
            pending = list(self._cookie_import_waiting)
            self._cookie_import_waiting.clear()
            self._cookie_import_active = False
            self._cookie_import_session_browser = browser
            for pending_item, pending_site in pending:
                try:
                    config = (pending_item.data(0, ItemRoles.ConfigRole) or self.config).copy()
                    config["general"] = config["general"].copy()
                    config["general"]["cookies"] = browser
                    pending_item.setData(0, ItemRoles.ConfigRole, config)
                    pending_item.setData(0, ItemRoles.CookieRetryAllowedRole, True)
                    logger.info(f"Using imported {browser} cookies. Retrying {pending_site} download.")
                    self.retry_download_item(pending_item)
                except RuntimeError:
                    continue  # Row may have been deleted during the import.

        def reset_waiting():
            pending = list(self._cookie_import_waiting)
            self._cookie_import_waiting.clear()
            self._cookie_import_active = False
            for pending_item, _ in pending:
                try:
                    pending_item.setData(0, ItemRoles.CookiePromptedRole, False)
                    pending_item.setData(0, ItemRoles.CookieRetryAllowedRole, False)
                except RuntimeError:
                    continue

        imported = getattr(self, "_cookie_import_session_browser", None)
        if imported:
            resume_waiting(imported)
            return
        self._cookie_import_active = True
        dialog = cookies_required_dialog_cls()(self, site_name)
        current_browser = self.config["general"].get("cookies", "None")
        index = dialog.browser.findData(current_browser)
        if index >= 0:
            dialog.browser.setCurrentIndex(index)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            reset_waiting()
            logger.info(f"{site_name} cookie import cancelled.")
            return

        browser = dialog.selected_browser()
        self.config["general"]["cookies"] = browser
        self.set_cookie_combo_value(browser)
        item.setData(0, ItemRoles.CookieRetryAllowedRole, True)
        config = item.data(0, ItemRoles.ConfigRole) or self.config
        config = config.copy()
        config["general"] = config["general"].copy()
        config["general"]["cookies"] = browser
        item.setData(0, ItemRoles.ConfigRole, config)

        def retry_after_import():
            resume_waiting(browser)

        def reset_failed_import():
            reset_waiting()

        self.test_cookie(browser, on_success=retry_after_import, on_failure=reset_failed_import)

    def is_4chan_thread_link(self, link):
        return is_4chan_thread_url(link)

    def is_booru_link(self, link):
        return is_booru_url(link)

    def is_archive_catalog_link(self, link):
        from archive_org import is_archive_catalog_url

        return is_archive_catalog_url(link)

    def prepare_archive_config(self, link):
        from ui.archive_dialog import ArchiveSelectionDialog

        pending = getattr(self, "_prepared_archive_catalog_config", None)
        if pending and pending[0] == link:
            self._prepared_archive_catalog_config = None
            return pending[1]

        dialog = ArchiveSelectionDialog(
            link,
            self.config.get("general", {}).get("filesize_format", "binary"),
            self,
        )
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return None
        selected_files = dialog.selected_files()
        if not selected_files:
            return None

        config = self.config.copy()
        config["general"] = self.config["general"].copy()
        config["general"]["archive_selected_files"] = selected_files
        config["general"]["archive_catalog_mode"] = dialog.catalog_mode
        return config

    def on_catalog_enabled_toggled(self, checked: bool) -> None:
        from catalog import ensure_catalog_config, has_catalogs

        ensure_catalog_config(self.config)["enabled"] = bool(checked)
        self.pb_catalog.setVisible(bool(checked and has_catalogs()))
        self.save_config()

    def on_catalog_blur_sensitive_default_toggled(self, checked: bool) -> None:
        from catalog import ensure_catalog_config

        ensure_catalog_config(self.config)["blur_sensitive_entries_by_default"] = bool(checked)
        self.save_config()

    def on_catalog_double_click_full_post_toggled(self, checked: bool) -> None:
        from catalog import ensure_catalog_config

        ensure_catalog_config(self.config)["double_click_social_full_post"] = bool(checked)
        self.save_config()

    def on_catalog_platform_toggled(self, platform: str, checked: bool) -> None:
        from catalog import ensure_catalog_config

        ensure_catalog_config(self.config)["platforms"][platform] = bool(checked)
        self.save_config()

    def refresh_catalog_option_sections(self) -> None:
        from catalog import available_platforms, ensure_catalog_config

        while self.catalog_platforms_layout.count():
            item = self.catalog_platforms_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.catalog_platform_controls = {}
        platform_settings = ensure_catalog_config(self.config)["platforms"]
        for platform, label in available_platforms():
            section = CollapsibleSection(label)
            checkbox = QtWidgets.QCheckBox(f"Enable {label} cataloging")
            checkbox.setChecked(bool(platform_settings.get(platform, True)))
            checkbox.toggled.connect(
                lambda checked, platform=platform: self.on_catalog_platform_toggled(platform, checked)
            )
            section.content_layout.addWidget(checkbox)
            self.catalog_platforms_layout.addWidget(section)
            self.catalog_platform_controls[platform] = checkbox

    def catalog_became_available(self) -> None:
        if not self.cb_enable_catalog.isChecked():
            self.cb_enable_catalog.setChecked(True)
        self.pb_catalog.setVisible(True)
        self.refresh_catalog_option_sections()
        self.save_config()

    def catalog_contents_changed(self) -> None:
        from catalog import ensure_catalog_config, has_catalogs

        enabled = bool(ensure_catalog_config(self.config).get("enabled"))
        self.pb_catalog.setVisible(bool(enabled and has_catalogs()))
        self.refresh_catalog_option_sections()

    def archive_catalog_became_available(self) -> None:
        self.catalog_became_available()

    def open_catalog(self) -> None:
        from ui.catalog_dialog import CatalogDialog

        library = CatalogDialog(
            self.config,
            self.config.get("general", {}).get("filesize_format", "binary"),
            self,
        )
        def queue_selection(
            selected_urls: list[str],
            selected_files: list[dict],
            selected_source_url: str,
            catalog_mode: str,
        ) -> None:
            if selected_urls:
                original_text = self.te_link.toPlainText()
                try:
                    self.te_link.setPlainText("\n".join(selected_urls))
                    self.button_add()
                finally:
                    self.te_link.setPlainText(original_text)
                return
            if not selected_files or not selected_source_url:
                return
            config = self.config.copy()
            config["general"] = self.config["general"].copy()
            config["general"]["archive_selected_files"] = selected_files
            config["general"]["archive_catalog_mode"] = catalog_mode
            self._prepared_archive_catalog_config = (selected_source_url, config)
            original_text = self.te_link.toPlainText()
            try:
                self.te_link.setPlainText(selected_source_url)
                self.button_add()
            finally:
                self.te_link.setPlainText(original_text)

        library.selection_requested.connect(queue_selection)
        library.exec()

    def host_from_codes(self, *codes):
        return "".join(chr(code) for code in codes)

    def is_restricted_site_link(self, link):
        try:
            from urllib.parse import urlparse
            host = urlparse(link).netloc.lower()
            restricted_hosts = (
                self.host_from_codes(115, 97, 110, 107, 97, 107, 117, 99, 111, 109, 112, 108, 101, 120, 46, 99, 111, 109),
                self.host_from_codes(115, 97, 110, 107, 97, 107, 117, 46, 97, 112, 112),
                self.host_from_codes(99, 104, 97, 110, 46, 115, 97, 110, 107, 97, 107, 117, 99, 111, 109, 112, 108, 101, 120, 46, 99, 111, 109),
            )
            return any(part in host for part in restricted_hosts)
        except Exception:
            return False

    def prepare_booru_config(self, link):
        media_choice = (
            self.confirm_large_booru_download(link)
            if is_booru_batch_url(link)
            else (self.dd_booru_download_option.currentData() or "all")
        )
        if not media_choice:
            return None
        config = self.config.copy()
        config["general"] = self.config["general"].copy()
        config["general"]["booru_thread_media"] = media_choice
        return config

    def confirm_large_booru_download(self, link):
        configured_choice = self.dd_booru_download_option.currentData() or ""
        if configured_choice not in ("images", "videos", "all"):
            configured_choice = ""
        if self.suppress_booru_warning:
            return configured_choice or "all"

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Large Download Warning")
        layout = QtWidgets.QVBoxLayout(dialog)
        label = QtWidgets.QLabel("Warning! This may be a very large download! Are you sure you know what you're doing?")
        label.setWordWrap(True)
        layout.addWidget(label)

        selected = {"value": configured_choice or "all"}
        if not configured_choice:
            choice_row = QtWidgets.QHBoxLayout()
            choice_row.addWidget(QtWidgets.QLabel("Download option"))
            media_choice = NoWheelComboBox()
            media_choice.addItem("Only images", "images")
            media_choice.addItem("Only videos", "videos")
            media_choice.addItem("All images and videos", "all")
            media_choice.setCurrentIndex(2)
            media_choice.currentIndexChanged.connect(
                lambda index: selected.update({"value": media_choice.itemData(index)})
            )
            choice_row.addWidget(media_choice)
            layout.addLayout(choice_row)

        action_row = QtWidgets.QHBoxLayout()
        action_row.addWidget(QtWidgets.QLabel("Action"))
        action_choice = NoWheelComboBox()
        action_choice.addItem("Start download", "start")
        action_choice.addItem("Cancel operation", "cancel")
        action_row.addWidget(action_choice)
        layout.addLayout(action_row)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch()
        apply_choice = QtWidgets.QPushButton("Apply")
        buttons.addWidget(apply_choice)
        layout.addLayout(buttons)

        suppress = QtWidgets.QCheckBox("Suppress this warning until next program launch")
        suppress_layout = QtWidgets.QHBoxLayout()
        suppress_layout.addStretch()
        suppress_layout.addWidget(suppress)
        suppress_layout.addStretch()
        layout.addLayout(suppress_layout)

        def apply_warning_choice():
            if action_choice.currentData() == "start":
                dialog.accept()
            else:
                dialog.reject()

        apply_choice.clicked.connect(apply_warning_choice)
        result = dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted
        if result and suppress.isChecked():
            self.suppress_booru_warning = True
        return selected["value"] if result else None

    def show_restricted_site_block_dialog(self):
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle("imagine using this garbage website")
        dialog.setTextFormat(QtCore.Qt.TextFormat.RichText)
        dialog.setText(f'<font color="{ui_color("restricted_text")}">>using shitkaku complex</font><br>Kill yourself you retarded faggot.')
        dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.NoButton)
        ok = dialog.addButton("Sorry for being a dipshit.", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        dialog.setDefaultButton(ok)
        dialog.setWindowFlag(QtCore.Qt.WindowType.WindowCloseButtonHint, False)
        dialog.setMinimumSize(420, 190)
        spacer = QtWidgets.QSpacerItem(
            420, 0,
            QtWidgets.QSizePolicy.Policy.Minimum,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        layout = dialog.layout()
        layout.addItem(spacer, layout.rowCount(), 0, 1, layout.columnCount())
        layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
        dialog.exec()

    def ask_4chan_thread_mode(self):
        remembered = self.config["general"].get("4chan_remembered_download_option")
        if self.config["general"].get("4chan_remember_download_option", False) and remembered in ("images", "videos", "all"):
            return remembered

        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("4chan Thread")
        layout = QtWidgets.QVBoxLayout(dialog)
        label = QtWidgets.QLabel("Would you like to download:")
        layout.addWidget(label)

        buttons = QtWidgets.QHBoxLayout()
        only_images = QtWidgets.QPushButton("Only images")
        only_videos = QtWidgets.QPushButton("Only videos")
        all_media = QtWidgets.QPushButton("All images and videos")
        cancel = QtWidgets.QPushButton("Nothing; close this, and cancel operation")
        for button in (only_images, only_videos, all_media, cancel):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        remember = QtWidgets.QCheckBox("Remember selection")
        remember_layout = QtWidgets.QHBoxLayout()
        remember_layout.addStretch()
        remember_layout.addWidget(remember)
        layout.addLayout(remember_layout)

        selected = {"value": None}

        def choose(value):
            if value is None and remember.isChecked():
                remember.setChecked(False)
                logger.info(
                    "4chan remembered download option was untoggled because Nothing cannot be remembered. "
                    "You can fix it in Options."
                )
                self.config["general"]["4chan_remember_download_option"] = False
                self.config["general"]["4chan_remembered_download_option"] = ""
                self.update_4chan_download_option_combo()
                return
            selected["value"] = value
            if remember.isChecked() and value in ("images", "videos", "all"):
                self.config["general"]["4chan_remember_download_option"] = True
                self.config["general"]["4chan_remembered_download_option"] = value
                self.update_4chan_download_option_combo()
            dialog.accept()

        only_images.clicked.connect(lambda: choose("images"))
        only_videos.clicked.connect(lambda: choose("videos"))
        all_media.clicked.connect(lambda: choose("all"))
        cancel.clicked.connect(lambda: choose(None))

        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            return selected["value"]
        return None

    def update_4chan_download_option_combo(self):
        if not hasattr(self, "dd_4chan_download_option"):
            return
        value = ""
        if self.config["general"].get("4chan_remember_download_option", False):
            value = self.config["general"].get("4chan_remembered_download_option", "")
        idx = self.dd_4chan_download_option.findData(value)
        if idx < 0:
            idx = 0
        old_blocked = self.dd_4chan_download_option.blockSignals(True)
        self.dd_4chan_download_option.setCurrentIndex(idx)
        self.dd_4chan_download_option.blockSignals(old_blocked)

    def on_4chan_download_option_changed(self, index):
        value = self.dd_4chan_download_option.itemData(index) or ""
        was_toggled = self.config["general"].get("4chan_remember_download_option", False)
        self.config["general"]["4chan_remember_download_option"] = bool(value)
        self.config["general"]["4chan_remembered_download_option"] = value
        self.reset_last_clipboard()
        if was_toggled and not value:
            logger.info("4chan remembered download option was untoggled. You can fix it in Options.")
