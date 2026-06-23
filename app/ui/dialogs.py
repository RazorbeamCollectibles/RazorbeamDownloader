from pathlib import Path

from PySide6 import QtWidgets

from color_theme import dialog_stylesheet
from runtime_support import BROWSE_COOKIE_BROWSER_VALUE, COOKIE_BROWSER_CHOICES, infer_cookie_browser_from_exe


class CookiesRequiredDialog(QtWidgets.QDialog):
    def __init__(self, parent, site_name):
        super().__init__(parent)
        self.setWindowTitle("Browser Cookies Required")
        self.setStyleSheet(dialog_stylesheet())
        self.resize(430, 150)
        self._last_valid_browser = "firefox"

        layout = QtWidgets.QVBoxLayout(self)
        message = QtWidgets.QLabel(
            f"{site_name} could not complete this download anonymously.<br><br>"
            "Import cookies from a browser where you are already signed in, then retry."
        )
        message.setWordWrap(True)
        layout.addWidget(message)

        browser_row = QtWidgets.QHBoxLayout()
        browser_row.addWidget(QtWidgets.QLabel("Browser"))
        self.browser = QtWidgets.QComboBox()
        for label, value in COOKIE_BROWSER_CHOICES:
            if value == "None":
                continue
            self.browser.addItem(label, value)
        self.browser.addItem("Browse...", BROWSE_COOKIE_BROWSER_VALUE)
        self.browser.currentIndexChanged.connect(self.on_browser_changed)
        browser_row.addWidget(self.browser)
        layout.addLayout(browser_row)

        buttons = QtWidgets.QDialogButtonBox()
        self.import_button = buttons.addButton("Import cookies and retry", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def on_browser_changed(self, _index):
        value = self.browser.currentData()
        if value != BROWSE_COOKIE_BROWSER_VALUE:
            if value:
                self._last_valid_browser = value
            return
        parent = self.parent()
        initial_dir = getattr(parent, "last_browser_dir", "") or str(Path.home())
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Browser Executable",
            initial_dir,
            "Executable Files (*.exe);;All files (*.*)",
        )
        if not file_path:
            self._set_browser_value(self._last_valid_browser)
            return
        inferred = infer_cookie_browser_from_exe(file_path)
        if not inferred:
            QtWidgets.QMessageBox.warning(
                self,
                "Browser Cookies",
                "Could not identify a supported cookie backend from that executable.",
            )
            self._set_browser_value(self._last_valid_browser)
            return
        if parent is not None:
            parent.last_browser_dir = str(Path(file_path).parent)
        self._set_browser_value(inferred)

    def _set_browser_value(self, value):
        index = self.browser.findData(value)
        if index < 0:
            index = 0
        blocked = self.browser.blockSignals(True)
        self.browser.setCurrentIndex(index)
        self.browser.blockSignals(blocked)
        self._last_valid_browser = self.browser.currentData() or "None"

    def selected_browser(self):
        return self.browser.currentData()
