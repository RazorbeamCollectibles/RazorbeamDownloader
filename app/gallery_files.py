import hashlib
import logging
import re
from pathlib import Path

from downloaders.filename import get_unique_path

logger = logging.getLogger(__name__)

_HASH_CHUNK_SIZE = 1024 * 1024


def _sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def remove_duplicate_files(files: list[Path], *, worker_id: int) -> int:
    """Remove byte-identical files created by one gallery-dl run."""
    seen: dict[tuple[int, str], Path] = {}
    removed = 0
    for file_path in sorted((Path(path) for path in files), key=lambda p: p.name.lower()):
        try:
            if not file_path.is_file():
                continue
            size = file_path.stat().st_size
            digest = _sha1_file(file_path)
            key = (size, digest)
            if key in seen:
                file_path.unlink()
                removed += 1
                logger.info(f"Download ({worker_id}) Removed duplicate media file: {file_path.name}")
            else:
                seen[key] = file_path
        except Exception as e:
            logger.warning(f"Download ({worker_id}) Duplicate media cleanup skipped for {file_path}: {e}")
    return removed


def rename_numbered_gallery_files(files: list[Path]) -> list[Path]:
    existing = [Path(path) for path in files if Path(path).is_file()]
    if len(existing) <= 1:
        return existing
    existing = sorted(existing, key=lambda path: path.name.lower())
    base_stem = re.sub(r"\s*\(\d+\)$", "", existing[0].stem).strip() or "instagram"
    renamed = []
    current_set = {path.resolve() for path in existing}
    for index, path in enumerate(existing, start=1):
        desired = path.with_name(f"{base_stem} ({index}){path.suffix}")
        if desired.resolve() == path.resolve():
            renamed.append(path)
            continue
        target = desired
        if target.exists() and target.resolve() not in current_set:
            target = get_unique_path(path.parent, desired.name)
        try:
            path.replace(target)
            renamed.append(target)
        except OSError:
            renamed.append(path)
    return renamed
