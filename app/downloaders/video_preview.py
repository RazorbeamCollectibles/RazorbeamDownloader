from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import uuid
import json
from pathlib import Path
from urllib.parse import urlparse

from downloaders.youtube_thumbnail import final_video_candidate, is_playable_video_file, probe_video_duration
from tool_paths import installed_or_system_tool
from utils import TreeColumn


VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov"}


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
                "-ss",
                f"{max(0.0, timestamp):.3f}",
                "-i",
                str(video_path),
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


def _video_dimensions(video_path: Path) -> tuple[int, int] | None:
    ffprobe_exe = installed_or_system_tool("ffprobe")
    if not ffprobe_exe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe_exe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=p=0:s=x",
                str(video_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=20,
        )
        if result.returncode != 0:
            return None
        width_text, height_text = (result.stdout or "").strip().split("x", 1)
        width, height = int(width_text), int(height_text)
        if width > 0 and height > 0:
            return width, height
    except Exception:
        return None
    return None


def _video_frame_rate(video_path: Path) -> str | None:
    ffprobe_exe = installed_or_system_tool("ffprobe")
    if not ffprobe_exe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe_exe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=avg_frame_rate,r_frame_rate",
                "-of",
                "json",
                str(video_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=20,
        )
        if result.returncode != 0:
            return None
        payload = json.loads(result.stdout or "{}")
        stream = (payload.get("streams") or [{}])[0]
        candidates = [
            stream.get("avg_frame_rate"),
            stream.get("r_frame_rate"),
        ]
        for candidate in candidates:
            if not isinstance(candidate, str):
                continue
            candidate = candidate.strip()
            if not candidate or candidate in {"0/0", "N/A"}:
                continue
            if re.fullmatch(r"\d+(?:/\d+)?(?:\.\d+)?", candidate) and _sane_frame_rate(candidate):
                return candidate
    except Exception:
        return None
    return None


def _sane_frame_rate(frame_rate: str | None) -> bool:
    value = _frame_rate_value(frame_rate)
    return value is not None and 1.0 <= value <= 120.0


def _frame_rate_value(frame_rate: str | None) -> float | None:
    if not frame_rate:
        return None
    try:
        if "/" in frame_rate:
            numerator, denominator = frame_rate.split("/", 1)
            value = float(numerator) / float(denominator)
        else:
            value = float(frame_rate)
        if value > 0:
            return value
    except Exception:
        return None
    return None


def _video_bitrate(video_path: Path) -> int | None:
    ffprobe_exe = installed_or_system_tool("ffprobe")
    if not ffprobe_exe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe_exe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=bit_rate",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            timeout=20,
        )
        if result.returncode != 0:
            return None
        value = int((result.stdout or "").strip() or 0)
        return value if value > 0 else None
    except Exception:
        return None


def _is_twitter_link(link: str) -> bool:
    try:
        host = urlparse(link).netloc.lower()
    except Exception:
        return False
    if host.startswith("www."):
        host = host[4:]
    return host in {"x.com", "twitter.com", "mobile.twitter.com", "t.co"}


