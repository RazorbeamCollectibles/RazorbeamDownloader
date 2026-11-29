from __future__ import annotations

import logging
from pathlib import Path
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from application_updater import (
    ApplicationUpdateWorker,
    ReleaseCheckWorker,
    launch_executable_replacement,
    release_asset,
)


logger = logging.getLogger(__name__)


class ApplicationUpdateMixin:
    def application_update_allows_close(self) -> bool:
        installer = getattr(self, "application_update_worker", None)
        if installer is not None and installer.isRunning():
            logger.warning("RBD update installation is still working; close request deferred.")
            return False
        return True

    def start_application_update_check(self) -> None:
        current = str(getattr(self, "app_version", "") or "")
        if not current or current.startswith("nightly-"):
            return
        self.application_release_check = ReleaseCheckWorker(current, self)
        self.application_release_check.available.connect(self.on_application_update_available)
        self.application_release_check.failed.connect(self._application_update_check_unavailable)
        self.application_release_check.finished.connect(self._release_check_finished)
        self.application_release_check.start()

    @staticmethod
    def _application_update_check_unavailable(message: str) -> None:
        detail = str(message or "").strip()
        if "timed out" in detail.casefold() or "timeout" in detail.casefold():
            logger.debug("Application update check skipped: server did not respond in time.")
            return
        logger.debug(f"Application update check unavailable: {detail or 'unknown reason'}")

    def _release_check_finished(self) -> None:
        worker = getattr(self, "application_release_check", None)
        if worker is not None:
            worker.deleteLater()
        self.application_release_check = None

    def on_application_update_available(self, release: dict) -> None:
        self._available_application_update = dict(release)
        version = str(release.get("tag_name") or "new version")
        release_url = str(release.get("html_url") or "")
        logger.info(f"RBD {version} is available. Click to review and install: {release_url}")

    def on_log_anchor_clicked(self, url: QtCore.QUrl) -> None:
        target = url.toString()
        release = getattr(self, "_available_application_update", None)
        if release and target == str(release.get("html_url") or ""):
            self.confirm_application_update()
            return
        QtGui.QDesktopServices.openUrl(url)

    def confirm_application_update(self) -> None:
        release = getattr(self, "_available_application_update", None)
        if not release:
            return
        if self.workers or self.to_dl:
            QtWidgets.QMessageBox.information(
                self,
                "RBD update",
                "Finish or cancel active and queued downloads before updating RBD.",
            )
            return
        frozen = bool(getattr(sys, "frozen", False))
        asset = release_asset(release, frozen)
        if not asset:
            QtWidgets.QMessageBox.warning(
                self,
                "RBD update",
                "The latest release does not contain the required update package.",
            )
            return
        version = str(release.get("tag_name") or "latest")
        text = f"Install Razorbeam Downloader {version} now?"
        if frozen:
            text += (
                "\n\nThe standalone .exe cannot replace itself while it is running. "
                "After the download, RBD will open a visible PowerShell window to replace the .exe and restart the program. "
                "That window is expected and belongs to the RBD updater."
            )
        else:
            text += "\n\nThe source files will be updated in place, then RBD will restart."
        answer = QtWidgets.QMessageBox.question(
            self,
            "Confirm RBD update",
            text,
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        install_root = Path(sys.executable).resolve().parent if frozen else Path(__file__).resolve().parent.parent
        self.application_update_progress = QtWidgets.QProgressDialog(
            "Preparing update...", "", 0, 0, self
        )
        self.application_update_progress.setWindowTitle("Updating RBD")
        self.application_update_progress.setCancelButton(None)
        self.application_update_progress.setWindowModality(QtCore.Qt.WindowModality.ApplicationModal)
        self.application_update_progress.show()
        self.application_update_worker = ApplicationUpdateWorker(release, install_root, frozen, self)
        self.application_update_worker.progress.connect(self.application_update_progress.setLabelText)
        self.application_update_worker.completed.connect(self._application_update_completed)
        self.application_update_worker.failed.connect(self._application_update_failed)
        self.application_update_worker.finished.connect(self._application_update_worker_finished)
        self.application_update_worker.start()

    def _close_application_update_progress(self) -> None:
        progress = getattr(self, "application_update_progress", None)
        if progress is not None:
            progress.close()
            progress.deleteLater()
        self.application_update_progress = None

    def _application_update_worker_finished(self) -> None:
        worker = getattr(self, "application_update_worker", None)
        if worker is not None:
            worker.deleteLater()
        self.application_update_worker = None

    def _application_update_failed(self, message: str) -> None:
        self._close_application_update_progress()
        logger.error(f"RBD application update failed: {message}")
        QtWidgets.QMessageBox.critical(self, "RBD update failed", message)

    def _application_update_completed(self, result_path: str) -> None:
        frozen = bool(getattr(sys, "frozen", False))
        self._close_application_update_progress()
        if frozen:
            QtWidgets.QMessageBox.information(
                self,
                "RBD update downloaded",
                "RBD will now close. The previously explained PowerShell window will replace the executable and restart RBD.",
            )
            launch_executable_replacement(Path(result_path), Path(sys.executable).resolve())
            QtWidgets.QApplication.quit()
            return
        QtWidgets.QMessageBox.information(
            self,
            "RBD update complete",
            "The update was installed. RBD will restart now.",
        )
        app_file = Path(result_path) / "app" / "app.py"
        QtCore.QProcess.startDetached(sys.executable, [str(app_file)])
        QtWidgets.QApplication.quit()
