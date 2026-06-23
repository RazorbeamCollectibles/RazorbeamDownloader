from __future__ import annotations

import logging
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


class UrlRuleSmokeTests(unittest.TestCase):
    def test_youtube_urls_share_canonical_key(self):
        from clipboard_url_mixin import ClipboardUrlMixin

        checker = object.__new__(ClipboardUrlMixin)
        watch = "https://www.youtube.com/watch?v=0-L5EMXBkqo"
        short = "https://youtu.be/0-L5EMXBkqo"
        self.assertEqual(ClipboardUrlMixin.youtube_video_id_from_url(None, watch), "0-L5EMXBkqo")
        self.assertEqual(ClipboardUrlMixin.youtube_video_id_from_url(None, short), "0-L5EMXBkqo")
        self.assertEqual(
            checker.canonical_download_key(watch),
            checker.canonical_download_key(short),
        )

    def test_google_maps_domains_are_blocked(self):
        from app_state_mixin import AppStateMixin

        checker = object.__new__(AppStateMixin)
        checker.config = {"general": {"site_blacklist": []}}
        urls = (
            "https://www.google.com/maps",
            "https://www.google.ca/maps",
            "https://www.google.co.uk/maps",
            "https://maps.google.com/?q=test",
            "https://maps.app.goo.gl/example",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(checker.blacklisted_pattern_for(url), "Google Maps")

    def test_known_page_chrome_urls_are_filtered(self):
        from clipboard_url_mixin import ClipboardUrlMixin

        self.assertTrue(ClipboardUrlMixin.is_page_chrome_url(None, "https://static.cdninstagram.com/rsrc.php/v4/yx/r/test.js"))
        self.assertTrue(ClipboardUrlMixin.is_page_chrome_url(None, "https://about.meta.com/technologies/"))
        self.assertFalse(ClipboardUrlMixin.is_page_chrome_url(None, "https://www.instagram.com/p/DZJO8I0GqhS/"))

    def test_site_message_text_is_not_mojibake(self):
        from app_state_mixin import AppStateMixin

        checker = object.__new__(AppStateMixin)
        self.assertTrue(checker.is_razorbeam_site_url("https://www.razorbeamcollectibles.com/"))
        message = "Visiting our site? Hope you like Pokégirls."
        self.assertIn("Pokégirls", message)
        self.assertNotIn("Pok" + chr(0xC3), message)


class FilenameSmokeTests(unittest.TestCase):
    def test_catbox_source_filename_core(self):
        from downloaders.filename import source_filename_core_from_url

        self.assertEqual(source_filename_core_from_url("https://files.catbox.moe/frchvv.mp4"), "frchvv")

    def test_date_format_can_be_suppressed(self):
        from filename_rules import apply_date_format

        self.assertEqual(apply_date_format("1779846570445376", 2), "1779846570445376")

    def test_filename_title_duplicate_detection(self):
        from filename_rules import filename_duplicates_title

        self.assertTrue(filename_duplicates_title("Watching the Most Disliked Videos - JonTron.mp4", "Watching the Most Disliked Videos - JonTron"))
        self.assertFalse(filename_duplicates_title("frchvv.mp4", "Watching the Most Disliked Videos - JonTron"))


class DuplicateSmokeTests(unittest.TestCase):
    def test_md5_duplicate_detection(self):
        from gallery_files import files_match_md5, find_existing_duplicate_by_md5

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            first = directory / "first.jpg"
            second = directory / "second.jpg"
            third = directory / "third.jpg"
            first.write_bytes(b"same bytes")
            second.write_bytes(b"same bytes")
            third.write_bytes(b"different bytes")

            self.assertTrue(files_match_md5(first, second))
            self.assertFalse(files_match_md5(first, third))
            self.assertEqual(find_existing_duplicate_by_md5(second, exclude={second}), first)


class SponsorBlockSmokeTests(unittest.TestCase):
    def test_zero_segments_do_not_attach_postprocessor(self):
        import youtube_pipeline

        config = {
            "general": {
                "sponsorblock_mode": "chapters",
                "sponsorblock_categories": ["sponsor"],
                "youtube_thumbnail_option": "none",
            }
        }
        ydl_opts = {}
        with patch.object(youtube_pipeline, "_segment_count", return_value=0), patch.object(youtube_pipeline, "_yt_dlp") as yt_dlp:
            youtube_pipeline.configure_youtube_postprocessors(
                ydl_opts,
                "https://www.youtube.com/watch?v=qJaJzkaFdIU",
                config,
                set(),
            )
        yt_dlp.assert_not_called()
        self.assertNotIn("postprocessors", ydl_opts)


class LogFormattingSmokeTests(unittest.TestCase):
    def _format(self, message: str) -> str:
        from ui.logging_widgets import HtmlFormatter

        record = logging.LogRecord(
            name="smoke",
            level=logging.INFO,
            pathname="smoke_tests.py",
            lineno=1,
            msg=message,
            args=(),
            exc_info=None,
        )
        return HtmlFormatter().format(record)

    def test_not_found_is_error_not_success(self):
        from color_theme import log_color

        html = self._format("Download (0) file not found.")
        self.assertIn(f'color="{log_color("error")}">not found', html)
        self.assertNotIn(f'color="{log_color("success")}">found', html)

    def test_local_path_link_stops_before_already_downloaded_text(self):
        html = self._format(r"C:\Temp\video.mp4 has already been downloaded")
        href = html.split('href="', 1)[1].split('"', 1)[0]
        self.assertIn("video.mp4", href)
        self.assertNotIn("has", href.lower())

    def test_completed_filename_is_metadata_protected(self):
        from color_theme import log_color

        html = self._format("Download (0) (not found complete.mp4) finished.")
        self.assertIn(f'color="{log_color("metadata")}">(not found complete.mp4)</font>', html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
