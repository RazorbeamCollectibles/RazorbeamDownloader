from __future__ import annotations

import re
import queue
import subprocess
import sys
import threading
from pathlib import Path


PROGRESS_RE = re.compile(r"Progress\s+(\d+)\s+of\s+(\d+)", re.IGNORECASE)
PACKAGE_RE = re.compile(r"^(Collecting|Downloading|Installing collected packages:|Requirement already satisfied:)\s+(.+)")


def emit(message: str) -> None:
    print(message, flush=True)


def run_pip(args: list[str]) -> int:
    process = subprocess.Popen(
        [sys.executable, "-m", "pip", *args],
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

    last_bucket = -1
    active_item = "Python package"
    install_packages: list[str] = []
    install_bucket = 0
    stream_done = False
    success_seen = False
    success_seen_at = 0.0
    success_after_stall = False
    while True:
        try:
            raw_line = line_queue.get(timeout=1.0)
        except queue.Empty:
            if install_packages and process.poll() is None and install_bucket < 95:
                install_bucket = min(95, install_bucket + 5)
                index = min(
                    len(install_packages) - 1,
                    max(0, (install_bucket * len(install_packages) - 1) // 100),
                )
                emit(f"pip: Installing packages: {install_bucket}% ({install_packages[index]})")
            elif success_seen and process.poll() is None:
                import time
                elapsed = time.monotonic() - success_seen_at
                if elapsed > 8:
                    emit("pip: Finalizer did not exit after success; validating installed packages...")
                    try:
                        process.terminate()
                        process.wait(timeout=5)
                    except Exception:
                        try:
                            process.kill()
                            process.wait(timeout=5)
                        except Exception:
                            pass
                    success_after_stall = True
                    break
            continue
        if raw_line is None:
            stream_done = True
            if process.poll() is not None:
                break
            continue
        line = raw_line.strip()
        if not line:
            continue

        package_match = PACKAGE_RE.search(line)
        if package_match:
            active_item = package_match.group(2).strip()
            last_bucket = -1
            emit(f"pip: {line}")
            if line.startswith("Installing collected packages:"):
                install_packages = [
                    package.strip()
                    for package in line.split(":", 1)[1].split(",")
                    if package.strip()
                ]
                install_bucket = 0
                if install_packages:
                    emit(f"pip: Installing packages: 0% ({install_packages[0]})")
            continue

        progress_match = PROGRESS_RE.search(line)
        if progress_match:
            current = int(progress_match.group(1))
            total = max(int(progress_match.group(2)), 1)
            bucket = min(100, (current * 100 // total) // 5 * 5)
            if bucket != last_bucket:
                last_bucket = bucket
                emit(f"pip: {active_item}: {bucket}%")
            continue

        emit(f"pip: {line}")
        if line.startswith("Successfully installed ") and install_packages:
            emit("pip: Installing packages: 100%")
            install_packages = []
            import time
            success_seen = True
            success_seen_at = time.monotonic()

        if stream_done and process.poll() is not None:
            break

    if process.poll() is None:
        return process.wait()
    return 0 if success_after_stall else process.returncode


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    requirements = root / "requirements-runtime.txt"
    if not requirements.is_file():
        emit(f"Missing requirements file: {requirements}")
        return 1

    emit("Updating pip...")
    code = run_pip(["install", "--user", "--upgrade", "pip", "--progress-bar", "raw"])
    if code:
        return code

    emit("Installing Razorbeam Downloader runtime packages...")
    return run_pip(["install", "--user", "--upgrade", "-r", str(requirements), "--progress-bar", "raw"])


if __name__ == "__main__":
    raise SystemExit(main())
