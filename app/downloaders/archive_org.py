from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from filename_rules import apply_date_format, basic_utc_filename
from http_client import chrome_media_headers, curl_requests
from utils import ItemRoles, TreeColumn


_INVALID_WINDOWS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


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


def _prepare_resume_path(final_path: Path, partial_path: Path, expected: int | None) -> bool:
    """Return True when an existing final file already satisfies the selection."""
    if final_path.is_file():
        final_size = final_path.stat().st_size
        if expected is None or final_size >= expected:
            return True
        if partial_path.is_file() and partial_path.stat().st_size >= final_size:
            final_path.unlink(missing_ok=True)
        else:
            partial_path.unlink(missing_ok=True)
            final_path.replace(partial_path)

    if partial_path.is_file() and expected is not None and partial_path.stat().st_size >= expected:
        partial_path.replace(final_path)
        return True
    return False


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
        destination = _destination_path(worker, file_info, creator_mode)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(f"{destination.name}.part")

        try:
            if _prepare_resume_path(destination, partial, expected):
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
                    headers = chrome_media_headers(
                        f"https://archive.org/details/{file_info.get('identifier', '')}"
                    )
                    if resume_from:
                        headers["Range"] = f"bytes={resume_from}-"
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
                    if resume_from and not resumed:
                        logger.info(
                            f"Download ({worker.id}) Archive.org server ignored resume request; "
                            f"restarting {destination.name}."
                        )
                        resume_from = 0

                    response_size = int(response.headers.get("Content-Length") or 0)
                    transfer_total = expected or (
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
                    if expected is not None and actual_size < expected:
                        raise OSError(
                            f"incomplete transfer ({actual_size} of {expected} bytes)"
                        )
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

            partial.replace(destination)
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
