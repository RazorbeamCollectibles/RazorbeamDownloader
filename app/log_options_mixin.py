from __future__ import annotations

import logging
import os
from datetime import datetime

from PySide6 import QtCore, QtGui, QtWidgets
from color_theme import log_color, ui_color
from ui.option_widgets import CollapsibleSection

logger = logging.getLogger(__name__)


class LogOptionsMixin:
    def toggle_log_search(self):
        if self.log_search_bar.isVisible():
            self.hide_log_search()
        else:
            self.show_log_search()

    def show_log_search(self):
        if self.tabs.tabText(self.tabs.currentIndex()) != "Log":
            self.tabs.setCurrentWidget(self.log_page)
        self.log_search_bar.show()
        self.le_log_search.setFocus()
        self.le_log_search.selectAll()
        self.update_log_highlights()

    def hide_log_search(self):
        self.log_search_bar.hide()
        self.log_widget.setExtraSelections([])
        self.lbl_log_search_hits.setText("0/0")
        self.log_widget.setFocus()

    def log_search_flags(self, backward=False):
        flags = QtGui.QTextDocument.FindFlag(0)
        if backward:
            flags |= QtGui.QTextDocument.FindFlag.FindBackward
        if self.cb_log_match_case.isChecked():
            flags |= QtGui.QTextDocument.FindFlag.FindCaseSensitively
        if self.cb_log_whole_words.isChecked():
            flags |= QtGui.QTextDocument.FindFlag.FindWholeWords
        return flags

    def find_log_text(self, backward=False):
        term = self.le_log_search.text()
        if not term:
            self.lbl_log_search_hits.setText("0/0")
            return
        flags = self.log_search_flags(backward)
        if not self.log_widget.find(term, flags):
            cursor = self.log_widget.textCursor()
            cursor.movePosition(
                QtGui.QTextCursor.MoveOperation.End if backward else QtGui.QTextCursor.MoveOperation.Start
            )
            self.log_widget.setTextCursor(cursor)
            self.log_widget.find(term, flags)
        self.update_log_search_counter()

    def log_search_matches(self):
        term = self.le_log_search.text() if hasattr(self, "le_log_search") else ""
        if not term:
            return []
        matches = []
        document = self.log_widget.document()
        cursor = QtGui.QTextCursor(document)
        flags = self.log_search_flags(False)
        while True:
            cursor = document.find(term, cursor, flags)
            if cursor.isNull():
                break
            matches.append(QtGui.QTextCursor(cursor))
            if len(matches) >= 1000:
                break
        return matches

    def update_log_search_counter(self, matches=None):
        if not hasattr(self, "lbl_log_search_hits"):
            return
        matches = self.log_search_matches() if matches is None else matches
        total = len(matches)
        if not total:
            self.lbl_log_search_hits.setText("0/0")
            return
        active_cursor = self.log_widget.textCursor()
        selected_start = active_cursor.selectionStart() if active_cursor.hasSelection() else -1
        selected = next(
            (index for index, cursor in enumerate(matches, start=1) if cursor.selectionStart() == selected_start),
            0,
        )
        self.lbl_log_search_hits.setText(f"{selected}/{total}")

    def update_log_highlights(self):
        if not hasattr(self, "log_widget"):
            return
        term = self.le_log_search.text() if hasattr(self, "le_log_search") else ""
        if (
            not term
            or not self.log_search_bar.isVisible()
        ):
            self.log_widget.setExtraSelections([])
            self.update_log_search_counter([])
            return

        selections = []
        highlight_format = QtGui.QTextCharFormat()
        highlight_format.setBackground(QtGui.QColor(log_color("search_highlight")))
        highlight_format.setForeground(QtGui.QColor(ui_color("text")))
        matches = self.log_search_matches()
        if self.cb_log_highlight.isChecked():
            for cursor in matches:
                selection = QtWidgets.QTextEdit.ExtraSelection()
                selection.cursor = cursor
                selection.format = highlight_format
                selections.append(selection)
        self.log_widget.setExtraSelections(selections)
        self.update_log_search_counter(matches)

    def toggle_all_options(self):
        sections = self.options_content.findChildren(CollapsibleSection)
        expand = any(not section.toggle_button.isChecked() for section in sections)
        for section in sections:
            section.set_expanded(expand)
        self.update_options_master_toggle_text()

    def update_options_master_toggle_text(self):
        sections = self.options_content.findChildren(CollapsibleSection)
        all_expanded = bool(sections) and all(
            section.toggle_button.isChecked() for section in sections
        )
        self.pb_toggle_all_options.setText("Hide all" if all_expanded else "Show all")

    def print_log_to_output(self):
        log_text = "\n".join(self.session_log_handler.lines)

        try:
            output_dir = self.le_path.text().strip()
            if not output_dir:
                raise ValueError("No output directory selected.")
            os.makedirs(output_dir, exist_ok=True)
            timestamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
            output_path = os.path.join(output_dir, f"Razorbeam Downloader log - {timestamp}.txt")
            with open(output_path, "w", encoding="utf-8") as file:
                file.write(log_text.rstrip() + "\n")
        except Exception as e:
            logger.error(f"Could not print log to output: {e}")
            return
        logger.info(f"Successfully printed log to output: {output_path}")

    def copy_log_to_clipboard(self):
        logger.info("Successfully copied log to clipboard.")
        QtWidgets.QApplication.processEvents()
        log_text = self.log_widget.toPlainText().rstrip() + "\n"
        self._ignore_next_clipboard_change = True
        QtWidgets.QApplication.clipboard().setText(log_text)
        QtCore.QTimer.singleShot(1000, self.clear_clipboard_ignore)

    def clear_clipboard_ignore(self):
        self._ignore_next_clipboard_change = False
