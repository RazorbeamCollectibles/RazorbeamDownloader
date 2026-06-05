from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import default_colors, sync_active_colors
from utils import BIN_DIR

logger = logging.getLogger(__name__)
SCHEMES_DIR = BIN_DIR / "color_schemes"
DEFAULT_SCHEME_PATH = SCHEMES_DIR / "Default.json"
MAX_SCHEMES = 10


def ensure_default_scheme():
    try:
        SCHEMES_DIR.mkdir(parents=True, exist_ok=True)
        if not DEFAULT_SCHEME_PATH.exists():
            write_scheme(DEFAULT_SCHEME_PATH, default_colors())
            logger.info(f"Color scheme: Default color scheme saved to {DEFAULT_SCHEME_PATH}")
        return True
    except OSError as exc:
        logger.warning(f"Color scheme: Could not initialize saved scheme folder {SCHEMES_DIR}: {exc}")
        return False


def write_scheme(path, colors):
    Path(path).write_text(json.dumps(colors, indent=2) + "\n", encoding="utf-8")


def read_scheme(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    holder = {"colors": data}
    sync_active_colors(holder)
    return holder["colors"]


def scheme_files():
    if not ensure_default_scheme():
        return []
    return sorted(SCHEMES_DIR.glob("*.json"), key=lambda path: path.name.lower())


def safe_name(name):
    cleaned = "".join(char for char in str(name).strip() if char not in '<>:"/\\|?*').strip(". ")
    return cleaned or "New Color Scheme"


def available_name(base="New Color Scheme"):
    existing = {path.stem.lower() for path in scheme_files()}
    if base.lower() not in existing:
        return base
    number = 2
    while f"{base} {number}".lower() in existing:
        number += 1
    return f"{base} {number}"


class ColorSchemesDialog(QtWidgets.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent_window = parent
        self.setWindowTitle("Saved color schemes")
        self.resize(640, 360)
        layout = QtWidgets.QVBoxLayout(self)
        self.list_widget = QtWidgets.QListWidget()
        layout.addWidget(self.list_widget)
        row = QtWidgets.QHBoxLayout()
        buttons = [
            ("Apply", self.apply_selected),
            ("Save current", self.save_current),
            ("Rename", self.rename_selected),
            ("Duplicate", self.duplicate_selected),
            ("Import JSON", self.import_json),
            ("Open folder", self.open_folder),
            ("Delete", self.delete_selected),
        ]
        for text, callback in buttons:
            button = QtWidgets.QPushButton(text)
            button.clicked.connect(callback)
            row.addWidget(button)
        layout.addLayout(row)
        close = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self._refreshing = False
        self._scheme_snapshot = ()
        self.refresh()
        self.scheme_watcher = QtCore.QFileSystemWatcher(self)
        if SCHEMES_DIR.exists():
            self.scheme_watcher.addPath(str(SCHEMES_DIR))
        self.scheme_watcher.directoryChanged.connect(self.schedule_refresh)
        self.scheme_refresh_timer = QtCore.QTimer(self)
        self.scheme_refresh_timer.setInterval(500)
        self.scheme_refresh_timer.timeout.connect(self.refresh_if_changed)
        self.scheme_refresh_timer.start()

    def refresh(self, select_path=None):
        if self._refreshing:
            return
        self._refreshing = True
        try:
            selected_path = Path(select_path) if select_path else self.selected_path()
            self.list_widget.clear()
            paths = scheme_files()
            for path in paths:
                item = QtWidgets.QListWidgetItem(path.stem)
                item.setData(QtCore.Qt.ItemDataRole.UserRole, str(path))
                self.list_widget.addItem(item)
                if selected_path == path:
                    self.list_widget.setCurrentItem(item)
            if self.list_widget.currentRow() < 0 and self.list_widget.count():
                self.list_widget.setCurrentRow(0)
            self._scheme_snapshot = self.scheme_snapshot()
        finally:
            self._refreshing = False

    def scheme_snapshot(self):
        if not SCHEMES_DIR.exists():
            return ()
        snapshot = []
        for path in SCHEMES_DIR.glob("*.json"):
            try:
                stat = path.stat()
                snapshot.append((path.name, stat.st_mtime_ns, stat.st_size))
            except OSError:
                pass
        return tuple(sorted(snapshot))

    def schedule_refresh(self, _path=None):
        QtCore.QTimer.singleShot(75, self.refresh_if_changed)

    def refresh_if_changed(self):
        if self.scheme_snapshot() != self._scheme_snapshot:
            self.refresh()

    def selected_path(self):
        item = self.list_widget.currentItem()
        return Path(item.data(QtCore.Qt.ItemDataRole.UserRole)) if item else None

    def pick_overwrite(self):
        if len(scheme_files()) < MAX_SCHEMES:
            return None
        warning = QtWidgets.QMessageBox(self)
        warning.setWindowTitle("All slots full")
        warning.setText("Warning! All slots full! Will you choose a slot to overwrite?")
        proceed = warning.addButton("Yes, proceed with overwrite selection.", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        warning.addButton("No, cancel operation.", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        warning.exec()
        if warning.clickedButton() is not proceed:
            return False
        choices = [path.stem for path in scheme_files() if path != DEFAULT_SCHEME_PATH]
        choice, ok = QtWidgets.QInputDialog.getItem(self, "Overwrite color scheme", "Choose a slot to overwrite:", choices, 0, False)
        if not ok or not choice:
            return False
        return SCHEMES_DIR / f"{choice}.json"

    def destination_for_new(self, suggested):
        overwrite = self.pick_overwrite()
        if overwrite is False:
            return None
        return overwrite or SCHEMES_DIR / f"{available_name(safe_name(suggested))}.json"

    def apply_selected(self):
        path = self.selected_path()
        if not path:
            return
        self.parent_window.config["colors"] = read_scheme(path)
        sync_active_colors(self.parent_window.config)
        self.parent_window.update_color_controls()
        self.parent_window.apply_color_theme()
        self.parent_window.save_config()
        logger.info(f"Color scheme: {path.stem} applied from {path}")

    def save_current(self):
        path = self.destination_for_new("New Color Scheme")
        if not path:
            return
        write_scheme(path, self.parent_window.config["colors"])
        logger.info(f"Color scheme: {path.stem} saved to {path}")
        self.refresh(path)

    def rename_selected(self):
        path = self.selected_path()
        if not path or path == DEFAULT_SCHEME_PATH:
            return
        name, ok = QtWidgets.QInputDialog.getText(self, "Rename color scheme", "Color scheme name:", text=path.stem)
        if not ok:
            return
        target = path.with_name(f"{safe_name(name)}.json")
        if target.exists() and target != path:
            QtWidgets.QMessageBox.warning(self, "Rename color scheme", "A scheme with that name already exists.")
            return
        path.rename(target)
        logger.info(f"Color scheme: {path.stem} renamed to {target.stem}")
        self.refresh(target)

    def duplicate_selected(self):
        path = self.selected_path()
        if not path:
            return
        target = self.destination_for_new(f"{path.stem} Copy")
        if not target:
            return
        shutil.copy2(path, target)
        logger.info(f"Color scheme: {path.stem} duplicated to {target}")
        self.refresh(target)

    def import_json(self):
        source, _filter = QtWidgets.QFileDialog.getOpenFileName(self, "Import color scheme", "", "JSON files (*.json)")
        if not source:
            return
        try:
            colors = read_scheme(source)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Import color scheme", f"Invalid color scheme JSON: {exc}")
            return
        target = self.destination_for_new(Path(source).stem)
        if not target:
            return
        write_scheme(target, colors)
        logger.info(f"Color scheme: {target.stem} imported to {target}")
        self.refresh(target)

    def delete_selected(self):
        path = self.selected_path()
        if not path or path == DEFAULT_SCHEME_PATH:
            return
        if QtWidgets.QMessageBox.question(self, "Delete color scheme", f"Delete {path.stem}?") != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        path.unlink(missing_ok=True)
        logger.info(f"Color scheme: {path.stem} deleted from {path}")
        self.refresh()

    def open_folder(self):
        ensure_default_scheme()
        path = self.selected_path()
        if os.name == "nt" and path:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(str(path))])
            return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.normpath(str(SCHEMES_DIR))))
