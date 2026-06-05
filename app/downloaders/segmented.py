from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cancellation_runtime import sleep_interruptibly
from downloaders.filename import get_unique_path
from http_client import chrome_html_headers, chrome_session, curl_requests
from tool_paths import tool_or_name
from utils import TreeColumn


def _yt_dlp():
    import yt_dlp

    return yt_dlp


def download_segmented_site(worker, logger):
    self = worker
    try:
        requests = curl_requests()
        from concurrent.futures import ThreadPoolExecutor
    except Exception as e:
        logger.error(f"Download ({self.id}) curl_cffi is required for Segmented site downloads: {e}")
        self.signals.progress.emit(self.item, [
            (TreeColumn.STATUS, "❌"),
            (TreeColumn.SPEED, "-"),
        ])
        self.signals.finished.emit(self.id)
        return

    movie_url = self.link.strip()
    movie_name = movie_url.rstrip('/').split('/')[-1]

    self.signals.progress.emit(self.item, [
        (TreeColumn.TITLE, f"Connecting to Segmented site..."),
        (TreeColumn.STATUS, "⏳"),
    ])

    headers = chrome_html_headers(movie_url)
    session = chrome_session()

    # 1. Fetch movie page HTML
    try:
        r = session.get(movie_url, headers=headers, verify=False, timeout=15)
        if r.status_code != 200:
            raise Exception(f"HTTP status code {r.status_code}")
        movie_html = r.text
    except Exception as e:
        logger.error(f"Download ({self.id}) Failed to fetch Segmented site page: {e}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        self.signals.finished.emit(self.id)
        return

    # 2. Extract UUID
    match_uuid_pattern = r'm3u8\|([a-f0-9\|]+)\|com\|surrit\|https\|video'
    match = re.search(match_uuid_pattern, movie_html)
    if not match:
        logger.error(f"Download ({self.id}) Could not find video playlist UUID in Segmented site page.")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        self.signals.finished.emit(self.id)
        return

    result = match.group(1)
    resule_str_list = result.split("|")
    uuid = "-".join(resule_str_list[::-1])
    logger.info(f"Download ({self.id}) Found UUID: {uuid}")

    # 3. Extract title & date
    movie_title = "Unknown"
    title_match = re.search(r'<title>(.*?)</title>', movie_html, re.DOTALL)
    if title_match:
        movie_title = html.unescape(title_match.group(1).strip())
        if movie_title.endswith(" - Segmented site.com"):
            movie_title = movie_title[:-13].strip()
        elif movie_title.endswith(" - Segmented site"):
            movie_title = movie_title[:-9].strip()
        # Clean title for filename usage
        for char in r'<>:"/\|?*':
            movie_title = movie_title.replace(char, '_')

    use_today_date = self.config["general"].get("use_today_date", True)
    date_format = self.config["general"].get("date_format", 0)
    if date_format == 2:
        date_str = None
    elif use_today_date:
        import datetime
        date_str = datetime.date.today().strftime("%Y-%m-%d")
    else:
        # Extract release date from HTML
        date_match = re.search(r'(?:Release Date|發行日期|発売日).*?(\d{4}-\d{2}-\d{2})', movie_html, re.IGNORECASE)
        date_str = date_match.group(1) if date_match else None

    # Build custom filename base
    fn_format = self.config["general"].get("filename_format", 0)

    if fn_format == 0:
        core = movie_name
    elif fn_format == 1:
        core = movie_title
    elif fn_format == 2:
        core = f"{movie_name} - {movie_title}"
    else:
        core = f"{movie_title} - {movie_name}"

    if date_str:
        if date_format == 0:
            core = f"{core} - {date_str}"
        elif date_format == 1:
            core = f"{date_str} - {core}"

    # Clean trailing and leading spaces
    core = core.strip()

    # Enforce Windows path length limits gracefully
    if len(core) > 200:
        core = core[:200]

    final_filename = f"{core}.mp4"
    final_output_path = get_unique_path(Path(self.path), final_filename)

    # Set clean Title in GUI
    self.signals.progress.emit(self.item, [(TreeColumn.TITLE, movie_title)])

    # 4. Fetch playlist.m3u8 to get resolutions
    playlist_url = f"https://surrit.com/{uuid}/playlist.m3u8"
    try:
        r_plist = session.get(playlist_url, headers=headers, verify=False, timeout=10)
        if r_plist.status_code != 200:
            raise Exception(f"HTTP status code {r_plist.status_code}")
        playlist = r_plist.text
    except Exception as e:
        logger.error(f"Download ({self.id}) Failed to fetch playlist: {e}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        self.signals.finished.emit(self.id)
        return

    # Parse resolutions
    RESOLUTION_PATTERN = r'RESOLUTION=(\d+)x(\d+)'
    matches = re.findall(RESOLUTION_PATTERN, playlist)
    quality_map = {}
    quality_list = []
    for m in matches:
        quality_map[m[1]] = m[0]
        quality_list.append(m[1])

    if not quality_list:
        logger.error(f"Download ({self.id}) No resolutions found in playlist.")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        self.signals.finished.emit(self.id)
        return

    # Find resolution
    pref_quality = self.config["general"].get("quality", None)
    if pref_quality and str(pref_quality).isdigit():
        closest = min(quality_list, key=lambda x: abs(int(x) - int(pref_quality)))
        resolution = f"{closest}p"
        res_val = closest
    else:
        resolution = f"{quality_list[-1]}p"
        res_val = quality_list[-1]

    # Get m3u8 line for final resolution
    m3u8_line = None
    for line in playlist.splitlines():
        if f"{res_val}p/video.m3u8" in line or f"{quality_map.get(res_val, 'unknown')}x{res_val}/video.m3u8" in line:
            m3u8_line = line.strip()
            break
    if not m3u8_line:
        m3u8_line = [l.strip() for l in playlist.splitlines() if l.strip() and not l.startswith("#")][-1]

    # 5. Fetch video.m3u8 segment index
    video_m3u8_url = f"https://surrit.com/{uuid}/{m3u8_line}"
    try:
        r_video = session.get(video_m3u8_url, headers=headers, verify=False, timeout=10)
        if r_video.status_code != 200:
            raise Exception(f"HTTP status code {r_video.status_code}")
        video_m3u8 = r_video.text
    except Exception as e:
        logger.error(f"Download ({self.id}) Failed to fetch video segments: {e}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        self.signals.finished.emit(self.id)
        return

    # Parse segment list
    segments = [line.strip() for line in video_m3u8.splitlines() if line.strip() and line.strip().endswith('.jpeg')]
    total_segments = len(segments)
    if total_segments == 0:
        logger.error(f"Download ({self.id}) No video segments found.")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        self.signals.finished.emit(self.id)
        return

    logger.info(f"Download ({self.id}) Starting concurrent download of {total_segments} segments at {resolution}...")

    # Create temporary directory inside output folder
    temp_dir = Path(self.path) / f"temp_{movie_name}"
    temp_dir.mkdir(parents=True, exist_ok=True)

    # Thread safe state tracking
    import threading
    state_lock = threading.Lock()
    thread_local = threading.local()
    downloaded_count = 0
    total_bytes = 0
    had_segment_error = False
    start_time = time.time()

    res_subfolder = m3u8_line.split('/')[0]

    def segment_session():
        sess = getattr(thread_local, "session", None)
        if sess is None:
            sess = requests.Session(impersonate='chrome')
            thread_local.session = sess
        return sess

    def download_segment(segment):
        nonlocal downloaded_count, total_bytes, had_segment_error
        if self._stop or had_segment_error:
            return

        seg_url = f"https://surrit.com/{uuid}/{res_subfolder}/{segment}"
        seg_path = temp_dir / segment

        # Skip already downloaded segments for retries
        if seg_path.exists() and seg_path.stat().st_size > 0:
            with state_lock:
                downloaded_count += 1
                total_bytes += seg_path.stat().st_size
            return

        retries = 3
        while retries > 0:
            try:
                r_seg = segment_session().get(seg_url, headers=headers, verify=False, timeout=10)
                if r_seg.status_code == 200:
                    seg_path.write_bytes(r_seg.content)
                    with state_lock:
                        downloaded_count += 1
                        total_bytes += len(r_seg.content)

                        percent = f"{downloaded_count / total_segments * 100:.1f}%"
                        elapsed = time.time() - start_time
                        speed_bps = total_bytes / elapsed if elapsed > 0 else 0
                        speed_str = f"{speed_bps / 1_000_000:.2f} MB/s" if speed_bps > 0 else "N/A"

                        self.signals.progress.emit(self.item, [
                            (TreeColumn.PROGRESS, percent),
                            (TreeColumn.SPEED, speed_str),
                            (TreeColumn.STATUS, "⏳"),
                        ])
                    return
                else:
                    raise Exception(f"HTTP status {r_seg.status_code}")
            except Exception as e:
                retries -= 1
                if retries == 0:
                    logger.error(f"Download ({self.id}) Failed to download segment {segment}: {e}")
                    had_segment_error = True
                else:
                    try:
                        sleep_interruptibly(self, 1)
                    except _yt_dlp().utils.DownloadCancelled:
                        return

    # Concurrently download segments (max 16 concurrent requests)
    cpu_count = os.cpu_count() or 4
    num_workers = min(16, max(4, cpu_count * 2))
    with ThreadPoolExecutor(max_workers=num_workers) as executor:
        executor.map(download_segment, segments)

    if self._stop:
        logger.info(f"Download ({self.id}) stopped by user.")
        shutil.rmtree(temp_dir, ignore_errors=True)
        self.emit_finished()
        return

    if had_segment_error or downloaded_count < total_segments:
        logger.error(f"Download ({self.id}) Segment download failed or incomplete.")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
        shutil.rmtree(temp_dir, ignore_errors=True)
        self.emit_finished()
        return

    # 6. Concat segments via FFmpeg
    self.signals.progress.emit(self.item, [
        (TreeColumn.STATUS, "⏳"),
        (TreeColumn.SPEED, "-"),
        (TreeColumn.PROGRESS, "Merging..."),
    ])

    # Write relative paths in input.txt inside temporary directory
    input_txt_path = temp_dir / "input.txt"
    with open(input_txt_path, "w", encoding="utf-8") as f_in:
        for segment in segments:
            f_in.write(f"file '{segment}'\n")

    # Find ffmpeg binary location
    ffmpeg_exe = tool_or_name("ffmpeg")

    # Execute FFmpeg concat command
    ffmpeg_cmd = [
        ffmpeg_exe,
        "-y",
        "-loglevel", "error",
        "-f", "concat",
        "-safe", "0",
        "-i", "input.txt",
        "-c", "copy",
        str(final_output_path.resolve())
    ]

    import subprocess
    try:
        logger.info(f"Download ({self.id}) Merging segments with FFmpeg...")
        result = self._run_tracked_process(
            ffmpeg_cmd,
            cwd=str(temp_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        )
        if result.returncode != 0:
            raise subprocess.CalledProcessError(result.returncode, ffmpeg_cmd, stderr=result.stderr)

        # Format final file size display
        final_size = final_output_path.stat().st_size
        if final_size < 1_000_000:
            size_str = f"{final_size / 1000:.2f} KB"
        else:
            size_str = f"{final_size / 1_000_000:.2f} MB"

        self.signals.progress.emit(self.item, [
            (TreeColumn.SIZE, size_str),
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "✅"),
        ])

    except Exception as e:
        if self._stop:
            logger.info(f"Download ({self.id}) stopped.")
            self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "\u26a0\ufe0f")])
            self.emit_finished()
            return
        logger.error(f"Download ({self.id}) FFmpeg merge failed: {e}")
        self.signals.progress.emit(self.item, [(TreeColumn.STATUS, "❌")])
    finally:
        # Clean up temp folder completely
        shutil.rmtree(temp_dir, ignore_errors=True)

    self.emit_finished()

