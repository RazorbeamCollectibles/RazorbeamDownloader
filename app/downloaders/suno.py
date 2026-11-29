"""Single-song Suno downloads and ID3 metadata."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import threading
import time
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlparse

from downloaders.filename import get_unique_path, truncate_filename_core
from http_client import add_browser_cookie_header, browser_cookie_header, chrome_html_headers, chrome_media_headers, chrome_session
from suno_tags import generation_time, property_sources, source_values
from tool_paths import installed_or_system_tool
from utils import TreeColumn


_SONG_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_SHARE_ID = re.compile(r"^[A-Za-z0-9_-]{8,32}$")
_PUBLISH_LOCK = threading.Lock()
_WINDOWS_FILENAME_GLYPHS = str.maketrans({
    '<': '＜',
    '>': '＞',
    ':': '：',
    '"': '＂',
    '/': '／',
    '\\': '＼',
    '|': '｜',
    '?': '？',
    '*': '＊',
})
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def _suno_filename_stem(title: str) -> str:
    """Preserve Suno's displayed title while making it a valid Windows name."""
    value = "".join(
        " " if ord(character) < 32 else character
        for character in str(title or "Suno song").translate(_WINDOWS_FILENAME_GLYPHS)
    )
    value = value.rstrip(" ")
    if value.endswith("."):
        value = value[:-1] + "．"
    if not value:
        value = "Suno song"
    if value.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        value = f"_{value}"
    return truncate_filename_core(value, max_utf16_units=180)


def is_suno_song_url(url: str) -> bool:
    parsed = urlparse(str(url or ""))
    return (
        parsed.scheme in {"http", "https"}
        and (parsed.hostname or "").lower() in {"suno.com", "www.suno.com"}
        and len(parsed.path.strip("/").split("/")) == 2
        and (
            (parsed.path.startswith("/song/") and bool(_SONG_ID.fullmatch(parsed.path.split("/")[-1])))
            or (parsed.path.startswith("/s/") and bool(_SHARE_ID.fullmatch(parsed.path.split("/")[-1])))
        )
    )


class _ScriptCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_script = False
        self.scripts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True
            self.scripts.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if self.in_script:
            self.scripts[-1] += data


class _MetadataCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        values = dict(attrs)
        key = str(values.get("property") or values.get("name") or "").casefold()
        content = str(values.get("content") or "").strip()
        if key and content:
            self.values.setdefault(key, content)


def _flight_records(html: str) -> dict[str, object]:
    collector = _ScriptCollector()
    collector.feed(html)
    decoder = json.JSONDecoder()
    records: dict[str, object] = {}
    for script in collector.scripts:
        marker = "self.__next_f.push("
        position = script.find(marker)
        if position < 0:
            continue
        try:
            payload, _ = decoder.raw_decode(script, position + len(marker))
            stream = payload[1]
        except (IndexError, TypeError, ValueError):
            continue
        for match in re.finditer(r"([0-9a-fA-F]+):T([0-9a-fA-F]+),", stream):
            count = int(match.group(2), 16)
            encoded_value = stream[match.end():].encode("utf-8")[:count]
            records[match.group(1)] = encoded_value.decode("utf-8")
        for match in re.finditer(r"([0-9a-fA-F]+):(?=[\[{])", stream):
            try:
                records[match.group(1)], _ = decoder.raw_decode(stream, match.end())
            except ValueError:
                continue
    return records


def _find_clip(value: object, song_id: str | None = None) -> dict | None:
    if isinstance(value, dict):
        clip = value.get("clip")
        if isinstance(clip, dict) and (song_id is None or clip.get("id") == song_id):
            return clip
        direct_id = str(value.get("id") or "")
        direct_clip = bool(
            _SONG_ID.fullmatch(direct_id)
            and (song_id is None or direct_id == song_id)
            and "status" in value
            and isinstance(value.get("metadata"), dict)
            and any(
                value.get(field)
                for field in ("audio_url", "media_urls", "image_url", "image_large_url", "title")
            )
        )
        if direct_clip:
            return value
        for child in value.values():
            found = _find_clip(child, song_id)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_clip(child, song_id)
            if found:
                return found
    return None


