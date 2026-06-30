from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from pathlib import Path

from direct_media import youtube_video_id
from tool_paths import installed_or_system_tool
from utils import TreeColumn

logger = logging.getLogger(__name__)

IMAGE_AUDIO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif", ".mp3", ".m4a", ".flac", ".wav"}
VIDEO_EXTENSIONS = {"mp4", "webm", "m4v", "mov", "avi", "mkv"}


def is_playable_video_file(worker, path: Path) -> bool:
    self = worker
    if not path or not path.exists() or not path.is_file():
        return False
    if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif", ".mp3", ".m4a", ".flac", ".wav"}:
        return True
    if path.stat().st_size < 1024:
        return False

    ffprobe_exe = installed_or_system_tool("ffprobe")
    if not ffprobe_exe:
        return True

    try:
        import json as json_module
        import subprocess

        result = subprocess.run(
            [
                ffprobe_exe,
                "-v", "error",
                "-show_entries", "format=duration:stream=codec_type",
                "-of", "json",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=20,
        )
        if result.returncode != 0:
            return False
        data = json_module.loads(result.stdout or "{}")
        has_video = any(stream.get("codec_type") == "video" for stream in data.get("streams", []))
        try:
            duration = float((data.get("format") or {}).get("duration") or 0)
        except Exception:
            duration = 0
        return has_video and duration > 0
    except Exception:
        return False

def probe_video_duration(worker, path: Path) -> float | None:
    self = worker
    if not path or not path.exists() or not path.is_file():
        return None
    ffprobe_exe = installed_or_system_tool("ffprobe")
    if not ffprobe_exe:
        return None

    try:
        import subprocess

        result = subprocess.run(
            [
                ffprobe_exe,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=20,
        )
        if result.returncode != 0:
            return None
        return float((result.stdout or "").strip() or 0)
    except Exception:
        return None

def final_video_candidate(worker) -> Path | None:
    self = worker
    candidates = [Path(path) for path in self._created_files if Path(path).is_file()]
    if self._last_saved_path and Path(self._last_saved_path).is_file():
        candidates.append(Path(self._last_saved_path))
    candidates = [
        path for path in dict.fromkeys(candidates)
        if path.suffix.lower().lstrip(".") in VIDEO_EXTENSIONS
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)

def track_final_video_candidate(worker) -> Path | None:
    self = worker
    video_path = final_video_candidate(self)
    if not video_path:
        return None
    self._last_saved_path = video_path
    if video_path not in self._created_files:
        self._created_files.append(video_path)
    return video_path

def dearrow_thumbnail_selection(worker, video_id: str, duration: float | None) -> tuple[float | None, bool]:
    self = worker
    if not video_id:
        return None, False
    query = urllib.parse.urlencode({"videoID": video_id})
    request = urllib.request.Request(
        f"https://sponsor.ajay.app/api/branding?{query}",
        headers={"User-Agent": "Razorbeam Downloader/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            payload = response.read(131072).decode("utf-8", errors="replace")
        data = json.loads(payload)
    except Exception:
        return None, False

    for thumbnail in data.get("thumbnails") or []:
        if thumbnail.get("original"):
            continue
        timestamp = thumbnail.get("timestamp")
        if timestamp is None:
            continue
        if thumbnail.get("locked") or float(thumbnail.get("votes") or 0) >= 0:
            try:
                return max(0.0, float(timestamp)), False
            except Exception:
                continue

    random_time = data.get("randomTime")
    if random_time is not None:
        try:
            return max(0.0, float(random_time)), True
        except (TypeError, ValueError):
            pass
    return None, False


def dearrow_thumbnail_timestamp(worker, video_id: str, duration: float | None) -> float | None:
    timestamp, _used_random_fallback = dearrow_thumbnail_selection(worker, video_id, duration)
    return timestamp

def fetch_dearrow_thumbnail(worker, video_id: str, timestamp: float, video_path: Path) -> Path | None:
    self = worker
    if not video_id:
        return None
    query = urllib.parse.urlencode({"videoID": video_id, "time": f"{timestamp:.6f}"})
    request = urllib.request.Request(
        f"https://dearrow-thumb.ajay.app/api/v1/getThumbnail?{query}",
        headers={"User-Agent": "Razorbeam Downloader/1.0"},
    )
    thumbnail_path = video_path.with_name(f"{video_path.stem}.thumbnail.webp")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if response.status != 200:
                return None
            returned_timestamp = response.headers.get("X-Timestamp")
            if returned_timestamp is not None and abs(float(returned_timestamp) - timestamp) > 0.001:
                return None
            payload = response.read(4 * 1024 * 1024)
        if not payload:
            return None
        thumbnail_path.write_bytes(payload)
        return thumbnail_path if thumbnail_path.is_file() else None
    except Exception:
        try:
            thumbnail_path.unlink(missing_ok=True)
        except Exception:
            pass
        return None

def extract_thumbnail_frame(worker, video_path: Path, timestamp: float) -> Path | None:
    self = worker
    ffmpeg_exe = installed_or_system_tool("ffmpeg")
    if not ffmpeg_exe:
        return None
    thumb_path = video_path.with_name(f"{video_path.stem}.thumbnail.jpg")
    try:
        result = self._run_tracked_process(
            [
                ffmpeg_exe,
                "-y",
                "-loglevel", "error",
                "-ss", f"{max(0.0, timestamp):.3f}",
                "-i", str(video_path),
                "-frames:v", "1",
                "-q:v", "2",
                str(thumb_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if result.returncode == 0 and thumb_path.is_file():
            return thumb_path
    except Exception:
        return None
    return None

def embed_thumbnail_image(worker, video_path: Path, thumbnail_path: Path, duration: float | None = None) -> bool:
    self = worker
    ffmpeg_exe = installed_or_system_tool("ffmpeg")
    if not ffmpeg_exe or not video_path.is_file() or not thumbnail_path.is_file():
        return False
    temp_output = video_path.with_name(f"{video_path.stem}.thumbnail-temp{video_path.suffix}")
    try:
        command = [
                ffmpeg_exe,
                "-y",
                "-loglevel", "error",
                "-progress", "pipe:1",
                "-nostats",
                "-i", str(video_path),
                "-i", str(thumbnail_path),
                "-map", "0",
                "-map", "1:v:0",
                "-c", "copy",
                "-c:v:1", "mjpeg",
                "-disposition:v:1", "attached_pic",
                "-movflags", "+faststart",
                str(temp_output),
        ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        self._set_active_process(process)
        progress_lines = queue.Queue()
        stderr_lines = []

        def read_progress():
            for line in process.stdout or ():
                progress_lines.put(line.strip())
            progress_lines.put(None)

        def read_stderr():
            for line in process.stderr or ():
                stderr_lines.append(line)

        reader = threading.Thread(target=read_progress, daemon=True)
        stderr_reader = threading.Thread(target=read_stderr, daemon=True)
        reader.start()
        stderr_reader.start()
        logger.info(f"Download ({self.id}) Thumbnail injection via ffmpeg: 0% processed.")
        self.signals.progress.emit(self.item, [(TreeColumn.PROGRESS, "0%")])
        last_bucket = 0
        stream_closed = False
        try:
            while not stream_closed or process.poll() is None:
                if self._stop:
                    process.kill()
                    process.communicate()
                    return False
                try:
                    line = progress_lines.get(timeout=0.2)
                except queue.Empty:
                    continue
                if line is None:
                    stream_closed = True
                    continue
                if not duration or not line.startswith(("out_time_us=", "out_time_ms=")):
                    continue
                try:
                    elapsed_us = int(line.split("=", 1)[1])
                    bucket = min(100, int((elapsed_us / 1_000_000) / duration * 100) // 5 * 5)
                except (TypeError, ValueError, ZeroDivisionError):
                    continue
                if bucket <= last_bucket or bucket <= 0:
                    continue
                for crossed_bucket in range(last_bucket + 5, bucket + 1, 5):
                    logger.info(f"Download ({self.id}) Thumbnail injection via ffmpeg: {crossed_bucket}% processed.")
                    self.signals.progress.emit(self.item, [(TreeColumn.PROGRESS, f"{crossed_bucket}%")])
                last_bucket = bucket
            process.wait()
            reader.join(timeout=1)
            stderr_reader.join(timeout=1)
        finally:
            self._clear_active_process(process)
        if process.returncode != 0 or not temp_output.is_file() or not is_playable_video_file(self, temp_output):
            stderr = "".join(stderr_lines)
            if stderr:
                logger.warning(f"Download ({self.id}) Thumbnail injection ffmpeg failed: {stderr.strip()}")
            return False
        if last_bucket < 100:
            logger.info(f"Download ({self.id}) Thumbnail injection via ffmpeg: 100% processed.")
            self.signals.progress.emit(self.item, [(TreeColumn.PROGRESS, "100%")])
        os.replace(temp_output, video_path)
        self._last_saved_path = video_path
        if video_path not in self._created_files:
            self._created_files.append(video_path)
        return True
    finally:
        try:
            if temp_output.exists():
                temp_output.unlink()
        except Exception:
            pass

def apply_youtube_generated_thumbnail(worker, logger) -> None:
    self = worker
    if self._stop:
        return
    video_path = track_final_video_candidate(self)
    if not video_path:
        return
    mode = self.config.get("general", {}).get("youtube_thumbnail_option", "uploader")
    if mode != "community":
        return
    duration = probe_video_duration(self, video_path)
    if not duration or duration <= 0:
        return

    video_id = youtube_video_id(self.link)
    timestamp, used_random_fallback = dearrow_thumbnail_selection(self, video_id, duration)
    if timestamp is None:
        logger.info(f"Download ({self.id}) DeArrow: Usable community cover not found. Keeping original video thumbnail.")
        return
    if used_random_fallback:
        logger.info(f"Download ({self.id}) DeArrow: Usable community cover not found. Using random thumbnail as fallback.")
    timestamp = max(0.0, min(float(timestamp), max(0.0, duration - 0.1)))

    logger.info(f"Download ({self.id}) DeArrow: Fetching community thumbnail for timestamp {timestamp:.1f}s.")
    thumbnail_path = fetch_dearrow_thumbnail(self, video_id, timestamp, video_path)
    if not thumbnail_path:
        logger.info(f"Download ({self.id}) DeArrow: Usable community cover not found. Keeping original video thumbnail.")
        return
    logger.info(f"Download ({self.id}) DeArrow: Community thumbnail retrieved. Injecting via ffmpeg.")
    try:
        if embed_thumbnail_image(self, video_path, thumbnail_path, duration):
            track_final_video_candidate(self)
            logger.info(f"Download ({self.id}) Thumbnail image attached as MP4 cover via ffmpeg.")
        else:
            logger.warning(f"Download ({self.id}) Thumbnail embedding failed.")
    finally:
        try:
            thumbnail_path.unlink()
        except Exception:
            pass

