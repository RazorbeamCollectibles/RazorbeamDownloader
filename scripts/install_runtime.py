from __future__ import annotations

import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from uv_runtime import ensure_uv, runtime_site_dir  # noqa: E402


REQUIRED_IMPORTS = ("PySide6", "requests", "tomlkit", "qtawesome", "platformdirs")


def emit(message: str) -> None:
    print(message, flush=True)


def validate_runtime(target: Path) -> list[str]:
    missing = []
    for package in REQUIRED_IMPORTS:
        probe = (
            "import sys; "
            f"sys.path.insert(0, {str(target)!r}); "
            f"import {package}"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if result.returncode:
            missing.append(package)
    return missing


def run_uv_install(uv_exe: Path, requirements: Path, target: Path) -> int:
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)

    command = [
        str(uv_exe),
        "pip",
        "install",
        "--python",
        sys.executable,
        "--target",
        str(target),
        "--upgrade",
        "-r",
        str(requirements),
    ]
    emit(f"uv: installing runtime packages into {target}")
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert process.stdout is not None
    line_queue: queue.Queue[str | None] = queue.Queue()

    def read_output() -> None:
        try:
            for raw in process.stdout or ():
                line_queue.put(raw)
        finally:
            line_queue.put(None)

    threading.Thread(target=read_output, daemon=True).start()

    bucket = 0
    last_heartbeat = 0.0
    while True:
        try:
            raw_line = line_queue.get(timeout=1.0)
        except queue.Empty:
            if process.poll() is not None:
                break
            if bucket < 95:
                bucket = min(95, bucket + 5)
                emit(f"uv: installing runtime packages {bucket}%")
            elif time.monotonic() - last_heartbeat >= 5:
                last_heartbeat = time.monotonic()
                emit("uv: still working; waiting for package finalization...")
            continue
        if raw_line is None:
            if process.poll() is not None:
                break
            continue
        line = raw_line.strip()
        if line:
            emit(f"uv: {line}")

    code = process.wait()
    if code == 0:
        emit("uv: installing runtime packages 100%")
    return code


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    requirements = root / "requirements-runtime.txt"
    if not requirements.is_file():
        emit(f"Missing requirements file: {requirements}")
        return 1

    try:
        uv_exe = ensure_uv(emit)
    except Exception as exc:
        emit(f"uv bootstrap failed: {exc}")
        return 1

    target = runtime_site_dir()
    code = run_uv_install(uv_exe, requirements, target)
    if code:
        return code

    missing = validate_runtime(target)
    if missing:
        emit("uv: runtime validation failed; missing " + ", ".join(missing))
        return 1
    emit("uv: runtime packages validated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