def _metadata_clip(html: str, song_id: str | None) -> dict | None:
    if not song_id or not _SONG_ID.fullmatch(song_id):
        return None
    collector = _MetadataCollector()
    collector.feed(html)
    title = collector.values.get("og:title") or collector.values.get("twitter:title")
    image = collector.values.get("og:image") or collector.values.get("twitter:image")
    if not title or collector.values.get("og:type") != "music.song":
        return None
    description = collector.values.get("description", "")
    identity = re.search(r"\s+by\s+(.+?)\s+\(@([^()]+)\)\.", description)
    return {
        "_rbd_metadata_fallback": True,
        "id": song_id,
        "status": "complete",
        "title": title,
        "audio_url": "",
        "media_urls": [{
            "url": f"https://d2lwuy8qc234o3.cloudfront.net/1/clip/{song_id}.m4a",
            "content_type": "m4a-opus",
            "delivery": "progressive",
        }],
        "image_url": image,
        "image_large_url": image,
        "display_name": identity.group(1) if identity else "",
        "handle": identity.group(2) if identity else "",
        "metadata": {"prompt": "", "tags": ""},
    }


def parse_suno_page(html: str, song_id: str | None = None) -> dict:
    records = _flight_records(html)
    clip = next((found for value in records.values() if (found := _find_clip(value, song_id))), None)
    if not clip:
        clip = _metadata_clip(html, song_id)
    if not clip:
        raise ValueError("song details are unavailable in page data or metadata")
    clip = dict(clip)
    metadata = dict(clip.get("metadata") or {})
    prompt = metadata.get("prompt") or ""
    if isinstance(prompt, str) and re.fullmatch(r"\$[0-9a-fA-F]+", prompt):
        prompt = records.get(prompt[1:], "")
    metadata["prompt"] = prompt if isinstance(prompt, str) else ""
    clip["metadata"] = metadata
    return clip


def _audio_candidates(clip: dict) -> list[str]:
    urls = []
    direct = str(clip.get("audio_url") or "")
    if direct and "/forbidden" not in urlparse(direct).path:
        urls.append(direct)
    for media in clip.get("media_urls") or []:
        if isinstance(media, dict) and str(media.get("content_type") or "").lower().startswith(("m4a", "mp3", "audio")):
            urls.append(str(media.get("url") or ""))
    clip_id = str(clip.get("id") or "")
    if _SONG_ID.fullmatch(clip_id):
        urls.append(f"https://d2lwuy8qc234o3.cloudfront.net/1/clip/{clip_id}.m4a")
    return [url for url in dict.fromkeys(urls) if urlparse(url).scheme == "https"]


def _audio_kind(path: Path) -> str | None:
    with path.open("rb") as handle:
        header = handle.read(16)
    if header.startswith(b"ID3") or header[:1] == b"\xff" and header[1:2] and header[1] & 0xE0 == 0xE0:
        return "mp3"
    if header[4:8] == b"ftyp":
        return "mp4"
    return None


def _same_suno_id(path: Path, song_id: str) -> bool:
    try:
        from mutagen.id3 import ID3
        from mutagen.mp3 import MP3

        frames = ID3(path).getall("TXXX:SUNO_ID")
        return (
            bool(frames)
            and str(frames[0].text[0]) == song_id
            and MP3(path).info.length > 0
        )
    except Exception:
        return False


def _existing_suno_file(directory: Path, stem: str, song_id: str) -> Path | None:
    for path in directory.iterdir():
        if (
            path.is_file()
            and path.suffix.lower() == ".mp3"
            and (path.stem == stem or path.stem.startswith(f"{stem} ("))
            and _same_suno_id(path, song_id)
        ):
            return path
    return None


