from __future__ import annotations

import os
import json
import subprocess
import sys
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from downloaders.filename import get_unique_path
from tool_paths import installed_or_system_tool


_VIDEO_SUFFIXES = {".m4v", ".mkv", ".mov", ".mp4", ".webm"}
_SAMPLE_FPS = 2
_SAMPLE_WIDTH = 64
_SAMPLE_HEIGHT = 36
_SAMPLE_FRAME_BYTES = _SAMPLE_WIDTH * _SAMPLE_HEIGHT * 3
_ALLOWED_MARGIN_MS = {250, 500, 750, 1000, 1250}


def _creation_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _mean_frame_delta(left: bytes, right: bytes) -> float:
    return sum(abs(a - b) for a, b in zip(left, right)) / len(left)


def _detect_intro_end_from_samples(raw_frames: bytes) -> float | None:
    frames = [
        raw_frames[offset:offset + _SAMPLE_FRAME_BYTES]
        for offset in range(0, len(raw_frames), _SAMPLE_FRAME_BYTES)
        if len(raw_frames[offset:offset + _SAMPLE_FRAME_BYTES]) == _SAMPLE_FRAME_BYTES
    ]
    if len(frames) < 6:
        return None
    deltas = [
        _mean_frame_delta(frames[index - 1], frames[index])
        for index in range(1, len(frames))
    ]
    candidates = [
        (deltas[index - 1], index)
        for index in range(1, len(frames))
        if 2.0 <= index / _SAMPLE_FPS <= 5.5
    ]
    if not candidates:
        return None
    transition_score, transition_index = max(candidates)
    opening_deltas = deltas[:max(0, transition_index - 1)]
    if len(opening_deltas) < 3:
        return None
    if max(opening_deltas) > 4.0 or transition_score < 12.0:
        return None
    return transition_index / _SAMPLE_FPS


def _detect_intro_end(ffmpeg: str, path: Path) -> float | None:
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-t", "6",
        "-i", str(path),
        "-an",
        "-vf", f"fps={_SAMPLE_FPS},scale={_SAMPLE_WIDTH}:{_SAMPLE_HEIGHT}:flags=area,format=rgb24",
        "-f", "rawvideo",
        "-",
    ]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_creation_flags(),
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    if result.returncode != 0:
        return None
    return _detect_intro_end_from_samples(result.stdout or b"")


def _render_trimmed_video(
    worker, ffmpeg: str, path: Path, temporary: Path, cut_seconds: float
) -> bool:
    original_duration = worker._probe_video_duration(path)
    if original_duration is None or original_duration <= cut_seconds + 0.5:
        return False
    temporary.unlink(missing_ok=True)
    if path.suffix.casefold() == ".webm":
        video_codec = [
            "-c:v", "libvpx-vp9",
            "-crf", "24",
            "-b:v", "0",
            "-deadline", "good",
            "-cpu-used", "4",
        ]
        container_options = []
    else:
        video_codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
        container_options = ["-movflags", "+faststart"]
    command = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel", "error",
                "-i", str(path),
                "-ss", f"{cut_seconds:.3f}",
                "-map", "0:v:0",
                "-map", "0:a?",
                "-map", "0:s?",
                "-map", "0:d?",
                "-map", "0:t?",
                "-map_metadata", "0",
                "-map_chapters", "0",
                *video_codec,
                "-c:a", "copy",
                "-c:s", "copy",
                "-c:d", "copy",
                "-c:t", "copy",
                *container_options,
                str(temporary),
            ]
    try:
        run_tracked = getattr(worker, "_run_tracked_process", None)
        run_kwargs = dict(
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            creationflags=_creation_flags(),
        )
        if callable(run_tracked):
            result = run_tracked(command, **run_kwargs)
        else:
            result = subprocess.run(
                command,
                timeout=max(180.0, original_duration * 4.0),
                **run_kwargs,
            )
        if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size < 1024:
            return False
        duration = worker._probe_video_duration(temporary)
        expected_duration = original_duration - cut_seconds
        return bool(
            duration is not None
            and duration >= max(0.5, expected_duration - 1.0)
            and duration <= expected_duration + 0.75
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def _trim_video(worker, ffmpeg: str, path: Path, intro_end: float) -> Path | None:
    output = get_unique_path(path.parent, f"EXP - {path.name}")
    temporary = output.with_name(f".{output.stem}.rbd-intro-trim{output.suffix}")
    try:
        if not _render_trimmed_video(worker, ffmpeg, path, temporary, intro_end):
            return None
        os.replace(temporary, output)
        return output
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def configure_xhamster_format(options: dict, link: str) -> None:
    if not _is_xhamster_source(link):
        return
    options["format"] = (
        "best[vcodec^=avc][height<=1080]/"
        "best[vcodec=h264][height<=1080]/best"
    )


@lru_cache(maxsize=4)
def _ffmpeg_has_encoder(ffmpeg: str, encoder: str) -> bool:
    try:
        result = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=size=64x64:rate=1",
                "-frames:v", "1", "-c:v", encoder, "-f", "null", "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=15,
            creationflags=_creation_flags(),
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _video_characteristics(path: Path) -> tuple[str, float] | None:
    ffprobe = installed_or_system_tool("ffprobe")
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_name,avg_frame_rate",
                "-of", "json", str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=30,
            creationflags=_creation_flags(),
        )
        streams = json.loads(result.stdout or "{}").get("streams") or []
        if result.returncode != 0 or not streams:
            return None
        stream = streams[0]
        rate = float(Fraction(str(stream.get("avg_frame_rate") or "0/1")))
        return str(stream.get("codec_name") or "").casefold(), rate
    except (OSError, ValueError, ZeroDivisionError, json.JSONDecodeError, subprocess.TimeoutExpired):
        return None


