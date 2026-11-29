"""Check which MP3 comment frame Windows Explorer actually exposes."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
from utils import ensure_python_deps_path

ensure_python_deps_path()

from mutagen.id3 import COMM, ID3, POPM, TALB, TCON, TIT2, TIT3, TPE1, TPE2, TPUB, TRCK, TDRC
from downloaders.suno import tag_suno_mp3
from tool_paths import installed_or_system_tool


with tempfile.TemporaryDirectory(prefix="rbd-suno-tags-") as directory:
    source = Path(directory) / "source.mp3"
    ffmpeg = installed_or_system_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required for the Windows tag smoke test")
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "1", "-codec:a", "libmp3lame", "-q:a", "9", str(source)],
        check=True,
        capture_output=True,
    )
    for version, encoding in ((3, 1), (4, 1), (4, 3)):
        path = Path(directory) / f"explorer-v2{version}-encoding{encoding}.mp3"
        shutil.copyfile(source, path)
        tags = ID3(path)
        tags.delall("COMM")
        tags.add(TIT2(encoding=encoding, text="Explorer test"))
        tags.add(COMM(encoding=encoding, lang="eng", desc="", text="Visible Suno comment test"))
        tags.save(path, v2_version=version)
        command = (
            "$shell=New-Object -ComObject Shell.Application;"
            f"$folder=$shell.Namespace('{directory}');"
            f"$item=$folder.ParseName('{path.name}');"
            "0..320 | ForEach-Object { $name=$folder.GetDetailsOf($null,$_);"
            "$value=$folder.GetDetailsOf($item,$_);"
            "if($name -match 'Comment|Title|Year' -and $value){\"$name=$value\"} }"
        )
        result = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
        print(f"ID3v2.{version}, encoding {encoding}: {result.stdout.strip()}")

    path = Path(directory) / "explorer-fields.mp3"
    shutil.copyfile(source, path)
    tags = ID3(path)
    for frame in ("TIT2", "TIT3", "TPE1", "TPE2", "TALB", "TDRC", "TRCK", "TCON", "TPUB", "COMM", "POPM"):
        tags.delall(frame)
    for frame in (
        TIT2(encoding=1, text="Test title"),
        TIT3(encoding=1, text="Test subtitle"),
        TPE1(encoding=1, text="Test contributing artist"),
        TPE2(encoding=1, text="Test album artist"),
        TALB(encoding=1, text="Test album"),
        TDRC(encoding=1, text="2026-08-13"),
        TRCK(encoding=1, text="7"),
        TCON(encoding=1, text="Test genre"),
        TPUB(encoding=1, text="Test publisher"),
        COMM(encoding=1, lang="eng", desc="", text="Test comment"),
        POPM(email="Windows Media Player 9 Series", rating=196, count=0),
    ):
        tags.add(frame)
    tags.save(path, v2_version=3)
    command = (
        "$shell=New-Object -ComObject Shell.Application;"
        f"$folder=$shell.Namespace('{directory}');"
        "$item=$folder.ParseName('explorer-fields.mp3');"
        "0..320 | ForEach-Object { $name=$folder.GetDetailsOf($null,$_);"
        "$value=$folder.GetDetailsOf($item,$_);"
        "if($name -and $value){\"$name=$value\"} }"
    )
    result = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    print(f"Fields: {ascii(result.stdout.strip())}")

    clip = {
        "id": "00000000-0000-4000-8000-000000000004",
        "title": "Tagged Suno test",
        "display_name": "Test creator",
        "created_at": "2026-08-13T17:04:03.360Z",
        "display_tags": "test style",
        "metadata": {"prompt": "Test lyrics", "tags": "Full test prompt"},
    }
    for remove_watermark in (False, True):
        path = Path(directory) / f"rbd-watermark-{remove_watermark}.mp3"
        shutil.copyfile(source, path)
        tag_suno_mp3(path, clip, b"\xff\xd8test", "https://suno.com/song/00000000-0000-4000-8000-000000000004", {"general": {"suno_watermark": remove_watermark}})
        tags = ID3(path)
        assert tags.getall("COMM")[0].text[0] == "Full test prompt"
        command = (
            "$shell=New-Object -ComObject Shell.Application;"
            f"$folder=$shell.Namespace('{directory}');"
            f"$item=$folder.ParseName('{path.name}');"
            "0..320 | ForEach-Object { $name=$folder.GetDetailsOf($null,$_);"
            "$value=$folder.GetDetailsOf($item,$_);"
            "if($name -match '^(Comments|Year|Recording time|Title)$' -and $value){\"$name=$value\"} }"
        )
        result = subprocess.run(["powershell", "-NoProfile", "-Command", command], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
        print(f"RBD watermark removed={remove_watermark}: {ascii(result.stdout.strip())}")
        assert "Comments=Full test prompt" in result.stdout
