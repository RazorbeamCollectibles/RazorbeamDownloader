from __future__ import annotations

# Compatibility re-exports. DownloadWorker lazy-imports the focused modules directly
# so normal app startup does not pay for every generic video fallback path.
from downloaders.hls_fallbacks import download_encoded_hls
from downloaders.page_fallbacks import download_dplayer_artplayer_sources, download_jwplayer_sources, download_vidara_stream, download_video_host_link, download_video_map
from downloaders.plain_mp4 import download_page_mp4
from downloaders.script_fallbacks import download_ajax_reversebuffer, download_hash_embed, download_kvs_obfuscated

__all__ = [
    "download_ajax_reversebuffer",
    "download_encoded_hls",
    "download_hash_embed",
    "download_jwplayer_sources",
    "download_dplayer_artplayer_sources",
    "download_kvs_obfuscated",
    "download_page_mp4",
    "download_vidara_stream",
    "download_video_host_link",
    "download_video_map",
]
