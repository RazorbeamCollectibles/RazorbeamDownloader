from __future__ import annotations

import logging
import os
import struct
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import (
    LOG_COLOR_DEFS,
    UI_COLOR_DEFS,
    search_bar_stylesheet,
    splitter_stylesheet,
    ui_color,
)
from sponsorblock import CATEGORY_DEFS as SPONSORBLOCK_CATEGORY_DEFS
from subtitle_options import populate_subtitle_language_combo
from tv_movies_ui import EpisodicFilenameOptionsWidget
from ui.logging_widgets import CenterDelegate, HtmlFormatter, LogStringHandler, LogTextBrowser, SessionTextLogHandler
from ui.option_widgets import CollapsibleSection, HexColorControl, NoWheelComboBox, SelectAllDoubleSpinBox, SelectAllSpinBox
from utils import ItemRoles, TreeColumn, saved_file_identity


class DownloadTreeItem(QtWidgets.QTreeWidgetItem):
    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else TreeColumn.TITLE
        left = self.data(column, ItemRoles.SortValueRole)
        right = other.data(column, ItemRoles.SortValueRole)
        if left is not None and right is not None:
            return left < right
        return self.text(column).lower() < other.text(column).lower()


class DownloadTreeWidget(QtWidgets.QTreeWidget):
    def _saved_file_urls(self, items):
        file_urls = []
        seen_paths = set()
        for item in items:
            saved_files = item.data(0, ItemRoles.SavedFilesRole) or []
            identities = item.data(0, ItemRoles.SavedFileIdentitiesRole) or {}
            if isinstance(saved_files, str):
                saved_files = [saved_files]
            for saved_file in saved_files:
                normalized_path = os.path.normpath(str(saved_file))
                if (
                    normalized_path in seen_paths
                    or not os.path.isfile(normalized_path)
                    or identities.get(str(saved_file)) not in (None, saved_file_identity(normalized_path))
                ):
                    continue
                seen_paths.add(normalized_path)
                file_urls.append(QtCore.QUrl.fromLocalFile(normalized_path))
        return file_urls

    def _file_mime_data(self, items):
        file_urls = self._saved_file_urls(items)
        if not file_urls:
            return None
        mime_data = QtCore.QMimeData()
        mime_data.setUrls(file_urls)
        if sys.platform == "win32":
            mime_data.setData(
                'application/x-qt-windows-mime;value="Preferred DropEffect"',
                QtCore.QByteArray(struct.pack("<I", 1)),
            )
        return mime_data

    def mimeData(self, items):
        mime_data = self._file_mime_data(items)
        if mime_data is not None:
            return mime_data
        return super().mimeData(items)

    def startDrag(self, supported_actions):
        mime_data = self._file_mime_data(self.selectedItems())
        if mime_data is None:
            return
        drag = QtGui.QDrag(self)
        drag.setMimeData(mime_data)
        drag.exec(QtCore.Qt.DropAction.CopyAction, QtCore.Qt.DropAction.CopyAction)

    def supportedDropActions(self):
        return QtCore.Qt.DropAction.CopyAction


class StableTabBar(QtWidgets.QTabBar):
    TAB_HEIGHT = 28

    def sizeHint(self):
        hint = super().sizeHint()
        return QtCore.QSize(hint.width(), self.TAB_HEIGHT)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QtCore.QSize(hint.width(), self.TAB_HEIGHT)

    def tabSizeHint(self, index):
        hint = super().tabSizeHint(index)
        return QtCore.QSize(hint.width(), self.TAB_HEIGHT)