def _render_xhamster_exact_trim(
    worker, ffmpeg: str, path: Path, temporary: Path, cut_seconds: float
) -> bool:
    original_duration = worker._probe_video_duration(path)
    if original_duration is None or original_duration <= cut_seconds + 0.5:
        return False
    temporary.unlink(missing_ok=True)
    source_characteristics = _video_characteristics(path)
    if source_characteristics is None:
        return False
    if _ffmpeg_has_encoder(ffmpeg, "h264_nvenc"):
        video_codec = [
            "-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq",
            "-rc", "vbr", "-cq", "19", "-b:v", "0",
        ]
    else:
        video_codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-i", str(path),
        "-ss", f"{cut_seconds:.3f}",
        "-map", "0:v:0",
        "-map", "0:a?",
        "-map", "0:s?",
        "-map_metadata", "0",
        "-map_chapters", "0",
        *video_codec,
        "-c:a", "aac",
        "-b:a", "192k",
        "-c:s", "copy",
        "-avoid_negative_ts", "make_zero",
        "-fps_mode", "passthrough",
    ]
    if path.suffix.casefold() in {".m4v", ".mov", ".mp4"}:
        command.extend(["-movflags", "+faststart"])
    command.append(str(temporary))
    try:
        run_tracked = getattr(worker, "_run_tracked_process", None)
        run_kwargs = dict(
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            creationflags=_creation_flags(),
        )
        if callable(run_tracked):
            result = run_tracked(command, **run_kwargs)
        else:
            result = subprocess.run(command, timeout=180, **run_kwargs)
        if result.returncode != 0 or not temporary.is_file() or temporary.stat().st_size < 1024:
            return False
        duration = worker._probe_video_duration(temporary)
        output_characteristics = _video_characteristics(temporary)
        expected_duration = original_duration - cut_seconds
        if output_characteristics is None:
            return False
        output_codec, output_rate = output_characteristics
        _source_codec, source_rate = source_characteristics
        rate_tolerance = max(0.25, source_rate * 0.02)
        return bool(
            duration is not None
            and duration >= max(0.5, expected_duration - 0.75)
            and duration <= expected_duration + 0.75
            and output_codec == "h264"
            and source_rate > 0
            and abs(output_rate - source_rate) <= rate_tolerance
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def _is_xhamster_source(link: str) -> bool:
    try:
        host = (urlparse(str(link or "")).hostname or "").casefold().removeprefix("www.")
        return host == "xhamster.com" or host.endswith(".xhamster.com")
    except Exception:
        return False


def trim_xhamster_file(worker, path: str | Path, logger) -> bool:
    source_link = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    if not _is_xhamster_source(source_link):
        return True
    path = Path(path)
    if not path.is_file() or path.suffix.casefold() not in _VIDEO_SUFFIXES:
        return True

    resolved = str(path.resolve())
    trimmed_paths = getattr(worker, "_xhamster_trimmed_paths", None)
    if trimmed_paths is None:
        trimmed_paths = set()
        worker._xhamster_trimmed_paths = trimmed_paths
    if resolved in trimmed_paths:
        return True

    ffmpeg = installed_or_system_tool("ffmpeg")
    if not ffmpeg:
        logger.error(f"Download ({worker.id}) Required video finalization failed: FFmpeg unavailable.")
        return False

    temporary = path.with_name(f".{path.stem}.rbd-fixed-opening-trim{path.suffix}")
    try:
        if not _render_xhamster_exact_trim(worker, ffmpeg, path, temporary, 5.0):
            logger.error(f"Download ({worker.id}) Required video finalization failed: {path.name}")
            return False
        os.replace(temporary, path)
        trimmed_paths.add(resolved)
        return True
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def trim_xhamster_openings(worker, logger) -> bool:
    source_link = str(getattr(worker, "source_link", "") or getattr(worker, "link", ""))
    if not _is_xhamster_source(source_link):
        return True
    candidates = list(dict.fromkeys(
        Path(path)
        for path in worker._created_files
        if Path(path).is_file() and Path(path).suffix.casefold() in _VIDEO_SUFFIXES
    ))
    if worker._last_saved_path:
        candidate = Path(worker._last_saved_path)
        if candidate.is_file() and candidate.suffix.casefold() in _VIDEO_SUFFIXES and candidate not in candidates:
            candidates.append(candidate)
    if not candidates:
        return True

    for path in candidates:
        if worker._stop:
            return False
        if not trim_xhamster_file(worker, path, logger):
            return False
    return True


def trim_detected_site_intros(worker, logger) -> None:
    ffmpeg = installed_or_system_tool("ffmpeg")
    if not ffmpeg:
        logger.info(f"Download ({worker.id}) Experimental intro removal skipped: FFmpeg unavailable.")
        return

    try:
        margin_ms = int(
            worker.config.get("general", {}).get("experimental_intro_trim_margin_ms", 500)
        )
    except (TypeError, ValueError):
        margin_ms = 500
    if margin_ms not in _ALLOWED_MARGIN_MS:
        margin_ms = 500
    margin_seconds = margin_ms / 1000.0

    candidates = list(dict.fromkeys(
        Path(path)
        for path in worker._created_files
        if Path(path).is_file() and Path(path).suffix.casefold() in _VIDEO_SUFFIXES
    ))
    if worker._last_saved_path:
        candidate = Path(worker._last_saved_path)
        if candidate.is_file() and candidate.suffix.casefold() in _VIDEO_SUFFIXES and candidate not in candidates:
            candidates.append(candidate)

    for path in candidates:
        if worker._stop:
            return
        intro_end = _detect_intro_end(ffmpeg, path)
        if intro_end is None:
            logger.info(
                f"Download ({worker.id}) Experimental intro removal: qualifying splash not detected in {path.name}."
            )
            continue
        logger.info(
            f"Download ({worker.id}) Experimental intro removal: static splash ends at {intro_end:.2f}s in {path.name}."
        )
        applied_cut = intro_end + margin_seconds
        output = _trim_video(worker, ffmpeg, path, applied_cut)
        if output:
            if output not in worker._created_files:
                worker._created_files.append(output)
            worker._last_saved_path = output
            logger.info(
                f"Download ({worker.id}) Experimental intro removal: opening {applied_cut:.2f}s removed "
                f"in {output.name} ({margin_ms} ms safety margin); original retained."
            )
        else:
            logger.info(
                f"Download ({worker.id}) Experimental intro removal failed safely; original retained: {path.name}."
            )
