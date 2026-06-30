from __future__ import annotations

import os
import shutil
import urllib.request
import zipfile
from pathlib import Path


UV_ZIP_URL = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"


def local_data_dir() -> Path:
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return local_appdata / "RazorbeamCollectibles" / "RazorbeamDownloader"


def dependencies_dir() -> Path:
    return local_data_dir() / "dependencies"


def uv_exe_path() -> Path:
    return dependencies_dir() / "uv.exe"


def runtime_site_dir(python_version: tuple[int, int] | None = None) -> Path:
    if python_version is None:
        import sys

        python_version = (sys.version_info.major, sys.version_info.minor)
    major, minor = python_version
    return dependencies_dir() / "runtime" / f"py{major}{minor}"


def ensure_uv(progress=None) -> Path:
    target = uv_exe_path()
    if target.is_file() and target.stat().st_size > 0:
        if progress:
            progress(f"uv.exe detected in appdata! Skipping appdata download...")
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    temp_zip = target.with_suffix(".zip.part")
    extract_dir = target.parent / "_uv_extract"
    shutil.rmtree(extract_dir, ignore_errors=True)
    extract_dir.mkdir(parents=True, exist_ok=True)

    if progress:
        progress("Downloading dependency: (uv.exe) 0%")
    with urllib.request.urlopen(UV_ZIP_URL, timeout=60) as response, temp_zip.open("wb") as handle:
        total = int(response.headers.get("content-length") or 0)
        downloaded = 0
        last_bucket = 0
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            handle.write(chunk)
            downloaded += len(chunk)
            if total > 0 and progress:
                bucket = min(100, (downloaded * 100 // total) // 5 * 5)
                if bucket >= last_bucket + 5 or bucket == 100:
                    last_bucket = bucket
                    progress(f"Downloading dependency: (uv.exe) {bucket}%")

    with zipfile.ZipFile(temp_zip) as archive:
        archive.extractall(extract_dir)

    uv_candidates = list(extract_dir.rglob("uv.exe"))
    if not uv_candidates:
        raise RuntimeError("uv.exe was not found in downloaded archive.")
    shutil.copy2(uv_candidates[0], target)
    try:
        temp_zip.unlink()
    except OSError:
        pass
    shutil.rmtree(extract_dir, ignore_errors=True)
    if progress:
        progress("uv.exe installed to appdata.")
    return target
