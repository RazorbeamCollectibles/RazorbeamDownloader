import io
import logging
import sys
import threading


# gallery-dl configuration is process-global. Downloads and catalog scans must
# never reconfigure it at the same time.
GALLERY_OPERATION_LOCK = threading.Lock()


class GalleryQuietContext:
    def __init__(self, *, suppress_twitter_chatter: bool = False):
        self.suppress_twitter_chatter = suppress_twitter_chatter
        self.stdout_original = None
        self.stderr_original = None
        self.quiet_loggers = []
        self.original_levels = []
        self.chatter_filter = None
        self.filtered_handlers = []

    def __enter__(self):
        self.stdout_original = sys.stdout
        self.stderr_original = sys.stderr
        self.quiet_loggers = [
            logging.getLogger(name)
            for name in (
                "gallery_dl",
                "gallery_dl.output",
                "gallery_dl.downloader",
                "gallery_dl.downloader.http",
                "urllib3",
                "urllib3.connectionpool",
                "requests",
                "cookies",
                "cache",
                "output",
                "connectionpool",
            )
        ]
        self.original_levels = [log.level for log in self.quiet_loggers]

        class _HttpChatterFilter(logging.Filter):
            def __init__(self, suppress_twitter: bool):
                super().__init__()
                self.suppress_twitter = suppress_twitter

            def filter(self, record):
                message = record.getMessage()
                if self.suppress_twitter and (
                    "/i/api/graphql/" in message
                    or "video.twimg.com" in message
                    or 'https://x.com:443 "GET ' in message
                    or 'https://twitter.com:443 "GET ' in message
                ):
                    return False
                return True

        self.chatter_filter = _HttpChatterFilter(self.suppress_twitter_chatter)
        for handler in logging.getLogger().handlers:
            handler.addFilter(self.chatter_filter)
            self.filtered_handlers.append(handler)
        for log in self.quiet_loggers:
            log.setLevel(logging.WARNING)
        if sys.stdout is None:
            sys.stdout = io.StringIO()
        if sys.stderr is None:
            sys.stderr = io.StringIO()
        return self

    def __exit__(self, exc_type, exc, traceback):
        for handler in self.filtered_handlers:
            try:
                handler.removeFilter(self.chatter_filter)
            except Exception:
                pass
        for log, level in zip(self.quiet_loggers, self.original_levels):
            log.setLevel(level)
        sys.stdout = self.stdout_original
        sys.stderr = self.stderr_original
        return False
