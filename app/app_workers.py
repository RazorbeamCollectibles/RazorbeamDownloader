from __future__ import annotations

import sys

from utils import ensure_python_deps_path, reset_downloaded_dependency_modules

_DEP_WORKER_CLS = None
_DOWNLOAD_WORKER_CLS = None


def dependency_worker_cls():
    global _DEP_WORKER_CLS
    if _DEP_WORKER_CLS is None:
        from dep_dl import DepWorker

        _DEP_WORKER_CLS = DepWorker
    return _DEP_WORKER_CLS


def download_worker_cls():
    global _DOWNLOAD_WORKER_CLS
    if _DOWNLOAD_WORKER_CLS is None:
        ensure_python_deps_path()
        reset_downloaded_dependency_modules()
        for module_name in (
            "cancellation_runtime",
            "http_client",
            "worker_run",
            "worker",
            "youtube_pipeline",
            "downloaders.gallery_dl_runner",
            "downloaders.archive_org",
            "downloaders.hls_fallbacks",
            "downloaders.page_fallbacks",
            "downloaders.plain_mp4",
            "downloaders.article_social",
            "downloaders.webpage",
            "downloaders.script_fallbacks",
            "downloaders.segmented",
            "downloaders.reddit",
            "downloaders.threads",
        ):
            sys.modules.pop(module_name, None)
        from worker import DownloadWorker

        _DOWNLOAD_WORKER_CLS = DownloadWorker
    return _DOWNLOAD_WORKER_CLS
