from __future__ import annotations

import logging
import threading
import time

from PySide6 import QtCore, QtGui, QtWidgets

from archive_org import (
    ArchiveCatalogCancelled,
    archive_creator_query,
    cached_archive_items,
    finalize_archive_creator_cache,
    group_archive_files,
    load_archive_catalog,
    load_archive_creator_cache,
    load_remembered_archive_catalog,
    merge_archive_creator_cache,
    new_archive_creator_cache,
    remember_archive_catalog,
    write_archive_creator_cache,
)
from downloaders.filename import format_file_size


logger = logging.getLogger(__name__)


_FILE_ROLE = QtCore.Qt.ItemDataRole.UserRole
_KIND_ROLE = QtCore.Qt.ItemDataRole.UserRole + 1
_SORT_ROLE = QtCore.Qt.ItemDataRole.UserRole + 2
_KEY_ROLE = QtCore.Qt.ItemDataRole.UserRole + 3
_STALE_ROLE = QtCore.Qt.ItemDataRole.UserRole + 4


class _SortableTreeItem(QtWidgets.QTreeWidgetItem):
    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else 0
        left = self.data(column, _SORT_ROLE)
        right = other.data(column, _SORT_ROLE)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            return left < right
        return str(left if left is not None else self.text(column)).casefold() < str(
            right if right is not None else other.text(column)
        ).casefold()


class _CatalogBridge(QtCore.QObject):
    progress = QtCore.Signal(int, int, str)
    item_loaded = QtCore.Signal(object)
    loaded = QtCore.Signal(object)
    failed = QtCore.Signal(str)
    cancelled = QtCore.Signal()


