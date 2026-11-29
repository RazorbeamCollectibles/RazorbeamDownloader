from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import log_color, ui_color
from tv_movies import (
    DEFAULT_ANIME_ACTIVE,
    DEFAULT_ANIME_TOKEN_ORDER,
    DEFAULT_MOVIE_ACTIVE,
    DEFAULT_MOVIE_TOKEN_ORDER,
    DEFAULT_TV_ACTIVE,
    DEFAULT_TV_TOKEN_ORDER,
    MediaMetadata,
    compose_episodic_filename,
    ensure_tv_movies_config,
    load_last_metadata,
    metadata_from_dict,
    parse_media_hint,
)
from utils import ROOT, save_toml
from subtitle_options import ASK_SUBTITLE_LANGUAGE, prompt_subtitle_language

TOKEN_LABELS = {
    "series_name": "Series Name",
    "movie_name": "Movie Name",
    "season_number": "Season Number",
    "episode_name": "Episode Name",
    "episode_number": "Episode Number",
    "series_collection": "Series Name",
    "media_type": "Type",
    "year": "Year (YYYY)",
    "date": "Date (YYYY-MM-DD)",
}


class TokenChipDelegate(QtWidgets.QStyledItemDelegate):
    """Paint filename pieces as compact rounded chips."""

    def paint(self, painter, option, index):
        active = bool(index.data(TokenRow.ACTIVE_ROLE))
        unavailable = bool(index.data(TokenRow.NA_ROLE))
        conflict_flash = bool(index.data(TokenRow.FLASH_ROLE))
        selected = bool(option.state & QtWidgets.QStyle.StateFlag.State_Selected)
        if conflict_flash:
            background = log_color("alert")
            foreground = ui_color("input_background")
            border = log_color("alert")
        else:
            background = ui_color("button_hover") if active and not unavailable else ui_color("input_background")
            foreground = ui_color("text") if active and not unavailable else ui_color("dialog_muted_text")
            border = ui_color("accent") if selected else ui_color("button_border")

        rect = option.rect.adjusted(3, 4, -3, -4)
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QtGui.QPen(QtGui.QColor(border), 1))
        painter.setBrush(QtGui.QColor(background))
        painter.drawRoundedRect(rect, 9, 9)
        painter.setPen(QtGui.QColor(foreground))
        painter.drawText(rect.adjusted(10, 0, -10, 0), QtCore.Qt.AlignmentFlag.AlignCenter, str(index.data()))
        painter.restore()

    def sizeHint(self, option, index):
        width = option.fontMetrics.horizontalAdvance(str(index.data())) + 34
        return QtCore.QSize(max(96, min(210, width)), 38)


