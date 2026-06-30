from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path


def runtime_key(root: Path) -> str:
    requirements = root / "requirements-runtime.txt"
    payload = requirements.read_bytes() if requirements.is_file() else b""
    digest = hashlib.sha256(payload).hexdigest()
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    return f"python={version}\ninstaller=uv\nrequirements={digest}\n"


def stamp_path() -> Path:
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return local_appdata / "RazorbeamCollectibles" / "RazorbeamDownloader" / "runtime-installed.stamp"


def runtime_site_path() -> Path:
    local_appdata = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return (
        local_appdata
        / "RazorbeamCollectibles"
        / "RazorbeamDownloader"
        / "dependencies"
        / "runtime"
        / f"py{sys.version_info.major}{sys.version_info.minor}"
    )


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[1]
    stamp = stamp_path()
    expected = runtime_key(root)
    command = argv[1] if len(argv) > 1 else "check"
    if command == "write":
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(expected, encoding="utf-8")
        return 0
    if command == "check":
        try:
            return 0 if stamp.read_text(encoding="utf-8") == expected else 1
        except OSError:
            return 1
    if command == "path":
        print(runtime_site_path())
        return 0
    print("Usage: runtime_stamp.py [check|write|path]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
