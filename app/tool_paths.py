import shutil
import sys

from utils import BIN_DIR


def installed_tool_path(name: str) -> str | None:
    exe_name = f"{name}.exe" if sys.platform == "win32" else name
    path = BIN_DIR / exe_name
    return str(path) if path.exists() else None


def installed_or_system_tool(name: str) -> str | None:
    return installed_tool_path(name) or shutil.which(name)


def tool_or_name(name: str) -> str:
    return installed_or_system_tool(name) or name
