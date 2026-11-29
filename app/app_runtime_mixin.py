from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from PySide6 import QtCore, QtWidgets

from app_workers import dependency_worker_cls, download_worker_cls
from app_ui_builder import DownloadTreeItem
from color_theme import (
    apply_application_theme,
    halted_progress_bar_stylesheet,
    progress_bar_stylesheet,
    search_bar_stylesheet,
    splitter_stylesheet,
    ui_color,
)
from download_scheduler import can_start as scheduler_can_start
from downloaders.filename import format_file_size
from ui.option_widgets import CursorTooltipFilter
from utils import ItemRoles, TreeColumn, saved_file_identity

logger = logging.getLogger(__name__)


class AppRuntimeMixin:
    def finish_startup_after_first_paint(self):
        # Explicitly apply stays on top after show to be 100% certain Windows honors it.
        self.toggle_ontop(self.cb_ontop.isChecked())
        QtCore.QTimer.singleShot(250, self.restore_window_controls)
        self.tw.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.tw.customContextMenuRequested.connect(self.open_menu)
        self.tw.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tw.setDragEnabled(True)
        self.tw.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.DragOnly)
        self.tw.itemDoubleClicked.connect(self.on_item_double_clicked)

        self.clipboard = QtWidgets.QApplication.clipboard()
        self.clipboard_timer = QtCore.QTimer(self)
        self.clipboard_timer.setSingleShot(True)
        self.clipboard_timer.timeout.connect(self.process_clipboard_change)
        self.clipboard.dataChanged.connect(self.on_clipboard_changed)
        self.te_link.textChanged.connect(self.on_te_link_changed)

        self._last_clipboard_url = None
        self._ignore_next_clipboard_change = False
        self.saved_file_reconcile_timer = QtCore.QTimer(self)
        self.saved_file_reconcile_timer.setInterval(1500)
        self.saved_file_reconcile_timer.timeout.connect(self.reconcile_saved_file_statuses)
        self.saved_file_reconcile_timer.start()
        self.work_heartbeat_timer = QtCore.QTimer(self)
        self.work_heartbeat_timer.setInterval(10000)
        self.work_heartbeat_timer.timeout.connect(self.report_active_work_heartbeats)
        self.work_heartbeat_timer.start()
        if (
            self.config["general"].get("extract_clipboard_urls", False)
            and self.cb_autostart.isChecked()
        ):
            QtCore.QTimer.singleShot(0, self.process_clipboard_change)
        QtCore.QTimer.singleShot(100, self.reconcile_startup_shortcut_after_first_paint)
        QtCore.QTimer.singleShot(150, lambda: self.start_dependency_worker(update_ytdlp=False))
        QtCore.QTimer.singleShot(300, self.start_application_update_check)

    def report_active_work_heartbeats(self):
        for worker_id, worker in list(self.workers.items()):
            if (
                not getattr(worker, "_stop", False)
                and not self.worker_visible_progress_changed(worker)
            ):
                logger.info(f"Download ({worker_id}) Still working...")

        queued_count = len(self.to_dl)
        if queued_count:
            logger.info(
                f"{queued_count} download(s) queued; waiting for an available download lane."
            )

        try:
            dependency_working = bool(self.dep_worker and self.dep_worker.isRunning())
        except RuntimeError:
            dependency_working = False
        if dependency_working:
            logger.info("Dependency check or update still working...")

    def worker_visible_progress_changed(self, worker) -> bool:
        item = getattr(worker, "item", None)
        if item is None:
            return False
        progress = self.tw.itemWidget(item, TreeColumn.PROGRESS)
        if progress is None:
            return False
        marker = (
            progress.value(),
            item.text(TreeColumn.SIZE),
            item.text(TreeColumn.BATCH),
        )
        previous = getattr(worker, "_heartbeat_progress_marker", None)
        worker._heartbeat_progress_marker = marker
        if previous is None:
            return progress.maximum() > progress.minimum() and progress.value() > progress.minimum()
        return marker != previous

    def create_download_worker(self, item, config, link, path, preset):
        return download_worker_cls()(item, config, link, path, preset)

    def connect_worker_signals(self, worker):
        if getattr(worker, "_rb_signals_connected", False):
            return
        worker.signals.finished.connect(self.on_worker_finished)
        worker.signals.progress.connect(self.on_dl_progress)
        worker.signals.cookies_required.connect(self.handle_cookies_required)
        worker.signals.article_media_requested.connect(self.queue_article_media_downloads)
        worker.signals.article_media_started.connect(self.begin_article_media_download)
        worker.signals.article_media_progress.connect(self.update_article_media_download)
        worker.signals.article_media_saved.connect(self.report_saved_article_media)
        worker.signals.article_oversize.connect(self.show_article_oversize_warning)
        worker.signals.catalog_updated.connect(self.catalog_became_available)
        worker._rb_signals_connected = True

    def _article_media_row(self, parent_id, url):
        for row in range(self.tw.topLevelItemCount()):
            item = self.tw.topLevelItem(row)
            if (
                item.data(0, ItemRoles.ArticleMediaParentRole) == parent_id
                and str(item.data(0, ItemRoles.LinkRole) or "") == str(url or "")
            ):
                return item
        return None

    def begin_article_media_download(self, entry):
        entry = dict(entry or {})
        url = str(entry.get("url") or "").strip()
        parent_id = entry.get("parent_id")
        if not url or parent_id is None or self._article_media_row(parent_id, url) is not None:
            return
        item = DownloadTreeItem(self.tw, [url, "-", "", "\u2b06\ufe0f", "-"])
        bar = QtWidgets.QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setStyleSheet(progress_bar_stylesheet())
        self.tw.setItemWidget(item, TreeColumn.PROGRESS, bar)
        for column in range(self.tw.columnCount()):
            item.setTextAlignment(column, QtCore.Qt.AlignmentFlag.AlignCenter)
        item.setData(0, ItemRoles.LinkRole, url)
        item.setData(0, ItemRoles.PathRole, str(entry.get("output_path") or ""))
        item.setData(0, ItemRoles.ArticleMediaParentRole, parent_id)
        item.setData(0, ItemRoles.ArticleMediaOrderRole, self._next_article_media_order(parent_id))
        self._repin_article_media_rows()

    def update_article_media_download(self, entry):
        entry = dict(entry or {})
        item = self._article_media_row(entry.get("parent_id"), entry.get("url"))
        if item is None:
            return
        bar = self.tw.itemWidget(item, TreeColumn.PROGRESS)
        if bar is not None and entry.get("percent") is not None:
            value = max(0, min(100, int(entry["percent"])))
            bar.setValue(value)
            item.setData(TreeColumn.PROGRESS, ItemRoles.SortValueRole, value)
        if entry.get("failed"):
            item.setData(0, ItemRoles.HaltedProgressRole, True)
            if bar is not None:
                bar.setStyleSheet(halted_progress_bar_stylesheet())

    def report_saved_article_media(self, entries):
        grouped = {}
        for entry in list(entries or []):
            url = str(entry.get("url") or "").strip()
            path = Path(str(entry.get("path") or ""))
            parent_id = entry.get("parent_id")
            if url and parent_id is not None and path.is_file():
                grouped.setdefault((parent_id, url), []).append(path)
        for (parent_id, url), paths in grouped.items():
            item = self._article_media_row(parent_id, url)
            if item is None:
                self.begin_article_media_download({
                    "url": url,
                    "parent_id": parent_id,
                    "output_path": str(paths[0].parent),
                })
                item = self._article_media_row(parent_id, url)
            if item is None:
                continue
            saved_files = list(dict.fromkeys([
                *list(item.data(0, ItemRoles.SavedFilesRole) or []),
                *(str(path) for path in paths),
            ]))
            total_size = sum(Path(path).stat().st_size for path in saved_files if Path(path).is_file())
            item.setText(
                TreeColumn.SIZE,
                format_file_size(total_size, self.config.get("general", {}).get("filesize_format", "binary")),
            )
            item.setData(0, ItemRoles.PathRole, str(paths[0].parent))
            item.setData(0, ItemRoles.SavedFilesRole, saved_files)
            item.setData(
                0,
                ItemRoles.SavedFileIdentitiesRole,
                {str(path): saved_file_identity(path) for path in saved_files},
            )
            item.setData(0, ItemRoles.HaltedProgressRole, False)
            bar = self.tw.itemWidget(item, TreeColumn.PROGRESS)
            if bar is not None:
                bar.setValue(100)
                bar.setStyleSheet(progress_bar_stylesheet())
            item.setData(TreeColumn.PROGRESS, ItemRoles.SortValueRole, 100)
        self._repin_article_media_rows()

    def queue_article_media_downloads(self, urls, output_path, parent_id):
        urls = [str(url).strip() for url in (urls or []) if str(url).strip()]
        if not urls:
            return
        original_links = self.te_link.toPlainText()
        original_path = self.le_path.text()
        blocker = QtCore.QSignalBlocker(self.te_link)
        queued_count = 0
        first_new_id = self.index
        try:
            self.te_link.setPlainText("\n".join(urls))
            self.le_path.setText(str(output_path or original_path))
            queued_count = self.button_add()
        finally:
            self.te_link.setPlainText(original_links)
            self.le_path.setText(original_path)
            del blocker
        media_order = self._next_article_media_order(parent_id)
        for row in range(self.tw.topLevelItemCount()):
            item = self.tw.topLevelItem(row)
            item_id = item.data(0, ItemRoles.IdRole)
            if item_id is None or item_id < first_new_id:
                continue
            item.setData(0, ItemRoles.ArticleMediaParentRole, parent_id)
            item.setData(0, ItemRoles.ArticleMediaOrderRole, media_order)
            item.setText(TreeColumn.STATUS, "\u2b06\ufe0f")
            media_order += 1
        self._repin_article_media_rows()
        if queued_count and self.dependencies_ready:
            self.schedule_pending_downloads()

    def show_article_oversize_warning(self, output_path, size_bytes):
        if self.config.get("general", {}).get("suppress_article_oversize_warning", False):
            return
        size_mode = self.config.get("general", {}).get("filesize_format", "binary")
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle("Large article archive")
        dialog.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        dialog.setText("This offline article archive will exceed 50 MB.")
        dialog.setInformativeText(
            f"{Path(output_path).name}\nEstimated size: {format_file_size(size_bytes, size_mode)}"
        )
        suppress = QtWidgets.QCheckBox("Suppress oversize warning")
        dialog.setCheckBox(suppress)
        dialog.setStandardButtons(QtWidgets.QMessageBox.StandardButton.Ok)
        dialog.exec()
        if suppress.isChecked():
            self.cb_suppress_article_oversize_warning.setChecked(True)
            self.config["general"]["suppress_article_oversize_warning"] = True
            self.save_config()

    def active_worker_links(self):
        links = []
        for worker in self.workers.values():
            link = getattr(worker, "link", None)
            if link:
                links.append(link)
        return links

    def can_start_worker_now(self, worker):
        return scheduler_can_start(getattr(worker, "link", ""), self.active_worker_links())

    def start_worker_now(self, idx, worker):
        from downloaders.webpage import is_known_article_publisher_url
        from youtube_pipeline import prepare_youtube_subtitle_config

        article_pipeline = bool(getattr(worker, "_webpage_retry", False)) or is_known_article_publisher_url(
            worker.link
        )
        if article_pipeline:
            prepared = worker.config
        else:
            prepared = prepare_youtube_subtitle_config(self, worker.link, worker.config)
            if prepared is not None:
                prepared = self.prepare_tv_movie_subtitle_config(worker.link, prepared)
        if prepared is None:
            self.to_dl.pop(idx, None)
            worker.item.setText(TreeColumn.STATUS, "❌")
            logger.info(f"Download ({idx}) cancelled before subtitle language selection.")
            return False
        worker.config = prepared
        worker._active_download_count = lambda: len(self.workers)
        worker.item.setData(0, ItemRoles.ConfigRole, prepared)
        self.to_dl.pop(idx, None)
        self.workers[idx] = worker
        self.connect_worker_signals(worker)
        self.pb_download.setEnabled(True)
        self.thread_pool.start(worker)
        return True

    def schedule_pending_downloads(self):
        started = 0
        made_progress = True
        while made_progress:
            made_progress = False
            for idx, worker in list(self.to_dl.items()):
                if not self.can_start_worker_now(worker):
                    continue
                if self.start_worker_now(idx, worker):
                    started += 1
                made_progress = True
                break
        return started

    def queue_worker(self, idx, worker, autostart=False):
        self.to_dl[idx] = worker
        if autostart and self.dependencies_ready:
            self.schedule_pending_downloads()

    def start_dependency_worker(self, update_ytdlp: bool):
        try:
            if getattr(self, "dep_worker", None) and self.dep_worker.isRunning():
                logger.warning("Dependency check or update already in progress. Please wait.")
                return False
        except RuntimeError:
            pass

        DepWorker = dependency_worker_cls()
        self.dep_worker = DepWorker(update_ytdlp)
        self.dep_worker.finished.connect(self.on_dep_finished)
        self.dep_worker.progress.connect(self.on_dep_progress)
        self.dep_worker.start()
        return True

    def install_cursor_tooltip(self, widget, text):
        widget.setToolTip("")
        if isinstance(widget, (QtWidgets.QLabel, QtWidgets.QCheckBox, QtWidgets.QComboBox)):
            existing_style = widget.styleSheet().strip()
            dotted_style = f"border-bottom: 1px dotted {ui_color('border')}; padding-bottom: 1px;"
            if "border-bottom" not in existing_style:
                widget.setStyleSheet(f"{existing_style}; {dotted_style}".strip("; "))
            widget.setProperty("rbTooltipUnderline", True)
        widget.setMouseTracking(True)
        widget.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover, True)
        tooltip_filter = CursorTooltipFilter(text, widget)
        widget.installEventFilter(tooltip_filter)
        if not hasattr(self, "_cursor_tooltip_filters"):
            self._cursor_tooltip_filters = []
        self._cursor_tooltip_filters.append(tooltip_filter)
        return tooltip_filter

    def apply_color_theme(self):
        apply_application_theme()
        if hasattr(self, "update_output_directory_history_button_size"):
            self.update_output_directory_history_button_size()
        if hasattr(self, "update_bottom_action_button_sizes"):
            self.update_bottom_action_button_sizes()
        for widget in self.findChildren(QtWidgets.QWidget):
            apply_theme = getattr(widget, "apply_theme", None)
            if callable(apply_theme):
                apply_theme()
            if widget.property("rbTooltipUnderline"):
                style = re.sub(
                    r"border-bottom:\s*1px dotted\s+#[0-9a-fA-F]{6}",
                    f"border-bottom: 1px dotted {ui_color('border')}",
                    widget.styleSheet(),
                )
                widget.setStyleSheet(style)
        if hasattr(self, "apply_youtube_timestamp_thumbnail_style"):
            self.apply_youtube_timestamp_thumbnail_style()
        if hasattr(self, "apply_global_utc_filename_override"):
            self.apply_global_utc_filename_override()
        if hasattr(self, "apply_experimental_intro_trim_state"):
            self.apply_experimental_intro_trim_state()
        if hasattr(self, "main_splitter"):
            self.main_splitter.setStyleSheet(splitter_stylesheet())
        if hasattr(self, "log_search_bar"):
            self.log_search_bar.setStyleSheet(search_bar_stylesheet())
        if hasattr(self, "tw"):
            for row in range(self.tw.topLevelItemCount()):
                progress = self.tw.itemWidget(self.tw.topLevelItem(row), TreeColumn.PROGRESS)
                if progress is not None:
                    item = self.tw.topLevelItem(row)
                    progress.setStyleSheet(
                        halted_progress_bar_stylesheet()
                        if item.data(0, ItemRoles.HaltedProgressRole)
                        else progress_bar_stylesheet()
                    )
        if hasattr(self, "_cursor_tooltip_filters"):
            for tooltip_filter in self._cursor_tooltip_filters:
                if tooltip_filter.popup is not None:
                    tooltip_filter.popup.deleteLater()
                    tooltip_filter.popup = None
        if hasattr(self, "update_log_highlights"):
            self.update_log_highlights()
        if hasattr(self, "log_handler") and hasattr(self, "log_widget"):
            self.log_handler.rerender(self.log_widget)

    def eventFilter(self, watched, event):
        if watched is self.tabs.tabBar() and event.type() == QtCore.QEvent.Type.MouseButtonPress:
            if not self.isMaximized() and not self.isFullScreen():
                self._tab_switch_geometry = QtCore.QRect(self.geometry())
                self.setMinimumSize(self.size())
                self.setMaximumSize(self.size())
                self._tab_switch_size_locked = True
        if watched is self.tw.viewport() and event.type() == QtCore.QEvent.Type.Resize:
            QtCore.QTimer.singleShot(0, self.apply_column_ratios)
        return super().eventFilter(watched, event)

    def normalized_column_ratios(self, values):
        if not values or len(values) != self.tw.columnCount():
            values = [0.448, 0.110, 0.215, 0.072, 0.155]
        values = [max(0.01, float(value)) for value in values]
        if len(values) == 5 and max(values) - min(values) < 0.02:
            values = [0.448, 0.110, 0.215, 0.072, 0.155]
        total = sum(values) or 1.0
        return [value / total for value in values]

    def current_column_ratios(self):
        widths = [max(1, self.tw.columnWidth(i)) for i in range(self.tw.columnCount())]
        return self.normalized_column_ratios(widths)

    def on_tree_column_resized(self, logical_index, old_size, new_size):
        if self._applying_column_ratios:
            return
        self._column_ratios = self.current_column_ratios()

    def sort_downloads_by_column(self, column):
        previous_column = getattr(self, "_download_sort_column", None)
        previous_order = getattr(self, "_download_sort_order", QtCore.Qt.SortOrder.DescendingOrder)
        if previous_column != column:
            order = (
                QtCore.Qt.SortOrder.AscendingOrder
                if column == TreeColumn.TITLE
                else QtCore.Qt.SortOrder.DescendingOrder
            )
        else:
            order = (
                QtCore.Qt.SortOrder.DescendingOrder
                if previous_order == QtCore.Qt.SortOrder.AscendingOrder
                else QtCore.Qt.SortOrder.AscendingOrder
            )
        self._download_sort_column = column
        self._download_sort_order = order
        self.tw.sortItems(column, order)
        linked_count = self._repin_article_media_rows()
        if linked_count:
            logger.info(
                f"Download list sorting ignored for {linked_count} embedded article media "
                "row(s); each remains directly below its parent article."
            )
        self.queue_repin_handoff_rows()

    def _repin_article_media_rows(self):
        groups = {}
        for row in range(self.tw.topLevelItemCount()):
            item = self.tw.topLevelItem(row)
            parent_id = item.data(0, ItemRoles.ArticleMediaParentRole)
            if parent_id is not None:
                groups.setdefault(parent_id, []).append(item)
        for parent_id, children in groups.items():
            parent = next(
                (
                    self.tw.topLevelItem(row)
                    for row in range(self.tw.topLevelItemCount())
                    if self.tw.topLevelItem(row).data(0, ItemRoles.IdRole) == parent_id
                ),
                None,
            )
            if parent is None:
                continue
            children.sort(key=lambda item: item.data(0, ItemRoles.ArticleMediaOrderRole) or 0)
            for offset, child in enumerate(children, start=1):
                self._move_download_row(child, self.tw.indexOfTopLevelItem(parent) + offset)
        return sum(len(children) for children in groups.values())

    def _next_article_media_order(self, parent_id):
        orders = [
            self.tw.topLevelItem(row).data(0, ItemRoles.ArticleMediaOrderRole)
            for row in range(self.tw.topLevelItemCount())
            if self.tw.topLevelItem(row).data(0, ItemRoles.ArticleMediaParentRole) == parent_id
        ]
        return max((int(order) for order in orders if order is not None), default=-1) + 1

    def _move_download_row(self, item, target_row):
        source_row = self.tw.indexOfTopLevelItem(item)
        if source_row < 0 or source_row == target_row:
            return
        progress = self.tw.itemWidget(item, TreeColumn.PROGRESS)
        progress_state = None
        if progress is not None:
            progress_state = (
                progress.minimum(),
                progress.maximum(),
                progress.value(),
                progress.styleSheet(),
                progress.isTextVisible(),
            )
            self.tw.removeItemWidget(item, TreeColumn.PROGRESS)
            progress.deleteLater()
        taken = self.tw.takeTopLevelItem(source_row)
        if source_row < target_row:
            target_row -= 1
        self.tw.insertTopLevelItem(max(0, target_row), taken)
        if progress_state is not None:
            replacement = QtWidgets.QProgressBar()
            replacement.setRange(progress_state[0], progress_state[1])
            replacement.setValue(progress_state[2])
            replacement.setStyleSheet(progress_state[3])
            replacement.setTextVisible(progress_state[4])
            self.tw.setItemWidget(taken, TreeColumn.PROGRESS, replacement)

    def queue_repin_handoff_rows(self):
        if getattr(self, "_handoff_repin_queued", False):
            return
        self._handoff_repin_queued = True
        QtCore.QTimer.singleShot(0, self._repin_handoff_rows)

    def _repin_handoff_rows(self):
        self._handoff_repin_queued = False
        handoff_rows = []
        for row in range(self.tw.topLevelItemCount()):
            item = self.tw.topLevelItem(row)
            source_id = item.data(0, ItemRoles.IdRole)
            target_id = item.data(0, ItemRoles.HandoffTargetRole)
            if source_id is None or target_id is None or source_id == target_id:
                continue
            handoff_rows.append((source_id, target_id))
        for source_id, target_id in sorted(handoff_rows):
            self._move_handoff_row_above_target(source_id, target_id)

    def queue_handoff_row_move(self, item, target_id):
        source_id = item.data(0, ItemRoles.IdRole)
        if source_id is None or target_id is None or source_id == target_id:
            return
        if not hasattr(self, "_pending_handoff_row_moves"):
            self._pending_handoff_row_moves = set()
        move = (source_id, target_id)
        if move in self._pending_handoff_row_moves:
            return
        self._pending_handoff_row_moves.add(move)
        QtCore.QTimer.singleShot(0, lambda: self._move_handoff_row_above_target(*move))

    def _move_handoff_row_above_target(self, source_id, target_id):
        if hasattr(self, "_pending_handoff_row_moves"):
            self._pending_handoff_row_moves.discard((source_id, target_id))
        item = next(
            (
                self.tw.topLevelItem(row)
                for row in range(self.tw.topLevelItemCount())
                if self.tw.topLevelItem(row).data(0, ItemRoles.IdRole) == source_id
            ),
            None,
        )
        target = next(
            (
                self.tw.topLevelItem(row)
                for row in range(self.tw.topLevelItemCount())
                if self.tw.topLevelItem(row).data(0, ItemRoles.IdRole) == target_id
            ),
            None,
        )
        if item is None or target is None or target is item:
            return
        progress = self.tw.itemWidget(item, TreeColumn.PROGRESS)
        progress_value = progress.value() if progress is not None else 0
        progress_style = progress.styleSheet() if progress is not None else progress_bar_stylesheet()
        source_row = self.tw.indexOfTopLevelItem(item)
        target_row = self.tw.indexOfTopLevelItem(target)
        if source_row < 0 or target_row < 0 or source_row == target_row - 1:
            return
        if progress is not None:
            self.tw.removeItemWidget(item, TreeColumn.PROGRESS)
            progress.deleteLater()
        taken = self.tw.takeTopLevelItem(source_row)
        if source_row < target_row:
            target_row -= 1
        self.tw.insertTopLevelItem(target_row, taken)
        replacement = QtWidgets.QProgressBar()
        replacement.setTextVisible(False)
        replacement.setValue(progress_value)
        replacement.setStyleSheet(progress_style)
        self.tw.setItemWidget(taken, TreeColumn.PROGRESS, replacement)

    def apply_column_ratios(self):
        if not self._column_ratios:
            return
        total_width = self.tw.viewport().width()
        if total_width <= 0:
            return
        widths = [max(1, round(total_width * ratio)) for ratio in self._column_ratios]
        drift = total_width - sum(widths)
        widths[-1] = max(1, widths[-1] + drift)
        self._applying_column_ratios = True
        try:
            for col, width in enumerate(widths):
                self.tw.setColumnWidth(col, width)
        finally:
            self._applying_column_ratios = False

    def reset_column_ratios(self, logical_index=None):
        self._column_ratios = self.normalized_column_ratios(None)
        self.apply_column_ratios()

    def reconcile_saved_file_statuses(self):
        for row in range(self.tw.topLevelItemCount()):
            item = self.tw.topLevelItem(row)
            saved_files = item.data(0, ItemRoles.SavedFilesRole) or []
            if isinstance(saved_files, str):
                saved_files = [saved_files]
            if not saved_files:
                continue
            identities = item.data(0, ItemRoles.SavedFileIdentitiesRole) or {}
            if not identities:
                identities = {str(path): saved_file_identity(path) for path in saved_files}
                item.setData(0, ItemRoles.SavedFileIdentitiesRole, identities)
            missing_files = {
                str(path) for path in saved_files
                if saved_file_identity(path) != identities.get(str(path))
            }
            previous_missing = set(item.data(0, ItemRoles.MissingFilesRole) or [])
            status = item.text(TreeColumn.STATUS)
            if status not in ("\u2705", "Finished", "\u2753"):
                continue
            download_id = item.data(0, ItemRoles.IdRole)
            for path in sorted(missing_files - previous_missing):
                logger.info(f"Download ({download_id}) ({os.path.basename(path)}) no longer in output folder. Did you move/delete it?")
            for path in sorted(previous_missing - missing_files):
                logger.info(f"Download ({download_id}) ({os.path.basename(path)}) restored to output folder.")
            item.setData(0, ItemRoles.MissingFilesRole, sorted(missing_files))
            if missing_files and status in ("\u2705", "Finished"):
                item.setText(TreeColumn.STATUS, "\u2753")
            elif not missing_files and status == "\u2753":
                item.setText(TreeColumn.STATUS, "\u2705")

    def update_tab_action_buttons(self, index=None):
        if self._tab_switch_geometry:
            old_geometry = QtCore.QRect(self._tab_switch_geometry)
        else:
            old_geometry = QtCore.QRect(self.geometry())
        current_tab = self.tabs.tabText(self.tabs.currentIndex())
        show_download_actions = current_tab == "Downloads"
        show_log_actions = current_tab == "Log"
        show_options_actions = current_tab == "Options"

        def set_action_visible(button, visible):
            button.setVisible(visible)
            visible_minimum = button.property("rbVisibleMinimumWidth") or 0
            visible_maximum = button.property("rbVisibleMaximumWidth") or 16777215
            button.setMinimumWidth(visible_minimum if visible else 0)
            button.setMaximumWidth(visible_maximum if visible else 0)

        set_action_visible(self.pb_clear_downloads, show_download_actions)
        set_action_visible(self.pb_download, show_download_actions)
        set_action_visible(self.pb_print_log, show_log_actions)
        set_action_visible(self.pb_copy_log, show_log_actions)
        set_action_visible(self.pb_toggle_all_options, show_options_actions)
        self.horizontalLayout_2.invalidate()
        if not self._tab_switch_size_locked:
            self.setMinimumSize(0, 0)

        def restore_tab_switch_geometry():
            if self.isMaximized() or self.isFullScreen():
                return
            if self.geometry() != old_geometry:
                self.setGeometry(old_geometry)
            if self._tab_switch_size_locked:
                self.setMinimumSize(0, 0)
                self.setMaximumSize(16777215, 16777215)
                self._tab_switch_size_locked = False
            self._tab_switch_geometry = None

        QtCore.QTimer.singleShot(0, restore_tab_switch_geometry)
        QtCore.QTimer.singleShot(50, restore_tab_switch_geometry)

    def set_initial_splitter_sizes(self):
        total = max(1, self.main_splitter.height())
        top = max(150, min(total // 3, 230))
        self.main_splitter.setSizes([top, max(200, total - top)])