def tag_suno_mp3(path: Path, clip: dict, cover: bytes | None, source_url: str, config: dict | None = None) -> None:
    from mutagen.id3 import APIC, COMM, ID3, TCON, TDRC, TIT2, TIT3, TPE1, TXXX, USLT, WOAS

    tags = ID3(path)
    metadata = clip.get("metadata") or {}
    generated = generation_time(clip)
    lyrics = str(metadata.get("prompt") or "")
    style = str(metadata.get("tags") or "")
    tags.clear()
    values = source_values(clip, source_url)
    mapping = property_sources(config)
    frames = {
        "title": TIT2,
        "subtitle": TIT3,
        "artist": TPE1,
        "genre": TCON,
    }
    for field, frame_type in frames.items():
        value = values[mapping[field]]
        if value:
            tags.add(frame_type(encoding=1, text=value))
    comment = values[mapping["comments"]]
    if comment:
        tags.add(COMM(encoding=1, lang="eng", desc="", text=comment))
    if generated:
        tags.add(TDRC(encoding=1, text=generated[:19]))
        tags.add(TXXX(encoding=1, desc="SUNO_GENERATED_AT", text=generated))
    if lyrics:
        tags.add(USLT(encoding=1, lang="eng", desc="", text=lyrics))
    if style:
        tags.add(TXXX(encoding=1, desc="SUNO_STYLE_PROMPT", text=style))
    if clip.get("id"):
        tags.add(TXXX(encoding=1, desc="SUNO_ID", text=str(clip["id"])))
    if clip.get("major_model_version"):
        tags.add(TXXX(encoding=1, desc="SUNO_MODEL", text=str(clip["major_model_version"])))
    if not (config or {}).get("general", {}).get("suno_watermark", True):
        tags.add(WOAS(url=source_url))
    if cover:
        mime = "image/png" if cover.startswith(b"\x89PNG") else "image/jpeg"
        tags.add(APIC(encoding=1, mime=mime, type=3, desc="Cover", data=cover))
    tags.save(path, v1=0, v2_version=3)


def _transfer(worker, session, url: str, destination: Path, referer: str) -> None:
    headers = chrome_media_headers(referer)
    add_browser_cookie_header(headers, worker.config, url, worker_id=worker.id, purpose="Suno audio")
    response = session.get(url, headers=headers, stream=True, timeout=30)
    worker._set_active_response(response)
    try:
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or 0)
        received = 0
        with destination.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if worker._stop:
                    raise RuntimeError("Download cancelled")
                if not chunk:
                    continue
                handle.write(chunk)
                received += len(chunk)
                percent = 5
                if total:
                    percent += int(min(1, received / total) * 55)
                worker.signals.progress.emit(worker.item, [
                    (TreeColumn.SIZE, worker._format_file_size(received)),
                    (TreeColumn.PROGRESS, f"{percent}%"),
                ])
    finally:
        response.close()
        worker._clear_active_response()


def _browser_m4a_capture(worker, logger, destination: Path) -> None:
    """Capture Suno's browser playback stream in an isolated Chromium profile."""
    from playwright.sync_api import sync_playwright

    cookie_header, _ = browser_cookie_header(worker.config, worker.link, worker_id=worker.id, purpose="Suno browser download")
    logger.info(f"Download ({worker.id}) Suno audio: capturing playback in headless Chromium.")
    with tempfile.TemporaryDirectory(prefix="rbd-suno-browser-") as profile, sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            profile,
            channel="chrome",
            headless=True,
            accept_downloads=True,
        )
        try:
            if cookie_header:
                cookies = SimpleCookie()
                cookies.load(cookie_header)
                context.add_cookies([{"name": name, "value": morsel.value, "url": "https://suno.com/"} for name, morsel in cookies.items()])
                logger.info(f"Download ({worker.id}) Suno browser download: using launch cookies.")
            context.add_init_script(path=str(Path(__file__).resolve().parent / "suno_capture.js"))
            page = context.new_page()
            def report_capture(state):
                if worker._stop:
                    return
                duration = float((state or {}).get("duration") or 0)
                buffered = float((state or {}).get("bufferedEnd") or 0)
                ratio = min(1.0, buffered / duration) if duration > 0 else 0.0
                worker.signals.progress.emit(worker.item, [
                    (TreeColumn.PROGRESS, f"{60 + int(ratio * 20)}%"),
                ])

            page.expose_function("__rbdSunoProgress", report_capture)
            response = page.goto(worker.link, wait_until="domcontentloaded", timeout=45000)
            if response is None or response.status >= 400:
                raise RuntimeError("Suno song page is unavailable")
            close_buttons = page.locator('button[aria-label="Close"]')
            for index in range(close_buttons.count()):
                button = close_buttons.nth(index)
                if button.is_visible():
                    button.click(force=True, timeout=5000)
            play = page.locator('#main-container button[aria-label="Play"]').first
            play.wait_for(state="attached", timeout=15000)
            page.wait_for_load_state("load", timeout=15000)
            page.wait_for_timeout(1000)
            started = False
            for _ in range(3):
                play.evaluate("button => button.click()")
                try:
                    page.wait_for_function(
                        """() => {
                            const audio = document.querySelector('audio#active-audio-play');
                            return audio && audio.currentSrc.startsWith('blob:')
                                && Number.isFinite(audio.duration) && audio.duration > 1;
                        }""",
                        timeout=7000,
                    )
                    started = True
                    break
                except Exception:
                    if worker._stop:
                        raise RuntimeError("Download cancelled")
            if not started:
                raise RuntimeError("Suno playback did not start")
            if worker._stop:
                raise RuntimeError("Download cancelled")
            with page.expect_download(timeout=45000) as download_info:
                page.evaluate("window.__rbdSunoCapture.download()")
            if worker._stop:
                raise RuntimeError("Download cancelled")
            download_info.value.save_as(str(destination))
            worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "80%")])
        finally:
            context.close()
    if not destination.is_file() or _audio_kind(destination) != "mp4":
        raise RuntimeError("Suno browser capture did not return a valid M4A")