class ArchiveSelectionDialog(QtWidgets.QDialog):
    def __init__(self, source_url: str, filesize_mode: str = "binary", parent=None):
        super().__init__(parent)
        self.source_url = source_url
        self.filesize_mode = filesize_mode
        self.catalog_mode = "creator" if archive_creator_query(source_url) else "item"
        self._cancel_event = threading.Event()
        self._thread = None
        self._changing_checks = False
        self._loading_complete = False
        self._live_identifiers = set()
        self._root_items = {}
        self._live_item_data = {}
        self._catalog_result = None
        self._showing_all = False
        self._creator_cache = None
        self._remembered_catalog_loaded = False
        self._loading_started_once = False
        self._sort_column = 0
        self._sort_order = QtCore.Qt.SortOrder.AscendingOrder
        self._progress_current = 0
        self._progress_total = 0
        self._progress_phase = "Loading download options"
        self._loading_started_at = 0.0

        self._heartbeat_timer = QtCore.QTimer(self)
        self._heartbeat_timer.setInterval(10000)
        self._heartbeat_timer.timeout.connect(self._report_loading_heartbeat)

        self._cache_flush_timer = QtCore.QTimer(self)
        self._cache_flush_timer.setSingleShot(True)
        self._cache_flush_timer.setInterval(500)
        self._cache_flush_timer.timeout.connect(self._flush_creator_cache)

        self.setWindowTitle("Archive.org download options")
        self.resize(920, 640)

        layout = QtWidgets.QVBoxLayout(self)
        filter_row = QtWidgets.QHBoxLayout()
        filter_row.addWidget(QtWidgets.QLabel("Filter"))
        self.filter_edit = QtWidgets.QLineEdit(self)
        self.filter_edit.setPlaceholderText("Type a format, title, filename, or extension")
        self.filter_edit.setClearButtonEnabled(True)
        filter_row.addWidget(self.filter_edit, 1)
        layout.addLayout(filter_row)

        self.status_label = QtWidgets.QLabel("Retrieving metadata...", self)
        layout.addWidget(self.status_label)

        self.tree = QtWidgets.QTreeWidget(self)
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(("Download option / file", "Size", "Filename / identifier"))
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(False)
        self.tree.setItemsExpandable(True)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tree, 1)

        footer = QtWidgets.QHBoxLayout()
        self.selection_label = QtWidgets.QLabel("0 files selected", self)
        footer.addWidget(self.selection_label)
        self.save_creator_checkbox = QtWidgets.QCheckBox("Save this creator", self)
        self.save_creator_checkbox.setChecked(self.catalog_mode == "creator")
        self.save_creator_checkbox.setVisible(self.catalog_mode == "creator")
        footer.addWidget(self.save_creator_checkbox)
        self.show_all_button = QtWidgets.QPushButton("Show all", self)
        footer.addWidget(self.show_all_button)
        footer.addStretch()
        self.retry_button = QtWidgets.QPushButton("Retry", self)
        self.retry_button.setVisible(False)
        footer.addWidget(self.retry_button)
        self.download_button = QtWidgets.QPushButton("Download selected", self)
        self.download_button.setEnabled(False)
        footer.addWidget(self.download_button)
        cancel_button = QtWidgets.QPushButton("Cancel", self)
        footer.addWidget(cancel_button)
        layout.addLayout(footer)

        self.filter_edit.textChanged.connect(self._apply_filter)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.header().sectionClicked.connect(self._on_sort_column_clicked)
        self.show_all_button.clicked.connect(self._toggle_show_all)
        self.save_creator_checkbox.toggled.connect(self._on_save_creator_toggled)
        self.download_button.clicked.connect(self._accept_selection)
        cancel_button.clicked.connect(self.reject)
        self.retry_button.clicked.connect(self._start_loading)

        self._bridge = _CatalogBridge(self)
        self._bridge.progress.connect(self._on_progress)
        self._bridge.item_loaded.connect(self._append_catalog_item)
        self._bridge.loaded.connect(self._on_loaded)
        self._bridge.failed.connect(self._on_failed)
        self._bridge.cancelled.connect(self._on_cancelled)
        self._load_remembered_catalog()
        self._load_cached_catalog()
        self._restore_sorting()
        QtCore.QTimer.singleShot(0, self._start_loading)

    def _start_loading(self):
        if self._thread and self._thread.is_alive():
            return
        self._cancel_event = threading.Event()
        self._loading_complete = False
        self._catalog_result = None
        self._progress_current = 0
        self._progress_total = 0
        self._progress_phase = "Loading download options"
        self._loading_started_at = time.monotonic()
        self._heartbeat_timer.start()
        self._live_identifiers.clear()
        self._live_item_data.clear()
        self._sort_column = max(0, self.tree.sortColumn())
        self._sort_order = self.tree.header().sortIndicatorOrder()
        self.tree.setSortingEnabled(False)
        if self._loading_started_once:
            self._rebuild_from_cache(preserve_state=True)
        else:
            self._loading_started_once = True
        self.retry_button.setVisible(False)
        self.download_button.setEnabled(False)
        if self.tree.topLevelItemCount():
            self.status_label.setText(
                "Retrieving metadata... Saved catalog ready for selection."
            )
        else:
            self.status_label.setText("Retrieving metadata...")

    def _load_remembered_catalog(self) -> None:
        catalog = load_remembered_archive_catalog(self.source_url)
        if not catalog:
            return
        self._changing_checks = True
        try:
            for item_data in catalog.get("items") or []:
                if isinstance(item_data, dict):
                    self._insert_catalog_item(item_data)
        finally:
            self._changing_checks = False
        if self.tree.topLevelItemCount():
            self._remembered_catalog_loaded = True
            self.status_label.setText("Loaded remembered catalog. Checking Archive.org...")

        def run():
            try:
                catalog = load_archive_catalog(
                    self.source_url,
                    cancel_event=self._cancel_event,
                    progress=lambda current, total, phase: self._bridge.progress.emit(
                        current, total, phase
                    ),
                    item_callback=self._bridge.item_loaded.emit,
                )
            except ArchiveCatalogCancelled:
                self._bridge.cancelled.emit()
            except Exception as exc:
                self._bridge.failed.emit(str(exc) or exc.__class__.__name__)
            else:
                self._bridge.loaded.emit(catalog)

        self._thread = threading.Thread(
            target=run,
            name="ArchiveCatalogLoader",
            daemon=True,
        )
        self._thread.start()

    def _on_progress(self, current: int, total: int, phase: str):
        self._progress_current = current
        self._progress_total = total
        self._progress_phase = phase
        if total > 0:
            self.status_label.setText(f"{phase}: {current}/{total}")
        else:
            self.status_label.setText(f"{phase}: {current}")

    def _report_loading_heartbeat(self):
        if not self._thread or not self._thread.is_alive():
            self._heartbeat_timer.stop()
            return
        elapsed = max(0, int(time.monotonic() - self._loading_started_at))
        if self._progress_total > 0:
            detail = f"{self._progress_phase}: {self._progress_current}/{self._progress_total}"
        elif self._progress_current > 0:
            detail = f"{self._progress_phase}: {self._progress_current}"
        else:
            detail = self._progress_phase
        message = f"Archive.org catalog still working ({elapsed}s). {detail}."
        self.status_label.setText(message)
        logger.info(message)

    def _on_sort_column_clicked(self, column: int) -> None:
        if self.tree.isSortingEnabled():
            return
        if column == self._sort_column:
            self._sort_order = (
                QtCore.Qt.SortOrder.DescendingOrder
                if self._sort_order == QtCore.Qt.SortOrder.AscendingOrder
                else QtCore.Qt.SortOrder.AscendingOrder
            )
        else:
            self._sort_column = column
            self._sort_order = QtCore.Qt.SortOrder.AscendingOrder
        self.tree.header().setSortIndicator(self._sort_column, self._sort_order)

    def _restore_sorting(self) -> None:
        self.tree.setSortingEnabled(True)
        self.tree.sortItems(self._sort_column, self._sort_order)

    @staticmethod
    def _make_checkable(item: QtWidgets.QTreeWidgetItem, kind: str, key: str):
        item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, QtCore.Qt.CheckState.Unchecked)
        item.setData(0, _KIND_ROLE, kind)
        item.setData(0, _KEY_ROLE, key)

    @staticmethod
    def _set_sort_values(item: QtWidgets.QTreeWidgetItem, size: int = 0):
        item.setData(0, _SORT_ROLE, item.text(0).casefold())
        item.setData(1, _SORT_ROLE, int(size or 0))
        item.setData(2, _SORT_ROLE, item.text(2).casefold())

    @staticmethod
    def _stale_tooltip(last_seen) -> str:
        stamp = str(last_seen or "unknown")
        if stamp.endswith("Z"):
            stamp = stamp[:-1].replace("T", " ") + " UTC"
        return f"No longer listed by Archive.org. Last known live: {stamp}"

    def _mark_stale(self, item: QtWidgets.QTreeWidgetItem, last_seen) -> None:
        item.setData(0, _STALE_ROLE, True)
        item.setCheckState(0, QtCore.Qt.CheckState.Unchecked)
        item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsUserCheckable)
        tooltip = self._stale_tooltip(last_seen)
        brush = QtGui.QBrush(QtGui.QColor("#ff0000"))
        for column in range(item.columnCount()):
            item.setForeground(column, brush)
            item.setToolTip(column, tooltip)

    def _format_group_item(self, parent, label: str, files: list[dict], key_prefix: str):
        display_label = f"{label} FILES" if len(files) != 1 and not label.endswith(" FILES") else label
        group = _SortableTreeItem(parent, [display_label, "", f"{len(files)} files"])
        group_key = f"{key_prefix}/format:{label.casefold()}"
        self._make_checkable(group, "format", group_key)
        total_size = sum(int(file_info.get("size") or 0) for file_info in files)
        if total_size:
            group.setText(1, format_file_size(total_size, self.filesize_mode))
        self._set_sort_values(group, total_size)
        all_stale = bool(files) and all(file_info.get("_cache_stale") for file_info in files)
        for file_info in files:
            title = str(file_info.get("title") or file_info.get("name") or "File")
            name = str(file_info.get("name") or "")
            leaf = _SortableTreeItem(
                group,
                [title, format_file_size(file_info.get("size"), self.filesize_mode), name],
            )
            self._make_checkable(leaf, "file", f"{key_prefix}/file:{name}")
            self._set_sort_values(leaf, int(file_info.get("size") or 0))
            leaf.setData(0, _FILE_ROLE, dict(file_info))
            leaf.setToolTip(0, str(file_info.get("url") or ""))
            if file_info.get("_cache_stale"):
                self._mark_stale(leaf, file_info.get("_cache_last_seen"))
        if all_stale:
            self._mark_stale(group, max(
                (str(file_info.get("_cache_last_seen") or "") for file_info in files),
                default="unknown",
            ))
        return group

    @staticmethod
    def _capture_item_state(item) -> dict[str, tuple[bool, QtCore.Qt.CheckState]]:
        state = {}

        def visit(item):
            key = str(item.data(0, _KEY_ROLE) or "")
            if key:
                state[key] = (item.isExpanded(), item.checkState(0))
            for index in range(item.childCount()):
                visit(item.child(index))

        visit(item)
        return state

    def _capture_tree_state(self) -> dict[str, tuple[bool, QtCore.Qt.CheckState]]:
        state = {}
        for index in range(self.tree.topLevelItemCount()):
            state.update(self._capture_item_state(self.tree.topLevelItem(index)))
        return state

    @staticmethod
    def _restore_item_state(item, state) -> None:
        value = state.get(str(item.data(0, _KEY_ROLE) or ""))
        if value:
            item.setExpanded(value[0])
            if item.flags() & QtCore.Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(0, value[1])
        for index in range(item.childCount()):
            ArchiveSelectionDialog._restore_item_state(item.child(index), state)

    def _restore_tree_state(self, state) -> None:
        self._changing_checks = True
        try:
            for index in range(self.tree.topLevelItemCount()):
                self._restore_item_state(self.tree.topLevelItem(index), state)
        finally:
            self._changing_checks = False

    def _insert_catalog_item(self, item_data: dict, replace_existing: bool = True):
        identifier = str(item_data.get("identifier") or "")
        files = [entry for entry in item_data.get("files") or [] if isinstance(entry, dict)]
        if not identifier or not files:
            return None
        existing = self._root_items.get(identifier)
        state = self._capture_item_state(existing) if replace_existing and existing is not None else {}
        if existing is not None:
            index = self.tree.indexOfTopLevelItem(existing)
            if index >= 0:
                self.tree.takeTopLevelItem(index)

        if self.catalog_mode == "creator":
            title = str(item_data.get("title") or identifier)
            total_size = sum(int(file_info.get("size") or 0) for file_info in files)
            # Build detached. Adding thousands of children to a live, sorted tree
            # makes Qt re-sort the entire branch after every child insertion.
            root = _SortableTreeItem([title, format_file_size(total_size, self.filesize_mode), identifier])
            root_key = f"item:{identifier}"
            self._make_checkable(root, "item", root_key)
            self._set_sort_values(root, total_size)
            for label, grouped_files in group_archive_files(files):
                self._format_group_item(root, label, grouped_files, root_key)
            if item_data.get("_cache_stale"):
                self._mark_stale(root, item_data.get("_cache_last_seen"))
            self.tree.addTopLevelItem(root)
            self._root_items[identifier] = root
        else:
            for label, grouped_files in group_archive_files(files):
                self._format_group_item(self.tree, label, grouped_files, "item:single")

        if state and self.catalog_mode == "creator":
            self._changing_checks = True
            try:
                self._restore_item_state(self._root_items[identifier], state)
            finally:
                self._changing_checks = False
        return self._root_items.get(identifier) if self.catalog_mode == "creator" else None

    def _load_cached_catalog(self) -> None:
        if self.catalog_mode != "creator":
            return
        cache = load_archive_creator_cache(self.source_url)
        self._creator_cache = cache or new_archive_creator_cache(self.source_url)
        for item_data in cached_archive_items(cache):
            self._insert_catalog_item(item_data, replace_existing=False)
        if cache and self.tree.topLevelItemCount():
            self.status_label.setText("Loaded saved creator list. Checking Archive.org...")

    def _rebuild_from_cache(self, preserve_state: bool = False) -> None:
        if self.catalog_mode != "creator":
            self.tree.clear()
            return
        state = self._capture_tree_state() if preserve_state else {}
        self.tree.clear()
        self._root_items.clear()
        self._load_cached_catalog()
        if state:
            self._restore_tree_state(state)
        self._apply_filter(self.filter_edit.text())

    def _refresh_stale_cache_rows(self) -> None:
        """Refresh only roots whose finalized cache gained stale entries."""
        if self.catalog_mode != "creator":
            return
        cache = load_archive_creator_cache(self.source_url)
        self._creator_cache = cache or self._creator_cache
        if not cache:
            return

        filter_text = self.filter_edit.text()
        for item_data in cached_archive_items(cache):
            identifier = str(item_data.get("identifier") or "")
            files = item_data.get("files") or []
            needs_refresh = (
                identifier not in self._live_identifiers
                or bool(item_data.get("_cache_stale"))
                or any(
                    file_info.get("_cache_stale")
                    for file_info in files
                    if isinstance(file_info, dict)
                )
            )
            if not needs_refresh:
                continue
            root = self._insert_catalog_item(item_data)
            if root is not None:
                self._apply_filter_to_root(root, filter_text)

    @QtCore.Slot(object)
    def _append_catalog_item(self, item_data):
        if not isinstance(item_data, dict):
            return
        identifier = str(item_data.get("identifier") or "")
        if not identifier or identifier in self._live_identifiers:
            return
        if self.catalog_mode == "item" and self._remembered_catalog_loaded:
            self.tree.clear()
            self._remembered_catalog_loaded = False
        self._live_identifiers.add(identifier)
        self._live_item_data[identifier] = dict(item_data)
        self._queue_creator_cache_update(item_data)

        self._changing_checks = True
        try:
            root = self._insert_catalog_item(item_data)
        finally:
            self._changing_checks = False
        if root is not None:
            self._apply_filter_to_root(root, self.filter_edit.text())

    @QtCore.Slot(object)
    def _on_loaded(self, catalog):
        self._heartbeat_timer.stop()
        self._loading_complete = True
        self._catalog_result = catalog or {}
        if self.catalog_mode == "creator" and self.save_creator_checkbox.isChecked():
            self._flush_creator_cache()
            finalize_archive_creator_cache(
                self.source_url,
                self._catalog_result.get("search_identifiers") or [],
                self._catalog_result.get("loaded_identifiers") or [],
                self._catalog_result.get("live_files_by_identifier") or {},
            )
            self._refresh_stale_cache_rows()
        self._restore_sorting()
        item_count = len(self._catalog_result.get("search_identifiers") or self._catalog_result.get("items") or [])
        file_count = len(self._all_file_items(include_stale=False))
        if not file_count:
            self.status_label.setText("No downloadable files found.")
            self.retry_button.setVisible(True)
            return
        remembered_path = remember_archive_catalog(self.source_url, self._catalog_result)
        if remembered_path:
            callback = getattr(self.parent(), "archive_catalog_became_available", None)
            if callable(callback):
                callback()
        if self.catalog_mode == "creator":
            self.status_label.setText(f"Loaded {file_count} files from {item_count} items.")
        else:
            self.status_label.setText(f"Loaded {file_count} files.")
        self._update_selection_summary()

    @QtCore.Slot(str)
    def _on_failed(self, message: str):
        self._heartbeat_timer.stop()
        self._loading_complete = False
        self._restore_sorting()
        self.status_label.setText(f"Unable to load download options: {message}")
        self.retry_button.setVisible(True)
        self.download_button.setEnabled(False)

    def _on_cancelled(self):
        self._heartbeat_timer.stop()
        self._restore_sorting()
        if self.isVisible():
            self.status_label.setText("Download option loading cancelled.")

    def _queue_creator_cache_update(self, item_data: dict) -> None:
        if self.catalog_mode != "creator" or not self.save_creator_checkbox.isChecked():
            return
        if self._creator_cache is None:
            self._creator_cache = load_archive_creator_cache(self.source_url) or new_archive_creator_cache(
                self.source_url
            )
        if merge_archive_creator_cache(self._creator_cache, item_data):
            self._cache_flush_timer.start()

    def _flush_creator_cache(self) -> None:
        if (
            self.catalog_mode == "creator"
            and self.save_creator_checkbox.isChecked()
            and self._creator_cache is not None
        ):
            write_archive_creator_cache(self.source_url, self._creator_cache)

    def _on_save_creator_toggled(self, checked: bool):
        if self.catalog_mode != "creator":
            return
        if not checked:
            self._cache_flush_timer.stop()
            self._creator_cache = load_archive_creator_cache(self.source_url)
            return
        for item_data in self._live_item_data.values():
            self._queue_creator_cache_update(item_data)
        self._flush_creator_cache()
        if self._catalog_result:
            finalize_archive_creator_cache(
                self.source_url,
                self._catalog_result.get("search_identifiers") or [],
                self._catalog_result.get("loaded_identifiers") or [],
                self._catalog_result.get("live_files_by_identifier") or {},
            )

    def _toggle_show_all(self):
        self._showing_all = not self._showing_all
        if self._showing_all:
            self.tree.expandAll()
            self.show_all_button.setText("Hide all")
        else:
            self.tree.collapseAll()
            self.show_all_button.setText("Show all")

    @staticmethod
    def _set_descendants(item: QtWidgets.QTreeWidgetItem, state: QtCore.Qt.CheckState):
        for index in range(item.childCount()):
            child = item.child(index)
            child.setCheckState(0, state)
            ArchiveSelectionDialog._set_descendants(child, state)

    @staticmethod
    def _update_parent_state(item: QtWidgets.QTreeWidgetItem | None):
        while item is not None:
            states = [item.child(index).checkState(0) for index in range(item.childCount())]
            if not states or all(state == QtCore.Qt.CheckState.Unchecked for state in states):
                state = QtCore.Qt.CheckState.Unchecked
            elif all(state == QtCore.Qt.CheckState.Checked for state in states):
                state = QtCore.Qt.CheckState.Checked
            else:
                state = QtCore.Qt.CheckState.PartiallyChecked
            item.setCheckState(0, state)
            item = item.parent()

    def _on_item_changed(self, item: QtWidgets.QTreeWidgetItem, column: int):
        if self._changing_checks or column != 0:
            return
        self._changing_checks = True
        try:
            if item.childCount() and item.checkState(0) != QtCore.Qt.CheckState.PartiallyChecked:
                self._set_descendants(item, item.checkState(0))
            self._update_parent_state(item.parent())
        finally:
            self._changing_checks = False
        self._update_selection_summary()

    def _all_file_items(self, include_stale: bool = True) -> list[QtWidgets.QTreeWidgetItem]:
        files = []

        def visit(item):
            if item.data(0, _KIND_ROLE) == "file":
                if include_stale or not item.data(0, _STALE_ROLE):
                    files.append(item)
                return
            for index in range(item.childCount()):
                visit(item.child(index))

        for index in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(index))
        return files

    def selected_files(self) -> list[dict]:
        return [
            dict(item.data(0, _FILE_ROLE))
            for item in self._all_file_items(include_stale=False)
            if item.checkState(0) == QtCore.Qt.CheckState.Checked and item.data(0, _FILE_ROLE)
        ]

    def _update_selection_summary(self):
        selected = self.selected_files()
        total_size = sum(int(entry.get("size") or 0) for entry in selected)
        suffix = f", {format_file_size(total_size, self.filesize_mode)}" if total_size else ""
        self.selection_label.setText(f"{len(selected)} files selected{suffix}")
        self.download_button.setEnabled(bool(selected))

    def _accept_selection(self) -> None:
        if not self.selected_files():
            return
        self._heartbeat_timer.stop()
        self._flush_creator_cache()
        self._cancel_event.set()
        self.accept()

    @staticmethod
    def _item_search_text(item: QtWidgets.QTreeWidgetItem) -> str:
        return " ".join(item.text(column) for column in range(item.columnCount())).casefold()

    def _filter_item(self, item: QtWidgets.QTreeWidgetItem, tokens: list[str], parent_matches=False) -> bool:
        own_match = not tokens or all(token in self._item_search_text(item) for token in tokens)
        inherited_match = parent_matches or own_match
        child_visible = False
        for index in range(item.childCount()):
            child_visible = self._filter_item(item.child(index), tokens, inherited_match) or child_visible
        visible = inherited_match or child_visible
        item.setHidden(not visible)
        return visible

    def _apply_filter(self, text: str):
        tokens = [token for token in str(text or "").casefold().split() if token]
        for index in range(self.tree.topLevelItemCount()):
            self._filter_item(self.tree.topLevelItem(index), tokens)

    def _apply_filter_to_root(self, root: QtWidgets.QTreeWidgetItem, text: str) -> None:
        tokens = [token for token in str(text or "").casefold().split() if token]
        self._filter_item(root, tokens)

    def reject(self):
        self._heartbeat_timer.stop()
        self._flush_creator_cache()
        self._cancel_event.set()
        super().reject()

    def closeEvent(self, event):
        self._heartbeat_timer.stop()
        self._flush_creator_cache()
        self._cancel_event.set()
        super().closeEvent(event)
