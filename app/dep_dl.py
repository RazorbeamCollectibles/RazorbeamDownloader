import os
import datetime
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
    RESOURCE_ROOT,
    BIN_DIR,
    PY_DEPS_ROOT,
    ensure_python_deps_path,
    reset_downloaded_dependency_modules,
    reset_python_deps_dir_cache,
)
from uv_runtime import ensure_uv
import subprocess as sp

logger = logging.getLogger(__name__)

os.environ["PATH"] += os.pathsep + str(BIN_DIR)
os.environ["PATH"] += os.pathsep + str(RESOURCE_ROOT / "bin")

BINARIES = {
    "Windows": {
        "deno": "deno-x86_64-pc-windows-msvc.zip",
    },
}

FFMPEG_ARCHIVE_URL = (
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
)
MINIMUM_FFMPEG_MAJOR = 7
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

    def _python_executable(self) -> str:
        command = self._python_command()
        result = sp.run(
            [*command, "-c", "import sys; print(sys.executable)"],
            stdout=sp.PIPE,
            stderr=sp.PIPE,
            text=True,
            timeout=10,
            creationflags=sp.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if result.returncode != 0:
            raise RuntimeError("Could not resolve selected Python executable.")
        executable = result.stdout.strip()
        if not executable:
            raise RuntimeError("Selected Python did not report an executable path.")
        path = Path(executable)
        if path.name.lower() == "pythonw.exe":
            console_python = path.with_name("python.exe")
            if console_python.is_file():
                return str(console_python)
        return executable

    @staticmethod
    def _usable_binary(path: Path) -> bool:
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False

    @staticmethod
    def _modern_ffmpeg(path: str | Path) -> bool:
        try:
            version = sp.run(
                [str(path), "-version"],
                stdout=sp.PIPE,
                stderr=sp.STDOUT,
                text=True,
                timeout=10,
                creationflags=sp.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            output = version.stdout or ""
            release_match = re.search(
                r"ffmpeg version\s+(?:n)?(\d+)", output, re.IGNORECASE
            )
            library_match = re.search(r"libavutil\s+(\d+)\.", output, re.IGNORECASE)
            modern_release = bool(
                release_match and int(release_match.group(1)) >= MINIMUM_FFMPEG_MAJOR
            )
            modern_nightly = bool(library_match and int(library_match.group(1)) >= 59)
            if version.returncode != 0 or not (modern_release or modern_nightly):
                return False
            decoders = sp.run(
                [str(path), "-hide_banner", "-decoders"],
                stdout=sp.PIPE,
                stderr=sp.STDOUT,
                text=True,
                timeout=10,
                creationflags=sp.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            decoder_text = (decoders.stdout or "").casefold()
            return decoders.returncode == 0 and (
                "libdav1d" in decoder_text or "av1_cuvid" in decoder_text
            )
        except (OSError, ValueError, sp.TimeoutExpired):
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

        self._clean_binary_artifacts()
        target_names = {exe: f"{exe}.exe" for exe in ("ffmpeg", "ffprobe", "deno")}

        if self.update_ytdlp:
            for target_name in target_names.values():
                target_path = BIN_DIR / target_name
                if target_path.exists():
                    try:
                        target_path.unlink()
                    except Exception as e:
                        logger.warning(f"Could not remove {target_name} for update: {e}")

        appdata_ffmpeg = BIN_DIR / target_names["ffmpeg"]
        appdata_ffprobe = BIN_DIR / target_names["ffprobe"]
        path_ffmpeg = shutil.which("ffmpeg")
        path_ffprobe = shutil.which("ffprobe")
        modern_appdata_pair = (
            not self.update_ytdlp
            and self._usable_binary(appdata_ffprobe)
            and self._modern_ffmpeg(appdata_ffmpeg)
        )
        modern_path_pair = (
            not self.update_ytdlp
            and bool(path_ffprobe)
            and bool(path_ffmpeg)
            and self._modern_ffmpeg(path_ffmpeg)
        )
        if modern_appdata_pair:
            self.detected_binary_locations["ffmpeg.exe"] = "appdata"
            self.detected_binary_locations["ffprobe.exe"] = "appdata"
        elif modern_path_pair:
            self.detected_binary_locations["ffmpeg.exe"] = "PATH"
            self.detected_binary_locations["ffprobe.exe"] = "PATH"
        else:
            self.missing.append((FFMPEG_ARCHIVE_URL, str(appdata_ffmpeg)))

        deno_target = BIN_DIR / target_names["deno"]
        path_deno = shutil.which("deno")
        if self._usable_binary(deno_target) and not self.update_ytdlp:
            self.detected_binary_locations["deno.exe"] = "appdata"
        elif path_deno and not self.update_ytdlp:
            self.detected_binary_locations["deno.exe"] = "PATH"
        else:
            self.missing.append((DENO_BASE_URL + BINARIES[system_os]["deno"], str(deno_target)))

        if self.detected_binary_locations:
            appdata_hits = [name for name, location in self.detected_binary_locations.items() if location == "appdata"]
            path_hits = [name for name, location in self.detected_binary_locations.items() if location == "PATH"]
            if appdata_hits:
                self.progress.emit(f"{', '.join(appdata_hits)} detected in appdata! Skipping appdata download...")
            if path_hits:
                self.progress.emit(f"{', '.join(path_hits)} detected in PATH! Skipping appdata download...")

        if not self.missing:
            return

        self._emit_dependency_notice()

    def _check_python_dependencies(self):
        package_names = ("yt_dlp", "yt_dlp_ejs", "gallery_dl", "curl_cffi", "PIL", "playwright", "mutagen")
        python_deps_dir = ensure_python_deps_path()

        for package_name in package_names:
            target_path = python_deps_dir / package_name
            if self.update_ytdlp or not target_path.exists():
                self.python_needed = True
                return
        try:
            version_text = (python_deps_dir / "yt_dlp" / "version.py").read_text(encoding="utf-8")
            release = re.search(r"^__version__\s*=\s*['\"](\d{4})\.(\d{2})\.(\d{2})", version_text, re.MULTILINE)
            if release:
                released = datetime.date(*(int(part) for part in release.groups()))
                if (datetime.date.today() - released).days > 14:
                    self.python_needed = True
                    self.progress.emit("Extractor runtime is older than 14 days; checking for updated dependencies.")
            channel_match = re.search(r"^CHANNEL\s*=\s*['\"]([^'\"]+)['\"]", version_text, re.MULTILINE)
            if not channel_match or channel_match.group(1) != "nightly":
                self.python_needed = True
        except OSError:
            self.python_needed = True

    @staticmethod
    def _missing_python_packages(python_deps_dir: Path) -> list[str]:
        package_names = ("yt_dlp", "yt_dlp_ejs", "gallery_dl", "curl_cffi", "PIL", "playwright", "mutagen")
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
            self.progress.emit("Required dependencies are installed.")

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
        flags = sp.CREATE_NO_WINDOW if sys.platform == "win32" else 0

        target_dir = self._new_python_target("official")
        target_dir.mkdir(parents=True, exist_ok=True)
        self._emit_dependency_notice()
        specs = ("yt-dlp[default,curl-cffi]", "gallery-dl", "curl-cffi", "pillow", "playwright", "mutagen")
        dependency_labels = (
            ("nightly yt-dlp", ("yt-dlp", "yt_dlp", "yt-dlp[default,curl-cffi]")),
            ("gallery-dl", ("gallery-dl", "gallery_dl")),
            ("curl-cffi", ("curl-cffi", "curl_cffi")),
            ("pillow", ("pillow", "PIL")),
            ("playwright", ("playwright",)),
            ("mutagen", ("mutagen",)),
        )

        self.progress.emit("Updating Python dependencies via uv: nightly yt-dlp, gallery-dl, curl-cffi, pillow, playwright, mutagen")
        try:
            uv_exe = ensure_uv(self.progress.emit)
            python_executable = self._python_executable()
            self.progress.emit(f"Python dependency installer: using {python_executable}")
            self.progress.emit(f"Python dependency installer: using uv at {uv_exe}")
            self._active_process = sp.Popen(
                [
                    str(uv_exe), "pip", "install",
                    "--python", python_executable,
                    "--target", str(target_dir),
                    "--upgrade",
                    "--prerelease", "allow",
                    *specs,
                ],
                stdout=sp.PIPE, stderr=sp.STDOUT, text=True, bufsize=1, creationflags=flags
            )
            line_queue: queue.Queue[str | None] = queue.Queue()

            def read_uv_output():
                try:
                    for raw in self._active_process.stdout or ():
                        line_queue.put(raw)
                finally:
                    line_queue.put(None)

            threading.Thread(target=read_uv_output, daemon=True).start()
            output_lines = []
            install_bucket = 0
            active_dependency_index = 0
            dependency_buckets = {label: -5 for label, _ in dependency_labels}
            finalizing_announced = False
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
                    self.progress.emit(f"Installing Python dependencies via uv: {install_bucket}%")

            threading.Thread(target=dependency_progress_heartbeat, daemon=True).start()

            while True:
                try:
                    raw_line = line_queue.get(timeout=1.0)
                except queue.Empty:
                    if self._active_process.poll() is not None:
                        break
                    if install_bucket < 95:
                        install_bucket = min(95, install_bucket + 5)
                    continue
                if raw_line is None:
                    if self._active_process.poll() is not None:
                        break
                    continue
                line = raw_line.strip()
                if not line:
                    continue
                output_lines.append(line)
                activate_dependency_from_line(line)
                lowered = line.lower()
                if "installed" in lowered or "prepared" in lowered or "resolved" in lowered:
                    install_bucket = min(95, install_bucket + 10)
                    self.progress.emit(f"Installing Python dependencies via uv: {install_bucket}%")
                if "installed" in lowered:
                    for label, _ in dependency_labels:
                        emit_dependency_progress(label, 100)
                self.progress.emit(f"uv: {line}")
            progress_stop.set()
            if not finalizing_announced:
                self.progress.emit("Installing Python dependencies via uv: 95% (finalizing)")
            if self._active_process.poll() is None:
                wait_started = time.monotonic()
                while self._active_process.poll() is None:
                    elapsed = int(time.monotonic() - wait_started)
                    if elapsed and elapsed % 5 == 0:
                        self.progress.emit(
                            "Python dependency installer: still working; waiting for uv to finish finalizing..."
                        )
                    try:
                        self._active_process.wait(timeout=1)
                    except sp.TimeoutExpired:
                        pass
            p = self._active_process
            self._active_process = None
            if p.returncode == 0:
                self.progress.emit("Installing Python dependencies via uv: 100%")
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
                logger.info("Python dependency uv update successful.")
                return
            logger.error(f"Python dependency uv update failed:\n{chr(10).join(output_lines)}")
        except Exception as e:
            logger.error(f"Failed to invoke uv for Python dependencies: {e}")
        finally:
            self._active_process = None

        shutil.rmtree(target_dir, ignore_errors=True)
        logger.error("Python dependency installation failed. Internet access is required.")

    def _new_python_target(self, prefix: str) -> Path:
        PY_DEPS_ROOT.mkdir(parents=True, exist_ok=True)
        return PY_DEPS_ROOT / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}"

    def _download(self):
        display_name = os.path.basename(self.filename)
        temp_filename = self.filename + ".part"
        with requests.get(self.url, stream=True, timeout=(15, 60)) as response:
            response.raise_for_status()

            total_size = int(response.headers.get("content-length", 0))
            block_size = 8192
            downloaded = 0
            last_logged_pct = -5
            last_logged_mb = -5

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

        if self.url == FFMPEG_ARCHIVE_URL:
            zip_filename = temp_filename + ".zip"
            try:
                shutil.move(temp_filename, zip_filename)
                staged = {}
                with zipfile.ZipFile(zip_filename, "r") as zf:
                    for executable in ("ffmpeg.exe", "ffprobe.exe"):
                        member = next(
                            (
                                name for name in zf.namelist()
                                if name.replace("\\", "/").casefold().endswith(f"/bin/{executable}")
                            ),
                            None,
                        )
                        if not member:
                            raise RuntimeError(f"FFmpeg bundle is missing {executable}.")
                        staged_path = BIN_DIR / f"{executable}.part"
                        with zf.open(member) as source, open(staged_path, "wb") as target:
                            shutil.copyfileobj(source, target)
                        staged[executable] = staged_path
                for executable, staged_path in staged.items():
                    os.replace(staged_path, BIN_DIR / executable)
                return
            finally:
                Path(zip_filename).unlink(missing_ok=True)
                for executable in ("ffmpeg.exe", "ffprobe.exe"):
                    (BIN_DIR / f"{executable}.part").unlink(missing_ok=True)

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
