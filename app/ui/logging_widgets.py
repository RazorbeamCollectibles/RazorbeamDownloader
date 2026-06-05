import html as html_lib
import logging
import os
import re

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import log_color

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

        def protect_filename(match):
            protected_filenames.append(match.group("filename"))
            return f"__RAZORBEAM_OUTPUT_FILENAME_{len(protected_filenames) - 1}__"

        def protect_completed_filename(match):
            return f"{match.group('prefix')}{protect_filename(match)}"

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

        msg = color_terms(
            protected_message,
            [
                (r'Unsupported URL', error_color),
                (r'not a valid URL', error_color),
                (r'ERROR:', error_color),
                (r'(?i:not a playable video)', error_color),
                (r'(?i:\bError 403\b)', error_color),
                (r'(?i:\bError 404\b)', error_color),
                (r'(?i:\bFailed\b)', error_color),
                (r'(?i:\bunable\b)', error_color),
                (r'(?i:\bincomplete\b)', error_color),
                (r'\bALERT:', alert_color),
                (r'(?i:this program does not have permission)', alert_color),
                (r'(?i:SponsorBlock)', alert_color),
                (r'(?i:\bSkipping\b)', alert_color),
                (r'(?i:continuing\.\.\.)', alert_color),
                (r'(?i:\bhanded off\b)', alert_color),
                (r'(?i:\bmove\b)', alert_color),
                (r'(?i:\bsleep(?:ing)?\b)', alert_color),
                (r'(?i:\bupdate successful\b)', success_color),
                (r'(?i:already been downloaded)', success_color),
                (r'(?i:\bstopp(?:ing|ed)?\b|\bstop\b)', error_color),
                (r'(?i:\bdelete\b)', error_color),
                (r'(?i:\binstalling\b)', alert_color),
                (r'(?i:\b(updating|update)\b)', alert_color),
                (r'(?i:\b(installed|updated|successfully|successful|succeeded|finished|completed|retrieved)\b)', success_color),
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
        for i, filename in enumerate(protected_filenames):
            msg = msg.replace(
                f"__RAZORBEAM_OUTPUT_FILENAME_{i}__",
                f'</font><font color="{log_color("metadata")}">({html_lib.escape(filename)})</font><font color="{text_color}">',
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

    def emit(self, record):
        message = record.getMessage()
        if " ETA " in message:
            return
        if re.match(r"^Sleeping \d+(?:\.\d+)? seconds \((?:download|extractor|request)\)$", message):
            return
        if "googlevideo.com" in message or "manifest.googlevideo.com" in message:
            return
        display_record = logging.makeLogRecord(record.__dict__.copy())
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

    def appendHtml(self, html):
        self.append(html)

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


