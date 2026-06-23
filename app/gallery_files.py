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


def _md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def files_match_md5(left: Path, right: Path) -> bool:
    try:
        left = Path(left)
        right = Path(right)
        if not left.is_file() or not right.is_file():
            return False
        if left.stat().st_size != right.stat().st_size:
            return False
        return _md5_file(left) == _md5_file(right)
    except OSError:
        return False


def find_existing_duplicate_by_md5(path: Path, *, exclude: set[Path] | None = None) -> Path | None:
    try:
        path = Path(path)
        if not path.is_file() or path.name.endswith(".part"):
            return None
        excluded = set()
        for excluded_path in exclude or set():
            try:
                excluded.add(Path(excluded_path).resolve())
            except OSError:
                excluded.add(Path(excluded_path).absolute())
        size = path.stat().st_size
        digest = _md5_file(path)
        for candidate in sorted(path.parent.iterdir(), key=lambda p: p.name.lower()):
            try:
                if not candidate.is_file() or candidate.name.endswith(".part"):
                    continue
                try:
                    resolved = candidate.resolve()
                except OSError:
                    resolved = candidate.absolute()
                if resolved in excluded:
                    continue
                if candidate.stat().st_size != size:
                    continue
                if _md5_file(candidate) == digest:
                    return candidate
            except OSError:
                continue
    except OSError:
        return None
    return None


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


def remove_duplicate_files_against_directory(files: list[Path], *, worker_id: int) -> int:
    """Remove byte-identical newly created files when the output folder already has them."""
    candidates = []
    seen_paths = set()
    for path in files:
        file_path = Path(path)
        try:
            resolved = file_path.resolve()
        except OSError:
            resolved = file_path.absolute()
        if resolved in seen_paths or not file_path.is_file() or file_path.name.endswith(".part"):
            continue
        seen_paths.add(resolved)
        candidates.append(file_path)

    if not candidates:
        return 0

    candidate_sizes = set()
    for path in candidates:
        try:
            candidate_sizes.add(path.stat().st_size)
        except OSError:
            pass

    preserved: dict[tuple[int, str], Path] = {}
    candidate_resolved = {path.resolve() for path in candidates}
    for directory in {path.parent for path in candidates}:
        try:
            existing_files = list(directory.iterdir())
        except OSError:
            continue
        for existing in existing_files:
            try:
                if not existing.is_file() or existing.name.endswith(".part"):
                    continue
                if existing.resolve() in candidate_resolved:
                    continue
                size = existing.stat().st_size
                if size not in candidate_sizes:
                    continue
                key = (size, _sha1_file(existing))
                preserved.setdefault(key, existing)
            except OSError:
                continue

    current: dict[tuple[int, str], Path] = {}
    removed = 0
    for path in sorted(candidates, key=lambda p: p.name.lower()):
        try:
            size = path.stat().st_size
            key = (size, _sha1_file(path))
            if key in preserved or key in current:
                path.unlink()
                removed += 1
                logger.info(f"Download ({worker_id}) Removed duplicate media file: {path.name}")
            else:
                current[key] = path
        except Exception as e:
            logger.warning(f"Download ({worker_id}) Duplicate media cleanup skipped for {path}: {e}")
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
