from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class DependencyActionsMixin:
    def run_update(self):
        logger.info("Initiating update sequence for yt-dlp and dependencies...")
        self.pb_update.setEnabled(False)
        if not self.start_dependency_worker(update_ytdlp=True):
            self.pb_update.setEnabled(True)

    def on_dep_progress(self, status):
        logger.info(status)

    def on_dep_finished(self):
        if getattr(self, "dep_worker", None):
            self.dep_worker.deleteLater()
            self.dep_worker = None
        self.dependencies_ready = True
        self.pb_download.setEnabled(bool(self.workers))
        self.pb_update.setEnabled(True)
        self.pb_send_to_queue.setEnabled(True)
        self.process_pending_autostarts()
        self.schedule_pending_downloads()
        if self.startup_cookie_browser:
            browser = self.startup_cookie_browser
            self.startup_cookie_browser = None
            self.ready_logged = True
            self.test_cookie(browser, announce_ready=True)
        else:
            self.log_ready()

    def process_pending_autostarts(self):
        if not self.pending_autostart_links:
            return
        pending = list(dict.fromkeys(self.pending_autostart_links))
        self.pending_autostart_links = []
        logger.info("Dependency checks completed; processing queued link(s).")
        for link in pending:
            self._autostart_url(link)
