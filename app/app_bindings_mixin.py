from __future__ import annotations

import logging

from PySide6 import QtWidgets

from utils import BIN_DIR, ROOT

logger = logging.getLogger(__name__)


class AppBindingsMixin:
    def connect_ui(self):
        # buttons
        self.pb_path.clicked.connect(self.button_path)
        self.pb_add.clicked.connect(self.button_add)
        self.pb_send_to_queue.clicked.connect(self.button_download)
        self.pb_clear.clicked.connect(self.button_clear)
        self.pb_clear_downloads.clicked.connect(self.clear_downloads)
        self.pb_print_log.clicked.connect(self.print_log_to_output)
        self.pb_copy_log.clicked.connect(self.copy_log_to_clipboard)
        self.pb_download.clicked.connect(self.cancel_in_progress)
        self.pb_clear_urls.clicked.connect(self.clear_url_list)
        self.pb_update.clicked.connect(self.run_update)
        self.le_log_search.returnPressed.connect(lambda: self.find_log_text(False))
        self.le_log_search.textChanged.connect(self.update_log_highlights)
        self.pb_log_find_next.clicked.connect(lambda: self.find_log_text(False))
        self.pb_log_find_prev.clicked.connect(lambda: self.find_log_text(True))
        self.pb_log_find_close.clicked.connect(self.hide_log_search)
        self.cb_log_highlight.toggled.connect(self.update_log_highlights)
        self.cb_log_match_case.toggled.connect(self.update_log_highlights)
        self.cb_log_whole_words.toggled.connect(self.update_log_highlights)
        self.tabs.currentChanged.connect(self.update_tab_action_buttons)
        self.cb_ontop.toggled.connect(self.toggle_ontop)
        self.pb_toggle_all_options.clicked.connect(self.toggle_all_options)
        self.pb_saved_color_schemes.clicked.connect(self.open_color_schemes_dialog)
        self.pb_reset_all_colors.clicked.connect(lambda: self.reset_color_section())
        self.pb_reset_ui_colors.clicked.connect(lambda: self.reset_color_section("ui"))
        self.pb_reset_log_colors.clicked.connect(lambda: self.reset_color_section("log"))
        for section, controls in self.color_controls.items():
            for key, control in controls.items():
                control.color_changed.connect(
                    lambda value, section=section, key=key: self.on_color_changed(section, key, value)
                )
        self.dd_cookies.currentIndexChanged.connect(self.on_cookie_selection_changed)

        # Live update of other general options in self.config dict while application is running
        self.cb_shutdown.toggled.connect(lambda checked: [self.config["general"].update({"shutdown_after": checked}), self.reset_last_clipboard()])
        self.cb_extract_clipboard_urls.toggled.connect(lambda checked: [self.config["general"].update({"extract_clipboard_urls": checked}), self.reset_last_clipboard()])
        self.cb_autostart.toggled.connect(lambda checked: [self.config["general"].update({"autostart": checked}), self.reset_last_clipboard()])
        self.cb_remember_window_position.toggled.connect(
            lambda checked: self.config["general"].update({"remember_window_position": checked})
        )
        self.cb_run_on_startup.toggled.connect(self.on_run_on_startup_toggled)
        self.cb_article_dark_mode.toggled.connect(
            lambda checked: self.config["general"].update({"article_dark_mode": checked})
        )
        self.cb_article_embed_social_media.toggled.connect(
            lambda checked: self.config["general"].update({"article_embed_social_media": checked})
        )
        self.cb_article_download_social_media.toggled.connect(
            lambda checked: self.config["general"].update({"article_download_social_media": checked})
        )
        self.cb_suppress_article_oversize_warning.toggled.connect(
            lambda checked: self.config["general"].update({"suppress_article_oversize_warning": checked})
        )
        self.pb_site_blacklist.clicked.connect(self.open_site_blacklist_dialog)
        self.dd_font_size.currentIndexChanged.connect(self.on_font_size_changed)
        self.dd_filesize_format.currentIndexChanged.connect(
            lambda idx: self.config["general"].update(
                {"filesize_format": self.dd_filesize_format.itemData(idx) or "binary"}
            )
        )
        self.sb_default_sleep.valueChanged.connect(lambda value: [self.config["general"].update({"default_sleep_seconds": value}), self.reset_last_clipboard()])
        self.cb_utc_filename.toggled.connect(lambda checked: [self.config["general"].update({"utc_filenames_only": checked}), self.reset_last_clipboard()])
        self.cb_instagram_social_filename.toggled.connect(self.on_instagram_social_filename_toggled)
        self.cb_twitter_social_filename.toggled.connect(self.on_twitter_social_filename_toggled)
        self.cb_sadpanda_disable_date.toggled.connect(lambda checked: [self.config["general"].update({"sadpanda_disable_date": checked}), self.reset_last_clipboard()])
        self.cb_archive_org_disable_date.toggled.connect(lambda checked: [self.config["general"].update({"archive_org_disable_date": checked}), self.reset_last_clipboard()])
        self.sb_filename_character_limit.editingFinished.connect(self.on_filename_character_limit_finished)
        self.sb_filename_character_limit.valueChanged.connect(self.on_filename_character_limit_value_changed)
        self.cb_4chan_filename.toggled.connect(lambda checked: [self.config["general"].update({"4chan_only_filename": checked}), self.reset_last_clipboard()])
        self.cb_4chan_utc_filename.toggled.connect(lambda checked: [self.config["general"].update({"4chan_utc_filenames": checked}), self.reset_last_clipboard()])
        self.cb_4chan_print_date.toggled.connect(lambda checked: [self.config["general"].update({"4chan_print_date": checked}), self.reset_last_clipboard()])
        self.dd_4chan_download_option.currentIndexChanged.connect(self.on_4chan_download_option_changed)
        self.cb_booru_md5_filename.toggled.connect(lambda checked: [self.config["general"].update({"booru_md5_filename": checked}), self.reset_last_clipboard()])
        self.cb_booru_utc_filename.toggled.connect(lambda checked: [self.config["general"].update({"booru_utc_filenames": checked}), self.reset_last_clipboard()])
        self.cb_booru_print_date.toggled.connect(lambda checked: [self.config["general"].update({"booru_print_date": checked}), self.reset_last_clipboard()])
        self.dd_booru_download_option.currentIndexChanged.connect(lambda idx: [self.config["general"].update({"booru_download_option": self.dd_booru_download_option.itemData(idx) or ""}), self.reset_last_clipboard()])
        self.cb_pull_cookies.toggled.connect(lambda checked: [self.config["general"].update({"pull_cookies_on_launch": checked}), self.reset_last_clipboard()])
        
        self.rb_today.toggled.connect(lambda: [self.config["general"].update({"use_today_date": self.rb_today.isChecked()}), self.reset_last_clipboard()])
        self.rb_upload.toggled.connect(lambda: [self.config["general"].update({"use_today_date": self.rb_today.isChecked()}), self.reset_last_clipboard()])
        self.dd_youtube_thumbnail.currentIndexChanged.connect(
            lambda idx: [
                self.config["general"].update({"youtube_thumbnail_option": self.dd_youtube_thumbnail.itemData(idx) or "uploader"}),
                self.reset_last_clipboard(),
            ]
        )
        self.dd_sponsorblock.currentIndexChanged.connect(self.on_sponsorblock_mode_changed)
        for checkbox in self.sponsorblock_category_checks.values():
            checkbox.toggled.connect(self.on_sponsorblock_categories_changed)
        
        self.dd_filename.currentIndexChanged.connect(lambda idx: [self.config["general"].update({"filename_format": idx}), self.reset_last_clipboard()])
        self.dd_date.currentIndexChanged.connect(lambda idx: [self.config["general"].update({"date_format": idx}), self.reset_last_clipboard()])
        self.dd_date.currentTextChanged.connect(self.update_date_widgets)

        # menu bar
        self.action_open_bin_folder.triggered.connect(lambda: self.open_folder(BIN_DIR))
        self.action_open_log_folder.triggered.connect(lambda: self.open_folder(ROOT))
        self.action_exit.triggered.connect(self.close)

    def on_instagram_social_filename_toggled(self, checked):
        self.config["general"].update({"instagram_social_filename": checked})
        logger.info("Instagram social filename format %s.", "enabled" if checked else "disabled")
        self.reset_last_clipboard()

    def on_twitter_social_filename_toggled(self, checked):
        self.config["general"].update({"twitter_social_filename": checked})
        logger.info("Twitter/X social filename format %s.", "enabled" if checked else "disabled")
        self.reset_last_clipboard()

    def on_filename_character_limit_value_changed(self, value):
        if 25 <= int(value) <= 180:
            self.config["general"].update({"filename_character_limit": int(value)})
            self.reset_last_clipboard()

    def on_filename_character_limit_finished(self):
        value = int(self.sb_filename_character_limit.value())
        if not 25 <= value <= 180:
            QtWidgets.QMessageBox.warning(
                self,
                "Invalid character limit",
                "Character limit must be between 25 and 180 due to File Explorer constraints.",
            )
            value = max(25, min(180, value))
            blocked = self.sb_filename_character_limit.blockSignals(True)
            self.sb_filename_character_limit.setValue(value)
            self.sb_filename_character_limit.blockSignals(blocked)
        self.config["general"].update({"filename_character_limit": value})
        self.reset_last_clipboard()

    def update_date_widgets(self):
        no_date = (self.dd_date.currentText() == "No date")
        self.rb_today.setEnabled(not no_date)
        self.rb_upload.setEnabled(not no_date)

    def on_sponsorblock_mode_changed(self, _index=None):
        sponsor_mode = self.dd_sponsorblock.currentData() or "disabled"
        self.config["general"]["sponsorblock_mode"] = sponsor_mode
        self.config["general"]["sponsorblock_disabled"] = sponsor_mode == "disabled"
        self.config["general"]["sponsorblock_chapters"] = sponsor_mode == "chapters"
        self.config["general"]["sponsorblock_remove"] = sponsor_mode == "remove"
        self.reset_last_clipboard()

    def selected_sponsorblock_categories(self):
        return [
            category_id
            for category_id, checkbox in self.sponsorblock_category_checks.items()
            if checkbox.isChecked()
        ]

    def on_sponsorblock_categories_changed(self, _checked=None):
        self.config["general"]["sponsorblock_categories"] = self.selected_sponsorblock_categories()
        self.reset_last_clipboard()
