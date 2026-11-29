from __future__ import annotations

from collections import defaultdict
import hashlib
import logging
from pathlib import Path
import threading
from urllib.parse import urlparse

from PySide6 import QtCore, QtGui, QtWidgets

from archive_org import group_archive_files
from catalog import (
    MISSING_TOOLTIP,
    PRIVATE_TOOLTIP,
    UNLISTED_TOOLTIP,
    bundled_platform_icon,
    catalog_entry_is_sensitive,
    catalog_snapshot,
    ensure_catalog_config,
    platform_label,
    platform_sort_key,
    refresh_all,
)
from color_theme import log_color, ui_color
from downloaders.filename import format_file_size
from ui.archive_dialog import ArchiveSelectionDialog


_KIND_ROLE = QtCore.Qt.ItemDataRole.UserRole
_DATA_ROLE = QtCore.Qt.ItemDataRole.UserRole + 1
_PRIVACY_ROLE = QtCore.Qt.ItemDataRole.UserRole + 2
_REAL_LABEL_ROLE = QtCore.Qt.ItemDataRole.UserRole + 3
_INLINE_ARCHIVE_FILE_LIMIT = 1500
_STATUS_SORT_CYCLE = ("downloaded", "available", "missing", "unlisted")
_STATUS_SORT_LABELS = {
    "downloaded": "Downloaded",
    "available": "Available",
    "missing": "Missing",
    "unlisted": "Unlisted",
}

logger = logging.getLogger(__name__)


class _CatalogSignals(QtCore.QObject):
    refreshed = QtCore.Signal()
    snapshot_ready = QtCore.Signal(int, object)
    snapshot_failed = QtCore.Signal(int, str)


