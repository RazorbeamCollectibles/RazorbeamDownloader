import os
import re

from PySide6 import QtCore, QtGui, QtWidgets

from color_theme import dialog_stylesheet, ui_color


class CookiesRequiredDialog(QtWidgets.QDialog):
    def __init__(self, parent, site_name):
        super().__init__(parent)
        self.setWindowTitle("Browser Cookies Required")
        self.setStyleSheet(dialog_stylesheet())
        self.resize(430, 150)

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
        self.browser.addItem("Firefox", "firefox")
        self.browser.addItem("Chrome", "chrome")
        self.browser.addItem("Edge", "edge")
        self.browser.addItem("Brave", "brave")
        browser_row.addWidget(self.browser)
        layout.addLayout(browser_row)

        buttons = QtWidgets.QDialogButtonBox()
        self.import_button = buttons.addButton("Import cookies and retry", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_browser(self):
        return self.browser.currentData()


class PrivateInstagramDialog(QtWidgets.QDialog):
    def __init__(self, parent, link):
        super().__init__(parent)
        self.parent_window = parent
        self.setWindowTitle("Private Instagram Downloader")
        self.resize(500, 420)
        self.setStyleSheet(dialog_stylesheet())

        layout = QtWidgets.QVBoxLayout(self)

        self.standard_instructions = (
            "<b>Private Instagram Profile/Post Downloader</b><br><br>"
            "To extract all high-resolution posts and media with 100% reliability:<br><br>"
            "1. Click <b>Open Original Page</b> below to open the profile.<br>"
            "2. Click the <b>Copy Auto-Scroll Code</b> button below.<br>"
            "3. Press <b>F12</b> on the profile page, select the <b>Console</b> tab, paste the code, and press <b>Enter</b> (wait for \"Successfully scrolled to bottom!\" text to appear).<br>"
            "4. In the Inspector or Elements tab, right-click the <b>&lt;html&gt;</b>, <b>&lt;body&gt;</b>, or <b>&lt;html class=</b> tag at the very top, and select <b>Copy &rarr; Copy Outer HTML</b>.<br>"
            "5. Paste the copied HTML code into the box below and click <b>Download</b>!"
        )
        self.lbl_info = QtWidgets.QLabel(self.standard_instructions)
        self.lbl_info.setWordWrap(True)
        layout.addWidget(self.lbl_info)

        base_link = link.split("?")[0].rstrip("/")
        self.graphql_url = f"{base_link}/?__a=1&__d=dis"
        self.original_url = link

        # Buttons layout
        btn_open_layout = QtWidgets.QHBoxLayout()
        
        self.btn_open_original = QtWidgets.QPushButton("Open Original Page")
        self.btn_open_original.clicked.connect(self.open_original_link)

        self.btn_copy_code = QtWidgets.QPushButton("Copy Auto-Scroll Code")
        self.btn_copy_code.setStyleSheet(f"background-color: {ui_color('dialog_panel')};")
        self.btn_copy_code.clicked.connect(self.copy_scroll_code)
        
        btn_open_layout.addWidget(self.btn_open_original)
        btn_open_layout.addWidget(self.btn_copy_code)
        layout.addLayout(btn_open_layout)

        # Logged in on a different browser selector section
        self.browser_exe_path = None
        browser_layout = QtWidgets.QHBoxLayout()
        self.lbl_browser = QtWidgets.QLabel("Logged in on a different browser?")
        self.lbl_browser.setStyleSheet(f"color: {ui_color('dialog_muted_text')}; font-size: 11px;")
        
        self.btn_select_browser = QtWidgets.QPushButton("Select browser .exe")
        self.btn_select_browser.setStyleSheet(f"""
            QPushButton {{
                background-color: {ui_color('dialog_panel')};
                color: {ui_color('dialog_text')};
                border: 1px solid {ui_color('dialog_border')};
                border-radius: 4px;
                padding: 4px 8px;
                font-weight: bold;
                font-size: 11px;
            }}
            QPushButton:hover {{
                background-color: {ui_color('dialog_border')};
            }}
        """)
        self.btn_select_browser.clicked.connect(self.select_browser_exe)
        
        browser_layout.addWidget(self.lbl_browser)
        browser_layout.addWidget(self.btn_select_browser)
        layout.addLayout(browser_layout)

        self.te_json = QtWidgets.QPlainTextEdit()
        self.te_json.setPlaceholderText("Paste HTML DOM or JSON Data here...")
        layout.addWidget(self.te_json)

        btn_layout = QtWidgets.QHBoxLayout()
        self.btn_cancel = QtWidgets.QPushButton("Cancel")
        self.btn_cancel.setStyleSheet(f"background-color: {ui_color('dialog_border')};")
        self.btn_cancel.clicked.connect(self.reject)
        
        self.btn_download = QtWidgets.QPushButton("Download")
        self.btn_download.clicked.connect(self.accept)

        btn_layout.addWidget(self.btn_cancel)
        btn_layout.addWidget(self.btn_download)
        layout.addLayout(btn_layout)

    def select_browser_exe(self):
        initial_dir = getattr(self.parent_window, "last_browser_dir", "C:\\Program Files")
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select Browser Executable",
            initial_dir,
            "Executable Files (*.exe)"
        )
        if file_path:
            self.browser_exe_path = os.path.normpath(file_path)
            self.parent_window.last_browser_dir = os.path.dirname(self.browser_exe_path)
            basename = os.path.basename(self.browser_exe_path)
            self.lbl_browser.setText(f"Browser selected: {basename}")
            self.lbl_browser.setStyleSheet(f"color: {ui_color('success')}; font-size: 11px; font-weight: bold;")

    def open_original_link(self):
        self.launch_url(self.original_url)

    def copy_scroll_code(self):
        code = "let lastH=0; let t=setInterval(()=>{ window.scrollTo(0,document.body.scrollHeight); let curH=document.body.scrollHeight; if(curH===lastH){ clearInterval(t); alert('Successfully scrolled to bottom!'); } lastH=curH; }, 1000);"
        QtWidgets.QApplication.clipboard().setText(code)
        self.btn_copy_code.setText("Copied!")
        QtCore.QTimer.singleShot(2000, lambda: self.btn_copy_code.setText("Copy Auto-Scroll Code"))

    def launch_url(self, url):
        if self.browser_exe_path and os.path.exists(self.browser_exe_path):
            try:
                import subprocess
                subprocess.Popen([self.browser_exe_path, url])
                return
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "Browser Launch Error", f"Failed to launch selected browser: {e}")
        
        # Fallback to default
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))

    def get_json_text(self):
        return self.te_json.toPlainText().strip()


