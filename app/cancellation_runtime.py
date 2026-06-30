from contextlib import contextmanager
import inspect
import logging
import threading
import time

logger = logging.getLogger(__name__)

_EXTERNAL_PROCESS_LOCAL = threading.local()
_SLEEP_LOCAL = threading.local()
_EXTERNAL_POPEN_PATCH_LOCK = threading.Lock()
_SLEEP_PATCH_LOCK = threading.Lock()
_GALLERY_RECEIVE_PATCH_LOCK = threading.Lock()
_GALLERY_REQUEST_PATCH_LOCK = threading.Lock()
_EXTERNAL_POPEN_PATCHED = False
_SLEEP_PATCHED = False
_GALLERY_RECEIVE_PATCHED = False
_GALLERY_REQUEST_PATCHED = False
_ORIGINAL_TIME_SLEEP = time.sleep


def _yt_dlp():
    import yt_dlp

    return yt_dlp


def sleep_interruptibly(worker, seconds: float) -> None:
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if getattr(worker, "_stop", False):
            yt_dlp = _yt_dlp()
            raise yt_dlp.utils.DownloadCancelled("User cancelled download.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        _ORIGINAL_TIME_SLEEP(min(0.1, remaining))


@contextmanager
def fixed_internal_sleep_context():
    previous = getattr(_SLEEP_LOCAL, "fixed_internal", False)
    _SLEEP_LOCAL.fixed_internal = True
    try:
        yield
    finally:
        _SLEEP_LOCAL.fixed_internal = previous


def run_ytdlp_download(worker, ydl, urls):
    with native_download_context(worker):
        return ydl.download(urls)


@contextmanager
def native_download_context(worker):
    _install_external_process_patch()
    _install_sleep_patch()
    previous_process_worker = getattr(_EXTERNAL_PROCESS_LOCAL, "worker", None)
    previous_sleep_worker = getattr(_SLEEP_LOCAL, "worker", None)
    previous_sleep_context = getattr(_SLEEP_LOCAL, "context", None)
    _EXTERNAL_PROCESS_LOCAL.worker = worker
    _SLEEP_LOCAL.worker = worker
    _SLEEP_LOCAL.context = "native"
    try:
        yield
    finally:
        _EXTERNAL_PROCESS_LOCAL.worker = previous_process_worker
        _SLEEP_LOCAL.worker = previous_sleep_worker
        _SLEEP_LOCAL.context = previous_sleep_context
        _clear_completed_process(worker)


@contextmanager
def gallery_download_context(worker):
    _install_sleep_patch()
    _install_gallery_request_patch()
    _install_gallery_receive_patch()
    previous_sleep_worker = getattr(_SLEEP_LOCAL, "worker", None)
    previous_sleep_context = getattr(_SLEEP_LOCAL, "context", None)
    _SLEEP_LOCAL.worker = worker
    _SLEEP_LOCAL.context = "gallery"
    try:
        yield
    finally:
        worker._clear_active_response()
        _SLEEP_LOCAL.worker = previous_sleep_worker
        _SLEEP_LOCAL.context = previous_sleep_context


def _install_gallery_request_patch() -> None:
    global _GALLERY_REQUEST_PATCHED
    with _GALLERY_REQUEST_PATCH_LOCK:
        if _GALLERY_REQUEST_PATCHED:
            return
        from requests.sessions import Session

        original_request = Session.request

        def tracked_request(session, *args, **kwargs):
            worker = getattr(_SLEEP_LOCAL, "worker", None)
            if worker is not None and getattr(worker, "_stop", False):
                from gallery_dl import exception as gdl_exception
                raise gdl_exception.StopExtraction()
            response = original_request(session, *args, **kwargs)
            if worker is not None and getattr(_SLEEP_LOCAL, "context", None) == "gallery":
                worker._set_active_response(response)
            return response

        Session.request = tracked_request
        _GALLERY_REQUEST_PATCHED = True


def _install_gallery_receive_patch() -> None:
    global _GALLERY_RECEIVE_PATCHED
    with _GALLERY_RECEIVE_PATCH_LOCK:
        if _GALLERY_RECEIVE_PATCHED:
            return
        from gallery_dl import exception as gdl_exception
        from gallery_dl.downloader import http as http_downloader

        def wrap_receive(original_receive):
            def interruptible_receive(downloader, fp, content, bytes_total, bytes_start):
                worker = getattr(_SLEEP_LOCAL, "worker", None)
                if worker is None:
                    return original_receive(downloader, fp, content, bytes_total, bytes_start)

                def checked_content():
                    downloaded = bytes_start
                    for chunk in content:
                        if getattr(worker, "_stop", False):
                            try:
                                worker._close_active_response()
                            except Exception:
                                pass
                            raise gdl_exception.StopExtraction()
                        downloaded += len(chunk)
                        worker._emit_gallery_download_progress(downloaded, bytes_total)
                        yield chunk

                return original_receive(downloader, fp, checked_content(), bytes_total, bytes_start)

            return interruptible_receive

        http_downloader.HttpDownloader.receive = wrap_receive(http_downloader.HttpDownloader.receive)
        http_downloader.HttpDownloader._receive_rate = wrap_receive(http_downloader.HttpDownloader._receive_rate)
        _GALLERY_RECEIVE_PATCHED = True


def _install_external_process_patch() -> None:
    global _EXTERNAL_POPEN_PATCHED
    _yt_dlp()
    import yt_dlp.downloader.external as external_downloader

    with _EXTERNAL_POPEN_PATCH_LOCK:
        if _EXTERNAL_POPEN_PATCHED:
            return
        original_popen = external_downloader.Popen

        def tracked_popen(*args, **kwargs):
            process = original_popen(*args, **kwargs)
            worker = getattr(_EXTERNAL_PROCESS_LOCAL, "worker", None)
            if worker is not None:
                worker._set_active_process(process)
            return process

        external_downloader.Popen = tracked_popen
        _EXTERNAL_POPEN_PATCHED = True




def _is_sadpanda_http_retry_sleep(worker, context, seconds) -> bool:
    if worker is None or context != "gallery":
        return False
    try:
        delay = float(seconds)
    except Exception:
        return False
    if delay <= 0 or delay > 10:
        return False
    try:
        from url_rules import is_ehentai_url
        if not is_ehentai_url(getattr(worker, "link", "")):
            return False
    except Exception:
        return False
    try:
        for frame in inspect.stack(context=0)[2:12]:
            filename = (frame.filename or "").replace("/", "\\").lower()
            if filename.endswith("gallery_dl\\downloader\\http.py") and frame.function == "_download_impl":
                return True
    except Exception:
        return False
    return False


def _sadpanda_retry_message(worker) -> str:
    return f"Download ({worker.id}) SadPanda image host timed out. Retrying current image in 10 seconds..."

def _install_sleep_patch() -> None:
    global _SLEEP_PATCHED
    with _SLEEP_PATCH_LOCK:
        if _SLEEP_PATCHED:
            return

        def interruptible_sleep(seconds):
            worker = getattr(_SLEEP_LOCAL, "worker", None)
            if worker is None:
                return _ORIGINAL_TIME_SLEEP(seconds)
            context = getattr(_SLEEP_LOCAL, "context", "native")
            sadpanda_http_retry_sleep = (
                not getattr(_SLEEP_LOCAL, "fixed_internal", False)
                and _is_sadpanda_http_retry_sleep(worker, context, seconds)
            )
            if sadpanda_http_retry_sleep:
                target = 10.0
            elif getattr(_SLEEP_LOCAL, "fixed_internal", False):
                target = max(0.0, float(seconds))
            elif context == "gallery":
                target = max(0.0, float(getattr(worker, "sleep_seconds", seconds)))
            elif context == "native":
                playlist_sleep = getattr(worker, "_native_playlist_sleep_seconds", None)
                try:
                    is_playlist_sleep = playlist_sleep is not None and abs(float(seconds) - float(playlist_sleep)) < 0.001
                except Exception:
                    is_playlist_sleep = False
                target = max(0.0, float(getattr(worker, "sleep_seconds", seconds) if is_playlist_sleep else seconds))
            else:
                target = max(0.0, float(seconds))
            if context == "gallery":
                fixed_internal = getattr(_SLEEP_LOCAL, "fixed_internal", False)
                if not fixed_internal and getattr(worker, "_skip_next_gallery_sleep", False):
                    worker._skip_next_gallery_sleep = False
                    return
                if sadpanda_http_retry_sleep:
                    logger.info(_sadpanda_retry_message(worker))
                elif not fixed_internal:
                    logger.info(f"Download ({worker.id}) Sleeping {target:g} second{'s' if target != 1 else ''} (download).")
            deadline = time.monotonic() + target
            while True:
                if getattr(worker, "_stop", False):
                    if context == "gallery":
                        from gallery_dl import exception as gdl_exception
                        raise gdl_exception.StopExtraction()
                    yt_dlp = _yt_dlp()
                    raise yt_dlp.utils.DownloadCancelled("User cancelled download.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                _ORIGINAL_TIME_SLEEP(min(0.1, remaining))

        time.sleep = interruptible_sleep
        _SLEEP_PATCHED = True


def _clear_completed_process(worker) -> None:
    try:
        process = worker._process_tracker.current()
        if process is not None and getattr(process, "poll", lambda: None)() is not None:
            worker._clear_active_process(process)
    except Exception:
        pass
