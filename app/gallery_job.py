from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from direct_media import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from downloaders.filename import (
    filename_character_limit,
    format_file_size,
    normalize_output_filename,
    sanitize_filename_core,
    strip_emojis,
    strip_twitter_shortlinks,
)
from filename_rules import basic_utc_filename
from gallery_files import files_match_md5, find_existing_duplicate_by_md5
from gallery_images import convert_webp_to_jpg
from gallery_results import GalleryMetadata
from gallery_setup import GallerySiteFlags
from gallery_state import GalleryRunState
from output_leases import CATBOX_TRANSFERS, catbox_url_key
from utils import TreeColumn


@dataclass
class GalleryTrackingContext:
    worker: object
    flags: GallerySiteFlags
    state: GalleryRunState
    total_expected: int | None
    media_mode: str
    booru_media_mode: str
    global_utc_filenames: bool
    booru_md5_filename: bool
    booru_cdn_identifier: bool
    is_instagram_collection: bool
    instagram_username: str | None = None
    instagram_type: str = "image"
    twitter_username: str | None = None
    twitter_display_name: str | None = None
    twitter_content: str | None = None
    twitter_type: str = "image"
    is_catbox: bool = False
    catbox_filename: str | None = None

    def to_metadata(self, link: str) -> GalleryMetadata:
        return GalleryMetadata(
            link=link,
            is_instagram=self.flags.is_instagram,
            instagram_username=self.instagram_username,
            instagram_type=self.instagram_type,
            is_twitter=self.flags.is_twitter,
            twitter_username=self.twitter_username,
            twitter_display_name=self.twitter_display_name,
            twitter_content=self.twitter_content,
            is_catbox=self.is_catbox,
            catbox_filename=self.catbox_filename,
            is_booru=self.flags.is_booru,
            is_ehentai=self.flags.is_ehentai,
            filesize_format=self.worker.config.get("general", {}).get("filesize_format", "binary"),
        )


def create_tracking_job(download_job_cls, extraction_link: str, context: GalleryTrackingContext):
    class GalleryTrackingJob(download_job_cls):
        def handle_url(self, url, kwdict):
            worker = context.worker
            if worker._stop:
                from gallery_dl import exception as gdl_exception
                raise gdl_exception.StopExtraction()

            ext = ""
            _capture_catbox_metadata(context, url)
            catbox_lease = CATBOX_TRANSFERS.claim(worker, url) if catbox_url_key(url) else None
            if catbox_lease and catbox_lease.skip:
                return
            if kwdict:
                ext = (kwdict.get("extension") or "").lower()
                _prepare_filename_fields(context, kwdict, ext)
                if _should_skip_media(context, ext):
                    if catbox_lease:
                        catbox_lease.release()
                    return
                _capture_site_metadata(context, kwdict, ext, url)
            elif _filtered_batch_without_metadata(context):
                if catbox_lease:
                    catbox_lease.release()
                return

            _emit_before_download_progress(context)
            planned_path = _current_pathfmt_path(self)
            existed_before = bool(planned_path and planned_path.is_file())
            path = Path("")
            try:
                result = super().handle_url(url, kwdict)
                path = _current_pathfmt_path(self) or planned_path or Path("")
                if path and path.is_file():
                    path = normalize_output_filename(
                        path,
                        worker.config.get("general", {}),
                    )
                record_path = path
                record_existed_before = existed_before
                duplicate_path = (
                    find_existing_duplicate_by_md5(path, exclude={path})
                    if path and path.is_file()
                    else None
                )
                if duplicate_path:
                    if (
                        context.flags.is_twitter
                        and planned_path
                        and _same_path(path, planned_path)
                    ):
                        record_path = _adopt_twitter_planned_filename(path, duplicate_path)
                    else:
                        try:
                            path.unlink()
                        except OSError:
                            pass
                        record_path = duplicate_path
                    worker._skip_next_gallery_sleep = True
                    record_existed_before = True
                elif path and path.is_file() and context.state.was_existing_file(path):
                    worker._skip_next_gallery_sleep = True
                    record_existed_before = True
                elif (
                    existed_before
                    and planned_path
                    and planned_path.is_file()
                    and path
                    and path.is_file()
                    and not _same_path(path, planned_path)
                ):
                    if files_match_md5(planned_path, path):
                        try:
                            path.unlink()
                        except OSError:
                            pass
                        worker._skip_next_gallery_sleep = True
                        record_path = planned_path
                        record_existed_before = True
                    else:
                        record_existed_before = False
                if context.flags.is_ehentai and not record_existed_before:
                    converted_path = convert_webp_to_jpg(record_path, worker_id=worker.id)
                    if converted_path != record_path:
                        path = converted_path
                        record_path = converted_path
                        duplicate_path = find_existing_duplicate_by_md5(record_path, exclude={record_path})
                        if duplicate_path:
                            try:
                                record_path.unlink()
                            except OSError:
                                pass
                            worker._skip_next_gallery_sleep = True
                            record_path = duplicate_path
                            record_existed_before = True
                context.state.record_download_result(
                    url,
                    record_path,
                    worker_id=worker.id,
                    existed_before=record_existed_before,
                )
                _emit_after_download_progress(context)
                return result
            finally:
                if catbox_lease:
                    catbox_lease.release(path if path.is_file() else None)
                if worker._stop:
                    _remove_cancelled_partial(worker, self)

    return GalleryTrackingJob(extraction_link)