class TokenRow(QtWidgets.QListWidget):
    changed = QtCore.Signal()

    TOKEN_ROLE = QtCore.Qt.ItemDataRole.UserRole
    ACTIVE_ROLE = QtCore.Qt.ItemDataRole.UserRole + 1
    NA_ROLE = QtCore.Qt.ItemDataRole.UserRole + 2
    FLASH_ROLE = QtCore.Qt.ItemDataRole.UserRole + 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QtWidgets.QListView.ViewMode.ListMode)
        self.setFlow(QtWidgets.QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.setMovement(QtWidgets.QListView.Movement.Static)
        self.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.NoDragDrop)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setSpacing(4)
        self.setMinimumHeight(92)
        self.setItemDelegate(TokenChipDelegate(self))
        self._press_pos = QtCore.QPoint()
        self._press_item = None
        self._dragging = False
        self._drag_item = None
        self._drag_hotspot = QtCore.QPoint()
        self._drag_ghost = None
        self._order_before_drag = []

    def add_token(self, token: str, active: bool, unavailable: bool = False) -> None:
        text = TOKEN_LABELS.get(token, token.replace("_", " ").title())
        if unavailable:
            text += " — N/A"
        item = QtWidgets.QListWidgetItem(text)
        item.setData(self.TOKEN_ROLE, token)
        item.setData(self.ACTIVE_ROLE, bool(active))
        item.setData(self.NA_ROLE, bool(unavailable))
        item.setData(self.FLASH_ROLE, False)
        item.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        item.setFlags(
            QtCore.Qt.ItemFlag.ItemIsEnabled
            | QtCore.Qt.ItemFlag.ItemIsSelectable
            | QtCore.Qt.ItemFlag.ItemIsDragEnabled
            | QtCore.Qt.ItemFlag.ItemIsDropEnabled
        )
        self.addItem(item)
        self._apply_item_style(item)

    def _apply_item_style(self, item: QtWidgets.QListWidgetItem) -> None:
        active = bool(item.data(self.ACTIVE_ROLE))
        unavailable = bool(item.data(self.NA_ROLE))
        if unavailable or not active:
            item.setForeground(QtGui.QBrush(QtGui.QColor(ui_color("dialog_muted_text"))))
            item.setBackground(QtGui.QBrush(QtGui.QColor(ui_color("input_background"))))
        else:
            item.setForeground(QtGui.QBrush(QtGui.QColor(ui_color("text"))))
            item.setBackground(QtGui.QBrush(QtGui.QColor(ui_color("button_hover"))))

    def token_items(self) -> list[QtWidgets.QListWidgetItem]:
        return [self.item(index) for index in range(self.count())]

    def order(self) -> list[str]:
        return [str(item.data(self.TOKEN_ROLE)) for item in self.token_items()]

    def active_tokens(self) -> list[str]:
        return [
            str(item.data(self.TOKEN_ROLE))
            for item in self.token_items()
            if bool(item.data(self.ACTIVE_ROLE))
        ]

    def _set_active(self, item: QtWidgets.QListWidgetItem, active: bool) -> None:
        item.setData(self.ACTIVE_ROLE, bool(active))
        self._apply_item_style(item)

    def _flash_and_disable(self, item: QtWidgets.QListWidgetItem) -> None:
        """Briefly mark an incompatible token before leaving it inactive."""
        item.setData(self.ACTIVE_ROLE, False)
        item.setData(self.FLASH_ROLE, True)
        self._apply_item_style(item)
        self.viewport().update()
        QtCore.QTimer.singleShot(320, lambda: self._clear_conflict_flash(item))

    def _clear_conflict_flash(self, item: QtWidgets.QListWidgetItem) -> None:
        if item.listWidget() is not self:
            return
        item.setData(self.FLASH_ROLE, False)
        self._apply_item_style(item)
        self.viewport().update()

    def _toggle(self, item: QtWidgets.QListWidgetItem) -> None:
        if bool(item.data(self.NA_ROLE)):
            return
        token = str(item.data(self.TOKEN_ROLE))
        new_state = not bool(item.data(self.ACTIVE_ROLE))
        if new_state and token in {"year", "date"}:
            other = "date" if token == "year" else "year"
            for candidate in self.token_items():
                if str(candidate.data(self.TOKEN_ROLE)) == other:
                    if bool(candidate.data(self.ACTIVE_ROLE)):
                        self._flash_and_disable(candidate)
                    else:
                        self._set_active(candidate, False)
                    break
        self._set_active(item, new_state)
        self.changed.emit()

    def mousePressEvent(self, event):
        self._press_pos = event.position().toPoint()
        self._press_item = self.itemAt(self._press_pos)
        self._drag_item = self._press_item
        self._dragging = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        position = event.position().toPoint()
        if not (event.buttons() & QtCore.Qt.MouseButton.LeftButton) or self._drag_item is None:
            super().mouseMoveEvent(event)
            return
        if not self._dragging:
            distance = (position - self._press_pos).manhattanLength()
            if distance < QtWidgets.QApplication.startDragDistance():
                super().mouseMoveEvent(event)
                return
            self._begin_live_drag(position)

        self._move_drag_ghost(position)
        target = self.itemAt(position)
        if target is not None and target is not self._drag_item:
            target_row = self.row(target)
            source_row = self.row(self._drag_item)
            moved = self.takeItem(source_row)
            self.insertItem(target_row, moved)
            self._drag_item = moved
            self.setCurrentItem(moved)
            self.viewport().update()
        event.accept()

    def mouseReleaseEvent(self, event):
        release_pos = event.position().toPoint()
        if self._dragging:
            self._finish_live_drag()
            self._press_item = None
            self._drag_item = None
            event.accept()
            return
        clicked_item = self.itemAt(release_pos)
        distance = (release_pos - self._press_pos).manhattanLength()
        super().mouseReleaseEvent(event)
        if (
            self._press_item is not None
            and clicked_item is self._press_item
            and distance < QtWidgets.QApplication.startDragDistance()
        ):
            self._toggle(self._press_item)
        self._press_item = None
        self._drag_item = None

    def _begin_live_drag(self, position: QtCore.QPoint) -> None:
        rect = self.visualItemRect(self._drag_item)
        source = self.viewport().grab(rect)
        pixmap = QtGui.QPixmap(source.size())
        pixmap.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pixmap)
        painter.setOpacity(0.82)
        painter.drawPixmap(0, 0, source)
        painter.end()

        self._drag_ghost = QtWidgets.QLabel(self.viewport())
        self._drag_ghost.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._drag_ghost.setPixmap(pixmap)
        self._drag_ghost.resize(pixmap.size())
        self._drag_ghost.raise_()
        self._drag_ghost.show()
        self._drag_hotspot = self._press_pos - rect.topLeft()
        self._order_before_drag = self.order()
        self._dragging = True
        self._move_drag_ghost(position)

    def _move_drag_ghost(self, position: QtCore.QPoint) -> None:
        if self._drag_ghost is not None:
            self._drag_ghost.move(position - self._drag_hotspot)

    def _finish_live_drag(self) -> None:
        if self._drag_ghost is not None:
            self._drag_ghost.hide()
            self._drag_ghost.deleteLater()
            self._drag_ghost = None
        changed = self.order() != self._order_before_drag
        self._order_before_drag = []
        self._dragging = False
        if changed:
            self.changed.emit()


