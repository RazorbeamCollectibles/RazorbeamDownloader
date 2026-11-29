from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from downloaders.youtube_thumbnail import final_video_candidate, is_playable_video_file
from tool_paths import installed_or_system_tool
from utils import ItemRoles


VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov"}


def _install_preview_output(worker, logger, temp_output: Path, video_path: Path) -> bool:
    last_error = None
    for attempt in range(4):
        try:
            os.replace(temp_output, video_path)
            return True
        except PermissionError as exc:
            last_error = exc
            if attempt < 3 and not worker._stop:
                time.sleep(0.25)
                continue
            break
        except OSError as exc:
            last_error = exc
            break

    if isinstance(last_error, PermissionError):
        worker.signals.progress.emit(worker.item, [(
            ItemRoles.PreviewReplacementRole,
            {"temporary": str(temp_output), "target": str(video_path)},
        )])
        logger.info(
            f"Download ({worker.id}) Preview frame replacement paused because the video is open "
            "in another program; original file kept. Close the video, then right-click this entry "
            "in the Downloads tab and choose Continue preview replacement."
        )
    else:
        try:
            temp_output.unlink(missing_ok=True)
        except OSError:
            pass
        logger.warning(
            f"Download ({worker.id}) Preview frame replacement could not be installed; "
            f"original file kept: {last_error}"
        )
    return False


def _scratch_frame_path(suffix: str) -> Path:
    return Path(tempfile.gettempdir()) / f"rbd-preview-{uuid.uuid4().hex}.{suffix}.jpg"


def _frame_darkness(frame_path: Path) -> tuple[float, int] | None:
    try:
        from PIL import Image, ImageStat

        with Image.open(frame_path) as image:
            gray = image.convert("L")
            stat = ImageStat.Stat(gray)
            extrema = gray.getextrema()
        return float(stat.mean[0]), int(extrema[1])
    except Exception:
        return None


def _frame_is_black(frame_path: Path) -> bool:
    darkness = _frame_darkness(frame_path)
    if darkness is None:
        return False
    mean, max_value = darkness
    return mean <= 16.0 and max_value <= 70


def _extract_frame(worker, video_path: Path, timestamp: float, suffix: str, logger=None) -> Path | None:
    ffmpeg_exe = installed_or_system_tool("ffmpeg")
    if not ffmpeg_exe:
        return None
    frame_path = _scratch_frame_path(suffix)
    stderr_text = ""
    try:
        result = worker._run_tracked_process(
            [
                ffmpeg_exe,
                "-y",
                "-loglevel",
                "error",
                "-threads",
                str(min(8, os.cpu_count() or 4)),
                "-ss",
                f"{max(0.0, timestamp):.3f}",
                "-i",
                str(video_path),
                "-map",
                "0:V:0",
                "-an",
                "-sn",
                "-dn",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(frame_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        stderr_text = (getattr(result, "stderr", "") or "").strip()
        if result.returncode == 0 and frame_path.is_file():
            return frame_path
        if logger:
            reason = stderr_text[:500] if stderr_text else "no stderr"
            logger.info(
                f"Download ({worker.id}) Preview frame extraction failed at {timestamp:.1f}s: {reason}"
            )
    except Exception as exc:
        if logger:
            logger.info(f"Download ({worker.id}) Preview frame extraction crashed at {timestamp:.3f}s: {exc!r}")
    try:
        frame_path.unlink(missing_ok=True)
    except Exception:
        pass
    return None


def _is_twitter_link(link: str) -> bool:
    try:
        host = urlparse(link).netloc.lower()
    except Exception:
        return False
    if host.startswith("www."):
        host = host[4:]
    return host in {"x.com", "twitter.com", "mobile.twitter.com", "t.co"}


def attach_twitter_preview_cover(worker, logger) -> bool:
    if worker._stop:
        return False
    video_path = final_video_candidate(worker)
    if not video_path or video_path.suffix.lower() not in VIDEO_SUFFIXES:
        return False
    if not _is_twitter_link(getattr(worker, "link", "")):
        return False

    frame_path = None
    source_timestamp = 1.0
    try:
        for timestamp in (1.0, 2.0, 3.0):
            candidate = _extract_frame(worker, video_path, timestamp, "twitter-cover", logger)
            if not candidate:
                continue
            if frame_path:
                frame_path.unlink(missing_ok=True)
            frame_path = candidate
            source_timestamp = timestamp
            if not _frame_is_black(candidate):
                break
        if not frame_path:
            logger.info(f"Download ({worker.id}) Twitter thumbnail: early cover frame unavailable; keeping original file.")
            return False

        ffmpeg_exe = installed_or_system_tool("ffmpeg")
        if not ffmpeg_exe:
            return False
        temp_output = video_path.with_name(f"{video_path.stem}.preview-cover-temp{video_path.suffix}")
        command = [
            ffmpeg_exe,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-i",
            str(frame_path),
            "-map",
            "0:V:0",
            "-map",
            "0:a?",
            "-map",
            "0:s?",
            "-map",
            "1:v:0",
            "-map_metadata",
            "0",
            "-map_chapters",
            "0",
            "-c",
            "copy",
            "-disposition:v:0",
            "default",
            "-disposition:v:1",
            "attached_pic",
            "-metadata:s:v:1",
            "title=Razorbeam early preview",
            "-movflags",
            "+faststart",
            str(temp_output),
        ]
        logger.info(
            f"Download ({worker.id}) Twitter thumbnail: attaching cover from {source_timestamp:.1f}s "
            "without re-encoding video."
        )
        result = worker._run_tracked_process(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if worker._stop:
            temp_output.unlink(missing_ok=True)
            return False
        if result.returncode != 0 or not temp_output.is_file() or not is_playable_video_file(worker, temp_output):
            reason = (getattr(result, "stderr", "") or "").strip()
            temp_output.unlink(missing_ok=True)
            if reason:
                logger.warning(f"Download ({worker.id}) Twitter thumbnail cover failed: {reason[:500]}")
            return False
        if not _install_preview_output(worker, logger, temp_output, video_path):
            return False
        worker._last_saved_path = video_path
        if video_path not in worker._created_files:
            worker._created_files.append(video_path)
        logger.info(f"Download ({worker.id}) Twitter thumbnail: early cover attached.")
        return True
    finally:
        if frame_path:
            frame_path.unlink(missing_ok=True)