def _current_pathfmt_path(job) -> Path | None:
    pathfmt = getattr(job, "pathfmt", None)
    path = Path(getattr(pathfmt, "path", "") or "")
    return path if str(path) != "." else None


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return left.absolute() == right.absolute()


def _adopt_twitter_planned_filename(downloaded_path: Path, existing_path: Path) -> Path:
    """Keep one identical file while correcting an older Twitter filename."""
    try:
        downloaded_path.unlink()
        existing_path.replace(downloaded_path)
        return downloaded_path
    except OSError:
        return existing_path


def _remove_cancelled_partial(worker, job) -> None:
    pathfmt = getattr(job, "pathfmt", None)
    temp_path = Path(getattr(pathfmt, "temppath", "") or "")
    if str(temp_path) == "." or not temp_path.name.endswith(".part"):
        return
    worker._track_partial_file(temp_path)
    try:
        temp_path.unlink(missing_ok=True)
    except OSError:
        return
    worker._untrack_partial_file(temp_path)


def _prepare_filename_fields(context: GalleryTrackingContext, kwdict: dict, ext: str) -> None:
    flags = context.flags
    if context.global_utc_filenames:
        kwdict["razorbeam_global_utc"] = basic_utc_filename()
    if flags.is_twitter:
        _prepare_twitter_filename_fields(kwdict, filename_character_limit(context.worker.config.get("general", {})))
        item_number = len(context.state.downloaded) + 1
        kwdict["razorbeam_twitter_suffix"] = f" ({item_number})" if item_number > 1 else ""
    if flags.is_instagram:
        item_number = len(context.state.downloaded) + 1
        kwdict["razorbeam_instagram_suffix"] = (
            f" ({item_number})"
            if context.is_instagram_collection or item_number > 1
            else ""
        )
    if flags.is_booru and context.booru_cdn_identifier and not context.booru_md5_filename:
        media_date = kwdict.get("date")
        if hasattr(media_date, "timestamp"):
            kwdict["razorbeam_booru_media_id"] = str(int(media_date.timestamp() * 1_000_000))


def _truncate_sanitized_content(value: str, limit: int) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 3)].rstrip(" .") + "..."


def _prepare_twitter_filename_fields(kwdict: dict, limit: int) -> None:
    def clean(value, fallback=""):
        text = strip_emojis(str(value or ""))
        text = (
            text.replace("\u2018", "'")
            .replace("\u2019", "'")
            .replace("\u201c", '"')
            .replace("\u201d", '"')
        )
        return sanitize_filename_core(text, fallback=fallback)

    user_data = kwdict.get("user") if isinstance(kwdict.get("user"), dict) else {}
    author_data = kwdict.get("author") if isinstance(kwdict.get("author"), dict) else {}
    author_text = kwdict.get("author") if isinstance(kwdict.get("author"), str) else ""

    handle = (
        user_data.get("name")
        or author_data.get("screen_name")
        or author_data.get("name")
        or kwdict.get("username")
        or author_text
        or kwdict.get("user")
    )
    handle = clean(str(handle).lstrip("@"), fallback="Twitter")

    display = (
        user_data.get("nick")
        or author_data.get("nick")
        or author_data.get("name")
        or kwdict.get("fullname")
        or kwdict.get("name")
        or handle
    )
    display = clean(display, fallback=handle or "Twitter")

    content = (
        kwdict.get("content")
        or kwdict.get("description")
        or kwdict.get("title")
        or kwdict.get("filename")
        or kwdict.get("id")
        or "tweet"
    )
    content = clean(strip_twitter_shortlinks(content), fallback=str(kwdict.get("id") or "tweet"))
    content = _truncate_sanitized_content(content, limit)

    kwdict["razorbeam_twitter_display"] = display
    kwdict["razorbeam_twitter_handle"] = handle
    kwdict["razorbeam_twitter_content"] = content


def _capture_catbox_metadata(context: GalleryTrackingContext, url: str) -> None:
    try:
        parsed = urlparse(str(url or ""))
        if not (parsed.hostname or "").lower().endswith("catbox.moe"):
            return
        context.is_catbox = True
        context.catbox_filename = Path(parsed.path).name or context.catbox_filename
    except Exception:
        return