def _replace_first_preview_frame(worker, logger, video_path: Path, frame_path: Path, duration: float, source_timestamp: float) -> bool:
    ffmpeg_exe = installed_or_system_tool("ffmpeg")
    if not ffmpeg_exe:
        return False
    dimensions = _video_dimensions(video_path)
    if not dimensions:
        logger.info(f"Download ({worker.id}) Preview frame replacement skipped: could not read video dimensions.")
        return False
    width, height = dimensions
    temp_output = video_path.with_name(f"{video_path.stem}.preview-replace-temp{video_path.suffix}")
    frame_rate = _video_frame_rate(video_path)
    frame_rate_value = _frame_rate_value(frame_rate)
    still_seconds = max(1.0 / frame_rate_value, 0.001) if frame_rate_value else 0.04
    bitrate = _video_bitrate(video_path)
    fps_filter = f",fps={frame_rate}" if frame_rate else ""
    filter_complex = (
        f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p{fps_filter}[still];"
        f"[1:v]trim=start={still_seconds:.6f},scale={width}:{height},setsar=1,"
        f"format=yuv420p{fps_filter},setpts=PTS-STARTPTS[main];"
        "[still][main]concat=n=2:v=1:a=0[v]"
    )
    command = [
        ffmpeg_exe,
        "-y",
        "-loglevel",
        "error",
        "-progress",
        "pipe:1",
        "-nostats",
        "-loop",
        "1",
        "-t",
        f"{still_seconds:.2f}",
        "-i",
        str(frame_path),
        "-i",
        str(video_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[v]",
        "-map",
        "1:a?",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
    ]
    if bitrate:
        command.extend(["-b:v", str(bitrate), "-maxrate", str(bitrate), "-bufsize", str(max(bitrate * 2, 1))])
    else:
        command.extend(["-crf", "18"])
    command.extend([
        "-c:a",
        "copy",
        "-movflags",
        "+faststart",
        str(temp_output),
    ])
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    worker._set_active_process(process)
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
    fps_suffix = f" Source framerate: {frame_rate}." if frame_rate else ""
    bitrate_suffix = f" Target bitrate: {bitrate}." if bitrate else ""
    logger.info(
        f"Download ({worker.id}) Preview frame: replacing first frame with frame from {source_timestamp:.1f}s "
        f"via ffmpeg.{fps_suffix}{bitrate_suffix}"
    )
    if width * height >= 3840 * 2160:
        logger.info("ALERT: 4K video file! This might take some time...")
    last_bucket = 0
    stream_closed = False
    expected_duration = max(duration, 0.1)
    try:
        while not stream_closed or process.poll() is None:
            if worker._stop:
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
            if not line.startswith(("out_time_us=", "out_time_ms=")):
                continue
            try:
                elapsed_us = int(line.split("=", 1)[1])
                bucket = min(100, int((elapsed_us / 1_000_000) / expected_duration * 100) // 5 * 5)
            except (TypeError, ValueError, ZeroDivisionError):
                continue
            if bucket <= last_bucket or bucket <= 0:
                continue
            for crossed_bucket in range(last_bucket + 5, bucket + 1, 5):
                logger.info(f"Download ({worker.id}) Preview frame replacement via ffmpeg: {crossed_bucket}% processed.")
                worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, f"{crossed_bucket}%")])
            last_bucket = bucket
        process.wait()
        reader.join(timeout=1)
        stderr_reader.join(timeout=1)
    finally:
        worker._clear_active_process(process)
    if process.returncode != 0 or not temp_output.is_file() or not is_playable_video_file(worker, temp_output):
        stderr = "".join(stderr_lines).strip()
        if stderr:
            logger.warning(f"Download ({worker.id}) Preview frame replacement failed: {stderr}")
        try:
            temp_output.unlink(missing_ok=True)
        except Exception:
            pass
        return False
    if last_bucket < 100:
        logger.info(f"Download ({worker.id}) Preview frame replacement via ffmpeg: 100% processed.")
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "100%")])
    verify_frame = _extract_frame(worker, temp_output, 0.0, "preview-verify", logger)
    try:
        if verify_frame and _frame_is_black(verify_frame):
            logger.warning(f"Download ({worker.id}) Preview frame replacement finished, but first frame still appears black.")
            try:
                temp_output.unlink(missing_ok=True)
            except Exception:
                pass
            return False
    finally:
        try:
            if verify_frame:
                verify_frame.unlink(missing_ok=True)
        except Exception:
            pass
    os.replace(temp_output, video_path)
    worker._last_saved_path = video_path
    if video_path not in worker._created_files:
        worker._created_files.append(video_path)
    logger.info(f"Download ({worker.id}) Preview frame replacement complete.")
    return True


def fix_black_first_frame(worker, logger) -> None:
    if worker._stop:
        return
    video_path = final_video_candidate(worker)
    if not video_path or video_path.suffix.lower() not in VIDEO_SUFFIXES:
        logger.info(f"Download ({worker.id}) Preview frame check skipped: no supported final video file found.")
        return
    logger.info(f"Download ({worker.id}) Preview frame check started for {video_path.name}.")
    duration = probe_video_duration(worker, video_path)
    if not duration or duration <= 1:
        logger.info(f"Download ({worker.id}) Preview frame check skipped: video duration unavailable or too short.")
        return
    frame_path = None
    try:
        if not _is_twitter_link(getattr(worker, "link", "")):
            return
        logger.info(f"Download ({worker.id}) Preview frame check: Twitter/X video detected.")
        source_timestamp = 1.0
        frame_path = _extract_frame(worker, video_path, source_timestamp, "preview-time", logger)
        if not frame_path:
            logger.info(f"Download ({worker.id}) Preview frame: 1.0s extraction failed; trying nearby timestamp fallback.")
            for fallback_timestamp in (0.5, 1.5, 2.0):
                frame_path = _extract_frame(worker, video_path, fallback_timestamp, "preview-time", logger)
                if frame_path:
                    source_timestamp = fallback_timestamp
                    logger.info(f"Download ({worker.id}) Preview frame: using timestamp fallback at {fallback_timestamp:.1f}s.")
                    break
        if not frame_path:
            logger.info(f"Download ({worker.id}) Preview frame replacement skipped: could not extract a non-black timestamp fallback.")
            return
        _replace_first_preview_frame(worker, logger, video_path, frame_path, duration, source_timestamp)
        return
    finally:
        try:
            if frame_path:
                frame_path.unlink(missing_ok=True)
        except Exception:
            pass
