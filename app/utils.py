from pathlib import Path
import importlib.machinery
import os
import sys

from PySide6 import QtCore

_LOCAL_APPDATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
LOCAL_DATA_DIR = _LOCAL_APPDATA / "RazorbeamCollectibles" / "RazorbeamDownloader"
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
ROOT = LOCAL_DATA_DIR if getattr(sys, "frozen", False) else Path(__file__).parent
ROOT.mkdir(parents=True, exist_ok=True)
BIN_DIR = LOCAL_DATA_DIR / "dependencies"
PY_DEPS_ROOT = BIN_DIR / "python"
COOKIES_DIR = BIN_DIR / "cookies"
MEMORY_DIR = BIN_DIR / "memory"
TV_MOVIES_DATA_DIR = BIN_DIR / "tv_movies"
CATALOG_DATA_DIR = BIN_DIR / "catalog"
SHARED_COLOR_SCHEMES_DIR = _LOCAL_APPDATA / "RazorbeamCollectibles" / "RazorbeamColorSchemes"
for _runtime_dir in (
    LOCAL_DATA_DIR,
    BIN_DIR,
    PY_DEPS_ROOT,
    COOKIES_DIR,
    MEMORY_DIR,
    TV_MOVIES_DATA_DIR,
    CATALOG_DATA_DIR,
    SHARED_COLOR_SCHEMES_DIR,
):
    _runtime_dir.mkdir(parents=True, exist_ok=True)
_PY_DEPS_DIR = None


def migrate_local_data_file(legacy_path: Path, destination: Path) -> Path:
    """Move a loose runtime-data file into its permanent dependency folder."""
    try:
        if not legacy_path.is_file():
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_file() and destination.stat().st_mtime >= legacy_path.stat().st_mtime:
            legacy_path.unlink()
        else:
            legacy_path.replace(destination)
    except OSError:
        pass
    return destination


def _has_compatible_extension(path, package, stem):
    package_dir = path / package
    suffixes = tuple(importlib.machinery.EXTENSION_SUFFIXES)
    if not package_dir.is_dir():
        return False
    for suffix in suffixes:
        if (package_dir / f"{stem}{suffix}").is_file():
            return True
    return False


def _compiled_extensions_are_compatible(path):
    suffixes = tuple(importlib.machinery.EXTENSION_SUFFIXES)
    py_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    try:
        extensions = list(path.rglob("*.pyd"))
    except OSError:
        return False
    for extension in extensions:
        name = extension.name.lower()
        if ".cp" in name and f".{py_tag}" not in name:
            return False
        if not name.endswith(suffixes):
            return False
    return True


def _has_compatible_compiled_dependencies(path):
    return (
        _has_compatible_extension(path, "PIL", "_imaging")
        and _has_compatible_extension(path, "curl_cffi", "_wrapper")
        and _compiled_extensions_are_compatible(path)
    )


def _is_complete_python_deps_dir(path):
    required = (
        Path("yt_dlp") / "__init__.py",
        Path("yt_dlp") / "__main__.py",
        Path("yt_dlp") / "version.py",
        Path("gallery_dl") / "__init__.py",
        Path("curl_cffi") / "__init__.py",
        Path("requests") / "__init__.py",
    )
    try:
        return (
            path.is_dir()
            and all((path / marker).is_file() for marker in required)
            and _has_compatible_compiled_dependencies(path)
        )
    except OSError:
        return False


def _select_python_deps_dir():
    if PY_DEPS_ROOT.exists():
        try:
            candidates = list(PY_DEPS_ROOT.iterdir())
        except OSError:
            candidates = []
        slots = [path for path in candidates if _is_complete_python_deps_dir(path)]
        if slots:
            def slot_mtime(path):
                try:
                    return path.stat().st_mtime
                except OSError:
                    return 0

            return max(slots, key=slot_mtime)
    return PY_DEPS_ROOT / "pending"


def python_deps_dir():
    global _PY_DEPS_DIR
    if _PY_DEPS_DIR is None:
        _PY_DEPS_DIR = _select_python_deps_dir()
    return _PY_DEPS_DIR


def reset_python_deps_dir_cache():
    global _PY_DEPS_DIR
    _PY_DEPS_DIR = None


def ensure_python_deps_path():
    deps_dir = python_deps_dir()
    deps_path = str(deps_dir)
    if deps_path in sys.path:
        sys.path.remove(deps_path)
    sys.path.insert(0, deps_path)
    return deps_dir


def reset_downloaded_dependency_modules():
    prefixes = (
        "Brotli",
        "brotli",
        "certifi",
        "cffi",
        "charset_normalizer",
        "curl_cffi",
        "gallery_dl",
        "idna",
        "mutagen",
        "PIL",
        "pycparser",
        "Cryptodome",
        "requests",
        "urllib3",
        "websockets",
        "yt_dlp",
        "yt_dlp_ejs",
    )
    for name in list(sys.modules):
        if name in prefixes or name.startswith(tuple(prefix + "." for prefix in prefixes)):
            sys.modules.pop(name, None)


def load_toml(path):
    import tomllib

    with open(path, "rb") as file:
        return tomllib.load(file)


def save_toml(path, data):
    import tomlkit

    with open(path, "w", encoding="utf-8") as file:
        file.write(tomlkit.dumps(data))


class ItemRoles:
    IdRole = QtCore.Qt.UserRole
    LinkRole = QtCore.Qt.UserRole + 1
    PathRole = QtCore.Qt.UserRole + 2
    PresetRole = QtCore.Qt.UserRole + 3
    ConfigRole = QtCore.Qt.UserRole + 4
    SavedFilesRole = QtCore.Qt.UserRole + 5
    SleepSecondsRole = QtCore.Qt.UserRole + 6
    ConfigSignatureRole = QtCore.Qt.UserRole + 7
    MissingFilesRole = QtCore.Qt.UserRole + 8
    SavedFileIdentitiesRole = QtCore.Qt.UserRole + 9
    HandoffTargetRole = QtCore.Qt.UserRole + 10
    HaltedProgressRole = QtCore.Qt.UserRole + 11
    CookieRetryAllowedRole = QtCore.Qt.UserRole + 12
    CookiePromptedRole = QtCore.Qt.UserRole + 13
    ResumeSourceIdRole = QtCore.Qt.UserRole + 14
    WebpageRetryRole = QtCore.Qt.UserRole + 15
    PreviewReplacementRole = QtCore.Qt.UserRole + 16
    ArticleMediaParentRole = QtCore.Qt.UserRole + 17
    ArticleMediaOrderRole = QtCore.Qt.UserRole + 18
    SortValueRole = QtCore.Qt.UserRole + 20


def saved_file_identity(path):
    try:
        stat = Path(path).stat()
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except OSError:
        return None


class TreeColumn:
    TITLE = 0
    SIZE = 1
    PROGRESS = 2
    STATUS = 3
    BATCH = 4
