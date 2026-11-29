import html as html_lib
import logging
import os
import re
import subprocess

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import log_color


def _is_third_party_debug_noise(record):
    if record.levelno > logging.DEBUG:
        return False
    name = str(record.name or "").casefold()
    module = str(record.module or "").casefold()
    return name.startswith(("gallery_dl", "urllib3", "requests")) or module in {
        "connectionpool",
        "output",
    }

class CenterDelegate(QtWidgets.QStyledItemDelegate):
    """Forces center alignment on all columns including col 0."""
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.displayAlignment = QtCore.Qt.AlignmentFlag.AlignCenter

    def paint(self, painter, option, index):
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.displayAlignment = QtCore.Qt.AlignmentFlag.AlignCenter
        super().paint(painter, opt, index)


class HtmlFormatter(logging.Formatter):
    def __init__(self):
        super().__init__("%(asctime)s|%(levelname)s (%(module)s:%(lineno)d)|%(message)s", "%Y-%m-%d %H:%M:%S")

    def format(self, record):
        text_color = log_color("text")
        error_color = log_color("error")
        alert_color = log_color("alert")
        success_color = log_color("success")
        link_color = log_color("link")
        record.message = record.getMessage()
        if self.usesTime():
            record.asctime = self.formatTime(record, self.datefmt)
        
        parts = record.asctime.split(" ")
        date_str = parts[0] if len(parts) > 0 else ""
        time_str = parts[1] if len(parts) > 1 else ""
        extra_text = ""
        
        import re

        def color_terms(text, rules, base_color):
            raw = str(text)
            combined = "|".join(f"(?P<r{i}>{pattern})" for i, (pattern, _color) in enumerate(rules))
            output = []
            pos = 0
            for match in re.finditer(combined, raw):
                output.append(html_lib.escape(raw[pos:match.start()]))
                color = next(color for i, (_pattern, color) in enumerate(rules) if match.group(f"r{i}") is not None)
                output.append(f'</font><font color="{color}">{html_lib.escape(match.group(0))}</font><font color="{base_color}">')
                pos = match.end()
            output.append(html_lib.escape(raw[pos:]))
            return "".join(output)

        protected_filenames = []

        def protect_filename(match, wrap=True):
            protected_filenames.append((match.group("filename"), wrap))
            return f"__RAZORBEAM_OUTPUT_FILENAME_{len(protected_filenames) - 1}__"

        def protect_completed_filename(match):
            return f"{match.group('prefix')}{protect_filename(match, True)}"

        def protect_inline_filename(match):
            return f"{match.group('prefix')}{protect_filename(match, False)}{match.groupdict().get('suffix', '')}"

        protected_message = re.sub(
            r'(?P<prefix>Download \(\d+\) )\((?P<filename>.+)\)(?= finished\.$)',
            protect_completed_filename,
            record.message,
        )
        protected_message = re.sub(
            r'(?P<prefix>^Download \(\d+\) )\((?P<filename>.+)\)(?= (?:no longer in output folder|restored to output folder)\.)',
            protect_completed_filename,
            protected_message,
        )
        protected_message = re.sub(
            r'(?P<prefix>Saved batch component(?: \d+/\d+)?: )(?P<filename>.+)$',
            protect_inline_filename,
            protected_message,
        )
        protected_message = re.sub(
            r'(?P<prefix>Batch component already present: ")(?P<filename>.+?)(?P<suffix>" Skipping\.\.\.)$',
            protect_inline_filename,
            protected_message,
        )
        protected_message = re.sub(
            r'(?P<prefix>Removed duplicate media file: )(?P<filename>.+)$',
            protect_inline_filename,
            protected_message,
        )
        protected_message = re.sub(
            r'(?P<prefix>Preview frame check started for )(?P<filename>.+?)(?P<suffix>\.)$',
            protect_inline_filename,
            protected_message,
        )
        media_suffix = r'(?:mp4|m4v|mov|mkv|webm|avi|mp3|m4a|flac|wav|ogg|opus)'
        for pattern in (
            rf'(?P<prefix>Episodic filename applied: )(?P<filename>.+?\.{media_suffix})$',
            rf'(?P<prefix>Embedded TV/movie metadata into )(?P<filename>.+?\.{media_suffix})(?P<suffix>\.)$',
            rf'(?P<prefix>MP4 metadata embedding failed for )(?P<filename>.+?\.{media_suffix})(?P<suffix>: .+)$',
            rf'(?P<prefix>Subtitle retrieval complete: embedded .+? subtitles into )(?P<filename>.+?\.{media_suffix})(?P<suffix>\.)$',
            rf'(?P<prefix>Experimental intro removal: .+? (?:detected in|in|retained:) )(?P<filename>.+?\.{media_suffix})(?P<suffix>\.)$',
            rf'(?P<prefix>Experimental intro removal: opening .+? removed in )(?P<filename>.+?\.{media_suffix})(?P<suffix> \(\d+ ms safety margin\); original retained\.)$',
            r'(?P<prefix>Episode Detection matched [^:]+: )(?P<filename>.+)$',
        ):
            protected_message = re.sub(
                pattern,
                protect_inline_filename,
                protected_message,
            )

        msg = color_terms(
            protected_message,
            [
                (r'(?i:\bmatching external subtitle not found\b)', error_color),
                (r'(?i:\bqualifying splash not detected\b)', error_color),
                (r'Unsupported URL', error_color),
                (r'not a valid URL', error_color),
                (r'ERROR:', error_color),
                (r'(?i:not a playable video)', error_color),
                (r'(?i:\bError 403\b)', error_color),
                (r'(?i:\bError 404\b)', error_color),
                (r'(?i:\bFailed\b)', error_color),
                (r'(?i:\bunable\b)', error_color),
                (r'(?i:\bincomplete\b)', error_color),
                (r'(?i:\brejected\b)', error_color),
                (r'(?i:\b(?:could not be|cannot be|was not|were not|not) found\b)', error_color),
                (r'(?i:\bcapture found no HLS manifest\.?)', error_color),
                (r'(?i:\bfound no playable manifest\.?)', error_color),
                (r'(?i:\bfound no manifest\b)', error_color),
                (r'(?i:\bnot installed\b)', error_color),
                (r'(?i:cannot be downloaded)', error_color),
                (r'(?i:JavaScript disabled)', alert_color),
                (r'\bALERT:', alert_color),
                (r'(?i:this program does not have permission)', alert_color),
                (r'(?i:SponsorBlock)', alert_color),
                (r'(?i:Timestamp thumbnail)', alert_color),
                (r'(?i:\bSkipping\b)', alert_color),
                (r'(?i:continuing\.\.\.)', alert_color),
                (r'(?i:\bhanded off\b)', alert_color),
                (r'(?i:\btesting\b)', alert_color),
                (r'(?i:\bstill capturing\b)', alert_color),
                (r'(?i:\breplacing\b)', alert_color),
                (r'(?i:\bretrying\b)', alert_color),
                (r'(?i:\bresuming\b)', alert_color),
                (r'(?i:shorter than expected)', alert_color),
                (r'(?i:\[truncated; print log to output for full line\])', alert_color),
                (r'(?i:\bmove\b)', alert_color),
                (r'(?i:\bsleep(?:ing)?\b)', alert_color),
                (r'(?i:\bupdate successful\b)', success_color),
                (r'(?i:already been downloaded)', success_color),
                (r'(?i:\bstopp(?:ing|ed)?\b|\bstop\b)', error_color),
                (r'(?i:\bdelete\b)', error_color),
                (r'(?i:\binstalling\b)', alert_color),
                (r'(?i:\b(updating|update)\b)', alert_color),
                (r'(?i:\bcomplete(?=\s+browser HTTP\(S\) traffic))', text_color),
                (r'(?i:\b(installed|updated|successfully|successful|succeeded|finished|complete|completed|retrieved|detected|found|matched)\b)', success_color),
                (r'(?i:\brestored\b)', success_color),
                (r'(?i:\baccepted\b)', success_color),
                (r'(?i:\benabled\b)', success_color),
                (r'(?i:\bdisabled\b)', error_color),
                (r'(?i:\bready for use\b)', success_color),
            ],
            text_color,
        )

        if "Attention!" in record.message:
            attention = "".join(
                f'</font><font color="{alert_color}">{html_lib.escape(char)}</font><font color="{text_color}">'
                for char in "Attention!"
            )
            msg = msg.replace("Attention!", attention)

        if "Color scheme" in record.message:
            rainbow = ("#ff0000", "#ffaa00", "#fcff00", "#00db29", "#4754ff", "#8200f0", "#c700e5", "#ff0000", "#ffaa00", "#fcff00", "#00db29")
            color_index = 0
            scheme_chars = []
            for char in "Color scheme":
                if char == " ":
                    scheme_chars.append(char)
                    continue
                scheme_chars.append(
                    f'</font><font color="{rainbow[color_index]}">{html_lib.escape(char)}</font><font color="{text_color}">'
                )
                color_index += 1
            scheme_text = "".join(scheme_chars)
            msg = msg.replace("Color scheme", scheme_text)
        
        def replace_pct(match):
            pct_str = match.group(0)
            if pct_str.startswith("100"):
                return f'</font><font color="{success_color}">{pct_str}</font><font color="{text_color}">'
            else:
                return f'</font><font color="{alert_color}">{pct_str}</font><font color="{text_color}">'
        msg = re.sub(r'\d+(?:\.\d+)?%', replace_pct, msg)

        access_log_links = []

        def replace_access_log_url(match):
            base_url = match.group("base")
            method = match.group("method")
            path = match.group("path")
            protocol = match.group("protocol")
            href = html_lib.escape(html_lib.unescape(base_url + path), quote=True)
            display_url = base_url + path
            replacement = (
                f'</font><a href="{href}"><font color="{link_color}"><u>{display_url}</u></font></a>'
                f'<font color="{text_color}"> {method} {protocol}'
            )
            access_log_links.append(replacement)
            return f"__RAZORBEAM_ACCESS_LOG_URL_{len(access_log_links) - 1}__"

        def replace_url(match):
            display_url = match.group(0)
            if "googlevideo.com" in display_url or "manifest.googlevideo.com" in display_url:
                return display_url
            trailing = ""
            trailing_entities = ("&#x27;", "&#39;", "&quot;")
            trailing_chars = ".,;:!?)]}'\""
            while display_url:
                lower_url = display_url.lower()
                entity = next((value for value in trailing_entities if lower_url.endswith(value.lower())), None)
                if entity:
                    trailing = display_url[-len(entity):] + trailing
                    display_url = display_url[:-len(entity)]
                elif display_url[-1] in trailing_chars:
                    trailing = display_url[-1] + trailing
                    display_url = display_url[:-1]
                else:
                    break
            href = html_lib.escape(html_lib.unescape(display_url), quote=True)
            return (
                f'</font><a href="{href}"><font color="{link_color}"><u>{display_url}</u></font></a>'
                f'<font color="{text_color}">{trailing}'
            )

        msg = re.sub(
            r'(?P<base>https?://[^\s<]+)\s+(?P<method>&quot;(?:GET|POST|HEAD|PUT|DELETE|PATCH|OPTIONS))\s+(?P<path>/[^\s<]+)\s+(?P<protocol>HTTP/[0-9.]+&quot;)',
            replace_access_log_url,
            msg,
        )

        msg = re.sub(
            r'https?://[^\s<]+',
            replace_url,
            msg,
        )
        for i, replacement in enumerate(access_log_links):
            msg = msg.replace(f"__RAZORBEAM_ACCESS_LOG_URL_{i}__", replacement)

        def replace_local_path(match):
            display_path = match.group(0)
            normalized = display_path
            if normalized.startswith("\\\\?\\"):
                return display_path
            trailing = ""
            for phrase in (
                " has already been downloaded",
                " already been downloaded",
            ):
                index = normalized.lower().find(phrase.lower())
                if index >= 0:
                    trailing = normalized[index:] + trailing
                    normalized = normalized[:index]
                    break
            if (
                "already been downloaded" in record.message.lower()
                and normalized.lower().endswith(" has ")
            ):
                trailing = normalized[-5:] + trailing
                normalized = normalized[:-5]
            while normalized and normalized[-1] in ".,;)]'\"":
                trailing = normalized[-1] + trailing
                normalized = normalized[:-1]
            if "fdash-" in normalized or "Deleting original file" in record.message or "Merging formats into" in record.message:
                return display_path
            href = QtCore.QUrl.fromLocalFile(os.path.normpath(normalized)).toString()
            return (
                f'</font><a href="{html_lib.escape(href, quote=True)}"><font color="{link_color}"><u>{html_lib.escape(normalized)}</u></font></a>'
                f'<font color="{text_color}">{html_lib.escape(trailing)}'
            )

        msg = re.sub(
            r'(?<![\w/])(?:[A-Za-z]:[\\/][^\n\r<>"]+)',
            replace_local_path,
            msg,
        )
        for i, (filename, wrap) in enumerate(protected_filenames):
            display_name = f"({filename})" if wrap else filename
            msg = msg.replace(
                f"__RAZORBEAM_OUTPUT_FILENAME_{i}__",
                f'</font><font color="{text_color}">{html_lib.escape(display_name)}</font><font color="{text_color}">',
            )
        
        html = (
            f'<font color="{log_color("date")}">{date_str}</font> '
            f'<font color="{log_color("time")}">{time_str}</font> '
            f'<font color="{log_color("metadata")}">{extra_text}</font>{" " if extra_text else ""}'
            f'<font color="{text_color}">{msg}</font>'
        )
        # Handle exceptions gracefully
        if record.exc_info:
            if not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            html += f'<br><font color="{error_color}">{html_lib.escape(record.exc_text)}</font>'
            
        return html

