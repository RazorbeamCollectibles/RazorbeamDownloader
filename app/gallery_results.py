from dataclasses import dataclass
from pathlib import Path

from downloaders.filename import format_file_size
from utils import ItemRoles, TreeColumn


@dataclass
class GalleryMetadata:
    link: str
    is_instagram: bool = False
    instagram_username: str | None = None
    instagram_type: str = "image"
    is_twitter: bool = False
    twitter_username: str | None = None
    twitter_display_name: str | None = None
    twitter_content: str | None = None
    is_catbox: bool = False
    catbox_filename: str | None = None
    is_booru: bool = False
    is_ehentai: bool = False
    filesize_format: str = "binary"


def display_title(metadata: GalleryMetadata) -> str:
    return metadata.link


def final_updates(metadata: GalleryMetadata, files: list[Path], total_expected: int | None):
    count = len([path for path in files if path.is_file()])
    total_size = sum(path.stat().st_size for path in files if path.is_file())
    updates = [
        (TreeColumn.TITLE, display_title(metadata)),
        (TreeColumn.PROGRESS, "100%"),
        (TreeColumn.SIZE, format_file_size(total_size, metadata.filesize_format)),
    ]
    if total_expected and total_expected > 1:
        updates.append((TreeColumn.BATCH, f"{min(count, total_expected)}/{total_expected}"))
    elif metadata.is_booru or metadata.is_ehentai:
        updates.append((TreeColumn.BATCH, f"{count}/?"))
    elif count > 1:
        updates.append((TreeColumn.BATCH, f"{count}/{count}"))
    else:
        updates.append((TreeColumn.BATCH, "-"))
    updates.append((ItemRoles.SavedFilesRole, [str(path) for path in files if path.is_file()]))
    return updates
