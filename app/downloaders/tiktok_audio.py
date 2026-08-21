from __future__ import annotations

import json
import gc
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from cancellation_runtime import run_ytdlp_download
from downloaders.youtube_thumbnail import final_video_candidate
from tool_paths import installed_or_system_tool


def _replace_with_retry(source: Path, target: Path, *, attempts: int = 20) -> None:
    last_error = None
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            last_error = exc
            gc.collect()
            time.sleep(min(0.25 + (attempt * 0.1), 1.0))
    raise last_error or PermissionError(f"Could not replace {target}")


def _is_tiktok_url(url: str) -> bool:
    try:
        host = (urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return False
    return host == "tiktok.com" or host.endswith(".tiktok.com")


def _stream_types(path: Path) -> set[str]:
    ffprobe = installed_or_system_tool("ffprobe")
    if not ffprobe or not path.is_file():
        return set()
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "json",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=20,
        )
        if result.returncode != 0:
            return set()
        data = json.loads(result.stdout or "{}")
        return {
            str(stream.get("codec_type") or "")
            for stream in data.get("streams", [])
            if stream.get("codec_type")
        }
    except Exception:
        return set()


def ensure_tiktok_audio(worker, logger, yt_dlp, base_options: dict) -> bool:
    if not _is_tiktok_url(getattr(worker, "link", "")):
        return True

    video_path = final_video_candidate(worker)
    if not video_path:
        return False
    if "audio" in _stream_types(video_path):
        return True

    ffmpeg = installed_or_system_tool("ffmpeg")
    if not ffmpeg:
        logger.error(f"Download ({worker.id}) TikTok audio recovery failed: ffmpeg not found.")
        return False

    logger.warning(
        f"Download ({worker.id}) TikTok selected a video-only representation despite reporting audio. "
        "Retrieving a compatible audio track."
    )
    temp_stem = video_path.with_name(f"{video_path.stem}.tiktok-audio-source")
    temp_template = f"{temp_stem}.%(ext)s"
    merged_path = video_path.with_name(f"{video_path.stem}.tiktok-audio-merge{video_path.suffix}")
    recovery_options = {
        "format": "best[format_id^=h264][ext=mp4]/best[vcodec^=h264][ext=mp4]/best[ext=mp4]/best",
        "outtmpl": temp_template,
        "quiet": True,
        "noprogress": True,
        "noplaylist": True,
        "overwrites": True,
        "continuedl": False,
        "nopart": True,
    }
    for key in (
        "cookiefile",
        "cookiesfrombrowser",
        "http_headers",
        "impersonate",
        "extractor_args",
        "js_runtimes",
        "remote_components",
    ):
        if base_options.get(key) is not None:
            recovery_options[key] = base_options[key]
    recovery_options["ffmpeg_location"] = ffmpeg

    audio_source = None
    try:
        with yt_dlp.YoutubeDL(recovery_options) as ydl:
            result = run_ytdlp_download(worker, ydl, [worker.link])
        if result not in (None, 0) or getattr(worker, "_stop", False):
            return False
        candidates = [
            path
            for path in video_path.parent.glob(f"{temp_stem.name}.*")
            if path.is_file() and path != merged_path
        ]
        audio_source = max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None
        if not audio_source or "audio" not in _stream_types(audio_source):
            logger.error(f"Download ({worker.id}) TikTok audio recovery failed: fallback contained no audio stream.")
            return False

        process = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(video_path),
                "-i",
                str(audio_source),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(merged_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=120,
        )
        if process.returncode != 0 or _stream_types(merged_path) < {"video", "audio"}:
            reason = (process.stderr or "").strip()
            logger.error(f"Download ({worker.id}) TikTok audio recovery failed: {reason or 'invalid merged output'}.")
            return False
        _replace_with_retry(merged_path, video_path)
        logger.info(f"Download ({worker.id}) TikTok audio track restored.")
        return True
    except Exception as exc:
        logger.error(f"Download ({worker.id}) TikTok audio recovery failed: {exc!r}")
        return False
    finally:
        for path in (audio_source, merged_path):
            if not path:
                continue
            try:
                Path(path).unlink(missing_ok=True)
            except Exception:
                pass
        for path in video_path.parent.glob(f"{temp_stem.name}.*"):
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