def _should_skip_media(context: GalleryTrackingContext, ext: str) -> bool:
    flags = context.flags
    if flags.is_4chan_thread:
        if context.media_mode == "images" and ext not in IMAGE_EXTENSIONS:
            return True
        if context.media_mode == "videos" and ext not in VIDEO_EXTENSIONS:
            return True
    if flags.is_booru:
        if context.booru_media_mode == "images" and ext not in IMAGE_EXTENSIONS:
            return True
        if context.booru_media_mode == "videos" and ext not in VIDEO_EXTENSIONS:
            return True
    return False


def _capture_site_metadata(
    context: GalleryTrackingContext,
    kwdict: dict,
    ext: str,
    media_url: str = "",
) -> None:
    from catalog import capture_gallery_info

    capture_gallery_info(context.worker, kwdict, media_url)
    if context.is_catbox:
        return
    if "username" in kwdict:
        context.instagram_username = kwdict["username"]
    if ext in ("mp4", "webm", "m4v", "mov"):
        context.instagram_type = "video"

    if context.flags.is_twitter:
        _sanitize_twitter_fields(kwdict)
        if not context.twitter_content and isinstance(kwdict.get("content"), str):
            context.twitter_content = kwdict["content"]
        if "username" in kwdict:
            context.twitter_username = kwdict["username"]
        elif "author" in kwdict:
            auth = kwdict["author"]
            if isinstance(auth, dict):
                context.twitter_username = auth.get("screen_name") or auth.get("name")
                context.twitter_display_name = auth.get("name") or auth.get("nick")
            else:
                context.twitter_username = auth
        if "user" in kwdict and isinstance(kwdict["user"], dict):
            user_data = kwdict["user"]
            context.twitter_username = context.twitter_username or user_data.get("name")
            context.twitter_display_name = context.twitter_display_name or user_data.get("nick")

        type_val = (kwdict.get("type") or "").lower()
        if "gif" in type_val or ext == "gif" or kwdict.get("category") == "gif":
            context.twitter_type = "GIF"
        elif ext in ("mp4", "webm", "m4v", "mov") or type_val == "video":
            context.twitter_type = "video"
        else:
            context.twitter_type = "image"


def _sanitize_twitter_fields(kwdict: dict) -> None:
    if isinstance(kwdict.get("content"), str):
        kwdict["content"] = strip_emojis(strip_twitter_shortlinks(kwdict["content"]))
    for key in ("user", "author"):
        if not isinstance(kwdict.get(key), dict):
            continue
        data = kwdict[key]
        if isinstance(data.get("nick"), str):
            data["nick"] = strip_emojis(data["nick"])
        if isinstance(data.get("name"), str):
            data["name"] = strip_emojis(data["name"])


def _filtered_batch_without_metadata(context: GalleryTrackingContext) -> bool:
    flags = context.flags
    return (
        flags.is_4chan_thread and context.media_mode in ("images", "videos")
    ) or (
        flags.is_booru and context.booru_media_mode in ("images", "videos")
    )


def _emit_before_download_progress(context: GalleryTrackingContext) -> None:
    worker = context.worker
    current_index = len(context.state.downloaded) + 1
    if context.total_expected and context.total_expected > 1:
        shown_index = min(current_index, context.total_expected)
        percent = max(1, min(99, int((shown_index - 1) / context.total_expected * 100)))
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.PROGRESS, f"{percent}%"),
            (TreeColumn.BATCH, f"{shown_index}/{context.total_expected}"),
        ])
    elif context.flags.is_booru or context.flags.is_ehentai or context.is_instagram_collection:
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.PROGRESS, "0%"),
            (TreeColumn.BATCH, f"{current_index}/?"),
        ])
    else:
        worker.signals.progress.emit(worker.item, [(TreeColumn.BATCH, "-")])


def _emit_after_download_progress(context: GalleryTrackingContext) -> None:
    worker = context.worker
    total_size = context.state.current_created_size()
    if context.total_expected and context.total_expected > 1:
        shown_count = min(len(context.state.downloaded), context.total_expected)
        percent = max(1, min(100, int(shown_count / context.total_expected * 100)))
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.PROGRESS, f"{percent}%"),
            (TreeColumn.BATCH, f"{shown_count}/{context.total_expected}"),
            (TreeColumn.SIZE, format_file_size(total_size, worker.config.get("general", {}).get("filesize_format", "binary"))),
        ])
    elif context.flags.is_booru or context.flags.is_ehentai or context.is_instagram_collection:
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.BATCH, f"{len(context.state.downloaded)}/?"),
            (TreeColumn.SIZE, format_file_size(total_size, worker.config.get("general", {}).get("filesize_format", "binary"))),
        ])
    else:
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.BATCH, "-"),
            (TreeColumn.SIZE, format_file_size(total_size, worker.config.get("general", {}).get("filesize_format", "binary"))),
        ])
