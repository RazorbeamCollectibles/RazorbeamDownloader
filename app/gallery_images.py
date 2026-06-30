from __future__ import annotations

import logging
from pathlib import Path

from downloaders.filename import get_unique_path
from utils import ensure_python_deps_path

logger = logging.getLogger(__name__)


def convert_webp_to_jpg(path: Path, *, worker_id: int | None = None) -> Path:
    path = Path(path)
    if not path.is_file() or path.suffix.lower() != ".webp":
        return path
    try:
        ensure_python_deps_path()
        from PIL import Image
    except ImportError as exc:
        prefix = f"Download ({worker_id}) " if worker_id is not None else ""
        logger.warning(f"{prefix}Gallery WebP to JPG conversion skipped: Pillow is not usable ({exc}).")
        return path

    try:
        jpg_path = get_unique_path(path.parent, path.with_suffix(".jpg").name)
        with Image.open(path) as img:
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                background = Image.new("RGB", img.size, (255, 255, 255))
                mask = img.split()[3] if img.mode == "RGBA" else None
                background.paste(img, mask=mask)
                img = background
            else:
                img = img.convert("RGB")
            img.save(jpg_path, "JPEG", quality=95)
        path.unlink()
        return jpg_path
    except Exception as exc:
        prefix = f"Download ({worker_id}) " if worker_id is not None else ""
        logger.warning(f"{prefix}Gallery WebP to JPG conversion failed for {path.name}: {exc}")
        return path


def convert_webp_files_to_jpg(files: list[Path], *, worker_id: int | None = None, enabled: bool = True) -> list[Path]:
    if not enabled:
        return files
    return [convert_webp_to_jpg(Path(path), worker_id=worker_id) for path in files]