def _rendered_song_details(worker, logger) -> dict:
    from playwright.sync_api import sync_playwright

    logger.info(f"Download ({worker.id}) Suno page data unavailable; resolving song in Chromium.")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page()
            page.goto(worker.link, wait_until="domcontentloaded", timeout=45000)
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if worker._stop:
                    raise RuntimeError("Download cancelled")
                song_id = urlparse(page.url).path.rstrip("/").split("/")[-1]
                try:
                    return parse_suno_page(page.content(), song_id)
                except ValueError:
                    page.wait_for_timeout(500)
            raise ValueError("Suno browser page did not expose song details")
        finally:
            browser.close()


def download_suno_song(worker, logger) -> bool:
    if not is_suno_song_url(worker.link):
        return False
    session = chrome_session()
    out_dir = Path(worker.path)
    work_dir = None
    try:
        headers = chrome_html_headers(worker.link)
        add_browser_cookie_header(headers, worker.config, worker.link, worker_id=worker.id, purpose="Suno song page")
        retry = bool(worker.config.get("general", {}).get("suno_retry_songs", False))
        while True:
            if worker._stop:
                raise RuntimeError("Download cancelled")
            page = session.get(worker.link, headers=headers, timeout=30, allow_redirects=True)
            page.raise_for_status()
            song_id = urlparse(page.url).path.split("/")[-1] if "/song/" in urlparse(page.url).path else None
            try:
                clip = parse_suno_page(page.text, song_id)
            except ValueError:
                clip = _rendered_song_details(worker, logger)
            if clip.get("_rbd_metadata_fallback"):
                logger.info(
                    f"Download ({worker.id}) Suno revised page shell detected; "
                    "using canonical metadata and media recovery."
                )
            if clip.get("status") == "complete":
                break
            if not retry:
                raise RuntimeError("song is not ready")
            logger.info(f"Download ({worker.id}) Suno song is not ready; retrying in 10 seconds.")
            worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "Waiting for song"), (TreeColumn.STATUS, "\U0001f504")])
            for _ in range(40):
                if worker._stop:
                    raise RuntimeError("Download cancelled")
                time.sleep(0.25)
        title = str(clip.get("title") or clip.get("id") or "Suno song").strip()
        clip_id = str(clip.get("id") or "")
        if not _SONG_ID.fullmatch(clip_id):
            raise RuntimeError("Suno song page returned an invalid song ID")
        canonical = f"https://suno.com/song/{clip_id}"
        stem = _suno_filename_stem(title)
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{stem}.mp3"
        existing = _existing_suno_file(out_dir, stem, clip_id)
        if existing:
            logger.info(f'Download ({worker.id}) Suno song already present: "{existing.name}". Skipping.')
            worker._created_files.append(existing)
            worker._last_saved_path = existing
            worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "100%"), (TreeColumn.STATUS, "\u2705")])
            return True

        logger.info(f"Download ({worker.id}) Suno song: {title}")
        worker.signals.progress.emit(worker.item, [(TreeColumn.TITLE, title), (TreeColumn.PROGRESS, "0%"), (TreeColumn.STATUS, "\u23f3")])
        candidates = _audio_candidates(clip)
        work_dir = tempfile.TemporaryDirectory(
            prefix=".rbd-suno-", dir=out_dir, ignore_cleanup_errors=True
        )
        source = Path(work_dir.name) / "audio.part"
        kind = None
        for url in candidates:
            try:
                _transfer(worker, session, url, source, canonical)
                kind = _audio_kind(source)
                if kind:
                    break
                logger.debug(f"RBD_VERBOSE_DETAIL Download ({worker.id}) Suno media source did not contain clear audio: {url}")
            except Exception as exc:
                if worker._stop:
                    raise
                logger.debug(f"RBD_VERBOSE_DETAIL Download ({worker.id}) Suno audio source unavailable: {exc!r}")
            source.unlink(missing_ok=True)
        if not kind:
            _browser_m4a_capture(worker, logger, source)
            kind = "mp4"

        tagged = Path(work_dir.name) / "tagged.mp3.part"
        if kind == "mp3":
            source.replace(tagged)
        else:
            ffmpeg = installed_or_system_tool("ffmpeg")
            if not ffmpeg:
                raise RuntimeError("FFmpeg is required to convert Suno audio to MP3")
            result = worker._run_tracked_process(
                [ffmpeg, "-y", "-loglevel", "error", "-i", str(source), "-vn", "-codec:a", "libmp3lame", "-q:a", "0", "-f", "mp3", str(tagged)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            if result.returncode or worker._stop or not tagged.is_file():
                raise RuntimeError("MP3 conversion failed or was cancelled")
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "90%")])

        cover = None
        skip_art = bool(worker.config.get("general", {}).get("suno_skip_ai_art", False))
        if not skip_art:
            cover_url = clip.get("image_large_url") or clip.get("image_url")
            if cover_url:
                cover_response = session.get(cover_url, headers=chrome_media_headers(canonical), timeout=30)
                cover_response.raise_for_status()
                if cover_response.content.startswith((b"\xff\xd8", b"\x89PNG")):
                    cover = cover_response.content
            if not cover:
                raise RuntimeError("Suno album art is unavailable; output was not finalized")
        else:
            logger.info(f"Download ({worker.id}) Suno album art omitted as per options.")
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "95%")])
        tag_suno_mp3(tagged, clip, cover, canonical, worker.config)
        if worker.config.get("general", {}).get("suno_watermark", True):
            logger.info(f"Download ({worker.id}) Suno watermark wiped as per options.")
        from mutagen.mp3 import MP3

        if MP3(tagged).info.length <= 0 or worker._stop:
            raise RuntimeError("Suno MP3 validation failed or was cancelled")
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "98%")])
        with _PUBLISH_LOCK:
            existing = _existing_suno_file(out_dir, stem, clip_id)
            if existing:
                tagged.unlink(missing_ok=True)
                target = existing
                logger.info(f'Download ({worker.id}) Suno song already present: "{target.name}". Skipping.')
            else:
                if target.exists():
                    target = get_unique_path(out_dir, target.name)
                tagged.replace(target)
        worker._created_files.append(target)
        worker._last_saved_path = target
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.SIZE, worker._format_file_size(target.stat().st_size)),
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "\u2705"),
        ])
        art_status = "without album art" if skip_art else "with album art"
        if clip.get("_rbd_metadata_fallback"):
            logger.info(f"Download ({worker.id}) Suno MP3 saved {art_status} using recovered page metadata.")
        else:
            logger.info(f"Download ({worker.id}) Suno MP3 saved {art_status}, generation time, lyrics, and full style prompt.")
        return True
    except Exception as exc:
        if worker._stop:
            logger.info(f"Download ({worker.id}) stopped.")
        else:
            worker._had_error = True
            logger.error(f"Download ({worker.id}) Suno download failed: {exc}")
            worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u274c")])
        return False
    finally:
        session.close()
        if work_dir is not None:
            work_dir.cleanup()
