from __future__ import annotations

import re

from PySide6 import QtGui, QtWidgets


UI_COLOR_DEFS = (
    ("window_background", "Window background", "#202020"),
    ("input_background", "Input background", "#151515"),
    ("panel_background", "Panel background", "#1e1e1e"),
    ("panel_hover", "Panel hover", "#2a2a2a"),
    ("border", "Borders and tooltip underline", "#303030"),
    ("strong_border", "Strong borders", "#404040"),
    ("text", "Primary text", "#ffffff"),
    ("accent", "Primary accent", "#6802a7"),
    ("button_background", "Button background", "#6802a7"),
    ("button_hover", "Button hover and highlight", "#911bff"),
    ("button_border", "Button border", "#6802a7"),
    ("progress", "Progress bars", "#911bff"),
    ("success", "Success status", "#00ff00"),
    ("error", "Error status", "#ff0000"),
    ("warning", "Warning status", "#ffff00"),
    ("restricted_text", "Restricted-site dialog text", "#b5bd68"),
    ("dialog_background", "Dialog background", "#1e1e2e"),
    ("dialog_panel", "Dialog input background", "#313244"),
    ("dialog_border", "Dialog border", "#45475a"),
    ("dialog_text", "Dialog text", "#cdd6f4"),
    ("dialog_muted_text", "Dialog muted text", "#a6adc8"),
    ("dialog_accent", "Dialog accent", "#7b42ff"),
    ("dialog_accent_hover", "Dialog accent hover", "#925cff"),
)

LOG_COLOR_DEFS = (
    ("date", "Date stamps", "#ffffff"),
    ("time", "Time stamps", "#adadad"),
    ("metadata", "Outputted filenames", "#636363"),
    ("text", "Standard log text", "#8200f0"),
    ("link", "Clickable links", "#4754ff"),
    ("search_highlight", "Search highlight", "#ef0fff"),
    ("error", "Critical text", "#ff0000"),
    ("alert", "Attention text", "#ffaa00"),
    ("success", "Positive text", "#00e52b"),
)

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_ACTIVE_UI = {key: default for key, _label, default in UI_COLOR_DEFS}
_ACTIVE_LOG = {key: default for key, _label, default in LOG_COLOR_DEFS}


def normalize_hex(value, fallback):
    value = str(value or "").strip()
    if not value.startswith("#"):
        value = f"#{value}"
    return value.lower() if _HEX_RE.fullmatch(value) else fallback.lower()


def default_colors():
    return {
        "ui": {key: default for key, _label, default in UI_COLOR_DEFS},
        "log": {key: default for key, _label, default in LOG_COLOR_DEFS},
    }


def sync_active_colors(config):
    colors = config.setdefault("colors", {})
    defaults = default_colors()
    for section, active in (("ui", _ACTIVE_UI), ("log", _ACTIVE_LOG)):
        stored = colors.setdefault(section, {})
        if not isinstance(stored, dict):
            stored = {}
        normalized = dict(stored)
        for key, fallback in defaults[section].items():
            normalized[key] = normalize_hex(stored.get(key), fallback)
        colors[section] = normalized
        active.clear()
        active.update({key: normalized[key] for key in defaults[section]})
    return colors


def reset_colors(config, section=None):
    colors = config.setdefault("colors", {})
    defaults = default_colors()
    sections = (section,) if section else ("ui", "log")
    for name in sections:
        colors[name] = defaults[name].copy()
    sync_active_colors(config)


def ui_color(key):
    return _ACTIVE_UI[key]


def log_color(key):
    return _ACTIVE_LOG[key]


def progress_bar_stylesheet(color=None):
    return (
        "QProgressBar { margin-bottom: 3px; }"
        f"QProgressBar::chunk {{ background-color: {color or ui_color('progress')}; }}"
    )


def halted_progress_bar_stylesheet():
    return progress_bar_stylesheet(log_color("alert"))


def search_bar_stylesheet():
    return (
        f"QFrame {{ background-color: {ui_color('panel_background')}; border: none; }}"
        f"QLineEdit {{ background-color: {ui_color('input_background')}; color: {ui_color('text')}; "
        f"border: 1px solid {ui_color('accent')}; padding: 3px 10px 3px 3px; }}"
        f"QPushButton {{ background-color: transparent; border: none; color: {ui_color('accent')}; "
        "padding: 0px; text-align: center; font-weight: normal; }"
        f"QPushButton:hover {{ color: {log_color('search_highlight')}; }}"
        f"QCheckBox {{ color: {ui_color('text')}; spacing: 5px; }}"
    )


def splitter_stylesheet():
    return (
        f"QSplitter::handle:vertical {{ background-color: {ui_color('panel_background')}; "
        f"border-top: 1px solid {ui_color('border')}; border-bottom: 1px solid {ui_color('border')}; }}"
        f"QSplitter::handle:vertical:hover {{ background-color: {ui_color('panel_hover')}; }}"
    )