class _BlurredContentDialog(QtWidgets.QDialog):
    def __init__(self, rows: list[tuple[str, str, bool, bool]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Blurred content")
        self.resize(620, 440)
        layout = QtWidgets.QVBoxLayout(self)
        self.tree = QtWidgets.QTreeWidget(self)
        self.tree.setHeaderLabels(("Catalog entry", "Privacy"))
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        for key, label, default, effective in rows:
            item = QtWidgets.QTreeWidgetItem([label, "Blurred" if effective else "Visible"])
            item.setData(0, _DATA_ROLE, (key, default))
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                0,
                QtCore.Qt.CheckState.Checked if effective else QtCore.Qt.CheckState.Unchecked,
            )
            self.tree.addTopLevelItem(item)
        self._check_anchor = None
        self.tree.itemClicked.connect(self._item_clicked)
        layout.addWidget(self.tree, 1)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _item_clicked(self, item, column) -> None:
        if column != 0:
            return
        if QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier:
            anchor = self._check_anchor
            if anchor is not None:
                rows = [self.tree.topLevelItem(index) for index in range(self.tree.topLevelItemCount())]
                if anchor in rows and item in rows:
                    start, end = sorted((rows.index(anchor), rows.index(item)))
                    blocked = self.tree.blockSignals(True)
                    for row in rows[start : end + 1]:
                        row.setCheckState(0, item.checkState(0))
                    self.tree.blockSignals(blocked)
        self._check_anchor = item

    def choices(self) -> list[tuple[str, bool, bool]]:
        result = []
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            key, default = item.data(0, _DATA_ROLE)
            result.append((key, default, item.checkState(0) == QtCore.Qt.CheckState.Checked))
        return result


class CatalogDialog(QtWidgets.QDialog):
    selection_requested = QtCore.Signal(object, object, str, str)

    def __init__(self, config: dict, filesize_mode: str = "binary", parent=None):
        super().__init__(parent)
        self.config = config
        self.filesize_mode = filesize_mode
        self.selected_source_url = ""
        self.catalog_mode = ""
        self._selected_files: list[dict] = []
        self._selected_urls: list[str] = []
        self._archive_view = None
        self._updating_checks = False
        self._check_anchor = None
        self._status_sort_index = -1
        self._active_sort_column = -1
        self._text_sort_descending = False
        self._date_sort_descending = {2: True, 3: True}
        self._population_generation = 0
        self._population_iterator = None
        self._population_count = 0
        self._population_total = 0
        self._population_context = None
        self._refresh_after_initial_population = False
        self._population_completion_text = ""
        self._population_silent = False
        self._search_generation = 0
        self._expansion_generation = 0
        self._showing_all = False
        self._signals = _CatalogSignals(self)
        self._signals.refreshed.connect(self._refresh_finished)
        self._signals.snapshot_ready.connect(self._snapshot_loaded)
        self._signals.snapshot_failed.connect(self._snapshot_failed)

        self.setWindowTitle("Catalog")
        self.resize(1040, 700)
        self.main_layout = QtWidgets.QVBoxLayout(self)

        self.status_label = QtWidgets.QLabel("Opening catalog...", self)
        self.main_layout.addWidget(self.status_label)

        self.load_progress = QtWidgets.QProgressBar(self)
        self.main_layout.addWidget(self.load_progress)
        self._set_load_progress_idle()

        self.search_edit = QtWidgets.QLineEdit(self)
        self.search_edit.setPlaceholderText("Search catalog")
        self.search_edit.setClearButtonEnabled(True)
        self.main_layout.addWidget(self.search_edit)

        self.catalog_page = QtWidgets.QWidget(self)
        catalog_layout = QtWidgets.QVBoxLayout(self.catalog_page)
        catalog_layout.setContentsMargins(0, 0, 0, 0)

        self.tree = QtWidgets.QTreeWidget(self.catalog_page)
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(("Platform", "Status", "Upload date", "Date downloaded"))
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            self.tree.header().setSectionResizeMode(column, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        catalog_layout.addWidget(self.tree, 1)

        buttons = QtWidgets.QHBoxLayout()
        self.refresh_button = QtWidgets.QPushButton("Refresh", self.catalog_page)
        self.show_all_button = QtWidgets.QPushButton("Show all", self.catalog_page)
        self.blur_button = QtWidgets.QPushButton("Blurred content...", self.catalog_page)
        self.download_button = QtWidgets.QPushButton("Download selected", self.catalog_page)
        close_button = QtWidgets.QPushButton("Close", self.catalog_page)
        self.download_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.blur_button.setEnabled(False)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.show_all_button)
        buttons.addWidget(self.blur_button)
        buttons.addStretch()
        buttons.addWidget(self.download_button)
        buttons.addWidget(close_button)
        catalog_layout.addLayout(buttons)
        self.main_layout.addWidget(self.catalog_page, 1)

        self.archive_holder = QtWidgets.QWidget(self)
        self.archive_holder_layout = QtWidgets.QVBoxLayout(self.archive_holder)
        self.archive_holder_layout.setContentsMargins(0, 0, 0, 0)
        self.archive_holder.setVisible(False)
        self.main_layout.addWidget(self.archive_holder, 1)

        self.tree.itemChanged.connect(self._item_changed)
        self.tree.itemClicked.connect(self._checkbox_item_clicked)
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        self.tree.itemExpanded.connect(self._archive_item_expanded)
        self.tree.header().sectionClicked.connect(self._header_clicked)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)
        self.search_edit.textChanged.connect(self._filter_catalog)
        self.refresh_button.clicked.connect(self._refresh)
        self.show_all_button.clicked.connect(self._toggle_show_all)
        self.blur_button.clicked.connect(self._manage_blurred_content)
        self.download_button.clicked.connect(self._accept_social_selection)
        close_button.clicked.connect(self.reject)

        QtCore.QTimer.singleShot(50, self._populate)

    @staticmethod
    def _item_identity(item) -> str:
        data = item.data(0, _DATA_ROLE) or {}
        return str(data.get("_privacy_key") or data.get("url") or "")

    @staticmethod
    def _archive_file_identity(file_info: dict) -> str:
        return "\n".join(
            (
                str(file_info.get("identifier") or ""),
                str(file_info.get("name") or file_info.get("url") or ""),
            )
        )

    def _capture_tree_state(self) -> dict:
        expanded = set()
        selected = set()
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item = iterator.value()
            identity = self._item_identity(item)
            if identity and item.isExpanded():
                expanded.add(identity)
            if identity and item.isSelected():
                selected.add(identity)
            iterator += 1
        return {
            "expanded": expanded,
            "selected": selected,
            "scroll": self.tree.verticalScrollBar().value(),
        }

    @staticmethod
    def _make_checkable(item, checked=False) -> None:
        item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(
            0,
            QtCore.Qt.CheckState.Checked if checked else QtCore.Qt.CheckState.Unchecked,
        )

    def _population_state(self) -> tuple[dict, set[str], set[str]]:
        tree_state = self._capture_tree_state()
        checked_urls = set()
        checked_archive_files = set()
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            existing = iterator.value()
            if (
                existing.data(0, _KIND_ROLE) == "item"
                and existing.checkState(0) == QtCore.Qt.CheckState.Checked
            ):
                data = existing.data(0, _DATA_ROLE) or {}
                url = str(data.get("url") or "")
                if url:
                    checked_urls.add(url)
            elif (
                existing.data(0, _KIND_ROLE) == "archive_file"
                and existing.checkState(0) == QtCore.Qt.CheckState.Checked
            ):
                data = existing.data(0, _DATA_ROLE) or {}
                checked_archive_files.add(self._archive_file_identity(data.get("_file") or data))
            iterator += 1
        return tree_state, checked_urls, checked_archive_files

    def _set_load_progress_idle(self) -> None:
        self.load_progress.setRange(0, 100)
        self.load_progress.setValue(0)
        self.load_progress.setFormat("")
        self.load_progress.setTextVisible(False)
        self.load_progress.setVisible(True)

    def _populate(self, completion_text: str = "", *, silent: bool = False) -> None:
        self._search_generation += 1
        self._expansion_generation += 1
        self._population_generation += 1
        generation = self._population_generation
        tree_state, checked_urls, checked_archive_files = self._population_state()
        self._population_completion_text = completion_text
        self._population_silent = bool(silent)
        self._population_iterator = None
        self._population_context = None
        self.refresh_button.setEnabled(False)
        self.blur_button.setEnabled(False)
        self.download_button.setEnabled(False)
        if silent:
            self.status_label.setVisible(False)
        else:
            self.status_label.setText(
                "Applying refreshed catalog..." if completion_text else "Reading saved catalog..."
            )
            self.status_label.setVisible(True)
        self.load_progress.setRange(0, 0)
        self.load_progress.setTextVisible(False)
        self.load_progress.setVisible(True)

        def load_snapshot() -> None:
            try:
                rows = catalog_snapshot()
            except Exception as exc:
                logger.exception("Catalog snapshot could not be loaded.")
                self._signals.snapshot_failed.emit(generation, str(exc))
                return
            self._signals.snapshot_ready.emit(
                generation,
                (rows, tree_state, checked_urls, checked_archive_files),
            )

        threading.Thread(
            target=load_snapshot,
            name="rbd-catalog-snapshot",
            daemon=True,
        ).start()

    @staticmethod
    def _snapshot_population_total(rows: list[dict]) -> int:
        total = 0
        for catalog in rows:
            items = catalog.get("items") or {}
            total += 1 + len(items)
        return max(1, total)

    @QtCore.Slot(int, object)
    def _snapshot_loaded(self, generation: int, payload: object) -> None:
        if generation != self._population_generation or not isinstance(payload, tuple):
            return
        rows, tree_state, checked_urls, checked_archive_files = payload
        self._checked_archive_files = set(checked_archive_files)
        blocked = self.tree.blockSignals(True)
        self.tree.clear()
        self._population_total = self._snapshot_population_total(rows)
        self._population_count = 0
        self._population_context = {
            "generation": generation,
            "tree_state": tree_state,
            "blocked": blocked,
        }
        self._population_phase = "build"
        self._population_iterator = self._population_rows(
            rows,
            checked_urls,
            checked_archive_files,
        )
        if not self._population_silent:
            self.status_label.setText(f"Loading catalog... 0/{self._population_total} rows")
        self.load_progress.setRange(0, self._population_total)
        self.load_progress.setValue(0)
        self.load_progress.setFormat("%v / %m rows")
        self.load_progress.setTextVisible(True)
        QtCore.QTimer.singleShot(0, self._drain_population_batch)

    @QtCore.Slot(int, str)
    def _snapshot_failed(self, generation: int, message: str) -> None:
        if generation != self._population_generation:
            return
        self.status_label.setText(f"Catalog could not be loaded: {message}")
        self.status_label.setVisible(True)
        self._set_load_progress_idle()
        self.refresh_button.setEnabled(True)
        self.blur_button.setEnabled(self.tree.topLevelItemCount() > 0)

    def _drain_population_batch(self) -> None:
        context = self._population_context or {}
        if context.get("generation") != self._population_generation:
            return
        iterator = self._population_iterator
        if iterator is None:
            return
        batch_size = 140 if self._population_phase == "build" else 280
        try:
            for _ in range(batch_size):
                next(iterator)
                if self._population_phase == "build":
                    self._population_count += 1
        except StopIteration:
            if self._population_phase == "build":
                self._apply_active_sort()
                self._population_phase = "finalize"
                self._population_iterator = self._finalize_population_rows(
                    context["tree_state"]
                )
                if not self._population_silent:
                    self.status_label.setText("Finalizing catalog...")
                self.load_progress.setRange(0, self._population_total)
                self.load_progress.setValue(self._population_total)
                self.load_progress.setTextVisible(False)
                QtCore.QTimer.singleShot(0, self._drain_population_batch)
                return
            self._finish_population()
            return

        if self._population_phase == "build":
            progress = min(self._population_count, self._population_total)
            self.load_progress.setValue(progress)
            if not self._population_silent:
                self.status_label.setText(
                    f"Loading catalog... {progress}/{self._population_total} rows"
                )
        QtCore.QTimer.singleShot(0, self._drain_population_batch)

    def _finalize_population_rows(self, tree_state: dict):
        overrides = self._privacy_overrides()
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item = iterator.value()
            identity = self._item_identity(item)
            expandable = item.data(0, _KIND_ROLE) in {"platform", "uploader", "archive"}
            item.setExpanded(
                expandable
                and (
                    self._showing_all
                    or identity in tree_state.get("expanded", set())
                )
            )
            item.setSelected(identity in tree_state.get("selected", set()))
            data = item.data(0, _DATA_ROLE) or {}
            key = str(data.get("_privacy_key") or "")
            parent = item.parent()
            inherited = bool(parent and parent.data(0, _PRIVACY_ROLE))
            default = bool(data.get("_privacy_default")) or inherited
            effective = bool(overrides[key]) if key in overrides else default
            self._apply_item_privacy(item, effective)
            iterator += 1
            yield
        self.tree.verticalScrollBar().setValue(int(tree_state.get("scroll") or 0))

    def _finish_population(self) -> None:
        context = self._population_context or {}
        self._population_iterator = None
        self._population_context = None
        self.tree.blockSignals(bool(context.get("blocked")))
        self._item_changed()
        self._filter_catalog(self.search_edit.text())
        self.refresh_button.setEnabled(True)
        self.blur_button.setEnabled(self.tree.topLevelItemCount() > 0)
        if self._refresh_after_initial_population:
            self._refresh_after_initial_population = False
            self.status_label.setVisible(False)
            self._set_load_progress_idle()
            self._refresh(silent=True)
            return
        if self._population_silent:
            self.status_label.setVisible(False)
        else:
            self.status_label.setText(self._population_completion_text or "Catalog loaded.")
            self.status_label.setVisible(True)
        self._set_load_progress_idle()
        if not self._population_silent:
            QtCore.QTimer.singleShot(2500, self._hide_finished_status)

    def _hide_finished_status(self) -> None:
        if self.refresh_button.isEnabled() and self._population_iterator is None:
            self.status_label.setVisible(False)
            self._set_load_progress_idle()

    def _filter_catalog(self, text: str) -> None:
        query = str(text or "").strip().casefold()
        self._search_generation += 1
        generation = self._search_generation
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        rows = []
        own_matches: set[int] = set()
        ancestor_matches: set[int] = set()

        def scan_batch() -> None:
            nonlocal iterator
            if generation != self._search_generation:
                return
            for _ in range(350):
                item = iterator.value()
                if item is None:
                    apply_batch(0)
                    return
                rows.append(item)
                if query:
                    if item.data(0, _PRIVACY_ROLE):
                        searchable = " ".join(
                            item.text(column) for column in range(item.columnCount())
                        )
                    else:
                        data = item.data(0, _DATA_ROLE) or {}
                        searchable = " ".join(
                            [item.text(column) for column in range(item.columnCount())]
                            + [
                                str(data.get("title") or ""),
                                str(data.get("url") or ""),
                                str(data.get("profile_url") or ""),
                                str(data.get("uploader_name") or ""),
                                str(data.get("profile_handle") or ""),
                            ]
                        )
                    if query in searchable.casefold():
                        own_matches.add(id(item))
                        parent = item.parent()
                        while parent is not None:
                            ancestor_matches.add(id(parent))
                            parent = parent.parent()
                iterator += 1
            QtCore.QTimer.singleShot(0, scan_batch)

        def apply_batch(start: int) -> None:
            if generation != self._search_generation:
                return
            end = min(len(rows), start + 350)
            for item in rows[start:end]:
                if not query:
                    visible = True
                else:
                    visible = id(item) in own_matches or id(item) in ancestor_matches
                    parent = item.parent()
                    while not visible and parent is not None:
                        visible = id(parent) in own_matches
                        parent = parent.parent()
                item.setHidden(not visible)
            if end < len(rows):
                QtCore.QTimer.singleShot(0, lambda: apply_batch(end))
                return

        QtCore.QTimer.singleShot(0, scan_batch)

    def _toggle_show_all(self) -> None:
        self._showing_all = not self._showing_all
        self.show_all_button.setText("Hide all" if self._showing_all else "Show all")
        self._apply_expansion_mode()

    def _apply_expansion_mode(self) -> None:
        self._expansion_generation += 1
        generation = self._expansion_generation
        rows = []
        for platform_index in range(self.tree.topLevelItemCount()):
            platform = self.tree.topLevelItem(platform_index)
            rows.append((platform, self._showing_all and not platform.isHidden()))
            for uploader_index in range(platform.childCount()):
                uploader = platform.child(uploader_index)
                rows.append((uploader, self._showing_all and not uploader.isHidden()))
                for item_index in range(uploader.childCount()):
                    item = uploader.child(item_index)
                    if item.childCount():
                        rows.append((item, False))

        def apply_batch(start: int = 0) -> None:
            if generation != self._expansion_generation:
                return
            end = min(len(rows), start + 120)
            for item, expanded in rows[start:end]:
                item.setExpanded(expanded)
            if end < len(rows):
                QtCore.QTimer.singleShot(0, lambda: apply_batch(end))

        QtCore.QTimer.singleShot(0, apply_batch)

    def _population_rows(
        self,
        snapshot: list[dict],
        checked_urls: set[str],
        checked_archive_files: set[str],
    ):
        grouped = defaultdict(list)
        for catalog in snapshot:
            grouped[str(catalog.get("platform") or "other")].append(catalog)

        icon_paths = {}
        for platform, catalogs in grouped.items():
            icon_paths[platform] = "" if platform == "profile_media" else (
                bundled_platform_icon(platform) or next(
                    (
                        str(row.get("favicon_path") or "")
                        for row in catalogs
                        if Path(str(row.get("favicon_path") or "")).is_file()
                    ),
                    "",
                )
            )

        for platform in sorted(
            grouped,
            key=lambda value: platform_sort_key(value, bool(icon_paths.get(value))),
        ):
            catalogs = grouped[platform]
            total = sum(len(row.get("items") or {}) or int(row.get("item_count") or 0) for row in catalogs)
            downloaded = sum(
                1
                for row in catalogs
                for item in (row.get("items") or {}).values()
                if item.get("downloaded")
            )
            platform_item = QtWidgets.QTreeWidgetItem(
                [platform_label(platform), f"{downloaded}/{total}", "", ""]
            )
            platform_item.setData(0, _KIND_ROLE, "platform")
            platform_data = {
                "platform": platform,
                "_privacy_key": f"platform:{platform}",
                "_privacy_default": False,
                "_has_icon": bool(icon_paths.get(platform)),
            }
            platform_item.setData(0, _DATA_ROLE, platform_data)
            platform_item.setData(0, _REAL_LABEL_ROLE, platform_label(platform))
            icon_path = icon_paths.get(platform, "")
            if icon_path and Path(icon_path).is_file():
                platform_item.setIcon(0, QtGui.QIcon(icon_path))
            platform_item.setToolTip(0, f"{platform_label(platform)}: {total} known item(s)")
            self.tree.addTopLevelItem(platform_item)

            for catalog in catalogs:
                items = catalog.get("items") or {}
                item_total = len(items) or int(catalog.get("item_count") or 0)
                item_downloaded = sum(1 for item in items.values() if item.get("downloaded"))
                uploader_label = self._uploader_label(catalog, platform)
                uploader = QtWidgets.QTreeWidgetItem(
                    platform_item,
                    [
                        uploader_label,
                        f"{item_downloaded}/{item_total}",
                        "",
                        "",
                    ],
                )
                uploader.setData(0, _KIND_ROLE, "archive" if platform == "archive_org" else "uploader")
                catalog_data = dict(catalog)
                catalog_data["_privacy_key"] = f"catalog:{catalog.get('key') or hashlib.sha256(str(catalog.get('profile_url') or '').encode('utf-8')).hexdigest()[:24]}"
                catalog_data["_privacy_default"] = bool(
                    ensure_catalog_config(self.config).get(
                        "blur_sensitive_entries_by_default", False
                    )
                    and catalog_entry_is_sensitive(catalog)
                )
                uploader.setData(0, _DATA_ROLE, catalog_data)
                uploader.setData(0, _REAL_LABEL_ROLE, uploader_label)
                profile_tooltip = str(catalog.get("profile_url") or "")
                if catalog.get("private"):
                    profile_tooltip = f"{profile_tooltip}\n{PRIVATE_TOOLTIP}"
                    uploader.setToolTip(1, PRIVATE_TOOLTIP)
                uploader.setToolTip(0, profile_tooltip)
                yield
                if platform == "archive_org":
                    uploader.setForeground(1, QtGui.QBrush(QtGui.QColor(log_color("alert"))))
                    self._make_checkable(uploader)
                    for item in sorted(
                        items.values(), key=lambda row: str(row.get("title") or "").casefold()
                    ):
                        status = str(item.get("status") or "available")
                        child = QtWidgets.QTreeWidgetItem(
                            uploader,
                            [
                                str(item.get("title") or item.get("id") or "Untitled"),
                                self._status_text(status, bool(item.get("downloaded"))),
                                "",
                                self._display_date(item.get("downloaded_at")),
                            ],
                        )
                        child.setData(0, _KIND_ROLE, "archive_item")
                        child_data = dict(item)
                        child_data["_privacy_key"] = self._child_privacy_key(catalog_data, item)
                        child_data["_privacy_default"] = False
                        child.setData(0, _DATA_ROLE, child_data)
                        child.setData(0, _REAL_LABEL_ROLE, child.text(0))
                        self._make_checkable(child)
                        child.setToolTip(
                            0,
                            f"{str(item.get('url') or '')}\nUse the checkboxes below or double-click to refresh metadata.",
                        )
                        self._apply_status(child, status, bool(item.get("downloaded")))
                        yield
                        files = [entry for entry in item.get("files") or [] if isinstance(entry, dict)]
                        if status == "missing" or not files:
                            child.setFlags(child.flags() & ~QtCore.Qt.ItemFlag.ItemIsEnabled)
                            continue
                        placeholder = QtWidgets.QTreeWidgetItem(
                            child,
                            [f"{len(files)} files; expand this item to load", "", "", ""],
                        )
                        placeholder.setData(0, _KIND_ROLE, "archive_placeholder")
                        placeholder.setFlags(
                            placeholder.flags() & ~QtCore.Qt.ItemFlag.ItemIsSelectable
                        )
                    self._sync_check_state(uploader)
                    continue
                self._make_checkable(uploader)
                for item in sorted(
                    items.values(),
                    key=lambda row: (str(row.get("upload_date") or ""), str(row.get("title") or "").casefold()),
                    reverse=True,
                ):
                    status = str(item.get("status") or "available")
                    downloaded_at = str(item.get("downloaded_at") or "")
                    child = QtWidgets.QTreeWidgetItem(
                        uploader,
                        [
                            str(item.get("title") or item.get("url") or "Untitled"),
                            self._status_text(status, bool(item.get("downloaded"))),
                            self._display_date(item.get("upload_date")),
                            self._display_date(downloaded_at),
                        ],
                    )
                    child.setData(0, _KIND_ROLE, "item")
                    child_data = dict(item)
                    child_data["_privacy_key"] = self._child_privacy_key(catalog_data, item)
                    child_data["_privacy_default"] = False
                    child.setData(0, _DATA_ROLE, child_data)
                    child.setData(0, _REAL_LABEL_ROLE, child.text(0))
                    self._make_checkable(child, str(item.get("url") or "") in checked_urls)
                    if status == "missing" or not item.get("url"):
                        child.setFlags(child.flags() & ~QtCore.Qt.ItemFlag.ItemIsEnabled)
                    self._apply_status(child, status, bool(item.get("downloaded")))
                    child.setToolTip(
                        0,
                        str(item.get("url") or "Authenticated media; no permanent page URL was provided."),
                    )
                    yield
                self._sync_check_state(uploader)

    def _archive_item_expanded(self, item) -> None:
        if item.data(0, _KIND_ROLE) != "archive_item" or item.childCount() != 1:
            return
        placeholder = item.child(0)
        if placeholder.data(0, _KIND_ROLE) != "archive_placeholder":
            return
        item_data = item.data(0, _DATA_ROLE) or {}
        files = [entry for entry in item_data.get("files") or [] if isinstance(entry, dict)]
        if len(files) > _INLINE_ARCHIVE_FILE_LIMIT:
            placeholder.setText(
                0,
                f"{len(files)} files; use Open item to browse this large file list",
            )
            placeholder.setToolTip(
                0,
                "Inline expansion is suppressed to keep Catalog responsive.",
            )
            placeholder.setData(0, _KIND_ROLE, "archive_suppressed")
            return

        parent_checked = item.checkState(0) == QtCore.Qt.CheckState.Checked
        privacy_key = str(item_data.get("_privacy_key") or "")
        status = str(item_data.get("status") or "available")
        downloaded = bool(item_data.get("downloaded"))
        checked_identities = set(getattr(self, "_checked_archive_files", set()))
        blocked = self.tree.blockSignals(True)
        item.takeChildren()
        try:
            for format_label, grouped_files in group_archive_files(files):
                format_size = sum(int(entry.get("size") or 0) for entry in grouped_files)
                group = QtWidgets.QTreeWidgetItem(
                    item,
                    [
                        f"{format_label} FILES",
                        format_file_size(format_size, self.filesize_mode),
                        f"{len(grouped_files)} file(s)",
                        "",
                    ],
                )
                group.setData(0, _KIND_ROLE, "archive_format")
                group_data = {
                    "status": status,
                    "downloaded": downloaded,
                    "_privacy_key": f"{privacy_key}:format:{hashlib.sha256(format_label.encode('utf-8')).hexdigest()[:16]}",
                    "_privacy_default": False,
                }
                group.setData(0, _DATA_ROLE, group_data)
                group.setData(0, _REAL_LABEL_ROLE, group.text(0))
                self._make_checkable(group, parent_checked)
                for raw_file in grouped_files:
                    file_info = dict(raw_file)
                    file_info.setdefault("identifier", str(item_data.get("id") or ""))
                    file_identity = self._archive_file_identity(file_info)
                    label = str(file_info.get("title") or file_info.get("name") or "Untitled")
                    file_row = QtWidgets.QTreeWidgetItem(
                        group,
                        [
                            label,
                            format_file_size(int(file_info.get("size") or 0), self.filesize_mode),
                            str(file_info.get("name") or ""),
                            "",
                        ],
                    )
                    file_row.setData(0, _KIND_ROLE, "archive_file")
                    file_data = dict(file_info)
                    file_data.update(
                        {
                            "status": status,
                            "downloaded": downloaded,
                            "_file": file_info,
                            "_privacy_key": f"{group_data['_privacy_key']}:file:{hashlib.sha256(file_identity.encode('utf-8')).hexdigest()[:16]}",
                            "_privacy_default": False,
                        }
                    )
                    file_row.setData(0, _DATA_ROLE, file_data)
                    file_row.setData(0, _REAL_LABEL_ROLE, label)
                    self._make_checkable(
                        file_row,
                        parent_checked or file_identity in checked_identities,
                    )
                    file_row.setToolTip(0, str(file_info.get("url") or ""))
                self._sync_check_state(group)
            self._sync_check_state(item)
            self._update_ancestor_checks(item.parent())
            item.setExpanded(True)
        finally:
            self.tree.blockSignals(blocked)
        if item.data(0, _PRIVACY_ROLE):
            for group_index in range(item.childCount()):
                group = item.child(group_index)
                group.setData(0, _PRIVACY_ROLE, True)
                group.setText(0, "\u2588" * 12)
                for column in range(group.columnCount()):
                    group.setToolTip(column, "Blurred for privacy.")
                for file_index in range(group.childCount()):
                    file_row = group.child(file_index)
                    file_row.setData(0, _PRIVACY_ROLE, True)
                    file_row.setText(0, "\u2588" * 12)
                    for column in range(file_row.columnCount()):
                        file_row.setToolTip(column, "Blurred for privacy.")
        self._update_download_button()
        search_text = self.search_edit.text()
        if search_text.strip():
            self._filter_catalog(search_text)

    @staticmethod
    def _display_date(value) -> str:
        text = str(value or "")
        if len(text) == 8 and text.isdigit():
            return f"{text[:4]}-{text[4:6]}-{text[6:]}"
        return text[:10]

    @staticmethod
    def _uploader_label(catalog: dict, platform: str) -> str:
        name = str(catalog.get("uploader_name") or platform_label(platform)).strip()
        if platform == "archive_org":
            return name
        handle = str(catalog.get("profile_handle") or "").strip().lstrip("@")
        if not handle:
            try:
                parts = [part for part in urlparse(str(catalog.get("profile_url") or "")).path.split("/") if part]
                handle = parts[-1].lstrip("@") if parts else ""
            except Exception:
                handle = ""
        identity = name
        if handle and handle.casefold() != name.casefold().lstrip("@"):
            return f"{name} ({handle}, \U0001f512)" if catalog.get("private") else f"{name} ({handle})"
        return f"{name} (\U0001f512)" if catalog.get("private") else identity

    @staticmethod
    def _child_privacy_key(catalog: dict, item: dict) -> str:
        identity = str(item.get("id") or item.get("url") or item.get("title") or "")
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        return f"item:{catalog.get('_privacy_key', 'catalog')}:{digest}"

    def _privacy_overrides(self) -> dict:
        return ensure_catalog_config(self.config)["privacy_overrides"]

    def _save_privacy(self) -> None:
        callback = getattr(self.parent(), "save_config", None)
        if callable(callback):
            callback()

    @staticmethod
    def _apply_item_privacy(item, effective: bool) -> None:
        item.setData(0, _PRIVACY_ROLE, effective)
        if effective:
            item.setText(0, "\u2588" * 12)
            for column in range(item.columnCount()):
                item.setToolTip(column, "Blurred for privacy.")
            return
        real_label = item.data(0, _REAL_LABEL_ROLE)
        if real_label is not None:
            item.setText(0, str(real_label))
        for column in range(item.columnCount()):
            if item.toolTip(column) == "Blurred for privacy.":
                item.setToolTip(column, "")
        data = item.data(0, _DATA_ROLE) or {}
        if item.data(0, _KIND_ROLE) in {"item", "archive_item"}:
            CatalogDialog._apply_status(
                item,
                str(data.get("status") or "available"),
                bool(data.get("downloaded")),
            )

    def _apply_privacy_masks(self) -> None:
        overrides = self._privacy_overrides()
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item = iterator.value()
            data = item.data(0, _DATA_ROLE) or {}
            key = str(data.get("_privacy_key") or "")
            parent = item.parent()
            inherited = bool(parent and parent.data(0, _PRIVACY_ROLE))
            default = bool(data.get("_privacy_default")) or inherited
            effective = bool(overrides[key]) if key in overrides else default
            self._apply_item_privacy(item, effective)
            iterator += 1

    @staticmethod
    def _item_and_descendants(item) -> list:
        rows = [item]
        for index in range(item.childCount()):
            rows.extend(CatalogDialog._item_and_descendants(item.child(index)))
        return rows

    def _set_items_privacy(self, items: list, blurred: bool) -> None:
        overrides = self._privacy_overrides()
        selected_ids = {id(item) for item in items}
        roots = []
        for item in items:
            parent = item.parent()
            if not any(id(ancestor) in selected_ids for ancestor in self._ancestor_items(parent)):
                roots.append(item)
        for root in roots:
            descendants = self._item_and_descendants(root)
            root_data = root.data(0, _DATA_ROLE) or {}
            root_key = str(root_data.get("_privacy_key") or "")
            if root_key:
                overrides[root_key] = bool(blurred)
            for descendant in descendants[1:]:
                data = descendant.data(0, _DATA_ROLE) or {}
                key = str(data.get("_privacy_key") or "")
                if key:
                    overrides.pop(key, None)

    @staticmethod
    def _ancestor_items(item) -> list:
        ancestors = []
        while item is not None:
            ancestors.append(item)
            item = item.parent()
        return ancestors

    @staticmethod
    def _owning_catalog_rows(items: list) -> list[dict]:
        catalogs = []
        seen = set()
        for selected in items:
            candidates = []
            if selected.data(0, _KIND_ROLE) == "platform":
                candidates.extend(
                    selected.child(index) for index in range(selected.childCount())
                )
            else:
                owner = selected
                while owner is not None and owner.data(0, _KIND_ROLE) not in {
                    "uploader",
                    "archive",
                }:
                    owner = owner.parent()
                if owner is not None:
                    candidates.append(owner)
            for owner in candidates:
                data = owner.data(0, _DATA_ROLE) or {}
                identity = (
                    str(data.get("platform") or ""),
                    str(data.get("key") or ""),
                    str(data.get("profile_url") or ""),
                )
                if identity in seen or not any(identity):
                    continue
                seen.add(identity)
                catalogs.append(dict(data))
        return catalogs

    def _remove_catalog_rows(self, catalogs: list[dict]) -> None:
        if not catalogs:
            return
        count = len(catalogs)
        noun = "catalog" if count == 1 else "catalogs"
        answer = QtWidgets.QMessageBox.question(
            self,
            "Remove from Catalog",
            f"Remove {count} selected {noun} from RBD?\n\n"
            "Downloaded files will not be deleted. A later download from the same uploader may create the catalog again.",
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.Cancel,
            QtWidgets.QMessageBox.StandardButton.Cancel,
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        from catalog import remove_catalogs

        removed = remove_catalogs(catalogs)
        if removed <= 0:
            QtWidgets.QMessageBox.warning(
                self,
                "Catalog removal failed",
                "RBD could not remove the selected catalog data.",
            )
            return
        logger.info(f"Removed {removed} catalog entr{'y' if removed == 1 else 'ies'}.")
        callback = getattr(self.parent(), "catalog_contents_changed", None)
        if callable(callback):
            callback()
        self._populate()

    @staticmethod
    def _valid_browser_url(value) -> str:
        url = str(value or "").strip()
        try:
            parsed = urlparse(url)
        except Exception:
            return ""
        return url if parsed.scheme.casefold() in {"http", "https"} and parsed.hostname else ""

    @staticmethod
    def _platform_browser_url(data: dict) -> str:
        platform = str(data.get("platform") or "")
        handle = str(data.get("profile_handle") or "").strip().lstrip("@")
        if platform == "twitter" and not handle.isdigit() and 1 <= len(handle) <= 15 and all(
            character.isascii() and (character.isalnum() or character == "_")
            for character in handle
        ):
            return f"https://twitter.com/{handle}"
        if platform == "twitter":
            return "https://twitter.com/" if not data.get("profile_url") else ""
        return ""

    @classmethod
    def _browser_url_for_item(cls, item, prefer_social_post: bool = False) -> str:
        if prefer_social_post and item.data(0, _KIND_ROLE) == "item":
            data = item.data(0, _DATA_ROLE) or {}
            post_url = cls._valid_browser_url(data.get("post_url"))
            if post_url:
                return post_url
        current = item
        while current is not None:
            data = current.data(0, _DATA_ROLE) or {}
            file_data = data.get("_file") if isinstance(data.get("_file"), dict) else {}
            item_url = cls._valid_browser_url(data.get("url"))
            if item_url:
                return item_url
            platform_url = cls._platform_browser_url(data)
            if platform_url:
                return platform_url
            for candidate in (
                data.get("profile_url"),
                data.get("webpage_url"),
                data.get("source_url"),
                file_data.get("url"),
            ):
                url = cls._valid_browser_url(candidate)
                if url:
                    return url
            current = current.parent()

        pending = [item.child(index) for index in range(item.childCount())]
        while pending:
            child = pending.pop(0)
            data = child.data(0, _DATA_ROLE) or {}
            platform_url = cls._platform_browser_url(data)
            if platform_url:
                return platform_url
            for candidate in (data.get("profile_url"), data.get("url")):
                url = cls._valid_browser_url(candidate)
                if url:
                    parsed = urlparse(url)
                    return f"{parsed.scheme}://{parsed.netloc}/"
            pending.extend(child.child(index) for index in range(child.childCount()))
        return ""

    def _open_item_in_browser(self, item, prefer_social_post: bool = False) -> None:
        url = self._browser_url_for_item(item, prefer_social_post)
        if not url:
            logger.warning("Catalog entry has no browser URL.")
            return
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl(url)):
            logger.warning(f"Could not open Catalog URL in the default browser: {url}")

    def _show_context_menu(self, point) -> None:
        item = self.tree.itemAt(point)
        if item is None:
            return
        data = item.data(0, _DATA_ROLE) or {}
        key = str(data.get("_privacy_key") or "")
        if not key:
            return
        if not item.isSelected():
            self.tree.clearSelection()
            item.setSelected(True)
        targets = self.tree.selectedItems() or [item]
        catalogs = self._owning_catalog_rows(targets)
        blurred = bool(item.data(0, _PRIVACY_ROLE))
        menu = QtWidgets.QMenu(self)
        open_browser_action = menu.addAction("Open in browser")
        open_browser_action.setEnabled(bool(self._browser_url_for_item(item)))
        menu.addSeparator()
        suffix = "entries" if len(targets) > 1 else "entry"
        privacy_action = menu.addAction(f"{'Unblur' if blurred else 'Blur'} selected {suffix}")
        remove_action = None
        if catalogs:
            menu.addSeparator()
            remove_action = menu.addAction(
                "Remove selected catalog" if len(catalogs) == 1 else "Remove selected catalogs"
            )
        selected = menu.exec(self.tree.viewport().mapToGlobal(point))
        if selected is open_browser_action:
            self._open_item_in_browser(item)
            return
        if selected is remove_action:
            self._remove_catalog_rows(catalogs)
            return
        if selected is not privacy_action:
            return
        self._set_items_privacy(targets, not blurred)
        self._save_privacy()
        self._apply_privacy_masks()
        self._filter_catalog(self.search_edit.text())

    def _manage_blurred_content(self) -> None:
        rows = []
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item = iterator.value()
            data = item.data(0, _DATA_ROLE) or {}
            key = str(data.get("_privacy_key") or "")
            default = bool(data.get("_privacy_default"))
            if key and bool(item.data(0, _PRIVACY_ROLE)):
                label = str(item.data(0, _REAL_LABEL_ROLE) or item.text(0))
                rows.append((key, label, default, bool(item.data(0, _PRIVACY_ROLE))))
            iterator += 1
        dialog = _BlurredContentDialog(rows, self)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        items_by_key = {}
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            data = iterator.value().data(0, _DATA_ROLE) or {}
            item_key = str(data.get("_privacy_key") or "")
            if item_key:
                items_by_key[item_key] = iterator.value()
            iterator += 1
        for key, _default, blurred in dialog.choices():
            item = items_by_key.get(key)
            if item is not None and blurred != bool(item.data(0, _PRIVACY_ROLE)):
                self._set_items_privacy([item], blurred)
        self._save_privacy()
        self._apply_privacy_masks()
        self._filter_catalog(self.search_edit.text())

    @staticmethod
    def _status_text(status: str, downloaded: bool) -> str:
        if status == "missing":
            return "Missing"
        if status == "unlisted":
            return "Unlisted"
        if downloaded:
            return "Downloaded"
        return "Available"

    @staticmethod
    def _apply_status(item, status: str, downloaded: bool) -> None:
        if status == "missing":
            color = ui_color("error")
            tooltip = MISSING_TOOLTIP
        elif status == "unlisted":
            color = ui_color("catalog_unlisted")
            tooltip = UNLISTED_TOOLTIP
        elif downloaded:
            color = ui_color("success")
            tooltip = "Downloaded and stored in the RBD catalog."
        else:
            color = log_color("alert")
            tooltip = "Available online; not downloaded through RBD."
        brush = QtGui.QBrush(QtGui.QColor(color))
        for column in range(item.columnCount()):
            item.setForeground(column, brush)
            item.setToolTip(column, tooltip if column else item.toolTip(0))
        item.setToolTip(1, tooltip)

    @staticmethod
    def _checkable_children(parent) -> list:
        return [
            parent.child(index)
            for index in range(parent.childCount())
            if (
                parent.child(index).flags() & QtCore.Qt.ItemFlag.ItemIsUserCheckable
                and parent.child(index).flags() & QtCore.Qt.ItemFlag.ItemIsEnabled
            )
        ]

    def _sync_check_state(self, parent) -> None:
        children = self._checkable_children(parent)
        if not children:
            parent.setCheckState(0, QtCore.Qt.CheckState.Unchecked)
            return
        states = [child.checkState(0) for child in children]
        if all(state == QtCore.Qt.CheckState.Checked for state in states):
            state = QtCore.Qt.CheckState.Checked
        elif all(state == QtCore.Qt.CheckState.Unchecked for state in states):
            state = QtCore.Qt.CheckState.Unchecked
        else:
            state = QtCore.Qt.CheckState.PartiallyChecked
        parent.setCheckState(0, state)

    def _set_descendant_checks(self, parent, state) -> None:
        for child in self._checkable_children(parent):
            child.setCheckState(0, state)
            self._set_descendant_checks(child, state)

    def _update_ancestor_checks(self, item) -> None:
        while item is not None:
            self._sync_check_state(item)
            item = item.parent()

    def _checkbox_item_clicked(self, item, column) -> None:
        if column != 0 or not item.flags() & QtCore.Qt.ItemFlag.ItemIsUserCheckable:
            return
        parent = item.parent()
        modifiers = QtWidgets.QApplication.keyboardModifiers()
        if modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier and self._check_anchor is not None:
            anchor = self._check_anchor
            if anchor.parent() is parent:
                siblings = self._checkable_children(parent) if parent is not None else []
                if anchor in siblings and item in siblings:
                    start, end = sorted((siblings.index(anchor), siblings.index(item)))
                    self._updating_checks = True
                    try:
                        for sibling in siblings[start : end + 1]:
                            sibling.setCheckState(0, item.checkState(0))
                            self._set_descendant_checks(sibling, item.checkState(0))
                        self._update_ancestor_checks(parent)
                    finally:
                        self._updating_checks = False
                    self._update_download_button()
        self._check_anchor = item

    def _update_download_button(self) -> None:
        checked = False
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            row = iterator.value()
            if (
                row.data(0, _KIND_ROLE) in {"item", "archive_file"}
                and row.checkState(0) == QtCore.Qt.CheckState.Checked
                and row.flags() & QtCore.Qt.ItemFlag.ItemIsEnabled
            ):
                checked = True
                break
            iterator += 1
        self.download_button.setEnabled(checked)

    def _item_changed(self, item=None, column=0) -> None:
        if self._updating_checks:
            return
        self._updating_checks = True
        try:
            if item is not None and column == 0:
                state = item.checkState(0)
                if item.childCount() and state != QtCore.Qt.CheckState.PartiallyChecked:
                    self._set_descendant_checks(item, state)
                self._update_ancestor_checks(item.parent())
        finally:
            self._updating_checks = False
        self._update_download_button()

    @staticmethod
    def _item_status_category(item) -> str:
        data = item.data(0, _DATA_ROLE) or {}
        status = str(data.get("status") or "available")
        if status == "missing":
            return "missing"
        if status == "unlisted":
            return "unlisted"
        if data.get("downloaded"):
            return "downloaded"
        return "available"

    def _header_clicked(self, column: int) -> None:
        if column == 0:
            if self._active_sort_column == 0:
                self._text_sort_descending = not self._text_sort_descending
            else:
                self._active_sort_column = 0
                self._text_sort_descending = False
            self._apply_text_sort()
            return
        if column == 1:
            self._active_sort_column = 1
            self._status_sort_index = (self._status_sort_index + 1) % len(_STATUS_SORT_CYCLE)
            self._apply_status_sort()
            return
        if column not in {2, 3}:
            return
        if self._active_sort_column == column:
            self._date_sort_descending[column] = not self._date_sort_descending[column]
        else:
            self._active_sort_column = column
            self._date_sort_descending[column] = True
        self._apply_date_sort(column)

    def _reset_sort_headers(self) -> None:
        labels = ("Platform", "Status", "Upload date", "Date downloaded")
        for column, label in enumerate(labels):
            self.tree.headerItem().setText(column, label)

    def _apply_active_sort(self) -> None:
        if self._active_sort_column == 0:
            self._apply_text_sort()
        elif self._active_sort_column == 1 and self._status_sort_index >= 0:
            self._apply_status_sort()
        elif self._active_sort_column in {2, 3}:
            self._apply_date_sort(self._active_sort_column)

    @staticmethod
    def _date_sort_value(item, column: int) -> int:
        data = item.data(0, _DATA_ROLE) or {}
        raw = data.get("upload_date") if column == 2 else data.get("downloaded_at")
        digits = "".join(character for character in str(raw or "") if character.isdigit())[:14]
        return int(digits.ljust(14, "0")) if digits else 0

    @classmethod
    def _descendant_date_values(cls, item, column: int) -> list[int]:
        own = cls._date_sort_value(item, column)
        values = [own] if own else []
        for index in range(item.childCount()):
            values.extend(cls._descendant_date_values(item.child(index), column))
        return values

    @classmethod
    def _date_sort_key(cls, item, column: int, descending: bool):
        values = cls._descendant_date_values(item, column)
        selected = (max(values) if descending else min(values)) if values else 0
        return (
            not bool(selected),
            -selected if descending else selected,
            item.text(0).casefold(),
        )

    @classmethod
    def _status_counts(cls, item) -> dict[str, int]:
        kind = item.data(0, _KIND_ROLE)
        if kind in {"item", "archive_item"}:
            return {cls._item_status_category(item): 1}
        counts = {category: 0 for category in _STATUS_SORT_CYCLE}
        for index in range(item.childCount()):
            for category, count in cls._status_counts(item.child(index)).items():
                counts[category] = counts.get(category, 0) + count
        return counts

    @classmethod
    def _status_sort_key(cls, item, preferred: str):
        counts = cls._status_counts(item)
        total = sum(counts.values())
        preferred_count = counts.get(preferred, 0)
        return (
            preferred_count == 0,
            -(preferred_count / total if total else 0.0),
            -preferred_count,
            item.text(0).casefold(),
        )

    @staticmethod
    def _replace_children(parent, children: list) -> None:
        parent.takeChildren()
        parent.addChildren(children)

    def _replace_top_level_items(self, items: list) -> None:
        while self.tree.topLevelItemCount():
            self.tree.takeTopLevelItem(0)
        for item in items:
            self.tree.addTopLevelItem(item)

    def _sort_all_levels(self, key, reverse: bool = False) -> None:
        def sort_descendants(parent) -> None:
            children = [parent.child(index) for index in range(parent.childCount())]
            for child in children:
                sort_descendants(child)
            children.sort(key=key, reverse=reverse)
            self._replace_children(parent, children)

        top_level = [
            self.tree.topLevelItem(index) for index in range(self.tree.topLevelItemCount())
        ]
        for item in top_level:
            sort_descendants(item)
        regular = [
            item for item in top_level
            if str((item.data(0, _DATA_ROLE) or {}).get("platform") or "") != "profile_media"
        ]
        sensitive = [item for item in top_level if item not in regular]
        regular.sort(key=key, reverse=reverse)
        sensitive.sort(key=key, reverse=reverse)
        self._replace_top_level_items(regular + sensitive)

    def _apply_text_sort(self) -> None:
        self._reset_sort_headers()
        direction = "Z-A" if self._text_sort_descending else "A-Z"
        self.tree.headerItem().setText(0, f"Platform: {direction}")
        self._sort_all_levels(
            lambda item: item.text(0).casefold(),
            reverse=self._text_sort_descending,
        )

    def _apply_status_sort(self) -> None:
        preferred = _STATUS_SORT_CYCLE[self._status_sort_index]
        self._reset_sort_headers()
        self.tree.headerItem().setText(1, f"Status: {_STATUS_SORT_LABELS[preferred]} first")
        self._sort_all_levels(lambda item: self._status_sort_key(item, preferred))

    def _apply_date_sort(self, column: int) -> None:
        descending = self._date_sort_descending[column]
        self._reset_sort_headers()
        label = "Upload date" if column == 2 else "Date downloaded"
        direction = "newest first" if descending else "oldest first"
        self.tree.headerItem().setText(column, f"{label}: {direction}")
        self._sort_all_levels(
            lambda item: self._date_sort_key(item, column, descending)
        )

    def _double_clicked(self, item, _column) -> None:
        if item.data(0, _KIND_ROLE) in {"archive", "archive_item"}:
            self._open_archive()
        else:
            prefer_social_post = bool(
                ensure_catalog_config(self.config).get("double_click_social_full_post", True)
            )
            self._open_item_in_browser(item, prefer_social_post=prefer_social_post)

    def _refresh(self, silent: bool = False) -> None:
        if not self.refresh_button.isEnabled():
            return
        self.refresh_button.setEnabled(False)
        self._refresh_silent = bool(silent)
        if silent:
            self.status_label.setVisible(False)
        else:
            self.status_label.setText("Refreshing catalog...")
            self.status_label.setVisible(True)
        self.load_progress.setRange(0, 0)
        self.load_progress.setTextVisible(False)
        self.load_progress.setVisible(True)
        refresh_all(self.config, self._signals.refreshed.emit)

    @QtCore.Slot()
    def _refresh_finished(self) -> None:
        silent = bool(getattr(self, "_refresh_silent", False))
        self._populate("" if silent else "Catalog refresh complete.", silent=silent)

    def _open_archive(self) -> None:
        selected = self.tree.selectedItems()
        if not selected:
            return
        selected_item = selected[0]
        if selected_item.data(0, _KIND_ROLE) == "archive_item":
            item_data = selected_item.data(0, _DATA_ROLE) or {}
            self.selected_source_url = str(item_data.get("url") or "")
        elif selected_item.data(0, _KIND_ROLE) == "archive":
            catalog = selected_item.data(0, _DATA_ROLE) or {}
            self.selected_source_url = str(catalog.get("profile_url") or "")
        else:
            return
        if not self.selected_source_url:
            return
        self.catalog_page.setVisible(False)
        self.search_edit.setVisible(False)
        self.status_label.setText("Retrieving metadata...")
        self.status_label.setVisible(True)
        QtCore.QTimer.singleShot(0, self._show_archive_view)

    def _show_archive_view(self) -> None:
        view = ArchiveSelectionDialog(self.selected_source_url, self.filesize_mode, self)
        view.setWindowFlags(QtCore.Qt.WindowType.Widget)
        view.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding)
        view.accepted.connect(self._archive_accepted)
        view.rejected.connect(self._show_catalog_page)
        self._archive_view = view
        self.archive_holder_layout.addWidget(view)
        self.archive_holder.setVisible(True)
        self.status_label.setVisible(False)
        view.show()

    def _archive_accepted(self) -> None:
        if self._archive_view is None:
            return
        self._selected_files = self._archive_view.selected_files()
        self.catalog_mode = self._archive_view.catalog_mode
        if self._selected_files:
            self.selection_requested.emit(
                [],
                self.selected_files(),
                self.selected_source_url,
                self.catalog_mode,
            )
        self._show_catalog_page()

    def _show_catalog_page(self) -> None:
        view = self._archive_view
        self._archive_view = None
        if view is not None:
            self.archive_holder_layout.removeWidget(view)
            view.hide()
            view.deleteLater()
        self.archive_holder.setVisible(False)
        self.status_label.setVisible(False)
        self.search_edit.setVisible(True)
        self.catalog_page.setVisible(True)

    def _accept_social_selection(self) -> None:
        urls = []
        archive_files = []
        archive_source_url = ""
        archive_mode = "creator"
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item = iterator.value()
            data = item.data(0, _DATA_ROLE) or {}
            if item.data(0, _KIND_ROLE) == "item" and item.checkState(0) == QtCore.Qt.CheckState.Checked:
                url = str(data.get("url") or "")
                if url and data.get("status") != "missing":
                    urls.append(url)
            elif (
                item.data(0, _KIND_ROLE) == "archive_file"
                and item.checkState(0) == QtCore.Qt.CheckState.Checked
            ):
                file_info = data.get("_file") or data
                if isinstance(file_info, dict) and file_info.get("url"):
                    archive_files.append(dict(file_info))
                    ancestor = item.parent()
                    while ancestor is not None and ancestor.data(0, _KIND_ROLE) != "archive":
                        ancestor = ancestor.parent()
                    if ancestor is not None and not archive_source_url:
                        catalog = ancestor.data(0, _DATA_ROLE) or {}
                        archive_source_url = str(catalog.get("profile_url") or "")
                        archive_mode = str(catalog.get("archive_mode") or "creator")
            iterator += 1
        if archive_files and archive_source_url:
            self._selected_urls = []
            self._selected_files = archive_files
            self.selected_source_url = archive_source_url
            self.catalog_mode = archive_mode
            self.selection_requested.emit(
                [],
                self.selected_files(),
                self.selected_source_url,
                self.catalog_mode,
            )
            self._clear_download_selection()
            return
        self._selected_urls = list(dict.fromkeys(urls))
        if self._selected_urls:
            self.selection_requested.emit(self.selected_urls(), [], "", "")
            self._clear_download_selection()

    def _clear_download_selection(self) -> None:
        blocked = self.tree.blockSignals(True)
        iterator = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item = iterator.value()
            if item.flags() & QtCore.Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(0, QtCore.Qt.CheckState.Unchecked)
            iterator += 1
        self.tree.blockSignals(blocked)
        self._selected_urls = []
        self._selected_files = []
        self.selected_source_url = ""
        self.catalog_mode = ""
        self._update_download_button()
        self.status_label.setText("Selection sent to queue.")
        self.status_label.setVisible(True)
        QtCore.QTimer.singleShot(2500, self._hide_finished_status)

    def selected_files(self) -> list[dict]:
        return [dict(entry) for entry in self._selected_files]

    def selected_urls(self) -> list[str]:
        return list(self._selected_urls)

    def archive_catalog_became_available(self) -> None:
        callback = getattr(self.parent(), "catalog_became_available", None)
        if callable(callback):
            callback()

    def _release_large_tree(self) -> None:
        self._population_generation += 1
        self._population_iterator = None
        self._population_context = None
        if self._archive_view is not None:
            self._archive_view._heartbeat_timer.stop()
            self._archive_view._flush_creator_cache()
            self._archive_view._cancel_event.set()
        self.tree.blockSignals(True)
        self.tree.clear()

    def accept(self) -> None:
        self._release_large_tree()
        super().accept()

    def reject(self) -> None:
        self._release_large_tree()
        super().reject()