class LogStringHandler(logging.Handler, QtCore.QObject):
    log_signal = QtCore.Signal(str)
    VISIBLE_MESSAGE_LIMIT = 500

    def __init__(self):
        logging.Handler.__init__(self)
        QtCore.QObject.__init__(self)
        self.records = []
        self._segmented_progress = {}

    def _summarize_segmented_proxy_message(self, message):
        if "Segmented proxy" not in message:
            return message
        prefix_match = re.match(r"^(Download \(\d+\) )", message)
        prefix = prefix_match.group(1) if prefix_match else ""
        body = re.sub(r"^Download \(\d+\) ", "", message)
        rules = (
            (r"manifest detected\. Testing|manifest candidate rejected", "Segmented proxy: testing manifests..."),
            (r"page selected-id URL samples|selected manifest body snippet|selected manifest references|linked asset references", "Segmented proxy: scanning page data..."),
            (r"exact chunk candidates|inferred \d+ exact chunk sequence|discovered init segment|chunk sequence detected|chunk init URL|first chunk URL|init segment unavailable|chunk sequence rejected", "Segmented proxy: testing media chunks..."),
            (r"CDP saw request|browser capture|automatic network capture", "Segmented proxy: scanning browser network..."),
            (r"media candidate detected|media candidate rejected by|media candidate accepted", "Segmented proxy: testing media candidates..."),
        )
        for pattern, summary in rules:
            if re.search(pattern, body, re.I):
                progress_key = f"{prefix}{summary}"
                previous = self._segmented_progress.get(progress_key, 0)
                current = min(95, previous + 5)
                if current == previous:
                    return None
                self._segmented_progress[progress_key] = current
                return f"{prefix}{summary} {current}%"
        return message

    @staticmethod
    def _truncate_filename(filename, limit=72):
        filename = str(filename or "")
        if len(filename) <= limit:
            return filename
        stem, dot, suffix = filename.rpartition(".")
        suffix_text = f".{suffix}" if dot and suffix else ""
        keep = max(12, limit - len(suffix_text) - 3)
        return f"{filename[:keep].rstrip()}...{suffix_text}"

    def _summarize_visible_message(self, message):
        lower = message.lower()
        if "traceback (most recent call last)" in lower and "gallery_dl" in lower:
            if "instagram" in lower and ("authrequired" in lower or "authenticated cookies" in lower):
                return "Instagram requires authenticated browser cookies."
            return "Extractor traceback suppressed in visible log. Print log to output for details."

        preview_match = re.match(
            r"^(Download \(\d+\) )Preview frame: replacing first frame with frame from .+$",
            message,
        )
        if preview_match:
            return f"{preview_match.group(1)}Replacing first frame to avoid black thumbnail..."

        batch_match = re.match(r"^(Download \(\d+\) Saved batch component(?: \d+/\d+)?: )(.+)$", message)
        if batch_match:
            return f"{batch_match.group(1)}{self._truncate_filename(batch_match.group(2))}"

        check_match = re.match(r"^(Download \(\d+\) Preview frame check started for )(.+)(\.)$", message)
        if check_match:
            return f"{check_match.group(1)}{self._truncate_filename(check_match.group(2))}{check_match.group(3)}"

        return message

    def emit(self, record):
        if _is_third_party_debug_noise(record):
            return
        message = record.getMessage()
        if message.startswith("RBD_VERBOSE_DETAIL "):
            return
        if " ETA " in message:
            return
        if re.match(r"^Sleeping \d+(?:\.\d+)? seconds \((?:download|extractor|request)\)$", message):
            return
        if "googlevideo.com" in message or "manifest.googlevideo.com" in message:
            return
        display_record = logging.makeLogRecord(record.__dict__.copy())
        visible_message = self._summarize_segmented_proxy_message(message)
        if visible_message is None:
            return
        visible_message = self._summarize_visible_message(visible_message)
        if visible_message != message:
            display_record.msg = visible_message
            display_record.args = ()
            display_record.exc_info = None
            display_record.exc_text = None
            message = visible_message
        if len(message) > self.VISIBLE_MESSAGE_LIMIT:
            display_record.msg = (
                message[: self.VISIBLE_MESSAGE_LIMIT].rstrip()
                + " ... [truncated; print log to output for full line]"
            )
            display_record.args = ()
            display_record.exc_info = None
            display_record.exc_text = None
        self.records.append(display_record)
        msg = self.format(display_record)
        self.log_signal.emit(msg)

    def rerender(self, widget):
        widget.clear()
        for record in self.records:
            widget.appendHtml(self.format(logging.makeLogRecord(record.__dict__.copy())))


class SessionTextLogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        message = record.getMessage()
        if " ETA " in message:
            return
        if re.match(r"^Sleeping \d+(?:\.\d+)? seconds \((?:download|extractor|request)\)$", message):
            return
        self.lines.append(self.format(record))


class LogTextBrowser(QtWidgets.QTextBrowser):
    find_requested = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)

    def _should_auto_scroll(self):
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum() - 8

    def _scroll_to_bottom(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    def appendHtml(self, html):
        should_scroll = self._should_auto_scroll()
        self.append(html)
        if should_scroll:
            QtCore.QTimer.singleShot(0, self._scroll_to_bottom)

    def _url_at(self, position):
        href = self.anchorAt(position)
        if href:
            return QtCore.QUrl(href)
        cursor = self.cursorForPosition(position)
        for move in (None, QtGui.QTextCursor.MoveOperation.PreviousCharacter):
            probe = QtGui.QTextCursor(cursor)
            if move is not None and not probe.movePosition(move):
                continue
            probe.movePosition(
                QtGui.QTextCursor.MoveOperation.NextCharacter,
                QtGui.QTextCursor.MoveMode.KeepAnchor,
            )
            href = probe.charFormat().anchorHref()
            if href:
                return QtCore.QUrl(href)
        return QtCore.QUrl()

    def _copy_context_text(self, position):
        cursor = self.textCursor()
        if not cursor.hasSelection():
            cursor = self.cursorForPosition(position)
            cursor.select(QtGui.QTextCursor.SelectionType.LineUnderCursor)
        text = cursor.selectedText().replace("\u2029", "\n")
        if text:
            QtGui.QGuiApplication.clipboard().setText(text)

    @staticmethod
    def _copy_url(url):
        if url.isValid() and not url.isEmpty():
            QtGui.QGuiApplication.clipboard().setText(url.toString())

    def contextMenuEvent(self, event):
        position = event.pos()
        url = self._url_at(position)
        cursor = self.textCursor()
        context_cursor = self.cursorForPosition(position)
        context_cursor.select(QtGui.QTextCursor.SelectionType.LineUnderCursor)

        menu = QtWidgets.QMenu(self)
        copy_action = menu.addAction("Copy")
        copy_action.setShortcut(QtGui.QKeySequence.StandardKey.Copy)
        copy_action.setEnabled(cursor.hasSelection() or bool(context_cursor.selectedText()))
        copy_action.triggered.connect(
            lambda _checked=False, p=position: self._copy_context_text(p)
        )
        copy_link_action = menu.addAction("Copy Link Location")
        copy_link_action.setEnabled(url.isValid() and not url.isEmpty())
        copy_link_action.triggered.connect(
            lambda _checked=False, u=QtCore.QUrl(url): self._copy_url(u)
        )
        menu.addSeparator()
        select_all_action = menu.addAction("Select All")
        select_all_action.setShortcut(QtGui.QKeySequence.StandardKey.SelectAll)
        select_all_action.triggered.connect(self.selectAll)

        if url.isLocalFile():
            path = os.path.normpath(url.toLocalFile())
            if path:
                menu.addSeparator()
                action = menu.addAction("Open file location")
                action.triggered.connect(lambda _checked=False, p=path: self.open_file_location(p))
        menu.exec(event.globalPos())

    def open_file_location(self, path):
        if not path:
            return
        if os.path.isdir(path):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
            return
        folder = os.path.dirname(path)
        if os.path.exists(path):
            try:
                subprocess.Popen(["explorer", "/select,", path])
                return
            except Exception:
                pass
        if folder and os.path.isdir(folder):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))

    def mouseDoubleClickEvent(self, event):
        url = self.anchorAt(event.position().toPoint())
        if url:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_F and event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            self.find_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event):
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            font = self.font()
            delta = event.angleDelta().y()
            if delta:
                font.setPointSize(max(6, min(48, font.pointSize() + (1 if delta > 0 else -1))))
                self.setFont(font)
            event.accept()
            return
        super().wheelEvent(event)


