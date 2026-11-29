from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path, PurePosixPath

from downloaders.filename import release_reserved_output_path, reserve_unique_output_path
from filename_rules import apply_date_format, basic_utc_filename
from http_client import chrome_media_headers, curl_requests
from utils import LOCAL_DATA_DIR, ItemRoles, TreeColumn


_INVALID_WINDOWS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
RECOVERY_DIR = LOCAL_DATA_DIR / "archive_org" / "unverified_partials"
RECEIPT_DIR = LOCAL_DATA_DIR / "archive_org" / "receipts"
_PUBLISH_LOCK = threading.Lock()
_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)", re.I)


def _safe_component(value: str, fallback: str = "file") -> str:
    component = _INVALID_WINDOWS_CHARS.sub("_", str(value or "")).rstrip(". ")
    if not component or component in {".", ".."}:
        component = fallback
    if component.split(".", 1)[0].upper() in _RESERVED_WINDOWS_NAMES:
        component = f"_{component}"
    return component


def _destination_path(worker, file_info: dict, creator_mode: bool) -> Path:
    base = Path(worker.path)
    if creator_mode:
        base /= _safe_component(file_info.get("identifier"), "archive-item")

    raw_name = str(file_info.get("name") or "download")
    parts = [
        _safe_component(part)
        for part in PurePosixPath(raw_name.replace("\\", "/")).parts
        if part not in {"", ".", "..", "/"}
    ]
    if not parts:
        parts = ["download"]
    path_name = Path(parts[-1])
    general = worker.config.get("general", {})
    if general.get("utc_filenames_only", False):
        parts[-1] = _safe_component(f"{basic_utc_filename()}{path_name.suffix}")
    elif not general.get("archive_org_disable_date", False):
        stem = apply_date_format(path_name.stem, general.get("date_format", 0))
        parts[-1] = _safe_component(f"{stem}{path_name.suffix}")
    return base.joinpath(*parts)


def _expected_size(file_info: dict) -> int | None:
    try:
        size = int(file_info.get("size"))
    except (TypeError, ValueError):
        return None
    return size if size > 0 else None


def _identity(file_info: dict, expected: int | None) -> dict:
    return {
        "identifier": str(file_info.get("identifier") or ""),
        "name": str(file_info.get("name") or ""),
        "size": expected,
        "md5": str(file_info.get("md5") or "").lower(),
        "sha1": str(file_info.get("sha1") or "").lower(),
    }


def _part_receipt_path(partial: Path) -> Path:
    return partial.with_name(f"{partial.name}.rbd.json")


def _completed_receipt_path(destination: Path) -> Path:
    key = hashlib.sha256(str(destination.resolve()).casefold().encode("utf-8")).hexdigest()
    return RECEIPT_DIR / f"{key}.json"