def dialog_stylesheet():
    return f"""
        QDialog {{ background-color: {ui_color('dialog_background')}; color: {ui_color('dialog_text')}; }}
        QLabel {{ color: {ui_color('dialog_text')}; font-size: 12px; }}
        QPushButton {{
            background-color: {ui_color('dialog_accent')}; color: {ui_color('text')};
            border: 1px solid {ui_color('button_border')}; border-radius: 4px; padding: 8px 16px; font-weight: normal;
        }}
        QPushButton:hover {{ background-color: {ui_color('dialog_accent_hover')}; }}
        QPlainTextEdit {{
            background-color: {ui_color('dialog_panel')}; color: {ui_color('dialog_text')};
            border: 1px solid {ui_color('dialog_border')}; border-radius: 4px;
        }}
    """


def apply_application_theme(app=None):
    app = app or QtWidgets.QApplication.instance()
    if app is None:
        return
    palette = QtGui.QPalette()
    palette.setColor(QtGui.QPalette.ColorRole.Window, QtGui.QColor(ui_color("window_background")))
    palette.setColor(QtGui.QPalette.ColorRole.WindowText, QtGui.QColor(ui_color("text")))
    palette.setColor(QtGui.QPalette.ColorRole.Base, QtGui.QColor(ui_color("input_background")))
    palette.setColor(QtGui.QPalette.ColorRole.AlternateBase, QtGui.QColor(ui_color("window_background")))
    palette.setColor(QtGui.QPalette.ColorRole.ToolTipBase, QtGui.QColor(ui_color("input_background")))
    palette.setColor(QtGui.QPalette.ColorRole.ToolTipText, QtGui.QColor(ui_color("text")))
    palette.setColor(QtGui.QPalette.ColorRole.Text, QtGui.QColor(ui_color("text")))
    palette.setColor(QtGui.QPalette.ColorRole.Button, QtGui.QColor(ui_color("window_background")))
    palette.setColor(QtGui.QPalette.ColorRole.ButtonText, QtGui.QColor(ui_color("text")))
    palette.setColor(QtGui.QPalette.ColorRole.BrightText, QtGui.QColor(ui_color("error")))
    palette.setColor(QtGui.QPalette.ColorRole.Link, QtGui.QColor(log_color("link")))
    palette.setColor(QtGui.QPalette.ColorRole.Highlight, QtGui.QColor(ui_color("accent")))
    palette.setColor(QtGui.QPalette.ColorRole.HighlightedText, QtGui.QColor(ui_color("text")))
    app.setPalette(palette)
    legacy_buttons = (
        ui_color("button_background").lower() == ui_color("panel_hover").lower()
        and ui_color("button_border").lower() == ui_color("strong_border").lower()
    )
    if legacy_buttons:
        button_style = (
            f"QPushButton {{ background-color: {ui_color('button_background')}; color: {ui_color('text')}; "
            f"border: 1px solid {ui_color('button_border')}; border-radius: 2px; padding: 4px 10px; font-weight: normal; }} "
            f"QPushButton:hover {{ background-color: {ui_color('button_hover')}; }} "
            f"QPushButton:pressed {{ background-color: {ui_color('input_background')}; }} "
            f"QPushButton:disabled {{ background-color: {ui_color('button_background')}; color: {ui_color('text')}; border: 1px solid {ui_color('button_border')}; }}"
        )
    else:
        button_style = (
            f"QPushButton {{ background-color: {ui_color('button_background')}; color: {ui_color('text')}; "
            f"border: 1px solid {ui_color('button_border')}; border-radius: 4px; padding: 7px 14px; font-weight: normal; }} "
            f"QPushButton:hover {{ background-color: {ui_color('button_hover')}; }} "
            f"QPushButton:pressed {{ background-color: {ui_color('dialog_accent_hover')}; }} "
            f"QPushButton:disabled {{ background-color: {ui_color('button_background')}; color: {ui_color('text')}; border: 1px solid {ui_color('button_border')}; }}"
        )
    app.setStyleSheet(
        f"QToolTip {{ color: {ui_color('text')}; background-color: {ui_color('input_background')}; "
        f"border: 1px solid {ui_color('strong_border')}; }} "
        f"QTabWidget::pane {{ border: 1px solid {ui_color('border')}; top: -1px; }} "
        f"QTabBar {{ qproperty-drawBase: 0; min-height: 28px; max-height: 28px; }} "
        f"QTabBar::tab {{ min-height: 28px; max-height: 28px; padding: 0px 16px; margin: 0px; "
        f"border: 1px solid {ui_color('border')}; background-color: {ui_color('input_background')}; color: {ui_color('text')}; }} "
        f"QTabBar::tab:selected {{ background-color: {ui_color('button_hover')}; border-color: {ui_color('button_hover')}; color: {ui_color('text')}; }} "
        f"QTabBar::tab:hover:!selected {{ background-color: {ui_color('input_background')}; border-color: {ui_color('border')}; color: {ui_color('text')}; }} "
        + button_style
    )