class StableTabWidget(QtWidgets.QTabWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        tab_bar = StableTabBar(self)
        tab_bar.setFixedHeight(StableTabBar.TAB_HEIGHT)
        self.setTabBar(tab_bar)

    def sizeHint(self):
        return QtCore.QSize(0, 0)

    def minimumSizeHint(self):
        return QtCore.QSize(0, 0)


def setup_base_window_ui(self) -> None:
    if not self.objectName():
        self.setObjectName("MainWindow")
    self.resize(775, 675)
    self.centralwidget = QtWidgets.QWidget(self)
    self.centralwidget.setObjectName("centralwidget")
    font = QtGui.QFont()
    font.setPointSize(9)
    self.centralwidget.setFont(font)
    self.verticalLayout = QtWidgets.QVBoxLayout(self.centralwidget)
    self.verticalLayout.setObjectName("verticalLayout")

    self.gb_params = QtWidgets.QGroupBox(self.centralwidget)
    self.gb_params.setObjectName("gb_params")
    self.gridLayout = QtWidgets.QGridLayout(self.gb_params)
    self.gridLayout.setObjectName("gridLayout")
    self.lb_path = QtWidgets.QLabel("Output directory:", self.gb_params)
    self.lb_path.setObjectName("lb_path")
    self.lb_path.setMinimumSize(QtCore.QSize(0, 0))
    self.pb_path = QtWidgets.QPushButton("Browse...", self.gb_params)
    self.pb_path.setObjectName("pb_path")
    self.pb_path_history = QtWidgets.QToolButton(self.gb_params)
    self.pb_path_history.setObjectName("pb_path_history")
    self.pb_path_history.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
    self.pb_path_history.setIcon(
        self.style().standardIcon(QtWidgets.QStyle.StandardPixmap.SP_ArrowDown)
    )
    self.pb_path_history.setToolTip("Recent output directories")
    self.output_directory_history_menu = QtWidgets.QMenu(self.pb_path_history)
    self.output_directory_history_menu.setLayoutDirection(
        QtCore.Qt.LayoutDirection.RightToLeft
    )
    self.output_directory_history_menu.setContextMenuPolicy(
        QtCore.Qt.ContextMenuPolicy.CustomContextMenu
    )
    self.pb_path_history.setMenu(self.output_directory_history_menu)
    self.pb_add = QtWidgets.QPushButton(self.gb_params)
    self.pb_add.setObjectName("pb_add")
    self.le_path = QtWidgets.QLineEdit(self.gb_params)
    self.le_path.setObjectName("le_path")
    self.le_path.setReadOnly(False)
    self.lb_link = QtWidgets.QLabel("URL(s)", self.gb_params)
    self.lb_link.setObjectName("lb_link")
    self.lb_link.setMinimumSize(QtCore.QSize(0, 0))
    self.dd_preset = QtWidgets.QComboBox(self.gb_params)
    self.dd_preset.setObjectName("dd_preset")
    self.te_link = QtWidgets.QPlainTextEdit(self.gb_params)
    self.te_link.setObjectName("te_link")

    self.gridLayout.addWidget(self.lb_link, 0, 0, 1, 1)
    self.gridLayout.addWidget(self.te_link, 0, 1, 1, 4)
    self.gridLayout.addWidget(self.lb_path, 2, 0, 1, 1)
    self.gridLayout.addWidget(self.le_path, 2, 1, 1, 1)
    self.gridLayout.addWidget(self.pb_path_history, 2, 2, 1, 1)
    self.gridLayout.addWidget(self.dd_preset, 2, 3, 1, 1)
    self.gridLayout.addWidget(self.pb_add, 2, 4, 1, 1)
    self.gridLayout.addWidget(self.pb_path, 2, 5, 1, 1)
    self.gridLayout.setColumnStretch(0, 1)
    self.gridLayout.setColumnStretch(1, 5)
    self.gridLayout.setColumnStretch(2, 1)
    self.gridLayout.setColumnStretch(3, 2)
    self.verticalLayout.addWidget(self.gb_params)

    self.gb_downloads = QtWidgets.QGroupBox(self.centralwidget)
    self.gb_downloads.setObjectName("gb_downloads")
    self.gridLayout_3 = QtWidgets.QGridLayout(self.gb_downloads)
    self.gridLayout_3.setObjectName("gridLayout_3")
    self.tw = QtWidgets.QTreeWidget(self.gb_downloads)
    self.tw.setObjectName("tw")
    self.gridLayout_3.addWidget(self.tw, 1, 0, 1, 1)
    self.verticalLayout.addWidget(self.gb_downloads)

    self.horizontalLayout_2 = QtWidgets.QHBoxLayout()
    self.horizontalLayout_2.setObjectName("horizontalLayout_2")
    self.horizontalSpacer_2 = QtWidgets.QSpacerItem(
        40,
        20,
        QtWidgets.QSizePolicy.Policy.Expanding,
        QtWidgets.QSizePolicy.Policy.Minimum,
    )
    self.horizontalLayout_2.addItem(self.horizontalSpacer_2)
    self.pb_clear = QtWidgets.QPushButton(self.centralwidget)
    self.pb_clear.setObjectName("pb_clear")
    self.pb_download = QtWidgets.QPushButton(self.centralwidget)
    self.pb_download.setObjectName("pb_download")
    self.horizontalLayout_2.addWidget(self.pb_clear)
    self.horizontalLayout_2.addWidget(self.pb_download)
    self.verticalLayout.addLayout(self.horizontalLayout_2)
    self.verticalLayout.setStretch(0, 2)
    self.verticalLayout.setStretch(1, 5)
    self.setCentralWidget(self.centralwidget)
    self.statusBar = QtWidgets.QStatusBar(self)
    self.setStatusBar(self.statusBar)
    self.action_open_bin_folder = QtGui.QAction(self)
    self.action_open_log_folder = QtGui.QAction(self)
    self.action_exit = QtGui.QAction(self)


def build_main_window_ui(self) -> None:
    self.pb_add.hide()
    self.dd_preset.hide()
    old_tw = self.tw
    self.gridLayout_3.removeWidget(old_tw)
    old_tw.setParent(None)
    old_tw.deleteLater()
    self.tw = DownloadTreeWidget(self.gb_downloads)
    self.tw.setObjectName("tw")
    self.gridLayout_3.addWidget(self.tw, 1, 0, 1, 1)
    # Re-span le_path and keep an explicit browse button.
    self.gridLayout.removeWidget(self.le_path)
    self.gridLayout.removeWidget(self.pb_path)
    self.gridLayout.removeWidget(self.pb_path_history)
    self.gridLayout.addWidget(self.le_path, 2, 1, 1, 3)
    self.gridLayout.addWidget(self.pb_path_history, 2, 4, 1, 1)
    self.gridLayout.addWidget(self.pb_path, 2, 5, 1, 1)
    self.pb_path.setText("Browse...")
    self.pb_path.show()
    self.pb_clear.hide()
    self.pb_clear_downloads = QtWidgets.QPushButton("Clear downloads")
    self.horizontalLayout_2.insertWidget(
        self.horizontalLayout_2.indexOf(self.pb_download),
        self.pb_clear_downloads,
    )
    self.pb_download.setText("Cancel all downloads")
    self.pb_download.setIcon(QtGui.QIcon())
    self.install_cursor_tooltip(self.pb_download, "Individual cancel via row right-click")
    self.pb_download.setMinimumWidth(0)
    self.pb_print_log = QtWidgets.QPushButton("Print log to output")
    self.horizontalLayout_2.insertWidget(
        self.horizontalLayout_2.indexOf(self.pb_download),
        self.pb_print_log,
    )
    self.pb_copy_log = QtWidgets.QPushButton("Copy log to clipboard")
    self.horizontalLayout_2.insertWidget(
        self.horizontalLayout_2.indexOf(self.pb_download),
        self.pb_copy_log,
    )
    self.pb_toggle_all_options = QtWidgets.QPushButton("Show all")
    self.horizontalLayout_2.insertWidget(
        self.horizontalLayout_2.indexOf(self.pb_download),
        self.pb_toggle_all_options,
    )
    self.horizontalLayout_2.removeItem(self.horizontalSpacer_2)
    self.horizontalLayout_2.addItem(self.horizontalSpacer_2)
    self.bottom_action_spacer = QtWidgets.QWidget()
    self.horizontalLayout_2.insertWidget(0, self.bottom_action_spacer)
    self.horizontalLayout_2.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetMinimumSize)
    for action_button in (self.pb_clear_downloads, self.pb_download, self.pb_print_log, self.pb_copy_log, self.pb_toggle_all_options):
        size_policy = action_button.sizePolicy()
        size_policy.setRetainSizeWhenHidden(False)
        action_button.setSizePolicy(size_policy)
    bottom_action_buttons = (
        self.pb_clear_downloads,
        self.pb_download,
        self.pb_print_log,
        self.pb_copy_log,
        self.pb_toggle_all_options,
    )
    self.bottom_action_buttons = bottom_action_buttons
    bottom_action_width = max(128, *(button.sizeHint().width() + 18 for button in bottom_action_buttons))
    bottom_action_height = max(30, *(button.sizeHint().height() + 8 for button in bottom_action_buttons))
    self.bottom_action_spacer.setFixedSize(1, bottom_action_height)
    for action_button in bottom_action_buttons:
        action_button.setFixedSize(bottom_action_width, bottom_action_height)
        action_button.setProperty("rbVisibleMinimumWidth", bottom_action_width)
        action_button.setProperty("rbVisibleMaximumWidth", bottom_action_width)
        self.horizontalLayout_2.setAlignment(action_button, QtCore.Qt.AlignmentFlag.AlignVCenter)
    self.te_link.setPlaceholderText("Paste your links here!")

    self.options_widget = QtWidgets.QWidget()
    self.options_widget.setMinimumSize(0, 0)
    self.options_widget.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Expanding,
        QtWidgets.QSizePolicy.Policy.Expanding,
    )
    self.options_outer_layout = QtWidgets.QVBoxLayout(self.options_widget)
    self.options_outer_layout.setContentsMargins(8, 8, 8, 8)
    self.options_outer_layout.setSpacing(6)
    self.options_scroll = QtWidgets.QScrollArea()
    self.options_scroll.setWidgetResizable(True)
    self.options_scroll.setMinimumSize(0, 0)
    self.options_scroll.setSizeAdjustPolicy(QtWidgets.QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
    self.options_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    self.options_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
    self.options_content = QtWidgets.QWidget()
    self.options_content.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Ignored,
        QtWidgets.QSizePolicy.Policy.Expanding,
    )
    self.options_layout = QtWidgets.QVBoxLayout(self.options_content)
    self.options_layout.setContentsMargins(0, 0, 8, 0)
    self.options_layout.setSpacing(4)
    self.options_scroll.setWidget(self.options_content)
    self.options_outer_layout.addWidget(self.options_scroll)
    self.option_sections = []

    self.cb_experimental_intro_trim = QtWidgets.QCheckBox(
        "Remove intros"
    )
    self.install_cursor_tooltip(
        self.cb_experimental_intro_trim,
        "Edits out any site intros or splashes in the beginning. Safety margin can be increased below.",
    )
    self.lbl_experimental_intro_trim_margin = QtWidgets.QLabel("Intro trim safety margin:")
    self.dd_experimental_intro_trim_margin = NoWheelComboBox()
    for label, milliseconds in (
        ("250 ms", 250),
        ("500 ms", 500),
        ("750 ms", 750),
        ("1000 ms", 1000),
        ("1250 ms", 1250),
    ):
        self.dd_experimental_intro_trim_margin.addItem(label, milliseconds)
    intro_margin_tooltip = (
        "Removes this much additional video after the detected end of a site intro."
    )
    self.experimental_intro_margin_label_tooltip_filter = self.install_cursor_tooltip(
        self.lbl_experimental_intro_trim_margin,
        intro_margin_tooltip,
    )
    self.experimental_intro_margin_tooltip_filter = self.install_cursor_tooltip(
        self.dd_experimental_intro_trim_margin,
        intro_margin_tooltip,
    )
    self.cb_shutdown = QtWidgets.QCheckBox("Close program after completion")
    self.cb_extract_clipboard_urls = QtWidgets.QCheckBox("Automatically extract URLs from clipboard")
    self.cb_autostart = QtWidgets.QCheckBox("Start download as soon as link is entered")
    self.cb_batch_download_folders = QtWidgets.QCheckBox(
        "Place batch downloads in individual folders"
    )
    self.cb_remember_window_position = QtWidgets.QCheckBox("Restore window position")
    self.cb_ontop = QtWidgets.QCheckBox("Always on top")
    self.cb_run_on_startup = QtWidgets.QCheckBox("Run program on startup")
    self.cb_enable_catalog = QtWidgets.QCheckBox("Enable catalog")
    self.install_cursor_tooltip(
        self.cb_enable_catalog,
        "When a download has been added, catalog the uploader to appdata as .json for fast retrieval, and add shortcut to UI.",
    )
    self.cb_catalog_blur_sensitive_default = QtWidgets.QCheckBox(
        "Blur sensitive entries by default"
    )
    self.install_cursor_tooltip(
        self.cb_catalog_blur_sensitive_default,
        "Automatically blur sensitive catalog entries when they are first displayed.",
    )
    self.cb_catalog_double_click_full_post = QtWidgets.QCheckBox(
        "Double-click social media entry to see full post"
    )
    self.install_cursor_tooltip(
        self.cb_catalog_double_click_full_post,
        "When disabled, double-clicking shows the media alone with no context.",
    )
    self.catalog_platforms_widget = QtWidgets.QWidget()
    self.catalog_platforms_layout = QtWidgets.QVBoxLayout(self.catalog_platforms_widget)
    self.catalog_platforms_layout.setContentsMargins(0, 0, 0, 0)
    self.catalog_platforms_layout.setSpacing(4)
    self.catalog_platform_controls = {}
    self.cb_episode_detection = QtWidgets.QCheckBox("Episode Detection")
    self.install_cursor_tooltip(
        self.cb_episode_detection,
        "Automatically interprets season and episode data.",
    )
    self.cb_retrieve_subtitles = QtWidgets.QCheckBox(
        "Retrieve and embed subtitle file into .mp4 file"
    )
    self.install_cursor_tooltip(
        self.cb_retrieve_subtitles,
        "Find a matching subtitle and embed it into supported MP4 media.",
    )
    self.lbl_tv_movie_subtitle_language = QtWidgets.QLabel("TV/movie subtitle language:")
    self.dd_tv_movie_subtitle_language = NoWheelComboBox()
    populate_subtitle_language_combo(self.dd_tv_movie_subtitle_language)
    self.tv_movie_filename_options = EpisodicFilenameOptionsWidget(self)
    self.cb_youtube_download_full_playlist = QtWidgets.QCheckBox(
        "Download full playlist when found in URL"
    )
    self.cb_article_dark_mode = QtWidgets.QCheckBox("Use dark mode for articles")
    self.cb_article_embed_social_media = QtWidgets.QCheckBox("Embed full social media")
    self.cb_article_download_social_media = QtWidgets.QCheckBox(
        "Always download embedded social media separately"
    )
    self.pb_article_social_replies = QtWidgets.QPushButton("Social media replies: 5")
    self.install_cursor_tooltip(
        self.pb_article_social_replies,
        "Set how many replies and their media are included in social-media webpage archives.",
    )
    self.pb_article_include_comments = QtWidgets.QPushButton("Comment section: Off")
    self.install_cursor_tooltip(
        self.pb_article_include_comments,
        "For articles.",
    )
    self.pb_article_include_reviews = QtWidgets.QPushButton("Reviews: Off")
    self.install_cursor_tooltip(
        self.pb_article_include_reviews,
        "For eCommerce sites.",
    )
    self.cb_suppress_article_oversize_warning = QtWidgets.QCheckBox("Suppress oversize warning")
    self.cb_suppress_article_count_warning = QtWidgets.QCheckBox("Suppress >25 entry warning")
    self.install_cursor_tooltip(
        self.cb_suppress_article_count_warning,
        "Stops the large HTML warning for reply, comment, and review limits above 25.",
    )
    self.lbl_font_size = QtWidgets.QLabel("Font size")
    self.install_cursor_tooltip(self.lbl_font_size, "Log can be adjusted with Ctrl+Scroll Wheel.")
    self.dd_font_size = NoWheelComboBox()
    self.dd_font_size.addItems(["Regular", "Large", "X-Large", "I CAN'T SEE DAMN IT"])
    self.lbl_filesize_format = QtWidgets.QLabel("Filesize format")
    self.dd_filesize_format = NoWheelComboBox()
    self.dd_filesize_format.addItem("MiB/KiB", "binary")
    self.dd_filesize_format.addItem("MB/KB", "decimal")
    self.lbl_default_sleep = QtWidgets.QLabel("Default sleep timer")
    self.sb_default_sleep = SelectAllDoubleSpinBox()
    self.sb_default_sleep.setRange(0.0, 3600.0)
    self.sb_default_sleep.setDecimals(2)
    self.sb_default_sleep.setSingleStep(0.25)
    self.sb_default_sleep.setAccelerated(True)
    self.sb_default_sleep.setFixedWidth(85)
    self.lbl_default_sleep_units = QtWidgets.QLabel("second(s)")
    self.cb_utc_filename = QtWidgets.QCheckBox("Global UTC filenames")
    self.install_cursor_tooltip(self.cb_utc_filename, "Overrides all other filename settings.")
    self.cb_instagram_social_filename = QtWidgets.QCheckBox("Instagram: name - @handle - content - date (if enabled)")
    self.install_cursor_tooltip(
        self.cb_instagram_social_filename,
        "If disabled, will use the filename format from the dropdown below.",
    )
    self.cb_twitter_social_filename = QtWidgets.QCheckBox("Twitter/X: name - @handle - content - date (if enabled)")
    self.install_cursor_tooltip(
        self.cb_twitter_social_filename,
        "If disabled, will use the filename format from the dropdown below.",
    )
    self.cb_sadpanda_disable_date = QtWidgets.QCheckBox("SadPanda: Disable date")
    self.install_cursor_tooltip(
        self.cb_sadpanda_disable_date,
        "Downloads continuing past midnight will no longer break file order.",
    )
    self.cb_archive_org_disable_date = QtWidgets.QCheckBox("Archive.org: Disable date")
    self.install_cursor_tooltip(
        self.cb_archive_org_disable_date,
        "Useful for objects that already have a date.",
    )
    self.lbl_filename_character_limit = QtWidgets.QLabel("Character limit")
    self.sb_filename_character_limit = SelectAllSpinBox()
    self.sb_filename_character_limit.setRange(0, 999)
    self.sb_filename_character_limit.setSingleStep(5)
    self.sb_filename_character_limit.setAccelerated(True)
    self.sb_filename_character_limit.setFixedWidth(85)
    self.install_cursor_tooltip(
        self.lbl_filename_character_limit,
        "Maximum complete filename length before the extension. Long output paths may reduce it further.",
    )
    self.install_cursor_tooltip(
        self.sb_filename_character_limit,
        "Maximum complete filename length before the extension. Long output paths may reduce it further.",
    )
    self.cb_4chan_filename = QtWidgets.QCheckBox("Only use uploader's original filename")
    self.global_utc_4chan_tooltip_filter = self.install_cursor_tooltip(
        self.cb_4chan_filename,
        "",
    )
    self.cb_4chan_utc_filename = QtWidgets.QCheckBox("CDN media identifier filenames")
    self.cb_4chan_print_date = QtWidgets.QCheckBox("Print date to filenames")
    self.lbl_4chan_download_option = QtWidgets.QLabel("4chan download option")
    self.dd_4chan_download_option = NoWheelComboBox()
    self.dd_4chan_download_option.addItem("Ask every time", "")
    self.dd_4chan_download_option.addItem("Only images", "images")
    self.dd_4chan_download_option.addItem("Only videos", "videos")
    self.dd_4chan_download_option.addItem("All images and videos", "all")
    self.cb_booru_md5_filename = QtWidgets.QCheckBox("Only use image MD5 as filename")
    self.global_utc_booru_tooltip_filter = self.install_cursor_tooltip(
        self.cb_booru_md5_filename,
        "",
    )
    self.cb_booru_utc_filename = QtWidgets.QCheckBox("CDN media identifier filenames")
    self.cb_booru_print_date = QtWidgets.QCheckBox("Print date to filenames")
    self.lbl_booru_download_option = QtWidgets.QLabel("Booru download option")
    self.dd_booru_download_option = NoWheelComboBox()
    self.dd_booru_download_option.addItem("Ask every time", "")
    self.dd_booru_download_option.addItem("Only images", "images")
    self.dd_booru_download_option.addItem("Only videos", "videos")
    self.dd_booru_download_option.addItem("All images and videos", "all")
    self.cb_pull_cookies = QtWidgets.QCheckBox("Pull cookies on program launch")

    self.lbl_cookies = QtWidgets.QLabel("Site cookies:")
    self.install_cursor_tooltip(self.lbl_cookies, "For logins, age verification, etc.")
    self.dd_cookies = NoWheelComboBox()
    from runtime_support import BROWSE_COOKIE_BROWSER_VALUE, COOKIE_BROWSER_CHOICES
    for label, value in COOKIE_BROWSER_CHOICES:
        self.dd_cookies.addItem(label, value)
    self.dd_cookies.addItem("Browse...", BROWSE_COOKIE_BROWSER_VALUE)
    self.install_cursor_tooltip(self.dd_cookies, "For logins, age verification, etc.")
    self.lbl_cookie_status = QtWidgets.QLabel("")
    self.lbl_cookie_status.setStyleSheet(f"color: {ui_color('error')};")

    self.lbl_filename = QtWidgets.QLabel("Filename format:")
    self.install_cursor_tooltip(self.lbl_filename, "Filename string will be dropped if it matches title.")
    self.dd_filename = NoWheelComboBox()
    self.dd_filename.addItems(["Filename only", "Title only", "Filename - Title", "Title - Filename"])
    self.dd_filename.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Fixed,
        QtWidgets.QSizePolicy.Policy.Fixed,
    )
    self.dd_filename.setMinimumWidth(185)

    self.lbl_date = QtWidgets.QLabel("YouTube: Filename date")
    self.rb_today = QtWidgets.QRadioButton("Use today's date")
    self.rb_upload = QtWidgets.QRadioButton("Use YouTube upload date")
    self.rb_today.setChecked(True)
    self.cb_youtube_timestamp_thumbnail = QtWidgets.QCheckBox("Timestamp thumbnail")
    self.install_cursor_tooltip(
        self.cb_youtube_timestamp_thumbnail,
        "When a timestamped URL is sent to queue, that frame will be the thumbnail.",
    )
    self.lbl_youtube_thumbnail = QtWidgets.QLabel("Thumbnail options:")
    self.dd_youtube_thumbnail = NoWheelComboBox()
    self.dd_youtube_thumbnail.addItem("Uploader's thumbnail", "uploader")
    self.dd_youtube_thumbnail.addItem("Community non-clickbait thumbnail", "community")
    self.youtube_thumbnail_tooltip_filter = self.install_cursor_tooltip(
        self.dd_youtube_thumbnail,
        "",
    )
    self.cb_youtube_retrieve_subtitles = QtWidgets.QCheckBox("Retrieve YouTube subtitles")
    self.cb_suno_watermark = QtWidgets.QCheckBox("Wipe Suno watermark")
    self.install_cursor_tooltip(
        self.cb_suno_watermark,
        "Removes Suno links and its original watermark while retaining mapped song metadata.",
    )
    self.cb_suno_skip_ai_art = QtWidgets.QCheckBox("Do not import AI-generated thumbnail/album art")
    self.install_cursor_tooltip(
        self.cb_suno_skip_ai_art,
        "Leaves Suno thumbnail and album artwork out of the downloaded MP3.",
    )
    self.cb_suno_retry_songs = QtWidgets.QCheckBox("Retry songs automatically")
    self.cb_suno_double_click_play = QtWidgets.QCheckBox("Double click opens song in default media player")
    self.install_cursor_tooltip(
        self.cb_suno_retry_songs,
        "Continuously attempts incomplete songs until a full download occurs.",
    )
    self.pb_suno_properties = QtWidgets.QPushButton("Windows properties...")
    self.lbl_youtube_subtitle_language = QtWidgets.QLabel("YouTube subtitle language:")
    self.dd_youtube_subtitle_language = NoWheelComboBox()
    populate_subtitle_language_combo(self.dd_youtube_subtitle_language)
    self.lbl_sponsorblock = QtWidgets.QLabel("SponsorBlock:")
    self.dd_sponsorblock = NoWheelComboBox()
    self.dd_sponsorblock.addItem("Add skip chapters", "chapters")
    self.dd_sponsorblock.addItem("Cut sponsor segments from video", "remove")
    self.dd_sponsorblock.addItem("Disable SponsorBlock integration", "disabled")
    self.sponsorblock_category_checks = {}

    self.dd_date = NoWheelComboBox()
    self.dd_date.addItems(["(filename) YYYY-MM-DD", "YYYY-MM-DD (filename)", "No date"])
    self.dd_date.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Fixed,
        QtWidgets.QSizePolicy.Policy.Fixed,
    )
    self.dd_date.setMinimumWidth(185)

    self.pb_update = QtWidgets.QPushButton("Force update dependencies")
    self.pb_site_blacklist = QtWidgets.QPushButton("Site blacklist")
    self.color_controls = {"ui": {}, "log": {}}
    self.pb_saved_color_schemes = QtWidgets.QPushButton("Color schemes")
    self.pb_reset_all_colors = QtWidgets.QPushButton("Reset all colors")
    self.pb_reset_ui_colors = QtWidgets.QPushButton("Reset UI colors")
    self.pb_reset_log_colors = QtWidgets.QPushButton("Reset log colors")

    def option_row(widget):
        row = QtWidgets.QHBoxLayout()
        row.addWidget(widget)
        row.addStretch()
        return row

    def two_item_row(left, right):
        row = QtWidgets.QHBoxLayout()
        row.addWidget(left)
        row.addWidget(right)
        row.addStretch()
        return row

    def default_sleep_row():
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.lbl_default_sleep)
        row.addWidget(self.sb_default_sleep)
        row.addWidget(self.lbl_default_sleep_units)
        row.addStretch()
        return row

    def add_section(title, items):
        section = CollapsibleSection(title)
        for item in items:
            if isinstance(item, QtWidgets.QWidget):
                section.content_layout.addWidget(item)
            else:
                section.content_layout.addLayout(item)
        self.options_layout.addWidget(section)
        self.option_sections.append(section)
        section.toggle_button.toggled.connect(self.update_options_master_toggle_text)
        return section

    def sponsorblock_category_row(category_id, label, color):
        row = QtWidgets.QHBoxLayout()
        cb = QtWidgets.QCheckBox(label)
        self.sponsorblock_category_checks[category_id] = cb
        swatch = QtWidgets.QLabel()
        swatch.setFixedSize(16, 16)
        swatch.setStyleSheet(
            f"background-color: {color}; border: 1px solid {ui_color('border')}; margin-left: 2px;"
        )
        row.addWidget(cb)
        row.addWidget(swatch)
        row.addStretch()
        return row

    log_color_tooltips = {
        "error": 'For words like "stop," "error," "delete," etc.',
        "alert": 'For words like "alert," "move," "sleep," etc.',
        "success": 'For words like "success," "ready," "restored," etc.',
    }
    ui_color_tooltips = {
        "success": "Color used for successful UI status indicators.",
        "error": "Color used for failed UI status indicators.",
        "warning": "Color used for waiting or attention UI status indicators.",
        "catalog_unlisted": "Color used for catalog videos that became unlisted.",
        "disabled_control": "Color used for controls disabled by another option.",
    }

    def color_row(section, key, label, default):
        row = QtWidgets.QHBoxLayout()
        label_widget = QtWidgets.QLabel(label)
        tooltip = (log_color_tooltips if section == "log" else ui_color_tooltips).get(key)
        if tooltip:
            self.install_cursor_tooltip(label_widget, tooltip)
        row.addWidget(label_widget)
        row.addStretch()
        control = HexColorControl(default)
        self.color_controls[section][key] = control
        row.addWidget(control)
        return row

    def color_subsection(title, section, definitions):
        subsection = CollapsibleSection(title)
        for key, label, default in definitions:
            subsection.content_layout.addLayout(color_row(section, key, label, default))
        return subsection

    cookie_layout = QtWidgets.QHBoxLayout()
    cookie_layout.addWidget(self.lbl_cookies)
    cookie_layout.addWidget(self.dd_cookies)
    cookie_layout.addWidget(self.lbl_cookie_status)
    cookie_layout.addStretch()

    date_opt_layout = QtWidgets.QHBoxLayout()
    self.rb_today.setText("Filename will use today's date")
    self.rb_upload.setText("Filename will use YouTube upload date")
    date_opt_layout.addWidget(self.rb_today)
    date_opt_layout.addWidget(self.rb_upload)
    date_opt_layout.addStretch()

    sponsorblock_category_rows = [
        sponsorblock_category_row(category_id, label, color)
        for category_id, label, color in SPONSORBLOCK_CATEGORY_DEFS
    ]
    self.lbl_sponsorblock_guidelines = QtWidgets.QLabel(
        '<a href="https://wiki.sponsor.ajay.app/w/Guidelines">SponsorBlock category guidelines</a>'
    )
    self.lbl_sponsorblock_guidelines.setTextFormat(QtCore.Qt.TextFormat.RichText)
    self.lbl_sponsorblock_guidelines.setTextInteractionFlags(
        QtCore.Qt.TextInteractionFlag.TextBrowserInteraction
    )
    self.lbl_sponsorblock_guidelines.setOpenExternalLinks(True)
    self.lbl_sponsorblock_guidelines.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Fixed,
        QtWidgets.QSizePolicy.Policy.Fixed,
    )

    add_section("General", [
        option_row(self.cb_shutdown),
        option_row(self.cb_extract_clipboard_urls),
        option_row(self.cb_autostart),
        option_row(self.cb_batch_download_folders),
        option_row(self.cb_remember_window_position),
        option_row(self.cb_ontop),
        option_row(self.cb_run_on_startup),
        option_row(self.cb_experimental_intro_trim),
        two_item_row(
            self.lbl_experimental_intro_trim_margin,
            self.dd_experimental_intro_trim_margin,
        ),
        two_item_row(self.lbl_font_size, self.dd_font_size),
        two_item_row(self.lbl_filesize_format, self.dd_filesize_format),
        default_sleep_row(),
        option_row(self.cb_pull_cookies),
        cookie_layout,
        option_row(self.pb_site_blacklist),
        option_row(self.pb_update),
    ])
    add_section("Filenames", [
        option_row(self.cb_utc_filename),
        option_row(self.cb_instagram_social_filename),
        option_row(self.cb_twitter_social_filename),
        option_row(self.cb_sadpanda_disable_date),
        option_row(self.cb_archive_org_disable_date),
        two_item_row(self.lbl_filename_character_limit, self.sb_filename_character_limit),
        self.lbl_filename,
        self.dd_filename,
        self.dd_date,
    ])
    add_section("Catalog", [
        option_row(self.cb_enable_catalog),
        option_row(self.cb_catalog_blur_sensitive_default),
        option_row(self.cb_catalog_double_click_full_post),
        self.catalog_platforms_widget,
    ])
    add_section("TV and Movies", [
        option_row(self.cb_episode_detection),
        option_row(self.cb_retrieve_subtitles),
        two_item_row(self.lbl_tv_movie_subtitle_language, self.dd_tv_movie_subtitle_language),
        self.tv_movie_filename_options,
    ])
    add_section("Articles && eCommerce", [
        option_row(self.cb_article_dark_mode),
        option_row(self.cb_article_embed_social_media),
        option_row(self.cb_article_download_social_media),
        option_row(self.pb_article_social_replies),
        option_row(self.pb_article_include_comments),
        option_row(self.pb_article_include_reviews),
        option_row(self.cb_suppress_article_oversize_warning),
        option_row(self.cb_suppress_article_count_warning),
    ])
    self.sponsorblock_section = CollapsibleSection("SponsorBlock")
    for sponsorblock_item in [
        two_item_row(self.lbl_sponsorblock, self.dd_sponsorblock),
        *sponsorblock_category_rows,
        option_row(self.lbl_sponsorblock_guidelines),
    ]:
        self.sponsorblock_section.content_layout.addLayout(sponsorblock_item)
    add_section("YouTube", [
        option_row(self.cb_youtube_download_full_playlist),
        option_row(self.cb_youtube_retrieve_subtitles),
        two_item_row(self.lbl_youtube_subtitle_language, self.dd_youtube_subtitle_language),
        option_row(self.cb_youtube_timestamp_thumbnail),
        two_item_row(self.lbl_youtube_thumbnail, self.dd_youtube_thumbnail),
        self.lbl_date,
        date_opt_layout,
        self.sponsorblock_section,
    ])
    add_section("Suno", [
        option_row(self.cb_suno_watermark),
        option_row(self.cb_suno_skip_ai_art),
        option_row(self.cb_suno_retry_songs),
        option_row(self.cb_suno_double_click_play),
        option_row(self.pb_suno_properties),
        option_row(QtWidgets.QLabel("Format: MP3")),
    ])
    add_section("4chan", [
        option_row(self.cb_4chan_filename),
        option_row(self.cb_4chan_utc_filename),
        option_row(self.cb_4chan_print_date),
        two_item_row(self.lbl_4chan_download_option, self.dd_4chan_download_option),
    ])
    add_section("Booru Sites", [
        option_row(self.cb_booru_md5_filename),
        option_row(self.cb_booru_utc_filename),
        option_row(self.cb_booru_print_date),
        two_item_row(self.lbl_booru_download_option, self.dd_booru_download_option),
    ])
    self.ui_color_section = color_subsection("UI", "ui", UI_COLOR_DEFS)
    self.log_color_section = color_subsection("Log", "log", LOG_COLOR_DEFS)
    self.color_scheme_section = CollapsibleSection("Custom Color Schemes")
    for scheme_button in (
        self.pb_saved_color_schemes,
        self.pb_reset_all_colors,
        self.pb_reset_ui_colors,
        self.pb_reset_log_colors,
    ):
        self.color_scheme_section.content_layout.addWidget(scheme_button, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
    add_section("Appearance", [
        self.ui_color_section,
        self.log_color_section,
        self.color_scheme_section,
    ])
    self.options_layout.addStretch()

    self.pb_catalog = QtWidgets.QPushButton("Catalog")
    self.pb_catalog.setVisible(False)
    self.pb_clear_urls = QtWidgets.QPushButton("Clear URL list")
    self.pb_send_to_queue = QtWidgets.QPushButton("Send to queue")

    btn_layout = QtWidgets.QHBoxLayout()
    btn_layout.addStretch()
    btn_layout.addWidget(self.pb_catalog)
    btn_layout.addWidget(self.pb_clear_urls)
    btn_layout.addWidget(self.pb_send_to_queue)
    self.gridLayout.addLayout(btn_layout, 1, 1, 1, 4)

    self.main_splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
    self.main_splitter.setChildrenCollapsible(False)
    self.main_splitter.setHandleWidth(8)
    self.main_splitter.setStyleSheet(splitter_stylesheet())
    self.verticalLayout.removeWidget(self.gb_params)
    self.verticalLayout.removeWidget(self.gb_downloads)
    self.main_splitter.addWidget(self.gb_params)
    self.main_splitter.addWidget(self.gb_downloads)
    self.verticalLayout.insertWidget(0, self.main_splitter)
    self.verticalLayout.setStretch(0, 1)
    self.verticalLayout.setStretch(1, 0)

    self.tw.setColumnCount(5)
    self.tw.setHeaderLabels(["URL", "Filesize", "Progress", "Status", "Batch Amount"])
    self._applying_column_ratios = False
    self._column_ratios = None
    self.tw.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Expanding,
        QtWidgets.QSizePolicy.Policy.Expanding,
    )
    self._center_delegate = CenterDelegate(self.tw)
    for col in range(self.tw.columnCount()):
        self.tw.setItemDelegateForColumn(col, self._center_delegate)
    header = self.tw.header()
    header.setStretchLastSection(False)
    header.setSectionsClickable(True)
    for col in range(self.tw.columnCount()):
        header.setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeMode.Interactive)
        self.tw.headerItem().setTextAlignment(col, QtCore.Qt.AlignmentFlag.AlignCenter)
    header.sectionResized.connect(self.on_tree_column_resized)
    header.sectionDoubleClicked.connect(self.reset_column_ratios)
    header.sectionClicked.connect(self.sort_downloads_by_column)
    self.tw.viewport().installEventFilter(self)
    self.statusBar.hide()

    self.tabs = StableTabWidget()
    self.gridLayout_3.removeWidget(self.tw)
    self.gridLayout_3.addWidget(self.tabs, 1, 0, 1, 1)
    self.tabs.addTab(self.tw, "Downloads")

    self.log_page = QtWidgets.QWidget()
    self.log_page.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Expanding,
        QtWidgets.QSizePolicy.Policy.Expanding,
    )
    self.log_page_layout = QtWidgets.QVBoxLayout(self.log_page)
    self.log_page_layout.setContentsMargins(0, 0, 0, 0)
    self.log_page_layout.setSpacing(0)

    self.log_widget = LogTextBrowser()
    self.log_widget.setReadOnly(True)
    self.log_widget.setFont(QtGui.QFont("Consolas", self.log_font_size))
    self.log_page_layout.addWidget(self.log_widget)
    self.log_widget.document().contentsChanged.connect(self.update_log_highlights)
    self.log_search_bar = QtWidgets.QFrame()
    self.log_search_bar.setObjectName("logSearchBar")
    self.log_search_bar.setStyleSheet(search_bar_stylesheet())
    search_layout = QtWidgets.QHBoxLayout(self.log_search_bar)
    search_layout.setContentsMargins(8, 4, 4, 4)
    search_layout.setSpacing(8)
    self.le_log_search = QtWidgets.QLineEdit()
    self.le_log_search.setPlaceholderText("Search log ")
    self.le_log_search.setFixedWidth(215)
    self.pb_log_find_prev = QtWidgets.QPushButton("^")
    self.pb_log_find_next = QtWidgets.QPushButton("v")
    for find_button in (self.pb_log_find_prev, self.pb_log_find_next):
        find_button.setFixedSize(22, 22)
    self.cb_log_highlight = QtWidgets.QCheckBox("Highlight All")
    self.cb_log_highlight.setChecked(True)
    self.cb_log_match_case = QtWidgets.QCheckBox("Match Case")
    self.cb_log_whole_words = QtWidgets.QCheckBox("Whole Words")
    self.lbl_log_search_hits = QtWidgets.QLabel("0/0")
    self.pb_log_find_close = QtWidgets.QPushButton("x")
    self.pb_log_find_close.setFixedSize(22, 22)
    search_layout.addWidget(self.le_log_search)
    search_layout.addWidget(self.pb_log_find_prev)
    search_layout.addWidget(self.pb_log_find_next)
    search_layout.addWidget(self.cb_log_highlight)
    search_layout.addWidget(self.cb_log_match_case)
    search_layout.addWidget(self.cb_log_whole_words)
    search_layout.addWidget(self.lbl_log_search_hits)
    search_layout.addStretch()
    search_layout.addWidget(self.pb_log_find_close)
    self.log_search_bar.hide()
    self.log_page_layout.addWidget(self.log_search_bar)
    self.tabs.addTab(self.log_page, "Log")
    self.tabs.addTab(self.options_widget, "Options")
    self.tabs.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Expanding,
        QtWidgets.QSizePolicy.Policy.Expanding,
    )
    self.tabs.setMinimumSize(0, 0)
    self.tabs.tabBar().installEventFilter(self)
    self._tab_switch_geometry = None
    self._tab_switch_size_locked = False

    self.log_handler = LogStringHandler()
    self.log_handler.setFormatter(HtmlFormatter())
    logging.getLogger().addHandler(self.log_handler)
    self.log_handler.log_signal.connect(self.log_widget.appendHtml)
    self.session_log_handler = SessionTextLogHandler()
    self.session_log_handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s (%(module)s:%(lineno)d) %(message)s",
        "%Y-%m-%d %H:%M:%S",
    ))
    logging.getLogger().addHandler(self.session_log_handler)
    self.log_widget.find_requested.connect(self.toggle_log_search)
    self.log_find_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+F"), self)
    self.log_find_shortcut.setContext(QtCore.Qt.ShortcutContext.ApplicationShortcut)
    self.log_find_shortcut.activated.connect(self.toggle_log_search)
    self.quit_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Q"), self)
    self.quit_shortcut.setContext(QtCore.Qt.ShortcutContext.ApplicationShortcut)
    self.quit_shortcut.activated.connect(self.close)
    self.force_quit_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Shift+Q"), self)
    self.force_quit_shortcut.setContext(QtCore.Qt.ShortcutContext.ApplicationShortcut)
    self.force_quit_shortcut.activated.connect(self.force_quit)
