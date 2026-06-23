import os
import platform
import queue
import re
import shutil
import stat
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import List, Tuple
import logging


import requests
from PySide6.QtCore import QThread, Signal

from utils import (
    ROOT,
    RESOURCE_ROOT,
    BIN_DIR,
    PY_DEPS_ROOT,
    ensure_python_deps_path,
    reset_downloaded_dependency_modules,
    reset_python_deps_dir_cache,
)
import subprocess as sp

logger = logging.getLogger(__name__)

os.environ["PATH"] += os.pathsep + str(BIN_DIR)
os.environ["PATH"] += os.pathsep + str(RESOURCE_ROOT / "bin")  # old version compatibility

BINARIES = {
    "Windows": {
        "ffmpeg": "ffmpeg-win64-v4.1.exe",
        "ffprobe": "ffprobe-win64-v4.1.exe",
        "deno": "deno-x86_64-pc-windows-msvc.zip",
    },
}

FFMPEG_BASE_URL = "https://github.com/imageio/imageio-binaries/raw/183aef992339cc5a463528c75dd298db15fd346f/ffmpeg/"
DENO_BASE_URL = "https://github.com/denoland/deno/releases/latest/download/"
DEPENDENCY_NOTICE = "Attention! This program is placing some dependencies in your appdata folder! The exact location is: {path}"


