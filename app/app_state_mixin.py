from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import halted_progress_bar_stylesheet, progress_bar_stylesheet, reset_colors, sync_active_colors, ui_color
from color_schemes import ColorSchemesDialog, ensure_default_scheme
from runtime_support import BROWSE_COOKIE_BROWSER_VALUE, infer_cookie_browser_from_exe
from sponsorblock import DEFAULT_CATEGORIES as SPONSORBLOCK_DEFAULT_CATEGORIES
from tv_movies import ensure_tv_movies_config
from youtube_pipeline import ensure_youtube_config
from subtitle_options import ASK_SUBTITLE_LANGUAGE, set_subtitle_language_combo
from utils import COOKIES_DIR, RESOURCE_ROOT, ROOT, ItemRoles, TreeColumn, ensure_python_deps_path, load_toml, save_toml, saved_file_identity

logger = logging.getLogger(__name__)


def _waterfox_profile_path() -> Path | None:
    profiles_dir = Path(os.environ.get("APPDATA", "")) / "Waterfox" / "Profiles"
    if not profiles_dir.is_dir():
        return None
    profiles = [path for path in profiles_dir.iterdir() if path.is_dir() and (path / "cookies.sqlite").is_file()]
    if not profiles:
        return None
    profiles.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return profiles[0]


class CookieTesterSignals(QtCore.QObject):
    completed = QtCore.Signal(bool)


