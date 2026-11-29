import logging
import multiprocessing
import os
import sys
import faulthandler
from pathlib import Path

multiprocessing.freeze_support()

_SINGLE_INSTANCE_HANDLE = None


def _claim_single_instance():
    if sys.platform != "win32":
        return
    import ctypes

    global _SINGLE_INSTANCE_HANDLE
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _SINGLE_INSTANCE_HANDLE = kernel32.CreateMutexW(None, False, "Local\\RazorbeamDownloader.SingleInstance")
    if not _SINGLE_INSTANCE_HANDLE:
        return
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = user32.FindWindowW(None, "Razorbeam Downloader")
        if hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            sys.exit(0)
        # A prior process can outlive its closed Qt window while a background
        # request unwinds. It must not make every later launch exit invisibly.


_claim_single_instance()


def _bootstrap_downloaded_python_dependencies():
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    dependencies = local_appdata / "RazorbeamCollectibles" / "RazorbeamDownloader" / "dependencies"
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
        slots = []
        try:
            candidates = list(python_root.iterdir())
        except OSError:
            candidates = []
        for slot in candidates:
            try:
                if slot.is_dir() and all((slot / marker).is_file() for marker in required):
                    slots.append(slot)
            except OSError:
                continue
        if slots:
            def slot_mtime(slot):
                try:
                    return slot.stat().st_mtime
                except OSError:
                    return 0

            selected = str(max(slots, key=slot_mtime))
            if selected in sys.path:
                sys.path.remove(selected)
            sys.path.insert(0, selected)
    os.environ["PATH"] = str(dependencies) + os.pathsep + os.environ.get("PATH", "")


def _bootstrap_source_runtime_dependencies():
    if getattr(sys, "frozen", False):
        return
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    runtime_site = (
        local_appdata
        / "RazorbeamCollectibles"
        / "RazorbeamDownloader"
        / "dependencies"
        / "runtime"
        / f"py{sys.version_info.major}{sys.version_info.minor}"
    )
    if not runtime_site.is_dir():
        return
    runtime_site_text = str(runtime_site)
    if runtime_site_text in sys.path:
        sys.path.remove(runtime_site_text)
    sys.path.insert(0, runtime_site_text)


_bootstrap_downloaded_python_dependencies()
_bootstrap_source_runtime_dependencies()

from PySide6 import QtCore, QtGui, QtWidgets
from color_theme import apply_application_theme
from dependency_actions_mixin import DependencyActionsMixin
from download_list_mixin import DownloadListMixin
from queue_actions_mixin import QueueActionsMixin
from site_dialogs_mixin import SiteDialogsMixin
from app_state_mixin import AppStateMixin
from log_options_mixin import LogOptionsMixin
from clipboard_url_mixin import ClipboardUrlMixin
from app_ui_builder import build_main_window_ui, setup_base_window_ui
from app_bindings_mixin import AppBindingsMixin
from app_runtime_mixin import AppRuntimeMixin
from application_update_mixin import ApplicationUpdateMixin
from tv_movies_ui import TVMoviesMixin
from utils import RESOURCE_ROOT, ROOT

__version__ = "1.5.0"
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

class MainWindow(ApplicationUpdateMixin, TVMoviesMixin, AppRuntimeMixin, AppBindingsMixin, LogOptionsMixin, AppStateMixin, DependencyActionsMixin, DownloadListMixin, QueueActionsMixin, SiteDialogsMixin, ClipboardUrlMixin, QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        setup_base_window_ui(self)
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
        self.app_version = __version__
        self._available_application_update = None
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

    try:
        window = MainWindow()
    except Exception:
        logger.exception("Razorbeam Downloader failed during startup.")
        _CRASH_LOG.flush()
        QtWidgets.QMessageBox.critical(
            None,
            "Razorbeam Downloader startup failed",
            "RBD could not finish starting. Details were written to app\\debug.log.",
        )
        raise

    def ensure_startup_window_visible():
        if not window.isVisible() or window.isMinimized():
            window.showNormal()
        window.raise_()
        window.activateWindow()

    ensure_startup_window_visible()
    QtCore.QTimer.singleShot(100, ensure_startup_window_visible)
    sys.exit(app.exec())