def _source_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _read_receipt(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_receipt(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _matches_checksum(path: Path, identity: dict) -> bool | None:
    algorithm = "sha1" if re.fullmatch(r"[0-9a-f]{40}", identity["sha1"]) else "md5"
    expected = identity[algorithm]
    if not re.fullmatch(r"[0-9a-f]{40}" if algorithm == "sha1" else r"[0-9a-f]{32}", expected):
        return None
    digest = hashlib.new(algorithm)
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == expected


def _verified_final(path: Path, identity: dict) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    stat = path.stat()
    if stat.st_size <= 0 or (identity["size"] is not None and stat.st_size != identity["size"]):
        return False
    receipt = _read_receipt(_completed_receipt_path(path))
    if (
        receipt.get("version") == 1
        and receipt.get("identity") == identity
        and receipt.get("size") == stat.st_size
        and receipt.get("mtime_ns") == stat.st_mtime_ns
    ):
        return True
    return _matches_checksum(path, identity) is True


def _verified_existing(preferred: Path, identity: dict) -> Path | None:
    candidates = [preferred]
    numbered = re.compile(rf"^{re.escape(preferred.stem)} \(\d+\){re.escape(preferred.suffix)}$", re.I)
    candidates.extend(
        path for path in preferred.parent.iterdir()
        if numbered.fullmatch(path.name)
    )
    return next((path for path in candidates if _verified_final(path, identity)), None)


def _next_available_path(preferred: Path) -> Path:
    counter = 1
    while True:
        candidate = preferred.with_name(f"{preferred.stem} ({counter}){preferred.suffix}")
        if not os.path.lexists(candidate):
            return candidate
        counter += 1


def _move_partial_to_recovery(partial: Path, logger, worker_id: int, reason: str) -> None:
    if not partial.is_file() or partial.is_symlink():
        raise RuntimeError(f"Unverified partial cannot be safely moved: {partial}")
    RECOVERY_DIR.mkdir(parents=True, exist_ok=True)
    recovered = RECOVERY_DIR / f"{uuid.uuid4().hex}-{_safe_component(partial.name)}"
    shutil.move(str(partial), str(recovered))
    receipt = _part_receipt_path(partial)
    if receipt.is_file():
        shutil.move(str(receipt), str(_part_receipt_path(recovered)))
    logger.warning(
        f"Download ({worker_id}) Archive.org partial moved to AppData ({reason}): "
        f"{partial} -> {recovered}. Starting a clean download."
    )


def _validate_range(response, offset: int, expected: int | None, etag: str = "") -> int:
    match = _CONTENT_RANGE.fullmatch(str(response.headers.get("Content-Range") or "").strip())
    if not match or int(match.group(1)) != offset or int(match.group(2)) < offset:
        raise OSError(f"Archive.org returned an invalid Content-Range for byte {offset}")
    total = int(match.group(3))
    if int(match.group(2)) + 1 != total:
        raise OSError("Archive.org resumed response did not reach the end of the file")
    if expected is not None and total != expected:
        raise OSError("Archive.org resumed file size differs from the selected file")
    length = response.headers.get("Content-Length")
    if length and int(length) != int(match.group(2)) - offset + 1:
        raise OSError("Archive.org resumed response length does not match Content-Range")
    returned_etag = str(response.headers.get("ETag") or "")
    if etag and returned_etag and returned_etag != etag:
        raise OSError("Archive.org ETag changed during resume")
    return total


def _publish_partial(partial: Path, preferred: Path, destination: Path, identity: dict, logger, worker_id: int) -> Path:
    with _PUBLISH_LOCK:
        existing = _verified_existing(preferred, identity)
        if existing:
            logger.info(
                f"Download ({worker_id}) Archive.org completed file already present: "
                f"{existing.name}. Keeping the verified copy."
            )
            destination = existing
        else:
            while True:
                if os.path.lexists(destination):
                    destination = _next_available_path(preferred)
                try:
                    os.link(partial, destination)
                    break
                except FileExistsError:
                    destination = _next_available_path(preferred)
                except OSError:
                    if os.name != "nt":
                        raise
                    try:
                        partial.rename(destination)
                        break
                    except FileExistsError:
                        destination = _next_available_path(preferred)
            logger.info(f"Download ({worker_id}) Archive.org file published: {destination.name}.")
        stat = destination.stat()
        try:
            _write_receipt(_completed_receipt_path(destination), {
                "version": 1,
                "identity": identity,
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            })
        except OSError as exc:
            logger.warning(
                f"Download ({worker_id}) Archive.org receipt could not be saved for "
                f"{destination.name}: {exc}"
            )
        try:
            partial.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                f"Download ({worker_id}) Archive.org published file but could not remove "
                f"its partial: {partial}: {exc}"
            )
        else:
            try:
                _part_receipt_path(partial).unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(
                    f"Download ({worker_id}) Archive.org partial receipt could not be removed: {exc}"
                )
    return destination


def download_archive_selection(worker, logger) -> bool:
    general = worker.config.get("general", {})
    selected = [entry for entry in general.get("archive_selected_files") or [] if isinstance(entry, dict)]
    if not selected:
        logger.error(f"Download ({worker.id}) Archive.org selection contained no files.")
        worker._had_error = True
        worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u274c")])
        return False

    creator_mode = general.get("archive_catalog_mode") == "creator"
    total_files = len(selected)
    expected_sizes = [_expected_size(entry) for entry in selected]
    expected_total = sum(expected_sizes) if all(size is not None for size in expected_sizes) else None
    completed_files = 0
    completed_bytes = 0
    failures = []
    last_logged_bucket = 0

    worker.signals.progress.emit(worker.item, [
        (TreeColumn.TITLE, worker.source_link),
        (TreeColumn.SIZE, worker._format_file_size(0)),
        (TreeColumn.PROGRESS, "0%"),
        (TreeColumn.STATUS, "\u23f3"),
        (TreeColumn.BATCH, f"0/{total_files}"),
        (ItemRoles.HaltedProgressRole, False),
    ])
    logger.info(
        f"Download ({worker.id}) Archive.org selection accepted: {total_files} file(s)."
    )

    def emit_progress(current_bytes: int, current_total: int | None) -> None:
        nonlocal last_logged_bucket
        aggregate_bytes = completed_bytes + current_bytes
        if expected_total:
            percent = aggregate_bytes / expected_total * 100
        elif current_total:
            percent = (completed_files + min(1.0, current_bytes / current_total)) / total_files * 100
        else:
            percent = completed_files / total_files * 100
        percent = max(0.0, min(99.9, percent))
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.SIZE, worker._format_file_size(aggregate_bytes)),
            (TreeColumn.PROGRESS, f"{percent:.1f}%"),
            (TreeColumn.BATCH, f"{completed_files}/{total_files}"),
        ])
        bucket = min(95, int(percent // 5) * 5)
        while last_logged_bucket + 5 <= bucket:
            last_logged_bucket += 5
            logger.info(
                f"Download ({worker.id}) Archive.org selection {last_logged_bucket}% downloaded."
            )

    for index, file_info in enumerate(selected, start=1):
        if worker._stop:
            break

        expected = expected_sizes[index - 1]
        identity = _identity(file_info, expected)
        preferred = _destination_path(worker, file_info, creator_mode)
        destination = preferred
        reserved = None

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            preferred_partial = preferred.with_name(f"{preferred.name}.part")
            if preferred_partial.is_symlink():
                raise RuntimeError(f"Archive.org partial is a symbolic link: {preferred_partial}")
            if preferred_partial.is_file():
                part_receipt = _read_receipt(_part_receipt_path(preferred_partial))
                if part_receipt.get("version") != 1 or part_receipt.get("identity") != identity:
                    _move_partial_to_recovery(
                        preferred_partial, logger, worker.id, "missing or mismatched receipt"
                    )
            existing = _verified_existing(preferred, identity)
            if existing:
                destination = existing
                size = destination.stat().st_size
                completed_files += 1
                completed_bytes += size
                worker._created_files.append(destination)
                worker._last_saved_path = destination
                logger.info(
                    f"Download ({worker.id}) Archive.org file already present: {destination.name}. Skipping..."
                )
                emit_progress(0, None)
                continue

            if preferred.exists() or preferred.is_symlink():
                logger.warning(
                    f"Download ({worker.id}) Archive.org existing file could not be verified: "
                    f"{preferred}. Leaving it untouched; using a unique filename."
                )
                if preferred_partial.is_file():
                    _move_partial_to_recovery(
                        preferred_partial, logger, worker.id, "final filename is occupied"
                    )
            destination = reserve_unique_output_path(preferred.parent, preferred.name)
            reserved = destination
            partial = destination.with_name(f"{destination.name}.part")
            receipt_path = _part_receipt_path(partial)
            if partial.is_symlink():
                raise RuntimeError(f"Archive.org partial is a symbolic link: {partial}")
            if partial.is_file():
                part_receipt = _read_receipt(receipt_path)
                if part_receipt.get("version") != 1 or part_receipt.get("identity") != identity:
                    _move_partial_to_recovery(
                        partial, logger, worker.id, "missing or mismatched receipt"
                    )
                    part_receipt = {}
            else:
                part_receipt = {}
            if partial.is_file() and expected is not None:
                partial_size = partial.stat().st_size
                if partial_size > expected or (
                    partial_size == expected and _matches_checksum(partial, identity) is False
                ):
                    _move_partial_to_recovery(
                        partial, logger, worker.id, "size or checksum mismatch"
                    )
                    part_receipt = {}
                elif partial_size == expected:
                    destination = _publish_partial(
                        partial, preferred, destination, identity, logger, worker.id
                    )
                    completed_files += 1
                    completed_bytes += destination.stat().st_size
                    worker._created_files.append(destination)
                    worker._last_saved_path = destination
                    logger.info(
                        f"Download ({worker.id}) Archive.org completed partial recovered: "
                        f"{destination.name}."
                    )
                    emit_progress(0, None)
                    continue

            raw_urls = file_info.get("urls")
            if not isinstance(raw_urls, (list, tuple)):
                raw_urls = [file_info.get("url")]
            download_urls = list(dict.fromkeys(
                str(candidate).strip() for candidate in raw_urls if str(candidate or "").strip()
            ))
            if not download_urls:
                raise ValueError("Archive.org file has no download URL.")

            actual_size = 0
            last_transfer_error = None
            for candidate_index, download_url in enumerate(download_urls, start=1):
                response = None
                try:
                    resume_from = partial.stat().st_size if partial.is_file() else 0
                    same_source = part_receipt.get("source_key") == _source_key(download_url)
                    if resume_from and not same_source and not identity["md5"] and not identity["sha1"]:
                        logger.info(
                            f"Download ({worker.id}) Archive.org mirror changed without a checksum; "
                            f"restarting {destination.name} from byte zero."
                        )
                        resume_from = 0
                    headers = chrome_media_headers(
                        f"https://archive.org/details/{file_info.get('identifier', '')}"
                    )
                    if resume_from:
                        headers["Range"] = f"bytes={resume_from}-"
                        if same_source and part_receipt.get("etag"):
                            headers["If-Range"] = part_receipt["etag"]
                        logger.info(
                            f"Download ({worker.id}) Resuming Archive.org file at byte {resume_from}: "
                            f"{destination.name}"
                        )

                    response = curl_requests().get(
                        download_url,
                        headers=headers,
                        impersonate="chrome",
                        stream=True,
                        timeout=60,
                    )
                    worker._set_active_response(response)
                    response.raise_for_status()
                    resumed = resume_from > 0 and getattr(response, "status_code", None) == 206
                    range_total = None
                    if getattr(response, "status_code", None) == 206:
                        range_total = _validate_range(
                            response, resume_from, expected,
                            str(part_receipt.get("etag") or "") if same_source else "",
                        )
                    if resume_from and not resumed:
                        logger.info(
                            f"Download ({worker.id}) Archive.org server ignored resume request; "
                            f"restarting {destination.name}."
                        )
                        resume_from = 0

                    part_receipt = {
                        "version": 1,
                        "identity": identity,
                        "source_key": _source_key(download_url),
                        "etag": str(response.headers.get("ETag") or part_receipt.get("etag") or "")
                        if same_source else str(response.headers.get("ETag") or ""),
                    }
                    _write_receipt(receipt_path, part_receipt)

                    response_size = int(response.headers.get("Content-Length") or 0)
                    transfer_total = expected or range_total or (
                        resume_from + response_size if resumed else response_size
                    ) or None
                    current_bytes = resume_from if resumed else 0
                    with open(partial, "ab" if resumed else "wb") as output:
                        for chunk in response.iter_content(chunk_size=256 * 1024):
                            if worker._stop:
                                raise InterruptedError("User cancelled download.")
                            if not chunk:
                                continue
                            output.write(chunk)
                            current_bytes += len(chunk)
                            emit_progress(current_bytes, transfer_total)

                    actual_size = partial.stat().st_size
                    if response_size and actual_size != resume_from + response_size:
                        raise OSError(
                            f"incomplete HTTP response ({actual_size} of "
                            f"{resume_from + response_size} bytes)"
                        )
                    if range_total is not None and actual_size != range_total:
                        raise OSError(
                            f"incomplete resumed response ({actual_size} of {range_total} bytes)"
                        )
                    if expected is not None and actual_size != expected:
                        raise OSError(
                            f"transfer size mismatch ({actual_size} of {expected} bytes)"
                        )
                    if actual_size <= 0:
                        raise OSError("Archive.org returned an empty file")
                    if _matches_checksum(partial, identity) is False:
                        _move_partial_to_recovery(
                            partial, logger, worker.id, "checksum mismatch"
                        )
                        part_receipt = {}
                        raise OSError("Archive.org downloaded file checksum did not match")
                    last_transfer_error = None
                    break
                except InterruptedError:
                    raise
                except Exception as exc:
                    last_transfer_error = exc
                    if candidate_index < len(download_urls):
                        logger.info(
                            f"Download ({worker.id}) Archive.org storage endpoint failed; "
                            "trying another mirror."
                        )
                finally:
                    if response is not None:
                        try:
                            response.close()
                        except Exception:
                            pass
                    worker._clear_active_response()

            if last_transfer_error is not None:
                raise last_transfer_error

            destination = _publish_partial(
                partial, preferred, destination, identity, logger, worker.id
            )
            completed_files += 1
            completed_bytes += actual_size
            worker._created_files.append(destination)
            worker._last_saved_path = destination
            logger.info(f"Download ({worker.id}) Saved batch component: {destination.name}")
            emit_progress(0, None)

            if index < total_files and worker.sleep_seconds > 0 and not worker._stop:
                plural = "s" if worker.sleep_seconds != 1 else ""
                logger.info(
                    f"Download ({worker.id}) Sleeping {worker.sleep_seconds:g} second{plural} (download)."
                )
                worker._sleep_between_downloads()
        except InterruptedError:
            break
        except Exception as exc:
            failures.append((destination, exc))
            logger.error(
                f"Download ({worker.id}) Archive.org file failed: {destination.name}: {exc}"
            )
        finally:
            release_reserved_output_path(reserved)

    saved_files = [str(path) for path in dict.fromkeys(worker._created_files) if Path(path).is_file()]
    final_size = sum(Path(path).stat().st_size for path in saved_files)
    updates = [
        (TreeColumn.SIZE, worker._format_file_size(final_size)),
        (TreeColumn.BATCH, f"{completed_files}/{total_files}"),
        (ItemRoles.SavedFilesRole, saved_files),
    ]

    if worker._stop:
        updates.extend([
            (TreeColumn.STATUS, "\u26a0\ufe0f"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        worker.signals.progress.emit(worker.item, updates)
        logger.info(
            f"Download ({worker.id}) Archive.org selection stopped at "
            f"{completed_files}/{total_files}. Partial files retained for resume."
        )
        return False

    if failures:
        worker._had_error = True
        updates.extend([
            (TreeColumn.PROGRESS, f"{completed_files / total_files * 100:.1f}%"),
            (TreeColumn.STATUS, "\u26a0\ufe0f" if completed_files else "\u274c"),
            (ItemRoles.HaltedProgressRole, True),
        ])
        worker.signals.progress.emit(worker.item, updates)
        logger.error(
            f"Download ({worker.id}) Archive.org selection incomplete: "
            f"{completed_files}/{total_files} file(s) saved; {len(failures)} failed."
        )
        return False

    worker._completion_logged = True
    updates.extend([
        (TreeColumn.PROGRESS, "100%"),
        (TreeColumn.STATUS, "\u2705"),
        (ItemRoles.HaltedProgressRole, False),
    ])
    worker.signals.progress.emit(worker.item, updates)
    logger.info(
        f"Download ({worker.id}) Archive.org selection completed: "
        f"{completed_files}/{total_files} file(s), {worker._format_file_size(final_size)}."
    )
    return True
