"""Optional live check of RBD's built-in Suno browser capture."""

import logging
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

from utils import ensure_python_deps_path

ensure_python_deps_path()

from downloaders.suno import download_suno_song
from mutagen.mp3 import MP3


with tempfile.TemporaryDirectory(prefix="rbd-suno-smoke-") as directory:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: python scripts/smoke_suno_live.py SONG_URL [EXPECTED_FILENAME]")
    link = sys.argv[1]
    expected_name = sys.argv[2] if len(sys.argv) > 2 else ""
    progress = SimpleNamespace(emit=lambda *_args: None)
    worker = SimpleNamespace(
        id=0,
        item=None,
        link=link,
        path=directory,
        config={"general": {"cookies": "None"}},
        _stop=False,
        _had_error=False,
        _created_files=[],
        _last_saved_path=None,
        _set_active_response=lambda _response: None,
        _clear_active_response=lambda: None,
        _format_file_size=lambda value: f"{value} bytes",
        _run_tracked_process=lambda args, **kwargs: subprocess.run(args, **kwargs, check=False),
        signals=SimpleNamespace(progress=progress),
    )
    assert download_suno_song(worker, logging.getLogger("suno-smoke"))
    assert not worker._had_error
    path = worker._last_saved_path
    audio = MP3(path)
    if expected_name:
        assert path.name == expected_name
    else:
        assert path.name.startswith("Rise of Video Game")
        assert audio.info.length > 200
        assert audio.tags["TXXX:SUNO_GENERATED_AT"].text[0] == "2026-08-13T03:06:16.957Z"
        assert len(audio.tags["USLT::eng"].text) > 500
        assert len(audio.tags["TXXX:SUNO_STYLE_PROMPT"].text[0]) > 200
    assert audio.info.length > 0
    assert audio.tags["APIC:Cover"].data.startswith(b"\xff\xd8")
    print(f"Suno RBD path: {audio.info.length:.1f}s, {audio.info.bitrate / 1000:.0f} kb/s, complete tags")