class FilenameBuilderPane(QtWidgets.QWidget):
    """Inline, live-saving filename token editor used by the Options page."""

    def __init__(self, app_window, media_mode: str, parent=None):
        super().__init__(parent)
        self.app_window = app_window
        self.media_mode = media_mode
        # MainWindow builds its widgets before load_config() creates the live table.
        # Use disposable defaults for initial rendering; load_config() refreshes this
        # pane against app_window.config before the window becomes interactive.
        self.table = ensure_tv_movies_config(getattr(app_window, "config", {}))
        self.metadata = self._matching_metadata(metadata_from_dict(load_last_metadata() or {}))

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)
        instructions = QtWidgets.QLabel(
            "Drag pieces to reorder. Click a piece to include/exclude it."
        )
        root.addWidget(instructions)

        self.language_combo = None
        if media_mode == "anime":
            language_row = QtWidgets.QHBoxLayout()
            language_row.addWidget(QtWidgets.QLabel("Name language"))
            self.language_combo = QtWidgets.QComboBox()
            self.language_combo.addItem("English", "english")
            self.language_combo.addItem("Japanese", "japanese")
            language_row.addWidget(self.language_combo)
            language_row.addStretch()
            root.addLayout(language_row)

        self.token_row = TokenRow(self)
        root.addWidget(self.token_row)
        preview_group = QtWidgets.QGroupBox("Preview")
        preview_layout = QtWidgets.QVBoxLayout(preview_group)
        self.preview = QtWidgets.QLabel()
        self.preview.setWordWrap(True)
        preview_layout.addWidget(self.preview)
        root.addWidget(preview_group)

        self.token_row.changed.connect(self._save_and_preview)
        if self.language_combo is not None:
            self.language_combo.currentIndexChanged.connect(self._save_and_preview)
        self.refresh_from_config()

    def _matching_metadata(self, metadata: MediaMetadata | None) -> MediaMetadata | None:
        if metadata is None:
            return None
        if self.media_mode == "anime":
            return metadata if metadata.anime else None
        if self.media_mode == "movie":
            return metadata if metadata.media_kind == "movie" and not metadata.anime else None
        return metadata if metadata.media_kind == "tv" and not metadata.anime else None

    def _all_tokens(self) -> list[str]:
        if self.media_mode == "tv":
            return list(DEFAULT_TV_TOKEN_ORDER)
        if self.media_mode == "movie":
            return list(DEFAULT_MOVIE_TOKEN_ORDER)
        return list(DEFAULT_ANIME_TOKEN_ORDER)

    def _current_order_active(self) -> tuple[list[str], set[str]]:
        if self.media_mode == "tv":
            return (
                list(self.table.get("tv_token_order") or DEFAULT_TV_TOKEN_ORDER),
                set(self.table.get("tv_active_tokens") or DEFAULT_TV_ACTIVE),
            )
        if self.media_mode == "movie":
            return (
                list(self.table.get("movie_token_order") or DEFAULT_MOVIE_TOKEN_ORDER),
                set(self.table.get("movie_active_tokens") or DEFAULT_MOVIE_ACTIVE),
            )
        return (
            list(self.table.get("anime_token_order") or DEFAULT_ANIME_TOKEN_ORDER),
            set(self.table.get("anime_active_tokens") or DEFAULT_ANIME_ACTIVE),
        )

    def _token_unavailable(self, token: str) -> bool:
        metadata = self.metadata
        if metadata is None:
            return False
        if self.media_mode == "anime":
            if metadata.media_kind == "movie" and token in {
                "series_name", "season_number", "episode_name", "episode_number"
            }:
                return True
            if metadata.media_kind == "tv" and token in {"movie_name", "series_collection"}:
                return True
        if token == "series_collection" and not metadata.collection_name:
            return True
        if token == "series_name" and self.media_mode == "movie" and not metadata.collection_name:
            return True
        return False

    def refresh_from_config(self) -> None:
        self.table = ensure_tv_movies_config(getattr(self.app_window, "config", {}))
        self.metadata = self._matching_metadata(metadata_from_dict(load_last_metadata() or {}))
        self.token_row.blockSignals(True)
        self.token_row.clear()
        order, active = self._current_order_active()
        all_tokens = self._all_tokens()
        order.extend(token for token in all_tokens if token not in order)
        for token in order:
            if token in all_tokens:
                self.token_row.add_token(token, token in active, self._token_unavailable(token))
        self.token_row.blockSignals(False)
        if self.language_combo is not None:
            blocked = self.language_combo.blockSignals(True)
            current = str(self.table.get("anime_title_language") or "english").lower()
            index = self.language_combo.findData(current)
            self.language_combo.setCurrentIndex(index if index >= 0 else 0)
            self.language_combo.blockSignals(blocked)
        self._update_preview()

    def _preview_table(self) -> dict:
        preview = dict(self.table)
        self._write_values(preview)
        return preview

    def _write_values(self, target: dict) -> None:
        order = self.token_row.order()
        active = self.token_row.active_tokens()
        if self.media_mode == "tv":
            target["tv_token_order"] = order
            target["tv_active_tokens"] = active
        elif self.media_mode == "movie":
            target["movie_token_order"] = order
            target["movie_active_tokens"] = active
        else:
            target["anime_token_order"] = order
            target["anime_active_tokens"] = active
            if self.language_combo is not None:
                target["anime_title_language"] = self.language_combo.currentData() or "english"

    def _update_preview(self) -> None:
        if self.metadata is None:
            self.preview.setText("Preview available after Episode Detection has matched media once.")
            return
        value = compose_episodic_filename(self.metadata, self._preview_table())
        self.preview.setText(value or "(no active values available for this item)")

    def _save_and_preview(self, *_args) -> None:
        self._write_values(self.table)
        save_toml(ROOT / "config.toml", self.app_window.config)
        self._update_preview()
        self.app_window.reset_last_clipboard()


