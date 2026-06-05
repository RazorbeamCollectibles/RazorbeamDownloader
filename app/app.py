import logging
import os
import sys
import faulthandler
from pathlib import Path


def _bootstrap_downloaded_python_dependencies():
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    dependencies = local_appdata / "RazorbeamDownloader" / "dependencies"
    python_root = dependencies / "python"
    required = (
        Path("yt_dlp") / "__init__.py",
        Path("yt_dlp") / "__main__.py",
        Path("yt_dlp") / "version.py",
        Path("gallery_dl") / "__init__.py",
        Path("curl_cffi") / "__init__.py",
        Path("requests") / "__init__.py",
    )
    if python_root.is_dir():
        slots = [
            slot for slot in python_root.iterdir()
            if slot.is_dir() and all((slot / marker).is_file() for marker in required)
        ]
        if slots:
            selected = str(max(slots, key=lambda slot: slot.stat().st_mtime))
            if selected in sys.path:
                sys.path.remove(selected)
            sys.path.insert(0, selected)
    os.environ["PATH"] = str(dependencies) + os.pathsep + os.environ.get("PATH", "")


_bootstrap_downloaded_python_dependencies()

from PySide6 import QtCore, QtGui, QtWidgets
from color_theme import apply_application_theme
from ui.main_window import Ui_MainWindow
from dependency_actions_mixin import DependencyActionsMixin
from download_list_mixin import DownloadListMixin
from queue_actions_mixin import QueueActionsMixin
from site_dialogs_mixin import SiteDialogsMixin
from app_state_mixin import AppStateMixin
from log_options_mixin import LogOptionsMixin
from clipboard_url_mixin import ClipboardUrlMixin
from app_ui_builder import build_main_window_ui
from app_bindings_mixin import AppBindingsMixin
from app_runtime_mixin import AppRuntimeMixin
from utils import RESOURCE_ROOT, ROOT

__version__ = ""
_CRASH_LOG = open(ROOT / "crash.log", "a", encoding="utf-8", buffering=1)
faulthandler.enable(file=_CRASH_LOG, all_threads=True)
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s %(levelname)s (%(module)s:%(lineno)d) %(message)s",
    handlers=[
        logging.FileHandler(ROOT / "debug.log", encoding="utf-8", delay=True),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)

class MainWindow(AppRuntimeMixin, AppBindingsMixin, LogOptionsMixin, AppStateMixin, DependencyActionsMixin, DownloadListMixin, QueueActionsMixin, SiteDialogsMixin, ClipboardUrlMixin, QtWidgets.QMainWindow, Ui_MainWindow):
    def __init__(self):
        super().__init__()
        self.setupUi(self)
        self.setWindowTitle("Razorbeam Downloader")
        self.gb_downloads.setTitle("")
        self.gb_params.setTitle("")
        self.setWindowIcon(QtGui.QIcon(str(RESOURCE_ROOT / "assets" / "razorbeam.ico")))
        self.to_dl = {}
        self.workers = {}
        self.index = 0
        self.thread_pool = QtCore.QThreadPool.globalInstance()
        self.thread_pool.setMaxThreadCount(16)
        self.last_browser_dir = "C:\\Program Files"
        self.suppress_booru_warning = False
        self.startup_cookie_browser = None
        self.startup_run_on_startup_requested = None
        self.base_app_font_size = self.font().pointSize()
        if self.base_app_font_size <= 0:
            self.base_app_font_size = 9
        self.log_font_size = 9
        self.ready_logged = False
        self.dependencies_ready = False
        self.dep_worker = None
        self.pending_autostart_links = []
        build_main_window_ui(self)
        self.te_link.setFocus()
        self.load_config()
        self.update_date_widgets()

        self.menuBar.removeAction(self.menuHelp.menuAction())
        self.menuBar.removeAction(self.menuEdit.menuAction())
        self.menuBar.removeAction(self.menuFile.menuAction())
        self.menuBar.setVisible(False)

        self.connect_ui()
        self.pb_download.setEnabled(False)
        self.pb_clear_downloads.setEnabled(True)
        self.update_tab_action_buttons()
        self.pb_update.setEnabled(False)
        self.pb_send_to_queue.setEnabled(True)
        self.showNormal()
        QtCore.QTimer.singleShot(0, self.set_initial_splitter_sizes)
        QtCore.QTimer.singleShot(50, self.finish_startup_after_first_paint)

if __name__ == "__main__":
    app = QtWidgets.QApplication(sys.argv)
    for effect_name in ("UI_AnimateTooltip", "UI_FadeTooltip"):
        try:
            app.setEffectEnabled(getattr(QtCore.Qt.UIEffect, effect_name), False)
        except Exception:
            pass
    
    app.setStyle("Fusion")
    apply_application_theme(app)

    window = MainWindow()
    sys.exit(app.exec())