class DepWorker(QThread):
    progress = Signal(str)

    def __init__(self, update_ytdlp: bool):
        super().__init__()
        self.missing: List[Tuple[str, str]] = []
        self.python_needed = False
        self.update_ytdlp = update_ytdlp
        self.notice_emitted = False
        self.detected_binary_locations: dict[str, str] = {}
        self._active_process = None

    def stop(self):
        process = self._active_process
        if process is not None:
            try:
                if process.poll() is None:
                    process.kill()
            except OSError:
                pass
        self.terminate()

    def _emit_dependency_notice(self):
        if not self.notice_emitted:
            BIN_DIR.mkdir(parents=True, exist_ok=True)
            self.progress.emit(DEPENDENCY_NOTICE.format(path=str(BIN_DIR)))
            self.notice_emitted = True

    def _python_command(self) -> list[str]:
        if not getattr(sys, "frozen", False):
            return [sys.executable]

        candidates: list[list[str]] = []
        env_python = os.environ.get("RBD_PYTHON")
        if env_python:
            candidates.append([env_python])

        if shutil.which("py"):
            candidates.extend((["py", "-3.11"], ["py", "-3.12"], ["py", "-3.13"]))

        for name in ("python3.11", "python3.12", "python3.13", "python"):
            if shutil.which(name):
                candidates.append([name])

        for command in candidates:
            try:
                result = sp.run(
                    [*command, "-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
                    stdout=sp.DEVNULL,
                    stderr=sp.DEVNULL,
                    timeout=10,
                    creationflags=sp.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
            except Exception:
                continue
            if result.returncode == 0:
                return command

        raise RuntimeError(
            "Python 3.11 or newer is required to install runtime dependencies. "
            "Install Python, or launch the source version with LaunchRazorbeamDownloader.bat."
        )

    @staticmethod
    def _usable_binary(path: Path) -> bool:
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False

    def _clean_binary_artifacts(self):
        if not BIN_DIR.exists():
            return
        for path in BIN_DIR.glob("*.part*"):
            try:
                path.unlink()
            except OSError as e:
                logger.warning(f"Could not remove stale dependency artifact {path.name}: {e}")

    def _prune_old_python_dependency_slots(self, keep: Path):
        if not PY_DEPS_ROOT.exists():
            self.progress.emit("Python dependency installer: no old dependency slots to clean.")
            return
        root = PY_DEPS_ROOT.resolve()
        keep = keep.resolve()
        removed = 0
        permission_warning_emitted = False
        for path in PY_DEPS_ROOT.iterdir():
            if not path.is_dir():
                continue
            resolved = path.resolve()
            if resolved == keep:
                continue
            if root not in resolved.parents:
                logger.warning(f"Refusing to remove dependency directory outside appdata root: {resolved}")
                continue
            self.progress.emit(f"Python dependency installer: checking old slot {path.name}...")
            try:
                shutil.rmtree(resolved)
                removed += 1
            except OSError:
                if not permission_warning_emitted:
                    logger.warning(
                        "Old dependencies still remain; you will have to manually delete them "
                        "as this program does not have permission to do so."
                    )
                    permission_warning_emitted = True
        if removed:
            self.progress.emit(f"Cleaned {removed} old Python dependency slot(s) from appdata")
        else:
            self.progress.emit("Python dependency installer: no old dependency slots removed.")

    def _check_missing_dependencies(self):
        system_os = platform.system()
        if system_os != "Windows":
            return

        required_binaries = ["ffmpeg", "ffprobe", "deno"]
        self._clean_binary_artifacts()
        target_names = {
            exe: f"{exe}.exe"
            for exe in required_binaries
        }

        if self.update_ytdlp:
            for target_name in target_names.values():
                target_path = BIN_DIR / target_name
                if target_path.exists():
                    try:
                        target_path.unlink()
                    except Exception as e:
                        logger.warning(f"Could not remove {target_name} for update: {e}")

        missing_exes = []
        for exe in required_binaries:
            target_path = BIN_DIR / target_names[exe]
            path_match = shutil.which(exe)
            if self._usable_binary(target_path) and not self.update_ytdlp:
                self.detected_binary_locations[target_names[exe]] = "appdata"
            elif path_match and not self.update_ytdlp:
                self.detected_binary_locations[target_names[exe]] = "PATH"
            else:
                missing_exes.append(exe)

        if self.detected_binary_locations:
            appdata_hits = [name for name, location in self.detected_binary_locations.items() if location == "appdata"]
            path_hits = [name for name, location in self.detected_binary_locations.items() if location == "PATH"]
            if appdata_hits:
                self.progress.emit(f"{', '.join(appdata_hits)} detected in appdata! Skipping appdata download...")
            if path_hits:
                self.progress.emit(f"{', '.join(path_hits)} detected in PATH! Skipping appdata download...")

        if not missing_exes:
            return

        self._emit_dependency_notice()

        for exe in missing_exes:
            binary_name = BINARIES[system_os][exe]
            target_path = str(BIN_DIR / target_names[exe])
            if exe == "deno":
                url = DENO_BASE_URL + binary_name
            else:
                url = FFMPEG_BASE_URL + binary_name

            self.missing.append((url, target_path))

    def _check_python_dependencies(self):
        package_names = ("yt_dlp", "yt_dlp_ejs", "gallery_dl", "curl_cffi", "PIL", "playwright")
        python_deps_dir = ensure_python_deps_path()

        for package_name in package_names:
            target_path = python_deps_dir / package_name
            if self.update_ytdlp or not target_path.exists():
                self.python_needed = True
                return
        try:
            version_text = (python_deps_dir / "yt_dlp" / "version.py").read_text(encoding="utf-8")
            channel_match = re.search(r"^CHANNEL\s*=\s*['\"]([^'\"]+)['\"]", version_text, re.MULTILINE)
            if not channel_match or channel_match.group(1) != "nightly":
                self.python_needed = True
        except OSError:
            self.python_needed = True

    @staticmethod
    def _missing_python_packages(python_deps_dir: Path) -> list[str]:
        package_names = ("yt_dlp", "yt_dlp_ejs", "gallery_dl", "curl_cffi", "PIL", "playwright")
        return [
            package_name
            for package_name in package_names
            if not (python_deps_dir / package_name).exists()
        ]

    @staticmethod
    def _yt_dlp_metadata(python_deps_dir: Path) -> tuple[str, str]:
        try:
            version_text = (python_deps_dir / "yt_dlp" / "version.py").read_text(encoding="utf-8")
        except OSError:
            return "unknown", "unknown"
        version_match = re.search(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", version_text, re.MULTILINE)
        channel_match = re.search(r"^CHANNEL\s*=\s*['\"]([^'\"]+)['\"]", version_text, re.MULTILINE)
        version = version_match.group(1) if version_match else "unknown"
        channel = channel_match.group(1) if channel_match else "unknown"
        return version, channel

    def chmod(self):
        try:
            st = os.stat(self.filename)
            os.chmod(self.filename, st.st_mode | stat.S_IEXEC)
        except OSError:
            pass

    def run(self):
        self._check_missing_dependencies()
        self._check_python_dependencies()

        if not self.update_ytdlp and not self.missing and not self.python_needed:
            self.progress.emit("Your dependencies are all up to date!")

        if self.missing:
            for url, target in self.missing:
                self.url = url
                self.filename = target
                try:
                    self._download()
                except Exception as e:
                    logger.error(f"Internet dependency download failed for {os.path.basename(target)}: {e}")
                else:
                    self.chmod()

        if self.python_needed or self.update_ytdlp:
            self.update()

        self.finished.emit()

    def update(self):
        import subprocess as sp
        import sys
        flags = sp.CREATE_NO_WINDOW if sys.platform == "win32" else 0

        target_dir = self._new_python_target("official")
        target_dir.mkdir(parents=True, exist_ok=True)
        self._emit_dependency_notice()
        specs = ("yt-dlp[default,curl-cffi]", "gallery-dl", "curl-cffi", "pillow", "playwright")
        dependency_labels = (
            ("nightly yt-dlp", ("yt-dlp", "yt_dlp", "yt-dlp[default,curl-cffi]")),
            ("gallery-dl", ("gallery-dl", "gallery_dl")),
            ("curl-cffi", ("curl-cffi", "curl_cffi")),
            ("pillow", ("pillow", "PIL")),
            ("playwright", ("playwright",)),
        )

        self.progress.emit("Updating Python dependencies via pip: nightly yt-dlp, gallery-dl, curl-cffi, pillow, playwright")
        try:
            python_command = self._python_command()
            self.progress.emit(f"Python dependency installer: using {' '.join(python_command)}")
            self._active_process = sp.Popen(
                [
                    *python_command, "-m", "pip", "install", "--upgrade", "--pre",
                    "--progress-bar", "raw", "--target", str(target_dir), *specs,
                ],
                stdout=sp.PIPE, stderr=sp.STDOUT, text=True, bufsize=1, creationflags=flags
            )
            line_queue: queue.Queue[str | None] = queue.Queue()

            def read_pip_output():
                try:
                    for raw in self._active_process.stdout or ():
                        line_queue.put(raw)
                finally:
                    line_queue.put(None)

            threading.Thread(target=read_pip_output, daemon=True).start()
            output_lines = []
            last_progress_bucket = -5
            install_packages = []
            install_bucket = 0
            active_dependency_index = 0
            dependency_buckets = {label: -5 for label, _ in dependency_labels}
            stream_done = False
            finalizing_announced = False
            pip_success_seen_at = None
            pip_success_after_stall = False
            progress_stop = threading.Event()

            def emit_dependency_progress(label: str, bucket: int) -> None:
                bucket = max(0, min(100, (int(bucket) // 5) * 5))
                if bucket <= dependency_buckets.get(label, -5):
                    return
                dependency_buckets[label] = bucket
                self.progress.emit(f"Updating Python dependency: {label} {bucket}%")

            def activate_dependency_from_line(line_text: str) -> str:
                nonlocal active_dependency_index
                lowered = line_text.lower()
                for index, (label, markers) in enumerate(dependency_labels):
                    if any(marker.lower() in lowered for marker in markers):
                        active_dependency_index = index
                        emit_dependency_progress(label, 0)
                        return label
                return dependency_labels[active_dependency_index][0]

            for label, _ in dependency_labels:
                emit_dependency_progress(label, 0)

            def dependency_progress_heartbeat():
                while not progress_stop.wait(1.0):
                    process = self._active_process
                    if process is None or process.poll() is not None:
                        return
                    for label, _ in dependency_labels:
                        if dependency_buckets.get(label, 0) < 95:
                            emit_dependency_progress(label, dependency_buckets.get(label, 0) + 5)

            threading.Thread(target=dependency_progress_heartbeat, daemon=True).start()

            while True:
                try:
                    raw_line = line_queue.get(timeout=1.0)
                except queue.Empty:
                    if self._active_process.poll() is not None:
                        break
                    active_label = dependency_labels[active_dependency_index][0]
                    if self._active_process.poll() is None and dependency_buckets.get(active_label, 0) < 95:
                        emit_dependency_progress(active_label, dependency_buckets.get(active_label, 0) + 5)
                    if install_packages and self._active_process.poll() is None and install_bucket < 95:
                        install_bucket = min(95, install_bucket + 5)
                        index = min(
                            len(install_packages) - 1,
                            max(0, (install_bucket * len(install_packages) - 1) // 100),
                        )
                        self.progress.emit(
                            f"Installing Python dependencies via pip: {install_bucket}% "
                            f"({install_packages[index]})"
                        )
                    elif pip_success_seen_at and self._active_process.poll() is None:
                        elapsed = int(time.monotonic() - pip_success_seen_at)
                        if elapsed and elapsed % 10 == 0:
                            self.progress.emit("Installing Python dependencies via pip: finalizing...")
                        if elapsed > 8:
                            self.progress.emit(
                                "Installing Python dependencies via pip: finalizer did not exit after success; validating installed packages..."
                            )
                            try:
                                self._active_process.terminate()
                                self._active_process.wait(timeout=5)
                            except Exception:
                                try:
                                    self._active_process.kill()
                                    self._active_process.wait(timeout=5)
                                except Exception:
                                    pass
                            pip_success_after_stall = True
                            break
                    continue
                if raw_line is None:
                    stream_done = True
                    if self._active_process.poll() is not None:
                        break
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                output_lines.append(line)
                active_label = activate_dependency_from_line(line)
                progress_match = re.search(r"Progress\s+(\d+)\s+of\s+(\d+)", line, re.IGNORECASE)
                if progress_match:
                    downloaded = int(progress_match.group(1))
                    total = int(progress_match.group(2))
                    if total > 0:
                        bucket = min(100, (downloaded * 100 // total) // 5 * 5)
                        if bucket >= last_progress_bucket + 5 or bucket == 100:
                            last_progress_bucket = bucket
                            self.progress.emit(f"Downloading Python dependencies via pip: {bucket}%")
                            emit_dependency_progress(active_label, bucket)
                    continue
                if line.startswith("Successfully installed "):
                    for label, _ in dependency_labels:
                        emit_dependency_progress(label, 100)
                    if install_packages:
                        self.progress.emit("Installing Python dependencies via pip: 95% (finalizing)")
                        install_packages = []
                        finalizing_announced = True
                    pip_success_seen_at = time.monotonic()
                elif line.startswith((
                    "Collecting ",
                    "Using cached ",
                    "Downloading ",
                    "Installing collected packages:",
                    "Requirement already satisfied:",
                )):
                    self.progress.emit(f"pip: {line}")
                    if line.startswith("Downloading "):
                        last_progress_bucket = -5
                    elif line.startswith("Installing collected packages:"):
                        install_packages = [
                            package.strip()
                            for package in line.split(":", 1)[1].split(",")
                            if package.strip()
                        ]
                        install_bucket = 0
                        if install_packages:
                            self.progress.emit(
                                f"Installing Python dependencies via pip: 0% ({install_packages[0]})"
                            )
                if stream_done and self._active_process.poll() is not None:
                    break
            progress_stop.set()
            if not finalizing_announced:
                self.progress.emit("Installing Python dependencies via pip: 95% (finalizing)")
            if self._active_process.poll() is None:
                wait_started = time.monotonic()
                while self._active_process.poll() is None:
                    elapsed = int(time.monotonic() - wait_started)
                    if elapsed and elapsed % 5 == 0:
                        self.progress.emit(
                            "Python dependency installer: still working; waiting for pip to finish finalizing..."
                        )
                    try:
                        self._active_process.wait(timeout=1)
                    except sp.TimeoutExpired:
                        pass
                    if time.monotonic() - wait_started > 10:
                        if pip_success_seen_at:
                            self.progress.emit(
                                "Installing Python dependencies via pip: finalizer timed out after success; validating installed packages..."
                            )
                            self._active_process.kill()
                            self._active_process.wait(timeout=10)
                            pip_success_after_stall = True
                            break
                        self._active_process.kill()
                        self._active_process.wait(timeout=10)
                        raise TimeoutError("pip did not exit after dependency installation")
            p = self._active_process
            self._active_process = None
            if p.returncode == 0 or pip_success_after_stall:
                self.progress.emit("Installing Python dependencies via pip: 100%")
                self.progress.emit("Validating Python dependency slot...")
                missing_packages = self._missing_python_packages(target_dir)
                if missing_packages:
                    raise RuntimeError(
                        "Python dependency validation failed; missing "
                        + ", ".join(missing_packages)
                    )
                self.progress.emit("Python dependency installer: dependency files validated.")
                self.progress.emit("Python dependency installer: refreshing dependency cache...")
                reset_python_deps_dir_cache()
                ensure_python_deps_path()
                reset_downloaded_dependency_modules()
                app_workers = sys.modules.get("app_workers")
                if app_workers is not None:
                    setattr(app_workers, "_DOWNLOAD_WORKER_CLS", None)
                self.progress.emit("Python dependency installer: dependency cache refreshed.")
                self.progress.emit("Cleaning old Python dependency slots...")
                self._prune_old_python_dependency_slots(target_dir)
                self.progress.emit("Python dependency installer: reading yt-dlp version metadata...")
                version, channel = self._yt_dlp_metadata(target_dir)
                self.progress.emit(f"Python dependencies updated: yt-dlp {version} ({channel})")
                logger.info("Python dependency pip update successful.")
                return
            logger.error(f"Python dependency pip update failed:\n{chr(10).join(output_lines)}")
        except Exception as e:
            logger.error(f"Failed to invoke pip for Python dependencies: {e}")
        finally:
            self._active_process = None

        shutil.rmtree(target_dir, ignore_errors=True)
        logger.error("Python dependency installation failed. Internet access is required.")

    def _new_python_target(self, prefix: str) -> Path:
        PY_DEPS_ROOT.mkdir(parents=True, exist_ok=True)
        return PY_DEPS_ROOT / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}"

    def _download(self):
        response = requests.get(self.url, stream=True)
        response.raise_for_status()

        total_size = int(response.headers.get("content-length", 0))
        block_size = 8192
        downloaded = 0
        last_logged_pct = -5
        last_logged_mb = -5

        display_name = os.path.basename(self.filename)
        temp_filename = self.filename + ".part"

        with open(temp_filename, "wb") as f:
            for chunk in response.iter_content(chunk_size=block_size):
                if not chunk:
                    continue
                f.write(chunk)
                downloaded += len(chunk)

                if total_size > 0:
                    percentage = int((downloaded / total_size) * 100)
                    should_log = percentage == 100 or percentage >= last_logged_pct + 5
                    if should_log:
                        last_logged_pct = (percentage // 5) * 5
                        dl_mb = downloaded / (1024 * 1024)
                        tot_mb = total_size / (1024 * 1024)
                        status = f"Downloading dependency: ({display_name}) {dl_mb:.2f} / {tot_mb:.2f} MB {percentage}%"
                        self.progress.emit(status)
                else:
                    dl_mb = downloaded / (1024 * 1024)
                    current_mb = int(dl_mb)
                    if current_mb >= last_logged_mb + 5:
                        last_logged_mb = current_mb
                        status = f"Downloading dependency: ({display_name}) {dl_mb:.2f} MB"
                        self.progress.emit(status)

        if self.url.endswith(".zip"):
            try:
                zip_filename = temp_filename + ".zip"
                shutil.move(temp_filename, zip_filename)

                with zipfile.ZipFile(zip_filename, "r") as zf:
                    target_filename = zf.namelist()[0]
                    with zf.open(target_filename) as source, open(
                        self.filename, "wb"
                    ) as target:
                        shutil.copyfileobj(source, target)

                if os.path.exists(zip_filename):
                    os.remove(zip_filename)
                return
            except Exception as e:
                if os.path.exists(zip_filename):
                    os.remove(zip_filename)
                raise e

        if os.path.exists(self.filename):
            os.remove(self.filename)
        os.rename(temp_filename, self.filename)
