from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

from downloaders.filename import get_unique_path
from tool_paths import installed_or_system_tool


_VIDEO_SUFFIXES = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm"}
_NATIVE_COMPONENT_RE = re.compile(r"\.f\d+\.(?:m4v|mkv|mov|mp4|webm)$", re.IGNORECASE)
_ACCEPTED_H264_PROFILES = {"baseline", "constrained baseline", "main", "high"}


def _creation_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _probe_media(ffprobe: str, path: Path) -> dict | None:
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-show_streams",
                "-show_format",
                "-of", "json",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            creationflags=_creation_flags(),
            timeout=30,
        )
        if result.returncode != 0:
            return None
        return json.loads(result.stdout or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _frame_rate(stream: dict) -> float:
    value = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1"
    try:
        return float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError):
        return 0.0


def _main_stream(probe: dict, codec_type: str) -> dict | None:
    return next(
        (
            stream
            for stream in probe.get("streams", [])
            if stream.get("codec_type") == codec_type
            and not (stream.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )


def _compatibility_issues(path: Path, probe: dict | None) -> list[str]:
    if not probe:
        return ["media could not be inspected"]
    video = _main_stream(probe, "video")
    if not video:
        return ["video stream is missing"]

    issues = []
    if path.suffix.casefold() != ".mp4":
        issues.append("container is not MP4")
    if str(video.get("codec_name") or "").casefold() != "h264":
        issues.append(f"video codec is {video.get('codec_name') or 'unknown'}, not H.264")
    profile = str(video.get("profile") or "").casefold()
    if profile and profile not in _ACCEPTED_H264_PROFILES:
        issues.append(f"H.264 profile is {video.get('profile')}")
    if str(video.get("pix_fmt") or "").casefold() not in {"yuv420p", "yuvj420p"}:
        issues.append(f"pixel format is {video.get('pix_fmt') or 'unknown'}")
    if _frame_rate(video) > 60.01:
        issues.append("frame rate exceeds 60 fps")

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    max_width, max_height = ((1920, 1080) if width >= height else (1080, 1920))
    if width > max_width or height > max_height:
        issues.append("dimensions exceed the Twitter/X upload limit")

    audio = _main_stream(probe, "audio")
    if audio:
        if str(audio.get("codec_name") or "").casefold() != "aac":
            issues.append(f"audio codec is {audio.get('codec_name') or 'unknown'}, not AAC")
        profile = str(audio.get("profile") or "").casefold()
        if profile and profile != "lc":
            issues.append(f"AAC profile is {audio.get('profile')}")
        if int(audio.get("channels") or 0) > 2:
            issues.append("audio has more than two channels")
    return issues


def _scaled_dimensions(video: dict) -> tuple[int, int] | None:
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if width <= 0 or height <= 0:
        return None
    max_width, max_height = ((1920, 1080) if width >= height else (1080, 1920))
    ratio = min(1.0, max_width / width, max_height / height)
    if ratio >= 1.0:
        return None
    return max(2, int(width * ratio) // 2 * 2), max(2, int(height * ratio) // 2 * 2)


def _replacement_path(path: Path) -> Path:
    if path.suffix.casefold() == ".mp4":
        return path
    return get_unique_path(path.parent, f"{path.stem}.mp4")


def _replace_worker_path(worker, source: Path, replacement: Path) -> None:
    worker._created_files = list(dict.fromkeys(
        replacement if Path(path) == source else Path(path)
        for path in worker._created_files
    ))
    if worker._last_saved_path and Path(worker._last_saved_path) == source:
        worker._last_saved_path = replacement


def _repair_file(worker, logger, ffmpeg: str, ffprobe: str, path: Path, probe: dict, issues: list[str]) -> bool:
    video = _main_stream(probe, "video") or {}
    audio = _main_stream(probe, "audio")
    subtitles = [stream for stream in probe.get("streams", []) if stream.get("codec_type") == "subtitle"]
    attached_pictures = [
        stream
        for stream in probe.get("streams", [])
        if stream.get("codec_type") == "video"
        and (stream.get("disposition") or {}).get("attached_pic")
    ]
    target = _replacement_path(path)
    temporary = target.with_name(f".{target.stem}.rbd-twitter-compatible.tmp.mp4")
    temporary.unlink(missing_ok=True)

    video_compatible = not any(
        marker in issue
        for issue in issues
        for marker in ("video codec", "H.264 profile", "pixel format", "frame rate", "dimensions")
    )
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-i", str(path),
        "-map", f"0:{video.get('index', 0)}",
    ]
    if audio:
        command += ["-map", f"0:{audio.get('index')}"]
    for subtitle in subtitles:
        command += ["-map", f"0:{subtitle.get('index')}"]
    for picture in attached_pictures:
        command += ["-map", f"0:{picture.get('index')}"]

    if video_compatible:
        command += ["-c:v:0", "copy"]
    else:
        filters = []
        if _frame_rate(video) > 60.01:
            filters.append("fps=60")
        if dimensions := _scaled_dimensions(video):
            filters.append(f"scale={dimensions[0]}:{dimensions[1]}:flags=lanczos")
        command += [
            "-c:v:0", "libx264",
            "-preset", "medium",
            "-crf", "20",
            "-pix_fmt", "yuv420p",
        ]
        if filters:
            command += ["-filter:v:0", ",".join(filters)]

    if audio:
        command += ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", "160k", "-ac", "2"]
    if subtitles:
        command += ["-c:s", "mov_text"]
    for index, _picture in enumerate(attached_pictures, start=1):
        command += [f"-c:v:{index}", "copy", f"-disposition:v:{index}", "attached_pic"]
    command += [
        "-map_metadata", "0",
        "-map_chapters", "-1",
        "-movflags", "+faststart",
        str(temporary),
    ]

    logger.info(
        f"Download ({worker.id}) Twitter/X compatibility repair: "
        f"{'; '.join(issues)}. Converting {path.name} to H.264/AAC MP4."
    )
    try:
        result = worker._run_tracked_process(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            creationflags=_creation_flags(),
        )
        repaired_probe = _probe_media(ffprobe, temporary)
        remaining = _compatibility_issues(temporary, repaired_probe)
        if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size < 1024 or remaining:
            detail = (result.stderr or "FFmpeg produced no valid output").strip()[-300:]
            logger.warning(
                f"Download ({worker.id}) Twitter/X compatibility repair failed safely; "
                f"original retained: {detail}"
            )
            return False
        os.replace(temporary, target)
        if target != path:
            path.unlink(missing_ok=True)
        _replace_worker_path(worker, path, target)
        logger.info(
            f"Download ({worker.id}) Twitter/X compatibility repair complete: {target.name}"
        )
        return True
    except Exception as exc:
        if not worker._stop:
            logger.warning(
                f"Download ({worker.id}) Twitter/X compatibility repair failed safely; "
                f"original retained: {exc!r}"
            )
        return False
    finally:
        temporary.unlink(missing_ok=True)


def ensure_youtube_twitter_compatibility(worker, logger) -> None:
    ffmpeg = installed_or_system_tool("ffmpeg")
    ffprobe = installed_or_system_tool("ffprobe")
    if not ffmpeg or not ffprobe:
        logger.warning(
            f"Download ({worker.id}) Twitter/X compatibility check skipped: FFmpeg or FFprobe unavailable."
        )
        return

    candidates = list(dict.fromkeys(
        Path(path)
        for path in [*worker._created_files, worker._last_saved_path]
        if path
        and Path(path).is_file()
        and Path(path).suffix.casefold() in _VIDEO_SUFFIXES
        and not _NATIVE_COMPONENT_RE.search(Path(path).name)
    ))
    for path in candidates:
        if worker._stop:
            return
        probe = _probe_media(ffprobe, path)
        issues = _compatibility_issues(path, probe)
        if issues:
            _repair_file(worker, logger, ffmpeg, ffprobe, path, probe or {}, issues)