def extract_high_res_instagram_cdn_links(text):
    import re
    from urllib.parse import urlparse
    
    # 1. Clean HTML entities, escaped slashes, and unicode escape sequences
    text = text.replace("\\/", "/").replace(r"\u0026", "&").replace("&amp;", "&")
    
    # 2. Extract standard JSON data structure if applicable
    urls = []
    trimmed = text.strip()
    if trimmed.startswith("{") or trimmed.startswith("["):
        try:
            import json
            data = json.loads(trimmed)
            
            # Recursive JSON extractor
            def extract_from_json(obj):
                found = []
                if isinstance(obj, dict):
                    v_url = obj.get("video_url")
                    d_url = obj.get("display_url")
                    direct_url = obj.get("url")
                    
                    if isinstance(v_url, str) and v_url.startswith("http"):
                        found.append(v_url)
                    elif isinstance(direct_url, str) and direct_url.startswith("http"):
                        found.append(direct_url)
                    elif isinstance(d_url, str) and d_url.startswith("http"):
                        if "edge_sidecar_to_children" not in obj:
                            found.append(d_url)
                            
                    for k, v in obj.items():
                        if "profile_pic" not in k.lower() and k != "owner":
                            found.extend(extract_from_json(v))
                elif isinstance(obj, list):
                    for item in obj:
                        found.extend(extract_from_json(item))
                return found
                
            urls = extract_from_json(data)
        except Exception:
            pass # Fallback to raw regex extraction if JSON decoding fails
            
    # 3. Raw regex extraction from HTML or malformed JSON
    if not urls:
        pattern = r'https?://[a-zA-Z0-9.-]*cdninstagram\.com/[^\s"\'\\<>]+'
        urls = re.findall(pattern, text)
        
    # 4. Rigorous post-filtering to exclude static UI assets, stylesheets, scripts, and avatars
    filtered_urls = []
    for url in urls:
        url_lower = url.lower()
        if "static.cdninstagram.com" in url_lower:
            continue
        if "rsrc.php" in url_lower:
            continue
        if ".css" in url_lower or ".js" in url_lower:
            continue
        if (
            "profile_pic" in url_lower
            or "/t51.2885-19/" in url_lower
            or "/t51.82787-19/" in url_lower
            or "150x150" in url_lower
            or "s100x100" in url_lower
            or "s320x320" in url_lower
            or ("video_default_cover_frame" in url_lower and ".mp4" not in url_lower)
        ):
            continue
        filtered_urls.append(url)
        
    # 5. Group URLs by their unique filename signature to select the highest resolution
    grouped = {}
    for url in filtered_urls:
        try:
            parsed = urlparse(url)
            path = parsed.path
            filename = path.split("/")[-1]
            if not filename:
                continue
            if filename not in grouped:
                grouped[filename] = []
            grouped[filename].append(url)
        except Exception:
            pass
        
    final_urls = []
    for filename, u_list in grouped.items():
        best_url = u_list[0]
        for u in u_list:
            if "s1080x1080" in u:
                best_url = u
                break
            elif len(u) > len(best_url):
                best_url = u
        final_urls.append(best_url)
        
    return list(dict.fromkeys(final_urls))


