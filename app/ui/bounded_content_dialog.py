from __future__ import annotations

from PySide6 import QtWidgets

from color_theme import ui_color


MAXIMUM_ENTRY_COUNT = 99
LIMIT_MESSAGE = "Cannot exceed 99 due to API conflict"


class BoundedContentDialog(QtWidgets.QDialog):
    def __init__(
        self,
        parent,
        *,
        title: str,
        value: int,
        enabled: bool = True,
        allow_disable: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(330)
        self.setMinimumHeight(165)
        self.resize(340, 165)

        layout = QtWidgets.QVBoxLayout(self)
        self.enabled_checkbox = None
        if allow_disable:
            self.enabled_checkbox = QtWidgets.QCheckBox(f"Include {title.lower()}")
            self.enabled_checkbox.setChecked(bool(enabled))
            layout.addWidget(self.enabled_checkbox)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Maximum entries:"))
        self.count = QtWidgets.QSpinBox()
        # Keep values above the real limit enterable so an attempted third digit
        # can produce useful feedback instead of being silently rejected by Qt.
        self.count.setRange(1, 2_147_483_647)
        self.count.setValue(max(1, min(MAXIMUM_ENTRY_COUNT, int(value))))
        self.count.setAccelerated(True)
        self.count.setFixedWidth(80)
        self.count.valueChanged.connect(self._enforce_count_limit)
        row.addWidget(self.count)
        row.addStretch(1)
        layout.addLayout(row)

        self.limit_message = QtWidgets.QLabel("")
        self.limit_message.setMinimumHeight(self.limit_message.fontMetrics().height())
        self.limit_message.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        self.limit_message.setStyleSheet(f"color: {ui_color('error')};")
        layout.addWidget(self.limit_message)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Save
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _enforce_count_limit(self, value: int) -> None:
        if value <= MAXIMUM_ENTRY_COUNT:
            self.limit_message.clear()
            return
        self.limit_message.setText(LIMIT_MESSAGE)
        blocked = self.count.blockSignals(True)
        self.count.setValue(MAXIMUM_ENTRY_COUNT)
        self.count.blockSignals(blocked)
        self.count.lineEdit().selectAll()

    def selected_enabled(self) -> bool:
        return True if self.enabled_checkbox is None else self.enabled_checkbox.isChecked()

    def selected_count(self) -> int:
        return min(MAXIMUM_ENTRY_COUNT, self.count.value())
