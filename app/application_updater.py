from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen
import zipfile

from PySide6 import QtCore, QtNetwork

from utils import LOCAL_DATA_DIR


REPOSITORY_URL = "https://github.com/RazorbeamCollectibles/RazorbeamDownloader"
LATEST_RELEASE_API = "https://api.github.com/repos/RazorbeamCollectibles/RazorbeamDownloader/releases/latest"
UPDATE_DIR = LOCAL_DATA_DIR / "updates"


def semantic_version(value: str) -> tuple[int, int, int] | None:
    text = str(value or "").strip().lower().removeprefix("v")
    parts = text.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def update_is_newer(current: str, candidate: str) -> bool:
    current_version = semantic_version(current)
    candidate_version = semantic_version(candidate)
    return bool(current_version and candidate_version and candidate_version > current_version)


def release_asset(release: dict, frozen: bool) -> dict | None:
    assets = [asset for asset in release.get("assets") or [] if isinstance(asset, dict)]
    if frozen:
        return next(
            (asset for asset in assets if str(asset.get("name") or "").casefold() == "razorbeamdownloader.exe"),
            None,
        )
    return next(
        (asset for asset in assets if str(asset.get("name") or "").casefold().endswith("-python-source.zip")),
        None,
    )


class ReleaseCheckWorker(QtCore.QObject):
    available = QtCore.Signal(object)
    failed = QtCore.Signal(str)
    finished = QtCore.Signal()

    def __init__(self, current_version: str, parent=None):
        super().__init__(parent)
        self.current_version = current_version
        self._manager: QtNetwork.QNetworkAccessManager | None = None
        self._reply: QtNetwork.QNetworkReply | None = None

    def start(self) -> None:
        self._manager = QtNetwork.QNetworkAccessManager(self)
        request = QtNetwork.QNetworkRequest(QtCore.QUrl(LATEST_RELEASE_API))
        request.setRawHeader(b"Accept", b"application/vnd.github+json")
        request.setRawHeader(
            b"User-Agent",
            f"RazorbeamDownloader/{self.current_version or 'source'}".encode("ascii", "ignore"),
        )
        request.setRawHeader(b"X-GitHub-Api-Version", b"2022-11-28")
        request.setTransferTimeout(15_000)
        self._reply = self._manager.get(request)
        self._reply.finished.connect(self._handle_reply)

    def _handle_reply(self) -> None:
        try:
            reply = self._reply
            if reply is None:
                raise RuntimeError("GitHub update request ended without a response.")
            if reply.error() != QtNetwork.QNetworkReply.NetworkError.NoError:
                raise RuntimeError(reply.errorString())
            release = json.loads(bytes(reply.readAll()).decode("utf-8"))
            if not isinstance(release, dict):
                raise ValueError("GitHub returned invalid release metadata.")
            if update_is_newer(self.current_version, str(release.get("tag_name") or "")):
                self.available.emit(release)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if self._reply is not None:
                self._reply.deleteLater()
            self._reply = None
            self.finished.emit()


class ApplicationUpdateWorker(QtCore.QThread):
    progress = QtCore.Signal(str)
    completed = QtCore.Signal(str)
    failed = QtCore.Signal(str)

    def __init__(self, release: dict, install_root: Path, frozen: bool, parent=None):
        super().__init__(parent)
        self.release = dict(release)
        self.install_root = Path(install_root)
        self.frozen = frozen

    def run(self) -> None:
        try:
            asset = release_asset(self.release, self.frozen)
            if not asset:
                kind = "RazorbeamDownloader.exe" if self.frozen else "Python source ZIP"
                raise RuntimeError(f"The latest GitHub release does not contain the expected {kind} asset.")
            UPDATE_DIR.mkdir(parents=True, exist_ok=True)
            name = str(asset.get("name") or ("RazorbeamDownloader.exe" if self.frozen else "source.zip"))
            destination = UPDATE_DIR / name
            self.progress.emit(f"Downloading {name}...")
            self._download_asset(str(asset.get("browser_download_url") or ""), destination, asset)
            if self.frozen:
                self.completed.emit(str(destination))
                return
            self.progress.emit("Installing source update in place...")
            self._install_source_archive(destination)
            self.completed.emit(str(self.install_root))
        except Exception as exc:
            self.failed.emit(str(exc))

    def _download_asset(self, url: str, destination: Path, asset: dict) -> None:
        if not url.startswith("https://github.com/"):
            raise RuntimeError("GitHub release asset URL was missing or invalid.")
        temporary = destination.with_suffix(f"{destination.suffix}.part")
        digest = hashlib.sha256()
        request = Request(url, headers={"User-Agent": "RazorbeamDownloader updater"})
        with urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                output.write(chunk)
                digest.update(chunk)
        expected_size = int(asset.get("size") or 0)
        if expected_size and temporary.stat().st_size != expected_size:
            temporary.unlink(missing_ok=True)
            raise RuntimeError("Downloaded update size did not match the GitHub release asset.")
        expected_digest = str(asset.get("digest") or "")
        if expected_digest.startswith("sha256:") and digest.hexdigest().casefold() != expected_digest.split(":", 1)[1].casefold():
            temporary.unlink(missing_ok=True)
            raise RuntimeError("Downloaded update failed SHA-256 verification.")
        temporary.replace(destination)

    def _install_source_archive(self, archive_path: Path) -> None:
        with tempfile.TemporaryDirectory(prefix="rbd-update-", dir=UPDATE_DIR) as directory:
            extraction_root = Path(directory)
            with zipfile.ZipFile(archive_path) as archive:
                root = extraction_root.resolve()
                for member in archive.infolist():
                    target = (extraction_root / member.filename).resolve()
                    if target != root and root not in target.parents:
                        raise RuntimeError("Source update archive contained an unsafe path.")
                archive.extractall(extraction_root)
            source_root = extraction_root
            if not (source_root / "app" / "app.py").is_file():
                candidates = list(source_root.glob("*/app/app.py"))
                if len(candidates) != 1:
                    raise RuntimeError("Could not locate app/app.py in the source update archive.")
                source_root = candidates[0].parent.parent
            for source in source_root.iterdir():
                if source.name == ".git":
                    continue
                destination = self.install_root / source.name
                if source.is_dir():
                    shutil.copytree(source, destination, dirs_exist_ok=True)
                else:
                    shutil.copy2(source, destination)


def launch_executable_replacement(staged_executable: Path, current_executable: Path) -> None:
    UPDATE_DIR.mkdir(parents=True, exist_ok=True)
    script = UPDATE_DIR / "finish-rbd-update.ps1"
    script.write_text(
        "param([int]$RbdPid,[string]$Source,[string]$Target)\n"
        "$ErrorActionPreference = 'Stop'\n"
        "try {\n"
        "  Write-Host 'Waiting for Razorbeam Downloader to close...'\n"
        "  Wait-Process -Id $RbdPid -ErrorAction SilentlyContinue\n"
        "  Start-Sleep -Milliseconds 750\n"
        "  Copy-Item -LiteralPath $Source -Destination $Target -Force\n"
        "  Write-Host 'Razorbeam Downloader update installed. Restarting...'\n"
        "  Start-Process -FilePath $Target\n"
        "} catch {\n"
        "  Write-Host ('Update failed: ' + $_.Exception.Message) -ForegroundColor Red\n"
        "  Read-Host 'Press Enter to close'\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-File", str(script),
            "-RbdPid", str(os.getpid()),
            "-Source", str(staged_executable),
            "-Target", str(current_executable),
        ],
        creationflags=subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0,
    )
