from __future__ import annotations

import logging
import os
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import halted_progress_bar_stylesheet, progress_bar_stylesheet
from ui.option_widgets import SelectAllDoubleSpinBox
from url_rules import is_ehentai_url
from utils import ItemRoles, RESOURCE_ROOT, TreeColumn

logger = logging.getLogger(__name__)
_QTA_MODULE = None


def qta_icon(name: str) -> QtGui.QIcon:
    global _QTA_MODULE
    try:
        if _QTA_MODULE is None:
            import qtawesome as qta

            _QTA_MODULE = qta
        return _QTA_MODULE.icon(name)
    except Exception:
        return QtGui.QIcon()


class DownloadListMixin:
    def cancel_in_progress(self):
        if not self.workers:
            return

        for worker_id, worker in list(self.workers.items()):
            worker.stop()
            item = getattr(worker, "item", None)
            if item is not None:
                item.setText(TreeColumn.STATUS, "⚠️")
                item.setData(0, ItemRoles.HaltedProgressRole, True)
                progress = self.tw.itemWidget(item, TreeColumn.PROGRESS)
                if progress is not None:
                    progress.setStyleSheet(halted_progress_bar_stylesheet())
            logger.info(f"Download ({worker_id}) cancellation requested.")

    def open_folder(self, path):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    def open_menu(self, position):
        menu = QtWidgets.QMenu()

        delete_action = menu.addAction("Delete")
        copy_url_action = menu.addAction("Copy URL")
        open_folder_action = menu.addAction("Open Folder")

        item = self.tw.itemAt(position)

        if item:
            item_path = item.data(0, ItemRoles.PathRole)
            item_link = item.data(0, ItemRoles.LinkRole)
            item_id = item.data(0, ItemRoles.IdRole)
            worker = self.workers.get(item_id) or self.to_dl.get(item_id)
            row_is_active = item_id in self.workers or item_id in self.to_dl
            row_is_halted = (
                bool(item.data(0, ItemRoles.HaltedProgressRole))
                and not row_is_active
                and item.text(TreeColumn.STATUS) == "\u26a0\ufe0f"
            )
            cancel_row_action = None
            resume_row_action = None
            webpage_retry_action = None
            if row_is_active:
                cancel_row_action = menu.addAction("Cancel this download")
            elif row_is_halted:
                resume_row_action = menu.addAction("Resume this download")
            if not row_is_active and item.text(TreeColumn.STATUS) in ("\u274c", "âŒ"):
                webpage_retry_action = menu.addAction("Retry as webpage")
            current_sleep = item.data(0, ItemRoles.SleepSecondsRole)
            if current_sleep is None and worker is not None:
                current_sleep = getattr(worker, "sleep_seconds", None)
            if current_sleep is None:
                current_sleep = float(self.config["general"].get("default_sleep_seconds", 1.25) or 1.25)
            sleep_action = menu.addAction(f"Sleep timer ({float(current_sleep):g}s)")
            action = menu.exec(self.tw.viewport().mapToGlobal(position))

            if action == delete_action:
                self.remove_item(item, 0)
            elif action == copy_url_action:
                QtWidgets.QApplication.clipboard().setText(item_link)
                logger.info(f"Copied URL to clipboard: {item_link}")
            elif action == open_folder_action:
                self.open_folder(item_path)
                logger.info(f"Opened folder: {item_path}")
            elif action == cancel_row_action:
                self.cancel_download_item(item)
            elif action == resume_row_action:
                self.resume_download_item(item)
            elif action == webpage_retry_action:
                self.retry_download_item(item, as_webpage=True)
            elif action == sleep_action:
                if is_ehentai_url(item_link):
                    self.show_sadpanda_sleep_locked_dialog()
                    logger.info(f"Download ({item.data(0, ItemRoles.IdRole)}) SadPanda sleep timer change blocked by site timeout policy.")
                    return
                seconds, ok = self.ask_sleep_timer_seconds(float(current_sleep))
                if ok:
                    item.setData(0, ItemRoles.SleepSecondsRole, seconds)
                    if worker is not None:
                        worker.set_sleep_seconds(seconds)
                    logger.info(f"Download ({item.data(0, ItemRoles.IdRole)}) Sleep timer set to {seconds:g} second(s).")

    def ask_sleep_timer_seconds(self, current_sleep: float):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Sleep timer")
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(QtWidgets.QLabel("How many seconds between downloads?"))

        row = QtWidgets.QHBoxLayout()
        spinbox = SelectAllDoubleSpinBox(dialog)
        spinbox.setRange(0.0, 3600.0)
        spinbox.setDecimals(2)
        spinbox.setSingleStep(0.25)
        spinbox.setValue(float(current_sleep))
        spinbox.setFixedWidth(100)
        row.addWidget(spinbox)
        row.addWidget(QtWidgets.QLabel("second(s)"))
        row.addStretch()
        layout.addLayout(row)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)

        spinbox.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)
        spinbox.selectAll()
        ok = dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted
        return spinbox.value(), ok

    def show_sadpanda_sleep_locked_dialog(self):
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Sleep timer locked")
        layout = QtWidgets.QVBoxLayout(dialog)

        image_path = RESOURCE_ROOT / "assets" / "sadpanda.jpg"
        image_label = QtWidgets.QLabel(dialog)
        pixmap = QtGui.QPixmap(str(image_path))
        if not pixmap.isNull():
            image_label.setPixmap(pixmap.scaled(240, 180, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation))
            image_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(image_label)

        message = QtWidgets.QLabel("Cannot change sleep timer for SadPanda due to site timeout policy.", dialog)
        message.setWordWrap(True)
        message.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(message)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok, dialog)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()

    def cancel_download_item(self, item):
        item_id = item.data(0, ItemRoles.IdRole)
        worker = self.workers.get(item_id) or self.to_dl.get(item_id)
        if worker is None:
            return
        worker.stop()
        self.to_dl.pop(item_id, None)
        self.workers.pop(item_id, None)
        item.setText(TreeColumn.STATUS, "\u26a0\ufe0f")
        item.setData(0, ItemRoles.HaltedProgressRole, True)
        progress = self.tw.itemWidget(item, TreeColumn.PROGRESS)
        if progress is not None:
            progress.setStyleSheet(halted_progress_bar_stylesheet())
        logger.info(f"Download ({item_id}) cancellation requested. Right-click again to resume.")
        self.schedule_pending_downloads()
        self.pb_download.setEnabled(bool(self.workers))

    def resume_download_item(self, item):
        self.retry_download_item(item)

    def remove_item(self, item, column):
        item_id = item.data(0, ItemRoles.IdRole)
        item_text = item.text(0)

        logger.debug(f"Removing download ({item_id}): {item_text}")

        if worker := self.workers.get(item_id):
            worker.stop()

        self.to_dl.pop(item_id, None)
        self.tw.takeTopLevelItem(
            self.tw.indexOfTopLevelItem(item)
        )  # remove and return a top-level item

    def delete_selected_items(self):
        items = self.tw.selectedItems()
        for item in items:
            self.remove_item(item, 0)

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_F and event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            self.toggle_log_search()
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_Escape and self.log_search_bar.isVisible():
            self.hide_log_search()
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_Delete:
            self.delete_selected_items()
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_A and event.modifiers() == QtCore.Qt.KeyboardModifier.ControlModifier:
            self.tw.selectAll()
            event.accept()
        else:
            super().keyPressEvent(event)

    def on_item_double_clicked(self, item, column):
        status = item.text(TreeColumn.STATUS)
        if status in ("\u2b07\ufe0f", "\u2757"):
            finished_file = self._finished_sibling_file(item)
            if finished_file:
                self._select_file_in_explorer(finished_file)
                return
        if status in ("⚠️", "❌"):
            finished_file = self._finished_sibling_file(item)
            if finished_file:
                self._select_file_in_explorer(finished_file)
                return
            self.resume_download_item(item)
            return
        if status in ("Finished", "✅"):
            path = item.data(0, ItemRoles.PathRole)
            title = item.text(0)

            import glob
            import subprocess

            search_pattern = os.path.join(path, f"{title}.*")
            files = glob.glob(search_pattern)

            if files:
                filepath = os.path.normpath(files[0])
                if sys.platform == "win32":
                    subprocess.Popen(['explorer', '/select,', filepath])
                elif sys.platform == "darwin":
                    subprocess.Popen(['open', '-R', filepath])
                else:
                    QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
            else:
                self.open_folder(path)

    def _finished_sibling_file(self, item):
        title = item.text(TreeColumn.TITLE)
        candidates = [item] + [
            self.tw.topLevelItem(row)
            for row in range(self.tw.topLevelItemCount())
            if self.tw.topLevelItem(row) is not item
        ]
        for sibling in candidates:
            if sibling is not item and sibling.text(TreeColumn.TITLE) != title:
                continue
            saved_files = sibling.data(0, ItemRoles.SavedFilesRole) or []
            if isinstance(saved_files, str):
                saved_files = [saved_files]
            for saved_file in saved_files:
                if os.path.isfile(saved_file):
                    return os.path.normpath(saved_file)
        return None

    def _select_file_in_explorer(self, filepath):
        import subprocess

        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", filepath])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", filepath])
        else:
            self.open_folder(os.path.dirname(filepath))

    def retry_download_item(self, item, as_webpage: bool = False):
        link = item.data(0, ItemRoles.LinkRole)
        path = item.data(0, ItemRoles.PathRole) or self.le_path.text()
        preset = item.data(0, ItemRoles.PresetRole) or self.dd_preset.currentText()
        config = item.data(0, ItemRoles.ConfigRole) or self.config
        if not link or not path:
            return

        old_id = item.data(0, ItemRoles.IdRole)
        if old_id in self.workers:
            return
        if bool(item.data(0, ItemRoles.HaltedProgressRole)):
            logger.info(f"Download ({old_id}) resuming. Continuing where possible.")

        new_id = self.index
        self.index += 1
        item.setData(0, ItemRoles.IdRole, new_id)
        item.setText(TreeColumn.TITLE, link)
        item.setText(TreeColumn.SIZE, "-")
        item.setText(TreeColumn.STATUS, "⏳")
        item.setText(TreeColumn.BATCH, "-")
        item.setData(0, ItemRoles.HaltedProgressRole, False)
        item.setData(0, ItemRoles.WebpageRetryRole, bool(as_webpage))
        pb = self.tw.itemWidget(item, TreeColumn.PROGRESS)
        if pb:
            pb.setValue(0)
            pb.setStyleSheet(progress_bar_stylesheet())

        worker = self.create_download_worker(item, config, link, path, preset)
        source_id = item.data(0, ItemRoles.ResumeSourceIdRole) or old_id
        item.setData(0, ItemRoles.ResumeSourceIdRole, source_id)
        if as_webpage:
            logger.info(f"Retrying Download ({source_id}) as webpage in Download ({new_id}): {link}")
        else:
            logger.info(f"Resuming cancelled download ({new_id}) from Download ({source_id}): {link}")
        self.queue_worker(new_id, worker, autostart=True)

    def clear_downloads(self):
        active_count = len(self.workers)
        for worker_id, worker in list(self.workers.items()):
            worker.stop()
            logger.info(f"Download ({worker_id}) cancellation requested.")

        for row in range(self.tw.topLevelItemCount() - 1, -1, -1):
            item = self.tw.topLevelItem(row)
            item_id = item.data(0, ItemRoles.IdRole)
            self.to_dl.pop(item_id, None)
            self.tw.takeTopLevelItem(row)

        self.workers = {}
        self.pb_download.setEnabled(False)
        if self.tw.topLevelItemCount() == 0 and not self.te_link.toPlainText().strip():
            self.reset_last_clipboard()
        if active_count:
            logger.info(f"Download list cleared; {active_count} active download(s) cancelled.")
        else:
            logger.info("Download list cleared.")

    def on_worker_finished(self, worker_id):
        self.workers.pop(worker_id, None)
        self.schedule_pending_downloads()
        self.pb_download.setEnabled(bool(self.workers))

        if not self.workers and not self.to_dl and self.cb_shutdown.isChecked():
            logger.info("All downloads finished. Initiating application shutdown.")
            QtWidgets.QApplication.quit()
