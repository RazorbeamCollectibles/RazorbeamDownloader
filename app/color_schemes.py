from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import default_colors, sync_active_colors
from utils import SHARED_COLOR_SCHEMES_DIR

logger = logging.getLogger(__name__)
SCHEMES_DIR = SHARED_COLOR_SCHEMES_DIR
DEFAULT_SCHEME_PATH = SCHEMES_DIR / "Bright Buttons.json"
MAX_SCHEMES = 10

LEGACY_SCHEME = {
    "ui": {
        "window_background": "#202020",
        "input_background": "#151515",
        "panel_background": "#1e1e1e",
        "panel_hover": "#2a2a2a",
        "border": "#303030",
        "strong_border": "#404040",
        "text": "#ffffff",
        "accent": "#6802a7",
        "button_background": "#2a2a2a",
        "button_hover": "#303030",
        "button_border": "#404040",
        "progress": "#911bff",
        "success": "#00ff00",
        "error": "#ff0000",
        "warning": "#ffff00",
        "restricted_text": "#b5bd68",
        "dialog_background": "#1e1e2e",
        "dialog_panel": "#313244",
        "dialog_border": "#45475a",
        "dialog_text": "#cdd6f4",
        "dialog_muted_text": "#a6adc8",
        "dialog_accent": "#7b42ff",
        "dialog_accent_hover": "#925cff",
    },
    "log": {
        "date": "#ffffff",
        "time": "#adadad",
        "metadata": "#636363",
        "text": "#8200f0",
        "link": "#4754ff",
        "search_highlight": "#ef0fff",
        "error": "#ff0000",
        "alert": "#ffaa00",
        "success": "#00e52b",
    },
}

BUILT_IN_SCHEMES = {
    "Legacy": LEGACY_SCHEME,
    "Tropical": {
            "ui": {
                    "window_background": "#f1dfc0",
                    "input_background": "#fff8e8",
                    "panel_background": "#f7e9cf",
                    "panel_hover": "#ead3aa",
                    "border": "#27c7ca",
                    "strong_border": "#00939b",
                    "text": "#2a1a10",
                    "accent": "#00a8b0",
                    "button_background": "#e08136",
                    "button_hover": "#f0953f",
                    "button_border": "#bd641f",
                    "progress": "#19cfd3",
                    "success": "#2d8c45",
                    "error": "#b7352d",
                    "warning": "#e69a22",
                    "restricted_text": "#79511e",
                    "dialog_background": "#f1dfc0",
                    "dialog_panel": "#fff8e8",
                    "dialog_border": "#22aeb2",
                    "dialog_text": "#2a1a10",
                    "dialog_muted_text": "#79511e",
                    "dialog_accent": "#d9782f",
                    "dialog_accent_hover": "#ee903f"
            },
            "log": {
                    "date": "#2a1a10",
                    "time": "#79511e",
                    "metadata": "#8a6a46",
                    "text": "#007f87",
                    "link": "#0066aa",
                    "search_highlight": "#e08136",
                    "error": "#b7352d",
                    "alert": "#e69a22",
                    "success": "#2d8c45"
            }
    },
}


def ensure_default_scheme():
    try:
        SCHEMES_DIR.mkdir(parents=True, exist_ok=True)
        if not DEFAULT_SCHEME_PATH.exists():
            write_scheme(DEFAULT_SCHEME_PATH, default_colors())
            logger.info(f"Color scheme: Bright Buttons color scheme saved to {DEFAULT_SCHEME_PATH}")
        for name, colors in BUILT_IN_SCHEMES.items():
            path = SCHEMES_DIR / f"{name}.json"
            if not path.exists():
                write_scheme(path, colors)
                logger.info(f"Color scheme: {name} color scheme saved to {path}")
        return True
    except OSError as exc:
        logger.warning(f"Color scheme: Could not initialize saved scheme folder {SCHEMES_DIR}: {exc}")
        return False


def write_scheme(path, colors):
    Path(path).write_text(json.dumps(colors, indent=2) + "\n", encoding="utf-8")


def read_scheme(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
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
        self.update_scheme_watches()
        self.scheme_watcher.directoryChanged.connect(self.schedule_refresh)
        self.scheme_watcher.fileChanged.connect(self.schedule_refresh)
        self.scheme_refresh_timer = QtCore.QTimer(self)
        self.scheme_refresh_timer.setInterval(250)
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
            self.update_scheme_watches()
        finally:
            self._refreshing = False

    def update_scheme_watches(self):
        if not hasattr(self, "scheme_watcher"):
            return
        ensure_default_scheme()
        watched = set(self.scheme_watcher.directories()) | set(self.scheme_watcher.files())
        desired = set()
        if SCHEMES_DIR.exists():
            desired.add(str(SCHEMES_DIR))
            desired.update(str(path) for path in SCHEMES_DIR.glob("*.json"))
        for path in watched - desired:
            self.scheme_watcher.removePath(path)
        for path in desired - watched:
            self.scheme_watcher.addPath(path)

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
        QtCore.QTimer.singleShot(25, self.refresh_if_changed)

    def refresh_if_changed(self):
        self.update_scheme_watches()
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
