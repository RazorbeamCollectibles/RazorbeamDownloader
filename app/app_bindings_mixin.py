from __future__ import annotations

import logging

from PySide6 import QtWidgets

from color_theme import ui_color
from utils import BIN_DIR, ROOT, save_toml

logger = logging.getLogger(__name__)


class AppBindingsMixin:
    def connect_ui(self):
        # buttons
        self.pb_path.clicked.connect(self.button_path)
        self.le_path.editingFinished.connect(self.commit_output_directory)
        self.output_directory_history_menu.customContextMenuRequested.connect(
            self.show_output_directory_history_context_menu
        )
        self.pb_add.clicked.connect(self.button_add)
        self.pb_send_to_queue.clicked.connect(self.button_download)
        self.pb_clear.clicked.connect(self.button_clear)
        self.pb_clear_downloads.clicked.connect(self.clear_downloads)
        self.pb_print_log.clicked.connect(self.print_log_to_output)
        self.pb_copy_log.clicked.connect(self.copy_log_to_clipboard)
        self.pb_download.clicked.connect(self.cancel_in_progress)
        self.pb_clear_urls.clicked.connect(self.clear_url_list)
        self.pb_catalog.clicked.connect(self.open_catalog)
        self.pb_update.clicked.connect(self.run_update)
        self.pb_suno_properties.clicked.connect(self.open_suno_properties_dialog)
        self.pb_article_social_replies.clicked.connect(
            lambda: self.open_bounded_article_content_dialog("social")
        )
        self.pb_article_include_comments.clicked.connect(
            lambda: self.open_bounded_article_content_dialog("comments")
        )
        self.pb_article_include_reviews.clicked.connect(
            lambda: self.open_bounded_article_content_dialog("reviews")
        )
        self.log_widget.anchorClicked.connect(self.on_log_anchor_clicked)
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
        self.cb_experimental_intro_trim.toggled.connect(self.on_experimental_intro_trim_toggled)
        self.dd_experimental_intro_trim_margin.currentIndexChanged.connect(
            lambda: self.config["general"].update({
                "experimental_intro_trim_margin_ms": (
                    self.dd_experimental_intro_trim_margin.currentData() or 500
                )
            })
        )
        self.cb_shutdown.toggled.connect(lambda checked: [self.config["general"].update({"shutdown_after": checked}), self.reset_last_clipboard()])
        self.cb_extract_clipboard_urls.toggled.connect(lambda checked: [self.config["general"].update({"extract_clipboard_urls": checked}), self.reset_last_clipboard()])
        self.cb_autostart.toggled.connect(lambda checked: [self.config["general"].update({"autostart": checked}), self.reset_last_clipboard()])
        self.cb_batch_download_folders.toggled.connect(
            lambda checked: self.config["general"].update({"batch_download_folders": checked})
        )
        self.cb_remember_window_position.toggled.connect(
            lambda checked: self.config["general"].update({"remember_window_position": checked})
        )
        self.cb_run_on_startup.toggled.connect(self.on_run_on_startup_toggled)
        self.cb_enable_catalog.toggled.connect(self.on_catalog_enabled_toggled)
        self.cb_catalog_blur_sensitive_default.toggled.connect(
            self.on_catalog_blur_sensitive_default_toggled
        )
        self.cb_catalog_double_click_full_post.toggled.connect(
            self.on_catalog_double_click_full_post_toggled
        )
        self.cb_episode_detection.toggled.connect(self.on_episode_detection_toggled)
        self.cb_retrieve_subtitles.toggled.connect(self.on_retrieve_subtitles_toggled)
        self.dd_tv_movie_subtitle_language.currentIndexChanged.connect(
            self.on_tv_movie_subtitle_language_changed
        )
        self.cb_youtube_retrieve_subtitles.toggled.connect(
            self.on_youtube_retrieve_subtitles_toggled
        )
        self.cb_youtube_download_full_playlist.toggled.connect(
            self.on_youtube_download_full_playlist_toggled
        )
        self.dd_youtube_subtitle_language.currentIndexChanged.connect(
            self.on_youtube_subtitle_language_changed
        )
        self.cb_article_dark_mode.toggled.connect(
            lambda checked: self.config["general"].update({"article_dark_mode": checked})
        )
        self.cb_suno_watermark.toggled.connect(
            lambda checked: self.config["general"].update({"suno_watermark": checked})
        )
        self.cb_suno_skip_ai_art.toggled.connect(
            lambda checked: self.config["general"].update({"suno_skip_ai_art": checked})
        )
        self.cb_suno_double_click_play.toggled.connect(
            lambda checked: self.config["general"].update({"suno_double_click_play": checked})
        )
        self.cb_suno_retry_songs.toggled.connect(
            lambda checked: self.config["general"].update({"suno_retry_songs": checked})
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
        self.cb_suppress_article_count_warning.toggled.connect(
            lambda checked: self.config["general"].update({"suppress_article_count_warning": checked})
        )
        self.pb_site_blacklist.clicked.connect(self.open_site_blacklist_dialog)
        self.dd_font_size.currentIndexChanged.connect(self.on_font_size_changed)
        self.dd_filesize_format.currentIndexChanged.connect(
            lambda idx: self.config["general"].update(
                {"filesize_format": self.dd_filesize_format.itemData(idx) or "binary"}
            )
        )
        self.sb_default_sleep.valueChanged.connect(lambda value: [self.config["general"].update({"default_sleep_seconds": value}), self.reset_last_clipboard()])
        self.cb_utc_filename.toggled.connect(self.on_global_utc_filename_toggled)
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
        self.cb_youtube_timestamp_thumbnail.toggled.connect(
            self.on_youtube_timestamp_thumbnail_toggled
        )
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

    def open_suno_properties_dialog(self):
        from ui.suno_tags_dialog import SunoPropertiesDialog

        dialog = SunoPropertiesDialog(self, self.config)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.config["general"]["suno_property_sources"] = dialog.selected_sources()
            save_toml(ROOT / "config.toml", self.config)
            self.reset_last_clipboard()

    def open_bounded_article_content_dialog(self, kind: str):
        from ui.bounded_content_dialog import BoundedContentDialog

        settings = {
            "social": ("Social media replies", "article_social_reply_limit", None),
            "comments": ("Comment section", "article_comment_limit", "article_include_comments"),
            "reviews": ("Reviews", "article_review_limit", "article_include_reviews"),
        }
        title, count_key, enabled_key = settings[kind]
        general = self.config["general"]
        dialog = BoundedContentDialog(
            self,
            title=title,
            value=general.get(count_key, 5),
            enabled=general.get(enabled_key, False) if enabled_key else True,
            allow_disable=enabled_key is not None,
        )
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        count = dialog.selected_count()
        if (
            count > 25
            and dialog.selected_enabled()
            and not general.get("suppress_article_count_warning", False)
        ):
            warning = QtWidgets.QMessageBox(self)
            warning.setWindowTitle("Large HTML file")
            warning.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            warning.setText("This will generate a very large HTML file. Are you sure?")
            suppress = QtWidgets.QCheckBox("Do not show this warning again")
            warning.setCheckBox(suppress)
            warning.setStandardButtons(
                QtWidgets.QMessageBox.StandardButton.Yes
                | QtWidgets.QMessageBox.StandardButton.No
            )
            warning.setDefaultButton(QtWidgets.QMessageBox.StandardButton.No)
            if warning.exec() != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            if suppress.isChecked():
                self.cb_suppress_article_count_warning.setChecked(True)
                general["suppress_article_count_warning"] = True
        general[count_key] = count
        if enabled_key:
            general[enabled_key] = dialog.selected_enabled()
        self.update_bounded_article_content_labels()
        self.save_config()
        self.reset_last_clipboard()

    def update_bounded_article_content_labels(self):
        general = self.config.get("general", {})
        self.pb_article_social_replies.setText(
            f"Social media replies: {max(1, min(99, int(general.get('article_social_reply_limit', 5))))}"
        )
        for button, label, enabled_key, count_key in (
            (self.pb_article_include_comments, "Comment section", "article_include_comments", "article_comment_limit"),
            (self.pb_article_include_reviews, "Reviews", "article_include_reviews", "article_review_limit"),
        ):
            value = max(1, min(99, int(general.get(count_key, 5))))
            button.setText(f"{label}: {value}" if general.get(enabled_key, False) else f"{label}: Off")

    def on_youtube_timestamp_thumbnail_toggled(self, checked):
        checked = bool(checked)
        self.config["general"]["youtube_timestamp_thumbnail"] = checked
        self.apply_youtube_timestamp_thumbnail_style()
        self.reset_last_clipboard()

    def on_global_utc_filename_toggled(self, checked):
        checked = bool(checked)
        self.config["general"]["utc_filenames_only"] = checked
        self.apply_global_utc_filename_override(checked)
        self.reset_last_clipboard()

    def on_experimental_intro_trim_toggled(self, checked):
        checked = bool(checked)
        self.config["general"]["experimental_intro_trim"] = checked
        self.apply_experimental_intro_trim_state(checked)

    def apply_experimental_intro_trim_state(self, checked=None):
        if checked is None:
            checked = self.cb_experimental_intro_trim.isChecked()
        checked = bool(checked)
        tooltip = (
            "Removes this much additional video after the detected end of a site intro."
            if checked
            else 'Enable "Options > General > Remove intros" to adjust this.'
        )
        self.lbl_experimental_intro_trim_margin.setEnabled(checked)
        self.dd_experimental_intro_trim_margin.setEnabled(checked)
        self.lbl_experimental_intro_trim_margin.setStyleSheet(
            (
                f"color: {ui_color('disabled_control')}; "
                if not checked
                else ""
            )
            + f"border-bottom: 1px dotted {ui_color('border')}; padding-bottom: 1px;"
        )
        self.experimental_intro_margin_label_tooltip_filter.set_text(tooltip)
        self.experimental_intro_margin_tooltip_filter.set_text(tooltip)

    def apply_global_utc_filename_override(self, checked=None):
        if checked is None:
            checked = self.cb_utc_filename.isChecked()
        tooltip = (
            'Disable "Options > Filenames > Global UTC filename" to enable this.'
            if checked
            else "Overrides the options below."
        )
        for widget, tooltip_filter in (
            (self.cb_4chan_filename, self.global_utc_4chan_tooltip_filter),
            (self.cb_booru_md5_filename, self.global_utc_booru_tooltip_filter),
        ):
            widget.setEnabled(not checked)
            color_style = f"color: {ui_color('disabled_control')}; " if checked else ""
            widget.setStyleSheet(
                f"{color_style}border-bottom: 1px dotted {ui_color('border')}; "
                "padding-bottom: 1px;"
            )
            tooltip_filter.set_text(tooltip)

    def apply_youtube_timestamp_thumbnail_style(self, checked=None):
        self.lbl_youtube_thumbnail.setEnabled(True)
        self.dd_youtube_thumbnail.setEnabled(True)
        self.lbl_youtube_thumbnail.setStyleSheet("")
        self.youtube_thumbnail_tooltip_filter.set_text("")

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