class AppStateMixin:
    def toggle_ontop(self, checked):
        self.setEnabled(True)
        if sys.platform.startswith("win"):
            try:
                import ctypes
                from ctypes import wintypes
                hwnd_topmost = -1
                hwnd_notopmost = -2
                swp_nosize = 0x0001
                swp_nomove = 0x0002
                swp_noactivate = 0x0010
                swp_showwindow = 0x0040
                set_window_pos = ctypes.windll.user32.SetWindowPos
                set_window_pos.argtypes = [
                    wintypes.HWND,
                    wintypes.HWND,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_uint,
                ]
                set_window_pos.restype = wintypes.BOOL
                flags = swp_nomove | swp_nosize | swp_showwindow
                if not checked:
                    flags |= swp_noactivate
                ok = set_window_pos(
                    int(self.winId()),
                    hwnd_topmost if checked else hwnd_notopmost,
                    0,
                    0,
                    0,
                    0,
                    flags,
                )
                if not ok:
                    raise ctypes.WinError(ctypes.get_last_error())
                if checked:
                    self.show()
                    self.raise_()
                    self.activateWindow()
                return
            except Exception as e:
                logger.warning(f"Native always-on-top toggle failed: {e}")
        self.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()
        if checked:
            self.raise_()
            self.activateWindow()

    def restore_window_controls(self):
        self.setEnabled(True)
        self.toggle_ontop(self.cb_ontop.isChecked())

    def save_config(self):
        self.remember_output_directory(self.le_path.text())
        self.config["general"]["experimental_intro_trim"] = self.cb_experimental_intro_trim.isChecked()
        self.config["general"]["experimental_intro_trim_margin_ms"] = (
            self.dd_experimental_intro_trim_margin.currentData() or 500
        )
        self.config["general"]["current_preset"] = self.dd_preset.currentIndex()
        self.config["general"]["path"] = self.le_path.text()
        self.config["general"]["autostart"] = self.cb_autostart.isChecked()
        self.config["general"]["batch_download_folders"] = self.cb_batch_download_folders.isChecked()
        self.config["general"]["extract_clipboard_urls"] = self.cb_extract_clipboard_urls.isChecked()
        self.config["general"]["shutdown_after"] = self.cb_shutdown.isChecked()
        self.config["general"]["run_on_startup"] = self.cb_run_on_startup.isChecked()
        from catalog import ensure_catalog_config

        catalog = ensure_catalog_config(self.config)
        catalog["enabled"] = self.cb_enable_catalog.isChecked()
        catalog["blur_sensitive_entries_by_default"] = (
            self.cb_catalog_blur_sensitive_default.isChecked()
        )
        catalog["double_click_social_full_post"] = (
            self.cb_catalog_double_click_full_post.isChecked()
        )
        self.config["general"].pop("show_archive_org_catalog_shortcut", None)
        self.config["general"]["article_dark_mode"] = self.cb_article_dark_mode.isChecked()
        self.config["general"]["article_embed_social_media"] = self.cb_article_embed_social_media.isChecked()
        self.config["general"]["article_download_social_media"] = self.cb_article_download_social_media.isChecked()
        self.config["general"]["suno_watermark"] = self.cb_suno_watermark.isChecked()
        self.config["general"]["suno_skip_ai_art"] = self.cb_suno_skip_ai_art.isChecked()
        self.config["general"]["suno_retry_songs"] = self.cb_suno_retry_songs.isChecked()
        self.config["general"]["suno_double_click_play"] = self.cb_suno_double_click_play.isChecked()
        self.config["general"].pop("article_embed_twitter_media", None)
        self.config["general"].pop("article_download_twitter_media", None)
        self.config["general"]["suppress_article_oversize_warning"] = (
            self.cb_suppress_article_oversize_warning.isChecked()
        )
        self.config["general"]["suppress_article_count_warning"] = (
            self.cb_suppress_article_count_warning.isChecked()
        )
        remember_window_position = self.cb_remember_window_position.isChecked()
        self.config["general"]["remember_window_position"] = remember_window_position
        if remember_window_position:
            rect = self.geometry()
            self.config["general"]["geometry"] = [rect.x(), rect.y(), rect.width(), rect.height()]
        else:
            self.config["general"]["geometry"] = []
        self.config["general"]["always_ontop"] = self.cb_ontop.isChecked()
        self.config["general"]["font_size_mode"] = self.dd_font_size.currentIndex()
        self.config["general"]["filesize_format"] = self.dd_filesize_format.currentData() or "binary"
        self.config["general"]["default_sleep_seconds"] = float(self.sb_default_sleep.value())
        self.config["general"]["utc_filenames_only"] = self.cb_utc_filename.isChecked()
        self.config["general"]["instagram_social_filename"] = self.cb_instagram_social_filename.isChecked()
        self.config["general"]["twitter_social_filename"] = self.cb_twitter_social_filename.isChecked()
        self.config["general"]["sadpanda_disable_date"] = self.cb_sadpanda_disable_date.isChecked()
        self.config["general"]["archive_org_disable_date"] = self.cb_archive_org_disable_date.isChecked()
        self.config["general"]["filename_character_limit"] = max(25, min(180, int(self.sb_filename_character_limit.value())))
        self.config["general"]["4chan_only_filename"] = self.cb_4chan_filename.isChecked()
        self.config["general"]["4chan_utc_filenames"] = self.cb_4chan_utc_filename.isChecked()
        self.config["general"]["4chan_print_date"] = self.cb_4chan_print_date.isChecked()
        self.config["general"]["4chan_remember_download_option"] = self.config["general"].get("4chan_remember_download_option", False)
        self.config["general"]["4chan_remembered_download_option"] = self.config["general"].get("4chan_remembered_download_option", "")
        self.config["general"]["booru_md5_filename"] = self.cb_booru_md5_filename.isChecked()
        self.config["general"]["booru_utc_filenames"] = self.cb_booru_utc_filename.isChecked()
        self.config["general"]["booru_print_date"] = self.cb_booru_print_date.isChecked()
        self.config["general"]["booru_download_option"] = self.dd_booru_download_option.currentData() or ""
        self.config["general"]["pull_cookies_on_launch"] = self.cb_pull_cookies.isChecked()
        self.config["general"]["use_today_date"] = self.rb_today.isChecked()
        self.config["general"]["youtube_timestamp_thumbnail"] = self.cb_youtube_timestamp_thumbnail.isChecked()
        self.config["general"]["youtube_thumbnail_option"] = self.dd_youtube_thumbnail.currentData() or "uploader"
        sponsor_mode = self.dd_sponsorblock.currentData() or "disabled"
        self.config["general"]["sponsorblock_mode"] = sponsor_mode
        self.config["general"]["sponsorblock_disabled"] = sponsor_mode == "disabled"
        self.config["general"]["sponsorblock_chapters"] = sponsor_mode == "chapters"
        self.config["general"]["sponsorblock_remove"] = sponsor_mode == "remove"
        self.config["general"]["sponsorblock_categories"] = self.selected_sponsorblock_categories()
        self.config["general"]["cookies"] = self.dd_cookies.currentData() or "None"
        self.config["general"]["filename_format"] = self.dd_filename.currentIndex()
        self.config["general"]["date_format"] = self.dd_date.currentIndex()
        self.config["general"]["col_ratios"] = self.current_column_ratios()
        self.config["general"]["last_browser_dir"] = self.last_browser_dir
        tv_movies = ensure_tv_movies_config(self.config)
        tv_movies["episode_detection"] = self.cb_episode_detection.isChecked()
        tv_movies["retrieve_subtitles"] = self.cb_retrieve_subtitles.isChecked()
        tv_movies["subtitle_language"] = (
            self.dd_tv_movie_subtitle_language.currentData() or ASK_SUBTITLE_LANGUAGE
        )
        youtube = ensure_youtube_config(self.config)
        youtube["download_full_playlist_from_url"] = self.cb_youtube_download_full_playlist.isChecked()
        youtube["retrieve_subtitles"] = self.cb_youtube_retrieve_subtitles.isChecked()
        youtube["subtitle_language"] = (
            self.dd_youtube_subtitle_language.currentData() or ASK_SUBTITLE_LANGUAGE
        )
        save_toml(ROOT / "config.toml", self.config)

    def update_color_controls(self):
        for section, controls in self.color_controls.items():
            for key, control in controls.items():
                control.set_color(self.config["colors"][section][key], emit=False)

    def on_youtube_retrieve_subtitles_toggled(self, checked: bool) -> None:
        table = ensure_youtube_config(self.config)
        table["retrieve_subtitles"] = bool(checked)
        save_toml(ROOT / "config.toml", self.config)
        self.reset_last_clipboard()

    def on_youtube_download_full_playlist_toggled(self, checked: bool) -> None:
        table = ensure_youtube_config(self.config)
        table["download_full_playlist_from_url"] = bool(checked)
        save_toml(ROOT / "config.toml", self.config)
        self.reset_last_clipboard()

    def on_youtube_subtitle_language_changed(self, _index: int = -1) -> None:
        table = ensure_youtube_config(self.config)
        table["subtitle_language"] = (
            self.dd_youtube_subtitle_language.currentData() or ASK_SUBTITLE_LANGUAGE
        )
        save_toml(ROOT / "config.toml", self.config)
        self.reset_last_clipboard()

    def on_color_changed(self, section, key, value):
        self.config["colors"][section][key] = value
        sync_active_colors(self.config)
        self.apply_color_theme()
        save_toml(ROOT / "config.toml", self.config)

    def reset_color_section(self, section=None):
        reset_colors(self.config, section)
        self.update_color_controls()
        self.apply_color_theme()
        save_toml(ROOT / "config.toml", self.config)

    def open_color_schemes_dialog(self):
        ColorSchemesDialog(self).exec()

    def force_quit(self):
        workers_stopped = True
        try:
            workers_stopped = self._stop_active_downloads_for_shutdown()
            self.save_config()
        finally:
            if workers_stopped:
                QtWidgets.QApplication.quit()
            else:
                logger.error("Download workers did not release during forced shutdown. Terminating process.")
                os._exit(0)

    def _stop_active_downloads_for_shutdown(self):
        workers = list(getattr(self, "workers", {}).values()) + list(getattr(self, "to_dl", {}).values())
        workers = list(dict.fromkeys(workers))
        for worker in workers:
            try:
                worker.stop()
            except Exception:
                logger.exception("Failed to stop download worker during shutdown")
        thread_pool = getattr(self, "thread_pool", None)
        if thread_pool is not None:
            stopped = thread_pool.waitForDone(5000)
        else:
            stopped = True
        for worker in workers:
            try:
                worker._cleanup_partial_files()
            except Exception:
                logger.exception("Failed to clean partial download during shutdown")
        return stopped

    def on_font_size_changed(self, index):
        self.config["general"]["font_size_mode"] = index
        self.apply_font_size(index)
        self.reset_last_clipboard()

    def apply_font_size(self, index):
        offsets = {0: 0, 1: 2, 2: 4, 3: 10}
        font = QtGui.QFont(self.centralwidget.font())
        font.setPointSize(max(6, self.base_app_font_size + offsets.get(index, 0)))
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.setFont(font)
        self.setFont(font)
        self.centralwidget.setFont(font)
        for widget in self.findChildren(QtWidgets.QWidget):
            if widget is self.log_widget or self.log_widget.isAncestorOf(widget):
                continue
            widget.setFont(font)
        self.update_output_directory_history_button_size()
        self.update_bottom_action_button_sizes()
        self.log_widget.setFont(QtGui.QFont("Consolas", self.log_font_size))
        QtCore.QTimer.singleShot(0, self.apply_column_ratios)

    def update_output_directory_history_button_size(self):
        button = getattr(self, "pb_path_history", None)
        browse = getattr(self, "pb_path", None)
        if button is None or browse is None:
            return

        browse.ensurePolished()
        button.ensurePolished()
        if not button.property("rbHistoryIconCropped"):
            pixmap = button.icon().pixmap(button.iconSize())
            if not pixmap.isNull():
                mask = pixmap.mask()
                bounds = (
                    QtGui.QRegion(mask).boundingRect()
                    if not mask.isNull()
                    else pixmap.rect()
                )
                if bounds.isValid() and not bounds.isEmpty():
                    cropped = pixmap.copy(bounds)
                    ratio = max(1.0, float(cropped.devicePixelRatio()))
                    icon_size = QtCore.QSize(
                        max(1, round(cropped.width() / ratio)),
                        max(1, round(cropped.height() / ratio)),
                    )
                    button.setIcon(QtGui.QIcon(cropped))
                    button.setIconSize(icon_size)
            button.setProperty("rbHistoryIconCropped", True)

        browse_hint = browse.sizeHint()
        button.setFixedSize(browse_hint.height(), browse_hint.height())

    def update_bottom_action_button_sizes(self):
        buttons = getattr(self, "bottom_action_buttons", ())
        if not buttons:
            return
        width = max(128, *(button.sizeHint().width() + 18 for button in buttons))
        height = max(30, *(button.sizeHint().height() + 8 for button in buttons))
        spacer = getattr(self, "bottom_action_spacer", None)
        if spacer is not None:
            spacer.setFixedSize(1, height)
        for button in buttons:
            button.setMinimumSize(width, height)
            button.setMaximumWidth(width)
            button.setProperty("rbVisibleMinimumWidth", width)
            button.setProperty("rbVisibleMaximumWidth", width)

    def startup_registry_value_name(self):
        return "Razorbeam Downloader"

    def startup_registry_command(self):
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}" --startup'
        return f'"{sys.executable}" "{ROOT / "app.py"}" --startup'

    def set_run_on_startup(self, enabled):
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        value_name = self.startup_registry_value_name()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, self.startup_registry_command())
            else:
                try:
                    winreg.DeleteValue(key, value_name)
                except FileNotFoundError:
                    pass

    def is_run_on_startup_enabled(self):
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        value_name = self.startup_registry_value_name()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ) as key:
                winreg.QueryValueEx(key, value_name)
                return True
        except FileNotFoundError:
            return False

    def reconcile_startup_shortcut_after_first_paint(self):
        requested = self.startup_run_on_startup_requested
        if not requested:
            try:
                self.set_run_on_startup(False)
            except Exception:
                pass
            return
        if self.is_run_on_startup_enabled():
            return
        try:
            self.set_run_on_startup(True)
        except Exception as e:
            logger.error(f"Could not enable startup setting from config: {e}")
            self.config["general"]["run_on_startup"] = False
            self.cb_run_on_startup.blockSignals(True)
            self.cb_run_on_startup.setChecked(False)
            self.cb_run_on_startup.blockSignals(False)

    def on_run_on_startup_toggled(self, checked):
        try:
            self.set_run_on_startup(checked)
        except Exception as e:
            logger.error(f"Could not update startup setting: {e}")
            self.cb_run_on_startup.blockSignals(True)
            self.cb_run_on_startup.setChecked(not checked)
            self.cb_run_on_startup.blockSignals(False)
            return
        self.config["general"]["run_on_startup"] = checked
        self.reset_last_clipboard()
        logger.info(f"Run program on startup {'enabled' if checked else 'disabled'}.")

    def site_blacklist(self):
        values = self.config["general"].get("site_blacklist", [])
        if not isinstance(values, list):
            values = []
        return [str(value).strip() for value in values if str(value).strip()]

    def blacklisted_pattern_for(self, link):
        lowered = link.lower()
        try:
            from urllib.parse import urlparse
            parsed = urlparse(link)
            host = parsed.netloc.lower().split(":", 1)[0].removeprefix("www.")
            path = parsed.path.lower()
            if (
                host.startswith("maps.google.")
                or (host.startswith("google.") and path.startswith("/maps"))
                or host == "maps.app.goo.gl"
                or (host == "goo.gl" and path.startswith("/maps"))
            ):
                return "Google Maps"
        except Exception:
            if any(pattern in lowered for pattern in ("maps.google.", "google.com/maps", "goo.gl/maps")):
                return "Google Maps"
        for pattern in self.site_blacklist():
            if pattern.lower() in lowered:
                return pattern
        return None

    def is_razorbeam_site_url(self, link):
        try:
            from urllib.parse import urlparse

            parsed = urlparse(link)
            host = parsed.netloc.lower().split(":", 1)[0].removeprefix("www.")
            return host == "razorbeamcollectibles.com"
        except Exception:
            return "razorbeamcollectibles.com" in str(link).lower()

    def block_razorbeam_site_url(self, link):
        if not self.is_razorbeam_site_url(link):
            return False
        if not getattr(self, "_razorbeam_site_message_logged", False):
            logger.info("Visiting our site? Hope you like Pokégirls.")
            self._razorbeam_site_message_logged = True
        return True

    def is_blacklisted_url(self, link):
        pattern = self.blacklisted_pattern_for(link)
        if not pattern:
            return False
        logger.info(f"Blocked blacklisted URL ({pattern}): {link}")
        return True

    def set_cookie_combo_value(self, value):
        value = value or "None"
        index = self.dd_cookies.findData(value)
        if index < 0:
            index = self.dd_cookies.findData("None")
        blocked = self.dd_cookies.blockSignals(True)
        self.dd_cookies.setCurrentIndex(index if index >= 0 else 0)
        self.dd_cookies.blockSignals(blocked)

    def on_cookie_selection_changed(self, index):
        value = self.dd_cookies.itemData(index) or "None"
        if value == BROWSE_COOKIE_BROWSER_VALUE:
            self.select_cookie_browser_exe()
            return
        self.config["general"]["cookies"] = value
        self.reset_last_clipboard()
        self.test_cookie(value)

    def select_cookie_browser_exe(self):
        previous = self.config["general"].get("cookies", "None")
        initial_dir = self.config["general"].get("last_browser_dir") or str(Path.home())
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Browser Executable",
            initial_dir,
            "Executable Files (*.exe);;All files (*.*)",
        )
        if not file_path:
            self.set_cookie_combo_value(previous)
            return
        inferred = infer_cookie_browser_from_exe(file_path)
        if not inferred:
            QtWidgets.QMessageBox.warning(
                self,
                "Browser Cookies",
                "Could not identify a supported cookie backend from that executable.",
            )
            self.set_cookie_combo_value(previous)
            return
        self.last_browser_dir = os.path.dirname(file_path)
        self.config["general"]["last_browser_dir"] = self.last_browser_dir
        self.config["general"]["cookies"] = inferred
        self.set_cookie_combo_value(inferred)
        self.reset_last_clipboard()
        logger.info(f"Cookie browser selected from executable: {os.path.basename(file_path)} -> {inferred}.")
        self.test_cookie(inferred)

    def open_site_blacklist_dialog(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Site blacklist")
        dialog.resize(620, 420)
        layout = QtWidgets.QVBoxLayout(dialog)
        editor = QtWidgets.QPlainTextEdit(dialog)
        editor.setPlainText("\n".join(self.site_blacklist()))
        editor.setPlaceholderText("One URL or domain per line")
        layout.addWidget(editor)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)

        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return

        seen = set()
        cleaned = []
        for line in editor.toPlainText().splitlines():
            value = line.strip()
            key = value.lower()
            if value and key not in seen:
                cleaned.append(value)
                seen.add(key)
        self.config["general"]["site_blacklist"] = cleaned
        save_toml(ROOT / "config.toml", self.config)
        self.reset_last_clipboard()
        logger.info(f"Site blacklist updated: {len(cleaned)} entr{'y' if len(cleaned) == 1 else 'ies'}.")

    def test_cookie(self, browser, announce_ready=False, on_success=None, on_failure=None):
        self.lbl_cookie_status.setText("")
        if browser == "None":
            if announce_ready:
                self.log_ready()
            return

        class CookieTester(QtCore.QRunnable):
            def __init__(self, browser_name, label, should_announce_ready):
                super().__init__()
                self.browser_name = browser_name
                self.label = label
                self.should_announce_ready = should_announce_ready
                self.signals = CookieTesterSignals()

            def run(self):
                ensure_python_deps_path()
                from yt_dlp.cookies import extract_cookies_from_browser
                success = False
                try:
                    COOKIES_DIR.mkdir(parents=True, exist_ok=True)
                    cookie_path = COOKIES_DIR / f"{self.browser_name}.txt"
                    extractor_browser = self.browser_name
                    extractor_profile = None
                    if self.browser_name == "waterfox":
                        extractor_browser = "firefox"
                        extractor_profile = _waterfox_profile_path()
                        if extractor_profile is None:
                            raise RuntimeError("Waterfox profile with cookies.sqlite was not found.")
                    cookie_jar = extract_cookies_from_browser(
                        extractor_browser,
                        profile=str(extractor_profile) if extractor_profile else None,
                    )
                    cookie_jar.save(str(cookie_path), ignore_discard=True, ignore_expires=True)
                    QtCore.QMetaObject.invokeMethod(self.label, "setText", QtCore.Qt.ConnectionType.QueuedConnection, QtCore.Q_ARG(str, "✔"))
                    QtCore.QMetaObject.invokeMethod(self.label, "setStyleSheet", QtCore.Qt.ConnectionType.QueuedConnection, QtCore.Q_ARG(str, f"color: {ui_color('success')};"))
                    logger.info(f"Successfully extracted cookies from {self.browser_name} to {cookie_path}")
                    from exhentai_passport import sync_exhentai_passport_cookie_file

                    passport_result = sync_exhentai_passport_cookie_file(cookie_path)
                    if passport_result.changed:
                        logger.info(passport_result.message)
                    elif passport_result.status == "invalid_forum_cookies":
                        logger.info(f"ExHentai passport: {passport_result.message}")
                    if self.should_announce_ready:
                        logger.info("Razorbeam Downloader is ready for use.")
                    success = True
                except Exception as e:
                    logger.error(f"Cookie extraction failed for {self.browser_name}: {e}")
                    QtCore.QMetaObject.invokeMethod(self.label, "setText", QtCore.Qt.ConnectionType.QueuedConnection, QtCore.Q_ARG(str, "Extraction failed! Check log."))
                    QtCore.QMetaObject.invokeMethod(self.label, "setStyleSheet", QtCore.Qt.ConnectionType.QueuedConnection, QtCore.Q_ARG(str, f"color: {ui_color('error')};"))
                    if self.should_announce_ready:
                        logger.info("Razorbeam Downloader is ready for use.")
                self.signals.completed.emit(success)

        self.lbl_cookie_status.setText("Testing ⏳...")
        self.lbl_cookie_status.setStyleSheet(f"color: {ui_color('warning')};")
        tester = CookieTester(browser, self.lbl_cookie_status, announce_ready)
        if not hasattr(self, "_cookie_testers"):
            self._cookie_testers = []
        self._cookie_testers.append(tester)

        def on_completed(success):
            if tester in self._cookie_testers:
                self._cookie_testers.remove(tester)
            if success and on_success is not None:
                on_success()
            elif not success and on_failure is not None:
                on_failure()

        tester.signals.completed.connect(on_completed)
        self.thread_pool.start(tester)

    def log_ready(self):
        if not self.ready_logged:
            self.ready_logged = True
            logger.info("Razorbeam Downloader is ready for use.")

    def load_config(self):
        config_path = ROOT / "config.toml"
        template_path = RESOURCE_ROOT / "config.example.toml"

        try:
            if not config_path.exists():
                self.config = load_toml(template_path)
                save_toml(config_path, self.config)
            self.config = load_toml(config_path)
        except Exception:
            QtWidgets.QMessageBox.critical(
                self,
                "Application Message",
                "Config file error.",
            )
            logger.error("Config file error.", exc_info=True)
            QtWidgets.QApplication.exit()
            return

        update_ytdlp = self.config["general"].get("update_ytdlp")
        self.config["general"]["update_ytdlp"] = False if update_ytdlp is None else update_ytdlp
        tv_movies = ensure_tv_movies_config(self.config)
        youtube = ensure_youtube_config(self.config)
        sync_active_colors(self.config)
        ensure_default_scheme()
        self.update_color_controls()
        self.apply_color_theme()

        self.cb_experimental_intro_trim.setChecked(
            self.config["general"].get("experimental_intro_trim", False)
        )
        intro_margin = self.config["general"].get("experimental_intro_trim_margin_ms", 500)
        intro_margin_index = self.dd_experimental_intro_trim_margin.findData(intro_margin)
        self.dd_experimental_intro_trim_margin.setCurrentIndex(
            intro_margin_index if intro_margin_index >= 0 else 1
        )
        self.apply_experimental_intro_trim_state()
        self.cb_autostart.setChecked(self.config["general"].get("autostart", False))
        self.cb_batch_download_folders.setChecked(
            self.config["general"].get("batch_download_folders", False)
        )
        self.cb_extract_clipboard_urls.setChecked(self.config["general"].get("extract_clipboard_urls", False))
        self.cb_shutdown.setChecked(self.config["general"].get("shutdown_after", False))
        run_on_startup = self.config["general"].get("run_on_startup", False)
        self.startup_run_on_startup_requested = run_on_startup
        self.cb_run_on_startup.setChecked(run_on_startup)
        from catalog import ensure_catalog_config, has_catalogs

        raw_catalog = self.config.get("catalog")
        had_catalog_enabled = isinstance(raw_catalog, dict) and "enabled" in raw_catalog
        legacy_catalog_enabled = bool(
            self.config["general"].pop("show_archive_org_catalog_shortcut", False)
        )
        catalog = ensure_catalog_config(self.config)
        if not had_catalog_enabled and (legacy_catalog_enabled or has_catalogs()):
            catalog["enabled"] = True
        self.cb_enable_catalog.setChecked(bool(catalog.get("enabled")))
        self.cb_catalog_blur_sensitive_default.setChecked(
            bool(catalog.get("blur_sensitive_entries_by_default", False))
        )
        self.cb_catalog_double_click_full_post.setChecked(
            bool(catalog.get("double_click_social_full_post", True))
        )
        self.pb_catalog.setVisible(bool(catalog.get("enabled") and has_catalogs()))
        self.refresh_catalog_option_sections()
        self.cb_episode_detection.setChecked(bool(tv_movies.get("episode_detection", False)))
        self.cb_retrieve_subtitles.setChecked(bool(tv_movies.get("retrieve_subtitles", False)))
        set_subtitle_language_combo(
            self.dd_tv_movie_subtitle_language,
            str(tv_movies.get("subtitle_language") or ASK_SUBTITLE_LANGUAGE),
        )
        self.cb_youtube_retrieve_subtitles.setChecked(
            bool(youtube.get("retrieve_subtitles", False))
        )
        self.cb_youtube_download_full_playlist.setChecked(
            bool(youtube.get("download_full_playlist_from_url", False))
        )
        set_subtitle_language_combo(
            self.dd_youtube_subtitle_language,
            str(youtube.get("subtitle_language") or ASK_SUBTITLE_LANGUAGE),
        )
        self.tv_movie_filename_options.refresh_from_config()
        self.sync_episode_detection_controls()
        self.cb_article_dark_mode.setChecked(self.config["general"].get("article_dark_mode", False))
        self.cb_article_embed_social_media.setChecked(
            self.config["general"].get(
                "article_embed_social_media",
                self.config["general"].get("article_embed_twitter_media", False),
            )
        )
        self.cb_article_download_social_media.setChecked(
            self.config["general"].get(
                "article_download_social_media",
                self.config["general"].get("article_download_twitter_media", False),
            )
        )
        self.update_bounded_article_content_labels()
        self.cb_suno_watermark.setChecked(
            self.config["general"].get("suno_watermark", True)
        )
        self.cb_suno_skip_ai_art.setChecked(
            self.config["general"].get("suno_skip_ai_art", False)
        )
        self.cb_suno_double_click_play.setChecked(
            self.config["general"].get("suno_double_click_play", False)
        )
        self.cb_suno_retry_songs.setChecked(
            self.config["general"].get("suno_retry_songs", False)
        )
        self.cb_suppress_article_oversize_warning.setChecked(
            self.config["general"].get("suppress_article_oversize_warning", False)
        )
        self.cb_suppress_article_count_warning.setChecked(
            self.config["general"].get("suppress_article_count_warning", False)
        )

        self.dd_preset.addItems(self.config["presets"].keys())
        self.dd_preset.setCurrentIndex(self.config["general"].get("current_preset", 0))

        self.cb_ontop.setChecked(self.config["general"].get("always_ontop", False))
        self.cb_remember_window_position.setChecked(self.config["general"].get("remember_window_position", False))
        font_size_mode = max(0, min(3, self.config["general"].get("font_size_mode", 0)))
        self.dd_font_size.setCurrentIndex(font_size_mode)
        self.apply_font_size(font_size_mode)
        filesize_format = self.config["general"].get("filesize_format", "binary")
        filesize_idx = self.dd_filesize_format.findData(filesize_format)
        self.dd_filesize_format.setCurrentIndex(filesize_idx if filesize_idx >= 0 else 0)
        self.sb_default_sleep.setValue(float(self.config["general"].get("default_sleep_seconds", 1.25) or 0.0))
        self.cb_utc_filename.setChecked(self.config["general"].get("utc_filenames_only", False))
        self.apply_global_utc_filename_override(self.cb_utc_filename.isChecked())
        self.cb_instagram_social_filename.setChecked(self.config["general"].get("instagram_social_filename", True))
        self.cb_twitter_social_filename.setChecked(self.config["general"].get("twitter_social_filename", True))
        self.cb_sadpanda_disable_date.setChecked(self.config["general"].get("sadpanda_disable_date", False))
        self.cb_archive_org_disable_date.setChecked(self.config["general"].get("archive_org_disable_date", False))
        filename_character_limit = self.config["general"].get("filename_character_limit", 100)
        try:
            filename_character_limit = int(filename_character_limit)
        except (TypeError, ValueError):
            filename_character_limit = 100
        filename_character_limit = max(25, min(180, filename_character_limit))
        self.config["general"]["filename_character_limit"] = filename_character_limit
        self.sb_filename_character_limit.setValue(filename_character_limit)
        self.cb_4chan_filename.setChecked(self.config["general"].get("4chan_only_filename", False))
        self.cb_4chan_utc_filename.setChecked(self.config["general"].get("4chan_utc_filenames", False))
        self.cb_4chan_print_date.setChecked(self.config["general"].get("4chan_print_date", False))
        self.update_4chan_download_option_combo()
        self.cb_booru_md5_filename.setChecked(self.config["general"].get("booru_md5_filename", False))
        self.cb_booru_utc_filename.setChecked(self.config["general"].get("booru_utc_filenames", False))
        self.cb_booru_print_date.setChecked(self.config["general"].get("booru_print_date", True))
        booru_idx = self.dd_booru_download_option.findData(self.config["general"].get("booru_download_option", ""))
        self.dd_booru_download_option.setCurrentIndex(booru_idx if booru_idx >= 0 else 0)
        self.cb_pull_cookies.setChecked(self.config["general"].get("pull_cookies_on_launch", False))
        self.rb_today.setChecked(self.config["general"].get("use_today_date", True))
        self.rb_upload.setChecked(not self.config["general"].get("use_today_date", True))
        self.cb_youtube_timestamp_thumbnail.setChecked(
            bool(self.config["general"].get("youtube_timestamp_thumbnail", False))
        )
        self.on_youtube_timestamp_thumbnail_toggled(
            self.cb_youtube_timestamp_thumbnail.isChecked()
        )
        thumbnail_mode = self.config["general"].get("youtube_thumbnail_option", "uploader")
        if thumbnail_mode not in {"uploader", "community"}:
            thumbnail_mode = "uploader"
            self.config["general"]["youtube_thumbnail_option"] = thumbnail_mode
        thumbnail_idx = self.dd_youtube_thumbnail.findData(thumbnail_mode)
        self.dd_youtube_thumbnail.setCurrentIndex(thumbnail_idx if thumbnail_idx >= 0 else 0)
        sponsor_mode = self.config["general"].get("sponsorblock_mode")
        if not sponsor_mode:
            if self.config["general"].get("sponsorblock_remove", False):
                sponsor_mode = "remove"
            elif self.config["general"].get("sponsorblock_chapters", False):
                sponsor_mode = "chapters"
            else:
                sponsor_mode = "disabled"
        sponsor_idx = self.dd_sponsorblock.findData(sponsor_mode)
        self.dd_sponsorblock.setCurrentIndex(sponsor_idx if sponsor_idx >= 0 else 2)
        self.on_sponsorblock_mode_changed()
        sponsor_categories = self.config["general"].get(
            "sponsorblock_categories",
            SPONSORBLOCK_DEFAULT_CATEGORIES,
        )
        if not isinstance(sponsor_categories, list):
            sponsor_categories = SPONSORBLOCK_DEFAULT_CATEGORIES
        sponsor_categories = {str(category) for category in sponsor_categories}
        for category_id, checkbox in self.sponsorblock_category_checks.items():
            blocked = checkbox.blockSignals(True)
            checkbox.setChecked(category_id in sponsor_categories)
            checkbox.blockSignals(blocked)
        self.on_sponsorblock_categories_changed()

        default_window_size = self.config["general"].get("default_window_size", [775, 675])
        if not isinstance(default_window_size, list) or len(default_window_size) != 2:
            default_window_size = [775, 675]
        default_width = max(640, int(default_window_size[0]))
        default_height = max(480, int(default_window_size[1]))
        startup_launch = "--startup" in sys.argv
        geo = None
        if not startup_launch and self.cb_remember_window_position.isChecked():
            geo = self.config["general"].get("geometry")
        screens = QtWidgets.QApplication.screens()
        if geo and len(geo) == 4:
            saved_rect = QtCore.QRect(*geo)
            if (
                saved_rect.width() >= 640
                and saved_rect.height() >= 480
                and any(screen.availableGeometry().intersects(saved_rect) for screen in screens)
            ):
                self.setGeometry(saved_rect)
            else:
                geo = None
        if not geo:
            self.resize(default_width, default_height)
            screen = QtWidgets.QApplication.screenAt(QtGui.QCursor.pos())
            if screen is None:
                screen = QtWidgets.QApplication.primaryScreen()
            if screen is not None:
                available = screen.availableGeometry()
                self.move(
                    available.x() + max(0, (available.width() - self.width()) // 2),
                    available.y() + max(0, (available.height() - self.height()) // 2),
                )
        self.set_cookie_combo_value(self.config["general"].get("cookies", "None"))
        self.dd_filename.setCurrentIndex(self.config["general"].get("filename_format", 0))
        self.dd_date.setCurrentIndex(self.config["general"].get("date_format", 0))

        ratios = self.config["general"].get("col_ratios")
        widths = self.config["general"].get("col_widths")
        if ratios and len(ratios) == self.tw.columnCount():
            self._column_ratios = self.normalized_column_ratios(ratios)
        elif widths and len(widths) == self.tw.columnCount():
            self._column_ratios = self.normalized_column_ratios(widths)
        else:
            self._column_ratios = self.normalized_column_ratios(None)
        QtCore.QTimer.singleShot(0, self.apply_column_ratios)

        path = self.config["general"].get("path")
        if not path:
            path = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.StandardLocation.DesktopLocation)
            self.config["general"]["path"] = path
        self.le_path.setText(path)
        self.remember_output_directory(path)
        self.last_browser_dir = self.config["general"].get("last_browser_dir", "C:\\Program Files")

        # Auto-pull cookies on startup if enabled
        if self.config["general"].get("pull_cookies_on_launch", False):
            selected_browser = self.config["general"].get("cookies", "None")
            if selected_browser != "None":
                self.startup_cookie_browser = selected_browser

    def closeEvent(self, event):
        workers_stopped = self._stop_active_downloads_for_shutdown()
        if not workers_stopped:
            logger.error("Download workers are still releasing open files. Close request deferred.")
            event.ignore()
            return
        if not self.application_update_allows_close():
            event.ignore()
            return
        if getattr(self, "dep_worker", None) and self.dep_worker.isRunning():
            logger.info("Waiting for dependency worker to terminate...")
            stop = getattr(self.dep_worker, "stop", None)
            if stop is not None:
                stop()
            else:
                self.dep_worker.terminate()
            self.dep_worker.wait(1500)

        self.save_config()
        event.accept()
        application = QtWidgets.QApplication.instance()
        if application is not None:
            QtCore.QTimer.singleShot(0, application.quit)

    def on_dl_progress(self, item: QtWidgets.QTreeWidgetItem, emit_data):
        try:
            for data in emit_data:
                index, update = data
                if index == ItemRoles.SavedFilesRole:
                    item.setData(0, ItemRoles.SavedFilesRole, update)
                    item.setData(
                        0,
                        ItemRoles.SavedFileIdentitiesRole,
                        {str(path): saved_file_identity(path) for path in update},
                    )
                    item.setData(0, ItemRoles.MissingFilesRole, [])
                    continue
                if index == ItemRoles.HandoffTargetRole:
                    item.setData(0, ItemRoles.HandoffTargetRole, update)
                    self.queue_handoff_row_move(item, update)
                    continue
                if index == ItemRoles.HaltedProgressRole:
                    item.setData(0, ItemRoles.HaltedProgressRole, bool(update))
                    pb = self.tw.itemWidget(item, TreeColumn.PROGRESS)
                    if pb is not None:
                        pb.setStyleSheet(
                            halted_progress_bar_stylesheet()
                            if update
                            else progress_bar_stylesheet()
                        )
                    continue
                if index == ItemRoles.PreviewReplacementRole:
                    item.setData(0, ItemRoles.PreviewReplacementRole, update)
                    continue
                if isinstance(index, int) and index >= self.tw.columnCount():
                    continue
                if index == TreeColumn.TITLE:
                    update = item.data(0, ItemRoles.LinkRole) or update
                if index != 2:
                    displayed_update = (
                        "\u2b06\ufe0f"
                        if index == TreeColumn.STATUS
                        and item.data(0, ItemRoles.ArticleMediaParentRole) is not None
                        else update
                    )
                    item.setText(index, displayed_update)
                    if index == TreeColumn.STATUS:
                        halted = str(update) not in ("\u23f3", "\u2705", "Finished")
                        item.setData(0, ItemRoles.HaltedProgressRole, halted)
                        pb = self.tw.itemWidget(item, TreeColumn.PROGRESS)
                        if pb is not None:
                            pb.setStyleSheet(
                                halted_progress_bar_stylesheet()
                                if halted
                                else progress_bar_stylesheet()
                            )
                else:
                    pb = self.tw.itemWidget(item, index)
                    try:
                        value = round(float(update.replace("%", "")))
                        pb.setValue(value)
                        item.setData(TreeColumn.PROGRESS, ItemRoles.SortValueRole, value)
                    except ValueError:
                        pass
                if index == TreeColumn.TITLE:
                    item.setData(TreeColumn.TITLE, ItemRoles.SortValueRole, str(update).lower())
                elif index == TreeColumn.SIZE:
                    match = re.match(r"([\d.]+)\s*(KiB|MiB|GiB|KB|MB|GB)", str(update), re.I)
                    if match:
                        factor = {
                            "KIB": 1024,
                            "MIB": 1024 * 1024,
                            "GIB": 1024 * 1024 * 1024,
                            "KB": 1_000,
                            "MB": 1_000_000,
                            "GB": 1_000_000_000,
                        }[match.group(2).upper()]
                        item.setData(TreeColumn.SIZE, ItemRoles.SortValueRole, float(match.group(1)) * factor)
        except AttributeError:
            logger.info(f"Download ({item.data(0, ItemRoles.IdRole)}) no longer exists")
