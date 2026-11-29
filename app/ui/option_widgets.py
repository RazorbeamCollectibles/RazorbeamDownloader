from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import normalize_hex, ui_color


class HexColorControl(QtWidgets.QWidget):
    color_changed = QtCore.Signal(str)

    def __init__(self, color="#ffffff", parent=None):
        super().__init__(parent)
        self.setFixedWidth(114)
        self._color = normalize_hex(color, "#ffffff")
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.swatch = QtWidgets.QPushButton()
        self.swatch.setFixedSize(26, 20)
        self.hex_edit = QtWidgets.QLineEdit()
        self.hex_edit.setFixedWidth(82)
        self.hex_edit.setMaxLength(7)
        layout.addWidget(self.swatch)
        layout.addWidget(self.hex_edit)
        self.swatch.clicked.connect(self.choose_color)
        self.hex_edit.editingFinished.connect(self.commit_hex)
        self.set_color(self._color, emit=False)

    def color(self):
        return self._color

    def set_color(self, color, emit=False):
        normalized = normalize_hex(color, self._color)
        changed = normalized != self._color
        self._color = normalized
        self.hex_edit.setText(normalized)
        self.swatch.setStyleSheet(
            f"background-color: {normalized}; border: 1px solid {ui_color('strong_border')};"
        )
        if emit and changed:
            self.color_changed.emit(normalized)

    def apply_theme(self):
        self.set_color(self._color, emit=False)

    def choose_color(self):
        selected = QtWidgets.QColorDialog.getColor(QtGui.QColor(self._color), self, "Choose color")
        if selected.isValid():
            self.set_color(selected.name(), emit=True)

    def commit_hex(self):
        self.set_color(self.hex_edit.text(), emit=True)


class CursorTooltipFilter(QtCore.QObject):
    def __init__(self, tooltip_text, parent=None):
        super().__init__(parent)
        self.tooltip_text = f" {tooltip_text} "
        self.popup = None

    def set_text(self, tooltip_text):
        self.tooltip_text = f" {tooltip_text} " if tooltip_text else ""
        if self.popup is not None:
            self.popup.setText(self.tooltip_text)
            self.popup.adjustSize()
            if not self.tooltip_text:
                self.popup.hide()

    def ensure_popup(self):
        if self.popup is not None:
            return
        self.popup = QtWidgets.QLabel()
        self.popup.setWindowFlags(QtCore.Qt.WindowType.ToolTip)
        self.popup.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.popup.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.popup.setStyleSheet(
            f"QLabel {{ color: {ui_color('text')}; background-color: {ui_color('input_background')}; "
            f"border: 1px solid {ui_color('strong_border')}; padding: 2px 0px; }}"
        )
        self.popup.setText(self.tooltip_text)
        self.popup.adjustSize()

    def hide_tooltip(self):
        if self.popup is not None:
            self.popup.hide()

    def eventFilter(self, watched, event):
        if event.type() in (QtCore.QEvent.Type.Enter, QtCore.QEvent.Type.MouseMove):
            if not self.tooltip_text:
                return False
            self.ensure_popup()
            if event.type() == QtCore.QEvent.Type.MouseMove:
                global_pos = watched.mapToGlobal(event.position().toPoint())
            else:
                global_pos = QtGui.QCursor.pos()
            self.popup.move(global_pos + QtCore.QPoint(22, 22))
            self.popup.adjustSize()
            if not self.popup.isVisible():
                self.popup.show()
            return False
        if event.type() in (
            QtCore.QEvent.Type.Leave,
            QtCore.QEvent.Type.HoverLeave,
            QtCore.QEvent.Type.FocusOut,
        ):
            self.hide_tooltip()
            return False
        return False


class CollapsibleSection(QtWidgets.QWidget):
    def __init__(self, title):
        super().__init__()
        self.toggle_button = QtWidgets.QToolButton()
        self.toggle_button.setText(f"▸ {title}")
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(False)
        self.toggle_button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.apply_theme()

        self.content = QtWidgets.QWidget()
        self.content_layout = QtWidgets.QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(16, 2, 0, 8)
        self.content_layout.setSpacing(6)
        self.content.setVisible(False)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.toggle_button)
        layout.addWidget(self.content)

        self.title = title
        self.toggle_button.toggled.connect(self.set_expanded)

    def set_expanded(self, expanded):
        self.toggle_button.setChecked(expanded)
        self.toggle_button.setText(f"{'▾' if expanded else '▸'} {self.title}")
        self.content.setVisible(expanded)

    def apply_theme(self):
        self.toggle_button.setStyleSheet(
            f"QToolButton {{ border: none; color: {ui_color('text')}; font-weight: bold; padding: 4px 0px; text-align: left; }}"
        )


class NoWheelComboBox(QtWidgets.QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.apply_theme()

    def apply_theme(self):
        self.setStyleSheet(
            f"QComboBox {{ color: {ui_color('text')}; selection-color: {ui_color('text')}; selection-background-color: {ui_color('accent')}; }}"
            f"QComboBox:disabled {{ color: {ui_color('disabled_control')}; }}"
            f"QComboBox QAbstractItemView {{ color: {ui_color('text')}; selection-color: {ui_color('text')}; selection-background-color: {ui_color('accent')}; }}"
        )

    def wheelEvent(self, event):
        event.ignore()


class _SelectAllSpinMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._select_on_mouse_release = False

    def focusInEvent(self, event):
        super().focusInEvent(event)
        QtCore.QTimer.singleShot(0, self.selectAll)
        self._select_on_mouse_release = True

    def mousePressEvent(self, event):
        already_focused = self.hasFocus()
        super().mousePressEvent(event)
        if already_focused:
            QtCore.QTimer.singleShot(0, self.selectAll)
        else:
            self._select_on_mouse_release = True

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self._select_on_mouse_release:
            self._select_on_mouse_release = False
            QtCore.QTimer.singleShot(0, self.selectAll)


class SelectAllDoubleSpinBox(_SelectAllSpinMixin, QtWidgets.QDoubleSpinBox):
    pass


class SelectAllSpinBox(_SelectAllSpinMixin, QtWidgets.QSpinBox):
    pass


