"""Editor for Suno metadata shown by Windows Explorer."""

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import ui_color
from suno_tags import SOURCE_LABELS, WINDOWS_FIELDS, WIPE_DISABLED_SOURCES, property_sources


_WIPE_TOOLTIP = 'Disabled by "Options > Suno > Wipe Suno watermark" setting.'


class PropertySourceCombo(QtWidgets.QComboBox):
    def __init__(self, wipe: bool, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(190)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        self._normal_font = QtGui.QFont(self.font())
        self._normal_palette = QtGui.QPalette(self.palette())
        model = QtGui.QStandardItemModel(self)
        for source, label in SOURCE_LABELS.items():
            item = QtGui.QStandardItem(label)
            item.setData(source, QtCore.Qt.ItemDataRole.UserRole)
            if source == "none":
                font = QtGui.QFont(item.font())
                font.setItalic(True)
                item.setFont(font)
                item.setForeground(QtGui.QColor(ui_color("dialog_muted_text")))
            if wipe and source in WIPE_DISABLED_SOURCES:
                item.setEnabled(False)
                item.setForeground(QtGui.QColor(ui_color("dialog_muted_text")))
                item.setToolTip(_WIPE_TOOLTIP)
            model.appendRow(item)
        self.setModel(model)
        self.currentIndexChanged.connect(self._update_empty_style)
        self.view().viewport().installEventFilter(self)
        self._update_empty_style()

    def _update_empty_style(self, _index=None):
        empty = self.currentData() == "none"
        font = QtGui.QFont(self._normal_font)
        font.setItalic(empty)
        self.setFont(font)
        palette = QtGui.QPalette(self._normal_palette)
        if empty:
            palette.setColor(QtGui.QPalette.ColorRole.ButtonText, QtGui.QColor(ui_color("dialog_muted_text")))
            palette.setColor(QtGui.QPalette.ColorRole.Text, QtGui.QColor(ui_color("dialog_muted_text")))
        self.setPalette(palette)

    def eventFilter(self, watched, event):
        if watched is self.view().viewport() and event.type() == QtCore.QEvent.Type.ToolTip:
            index = self.view().indexAt(event.pos())
            if index.isValid() and not (index.flags() & QtCore.Qt.ItemFlag.ItemIsEnabled):
                QtWidgets.QToolTip.showText(event.globalPos(), _WIPE_TOOLTIP, self.view())
                return True
        return super().eventFilter(watched, event)


class SunoPropertiesDialog(QtWidgets.QDialog):
    def __init__(self, parent, config: dict):
        super().__init__(parent)
        self.setWindowTitle("Suno properties")
        self.resize(490, 505)
        self.setMinimumSize(430, 420)
        mapping = property_sources(config)
        wipe = bool(config.get("general", {}).get("suno_watermark", True))
        self.combos: dict[str, PropertySourceCombo] = {}

        root = QtWidgets.QVBoxLayout(self)
        property_panel = QtWidgets.QScrollArea()
        property_panel.setWidgetResizable(True)
        property_panel.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        property_content = QtWidgets.QWidget()
        rows = QtWidgets.QGridLayout(property_content)
        rows.setContentsMargins(0, 0, 8, 0)
        rows.setColumnMinimumWidth(0, 145)
        rows.setColumnStretch(1, 1)
        property_panel.setWidget(property_content)
        root.addWidget(property_panel, 1)

        row = 0
        section = None
        automatic = {
            "Rating": "Not set",
            "Year": "Generation year",
            "Length": "From audio",
            "Bit rate": "From audio",
            "Recording time": "Generation timestamp",
        }
        for group, label, field in WINDOWS_FIELDS:
            if group != section:
                section = group
                heading = QtWidgets.QLabel(group)
                font = heading.font()
                font.setBold(True)
                heading.setFont(font)
                rows.addWidget(heading, row, 0, 1, 2)
                row += 1
            rows.addWidget(QtWidgets.QLabel(label), row, 0)
            if field is None:
                rows.addWidget(QtWidgets.QLabel(automatic.get(label, "Not set")), row, 1)
            else:
                combo = PropertySourceCombo(wipe, self)
                combo.setCurrentIndex(max(0, combo.findData(mapping[field])))
                rows.addWidget(combo, row, 1)
                self.combos[field] = combo
            row += 1
        rows.setRowStretch(row, 1)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def selected_sources(self) -> dict[str, str]:
        return {field: str(combo.currentData() or "none") for field, combo in self.combos.items()}
