from __future__ import annotations

from PySide6 import QtWidgets


ASK_SUBTITLE_LANGUAGE = "ask"
SUBTITLE_LANGUAGE_CHOICES = [
    ("Ask when download starts", ASK_SUBTITLE_LANGUAGE),
    ("English", "en"),
    ("Spanish", "es"),
    ("French", "fr"),
    ("German", "de"),
    ("Italian", "it"),
    ("Portuguese", "pt"),
    ("Japanese", "ja"),
    ("Korean", "ko"),
    ("Chinese", "zh"),
    ("Arabic", "ar"),
    ("Hindi", "hi"),
    ("Russian", "ru"),
    ("Dutch", "nl"),
    ("Polish", "pl"),
    ("Turkish", "tr"),
]
SUBTITLE_LANGUAGE_NAMES = {
    code: label
    for label, code in SUBTITLE_LANGUAGE_CHOICES
    if code != ASK_SUBTITLE_LANGUAGE
}


def subtitle_language_name(language: str) -> str:
    code = str(language or "en").strip().lower()
    if code == ASK_SUBTITLE_LANGUAGE:
        code = "en"
    return SUBTITLE_LANGUAGE_NAMES.get(code, code.upper() or "Unknown")


def populate_subtitle_language_combo(combo, *, include_ask: bool = True) -> None:
    combo.clear()
    for label, code in SUBTITLE_LANGUAGE_CHOICES:
        if include_ask or code != ASK_SUBTITLE_LANGUAGE:
            combo.addItem(label, code)


def set_subtitle_language_combo(combo, language: str) -> None:
    index = combo.findData(str(language or ASK_SUBTITLE_LANGUAGE))
    combo.setCurrentIndex(index if index >= 0 else 0)


def prompt_subtitle_language(
    parent,
    *,
    title: str,
    prompt: str,
    initial_language: str = "en",
) -> tuple[str, bool] | None:
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(390)
    layout = QtWidgets.QVBoxLayout(dialog)

    layout.addWidget(QtWidgets.QLabel(prompt))
    language_combo = QtWidgets.QComboBox(dialog)
    populate_subtitle_language_combo(language_combo, include_ask=False)
    set_subtitle_language_combo(language_combo, initial_language)
    layout.addWidget(language_combo)

    remember = QtWidgets.QCheckBox("Remember selection", dialog)
    layout.addWidget(remember)

    buttons = QtWidgets.QDialogButtonBox(
        QtWidgets.QDialogButtonBox.StandardButton.Ok
        | QtWidgets.QDialogButtonBox.StandardButton.Cancel,
        parent=dialog,
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)

    if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
        return None
    return str(language_combo.currentData() or "en"), remember.isChecked()