class EpisodicFilenameOptionsWidget(QtWidgets.QTabWidget):
    def __init__(self, app_window, parent=None):
        super().__init__(parent)
        self.app_window = app_window
        self.panes = {
            "tv": FilenameBuilderPane(app_window, "tv", self),
            "movie": FilenameBuilderPane(app_window, "movie", self),
            "anime": FilenameBuilderPane(app_window, "anime", self),
        }
        self.addTab(self.panes["tv"], "TV")
        self.addTab(self.panes["movie"], "Movies")
        self.addTab(self.panes["anime"], "Anime")
        self.setMinimumHeight(245)

    def refresh_from_config(self) -> None:
        for pane in self.panes.values():
            pane.refresh_from_config()


class TVMoviesMixin:
    def _tv_movies_table(self) -> dict:
        return ensure_tv_movies_config(self.config)

    def on_episode_detection_toggled(self, checked: bool) -> None:
        table = self._tv_movies_table()
        table["episode_detection"] = bool(checked)
        self.sync_episode_detection_controls(checked)
        save_toml(ROOT / "config.toml", self.config)
        self.reset_last_clipboard()

    def sync_episode_detection_controls(self, checked: bool | None = None) -> None:
        visible = self.cb_episode_detection.isChecked() if checked is None else bool(checked)
        self.cb_retrieve_subtitles.setVisible(visible)
        self.lbl_tv_movie_subtitle_language.setVisible(visible)
        self.dd_tv_movie_subtitle_language.setVisible(visible)
        self.dd_tv_movie_subtitle_language.setEnabled(
            visible and self.cb_retrieve_subtitles.isChecked()
        )
        self.tv_movie_filename_options.setVisible(visible)

    def on_retrieve_subtitles_toggled(self, checked: bool) -> None:
        table = self._tv_movies_table()
        table["retrieve_subtitles"] = bool(checked)
        self.dd_tv_movie_subtitle_language.setEnabled(bool(checked))
        save_toml(ROOT / "config.toml", self.config)
        self.reset_last_clipboard()

    def on_tv_movie_subtitle_language_changed(self, _index: int = -1) -> None:
        table = self._tv_movies_table()
        table["subtitle_language"] = (
            self.dd_tv_movie_subtitle_language.currentData() or ASK_SUBTITLE_LANGUAGE
        )
        save_toml(ROOT / "config.toml", self.config)
        self.reset_last_clipboard()

    def prepare_tv_movie_subtitle_config(self, link: str, config: dict) -> dict | None:
        table = ensure_tv_movies_config(config)
        if not bool(table.get("episode_detection", False)) or not bool(
            table.get("retrieve_subtitles", False)
        ):
            return config
        hint = parse_media_hint(link)
        if hint.media_kind not in {"tv", "movie"}:
            return config
        configured = str(table.get("subtitle_language") or ASK_SUBTITLE_LANGUAGE)
        if configured != ASK_SUBTITLE_LANGUAGE:
            return config

        answer = prompt_subtitle_language(
            self,
            title="TV/movie subtitle language",
            prompt="Choose the subtitle language for this TV/movie download:",
        )
        if answer is None:
            return None
        language, remember = answer
        if remember:
            self.dd_tv_movie_subtitle_language.setCurrentIndex(
                self.dd_tv_movie_subtitle_language.findData(language)
            )
            self.save_config()
            return self.config

        prepared = config.copy()
        prepared["tv_movies"] = table.copy()
        prepared["tv_movies"]["subtitle_language"] = language
        return prepared
