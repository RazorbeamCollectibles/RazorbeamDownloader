from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

NODE_VERSION = "24.16.0"
NODE_ARCHIVE = f"node-v{NODE_VERSION}-win-x64.zip"
NODE_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ARCHIVE}"
NODE_SHA256 = "edaca9bd58ec8e92037dac4e877d52f6b8f430b81c18b57e264b4e2fb111cd56"
MOCKTTP_VERSION = "4.6.0"

_INSTALL_LOCK = threading.Lock()


def _base_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "RazorbeamCollectibles" / "RazorbeamDownloader" / "dependencies" / "http_toolkit_capture"
    return Path.home() / "AppData" / "Local" / "RazorbeamCollectibles" / "RazorbeamDownloader" / "dependencies" / "http_toolkit_capture"


def runtime_paths() -> tuple[Path, Path, Path]:
    base = _base_dir()
    node_dir = base / f"node-v{NODE_VERSION}-win-x64"
    node_exe = node_dir / "node.exe"
    packages = base / "packages"
    return node_exe, packages, packages / "node_modules"


def _log(logger: Callable[[str], None] | None, text: str) -> None:
    if logger:
        logger(text)


def _download_node(target_zip: Path, logger: Callable[[str], None] | None) -> None:
    _log(logger, f"Downloading portable Node.js {NODE_VERSION} for HTTP capture runtime...")
    digest = hashlib.sha256()
    with urllib.request.urlopen(NODE_URL, timeout=60) as response, target_zip.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        received = 0
        next_bucket = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            digest.update(chunk)
            received += len(chunk)
            if total:
                bucket = int((received * 100 / total) // 10) * 10
                if bucket >= next_bucket:
                    _log(logger, f"Node.js runtime download: {min(bucket, 100)}%")
                    next_bucket = bucket + 10
    actual = digest.hexdigest().lower()
    if actual != NODE_SHA256:
        raise RuntimeError(f"Node.js archive SHA-256 mismatch: {actual}")


def _install_node(base: Path, node_exe: Path, logger: Callable[[str], None] | None) -> None:
    if platform.system().lower() != "windows":
        raise RuntimeError("RBD HTTP Toolkit capture runtime currently targets Windows.")
    if platform.machine().lower() not in {"amd64", "x86_64", "x64"}:
        raise RuntimeError(f"Unsupported Windows architecture for bundled Node runtime: {platform.machine()}")

    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rbd-node-install-", dir=str(base)) as temp_dir:
        temp = Path(temp_dir)
        archive = temp / NODE_ARCHIVE
        _download_node(archive, logger)
        extract_root = temp / "extract"
        extract_root.mkdir()
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(extract_root)
        extracted = extract_root / f"node-v{NODE_VERSION}-win-x64"
        if not (extracted / "node.exe").is_file():
            raise RuntimeError("Portable Node.js archive did not contain node.exe.")
        final_dir = node_exe.parent
        if final_dir.exists():
            shutil.rmtree(final_dir, ignore_errors=True)
        shutil.move(str(extracted), str(final_dir))
    _log(logger, f"Portable Node.js {NODE_VERSION} installed.")


def _install_mockttp(node_exe: Path, packages: Path, logger: Callable[[str], None] | None) -> None:
    npm_cmd = node_exe.parent / "npm.cmd"
    if not npm_cmd.is_file():
        raise RuntimeError(f"npm.cmd missing beside portable Node.js: {npm_cmd}")
    packages.mkdir(parents=True, exist_ok=True)
    package_json = packages / "package.json"
    package_json.write_text(
        '{\n'
        '  "name": "razorbeam-http-toolkit-capture-runtime",\n'
        '  "private": true,\n'
        '  "dependencies": {\n'
        f'    "mockttp": "{MOCKTTP_VERSION}"\n'
        '  }\n'
        '}\n',
        encoding="utf-8",
    )
    _log(logger, f"Installing Mockttp {MOCKTTP_VERSION} HTTP interception engine...")
    env = os.environ.copy()
    env["PATH"] = str(node_exe.parent) + os.pathsep + env.get("PATH", "")
    result = subprocess.run(
        [
            str(npm_cmd), "install", "--omit=dev", "--no-audit", "--no-fund",
            "--prefix", str(packages),
        ],
        cwd=str(packages),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if result.returncode != 0:
        detail = (result.stdout or "").strip()[-4000:]
        raise RuntimeError(f"Mockttp runtime installation failed:\n{detail}")
    marker = packages / ".rbd-http-toolkit-runtime-ready"
    marker.write_text(f"node={NODE_VERSION}\nmockttp={MOCKTTP_VERSION}\n", encoding="utf-8")
    _log(logger, f"Mockttp {MOCKTTP_VERSION} installed.")


def ensure_runtime(logger: Callable[[str], None] | None = None) -> tuple[Path, Path]:
    with _INSTALL_LOCK:
        node_exe, packages, node_modules = runtime_paths()
        marker = packages / ".rbd-http-toolkit-runtime-ready"
        mockttp_package = node_modules / "mockttp" / "package.json"
        if node_exe.is_file() and mockttp_package.is_file() and marker.is_file():
            return node_exe, node_modules

        base = node_exe.parent.parent
        if not node_exe.is_file():
            _install_node(base, node_exe, logger)
        if not mockttp_package.is_file() or not marker.is_file():
            _install_mockttp(node_exe, packages, logger)
        return node_exe, node_modules


if __name__ == "__main__":
    node, modules = ensure_runtime(print)
    print(f"Node: {node}")
    print(f"NODE_PATH: {modules}")
