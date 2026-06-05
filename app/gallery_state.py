import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class GalleryRunState:
    def __init__(self):
        self.downloaded: list[str] = []
        self.files: list[Path] = []
        self._seen_files: set[Path] = set()
        self._total_size = 0
        self.partial_continue_logged = False

    def current_created_files(self) -> list[Path]:
        return [path for path in self.files if path.is_file() and not path.name.endswith(".part")]

    def current_created_size(self) -> int:
        return self._total_size

    def record_download_result(self, url: str, path: Path, *, worker_id: int, existed_before: bool = False) -> None:
        is_complete_file = path.is_file() and not path.name.endswith(".part")
        if is_complete_file and existed_before and not self.partial_continue_logged:
            logger.info(f"Download ({worker_id}) Partial batch download detected. Continuing...")
            self.partial_continue_logged = True
        if is_complete_file and path not in self._seen_files:
            self.files.append(path)
            self._seen_files.add(path)
            try:
                self._total_size += path.stat().st_size
            except OSError:
                pass
        self.downloaded.append(url)
