from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import halted_progress_bar_stylesheet, progress_bar_stylesheet
from ui.option_widgets import SelectAllDoubleSpinBox
from url_rules import is_ehentai_url, is_reddit_url
from utils import ItemRoles, RESOURCE_ROOT, TreeColumn

logger = logging.getLogger(__name__)
class DownloadListMixin:
    def cancel_in_progress(self):
        if not self.workers and not self.to_dl:
            return

        def mark_cancelled(worker):
            item = getattr(worker, "item", None)
            if item is None:
                return
            item.setText(TreeColumn.STATUS, "⚠️")
            item.setData(0, ItemRoles.HaltedProgressRole, True)
            progress = self.tw.itemWidget(item, TreeColumn.PROGRESS)
            if progress is not None:
                progress.setStyleSheet(halted_progress_bar_stylesheet())

        pending_workers = list(self.to_dl.items())
        self.to_dl.clear()
        for worker_id, worker in pending_workers:
            worker.stop()
            mark_cancelled(worker)
            logger.info(f"Download ({worker_id}) cancelled before its download lane started.")

        for worker_id, worker in list(self.workers.items()):
            worker.stop()
            mark_cancelled(worker)
            logger.info(f"Download ({worker_id}) cancellation requested.")

        logger.info(
            f"Cancel all downloads: {len(self.workers)} active cancellation request(s), "
            f"{len(pending_workers)} queued download(s) cancelled."
        )
        self.pb_download.setEnabled(bool(self.workers))

    def open_folder(self, path):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    @staticmethod
    def _completed_webpage_path(item) -> Path | None:
        if item.text(TreeColumn.STATUS) not in ("\u2705", "Finished"):
            return None
        for value in item.data(0, ItemRoles.SavedFilesRole) or []:
            path = Path(value)
            if path.suffix.casefold() in {".html", ".htm"} and path.is_file():
                return path
        return None

    def download_webpage_assets_separately(self, html_path: Path) -> None:
        logger.info(f'Extracting embedded web page assets from "{html_path.name}"...')

        def run() -> None:
            try:
                from webpage_assets import extract_offline_webpage_assets

                extract_offline_webpage_assets(html_path, logger)
            except Exception as exc:
                logger.error(f"Web page asset extraction failed: {exc}")

        threading.Thread(
            target=run,
            name="rbd-webpage-assets",
            daemon=True,
        ).start()

    @staticmethod
    def _pending_preview_replacement(item):
        value = item.data(0, ItemRoles.PreviewReplacementRole)
        if not isinstance(value, dict):
            return None
        temporary = Path(str(value.get("temporary") or ""))
        target = Path(str(value.get("target") or ""))
        if temporary.is_file() and target.is_file():
            return temporary, target
        item.setData(0, ItemRoles.PreviewReplacementRole, None)
        return None

    def continue_preview_replacement(self, item, temporary: Path, target: Path) -> None:
        download_id = item.data(0, ItemRoles.IdRole)
        try:
            os.replace(temporary, target)
        except PermissionError:
            logger.info(
                f"Download ({download_id}) Preview frame replacement still paused because the video "
                "is open in another program. Close it and use Continue preview replacement again."
            )
            return
        except OSError as exc:
            logger.warning(
                f"Download ({download_id}) Preview frame replacement could not continue; "
                f"original file kept: {exc}"
            )
            return
        item.setData(0, ItemRoles.PreviewReplacementRole, None)
        logger.info(f"Download ({download_id}) Preview frame replacement continued successfully.")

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
            )
            cancel_row_action = None
            resume_row_action = None
            webpage_retry_action = None
            webpage_assets_action = None
            preview_replacement_action = None
            if row_is_active:
                cancel_row_action = menu.addAction("Cancel this download")
            elif row_is_halted:
                resume_row_action = menu.addAction("Continue (interrupted) download")
            webpage_retry_action = menu.addAction(
                "Download webpage with embeds"
                if is_reddit_url(item_link)
                else "Retry as webpage/article"
            )
            webpage_retry_action.setEnabled(not row_is_active)
            completed_webpage = self._completed_webpage_path(item)
            if not row_is_active and completed_webpage is not None:
                webpage_assets_action = menu.addAction(
                    "Download all web page assets separately"
                )
            pending_preview_replacement = self._pending_preview_replacement(item)
            if not row_is_active and pending_preview_replacement is not None:
                preview_replacement_action = menu.addAction("Continue preview replacement")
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
            elif action == webpage_assets_action:
                self.download_webpage_assets_separately(completed_webpage)
            elif action == preview_replacement_action:
                self.continue_preview_replacement(item, *pending_preview_replacement)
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
        logger.info(f"Download ({item_id}) cancellation requested. Right-click again to continue.")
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
        if status in ("Finished", "\u2705") and self.config.get("general", {}).get("suno_double_click_play", False):
            from downloaders.suno import is_suno_song_url

            if is_suno_song_url(item.data(0, ItemRoles.LinkRole) or ""):
                for saved in item.data(0, ItemRoles.SavedFilesRole) or []:
                    path = Path(saved)
                    if path.is_file() and path.suffix.casefold() == ".mp3":
                        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path.resolve())))
                        return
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
        if bool(item.data(0, ItemRoles.HaltedProgressRole)) and not as_webpage:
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
