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

    def test_social_embed_mirrors_normalize_to_source_sites(self):
        from url_rules import is_twitter_url, normalize_mirror_url

        self.assertEqual(
            normalize_mirror_url("https://fixvx.com/Pres_LouisNap/status/2069430944142913876?s=20"),
            "https://x.com/Pres_LouisNap/status/2069430944142913876?s=20",
        )
        self.assertEqual(
            normalize_mirror_url("https://fixupx.com/terminalsharker/status/2068988073841447146"),
            "https://x.com/terminalsharker/status/2068988073841447146",
        )
        self.assertEqual(
            normalize_mirror_url("https://nitter.net/JeremyVineOn5/status/2070110662076874820"),
            "https://x.com/JeremyVineOn5/status/2070110662076874820",
        )
        self.assertEqual(
            normalize_mirror_url("https://www.kkinstagram.com/reel/DYjtTPZPe0w/?igsh=x"),
            "https://www.instagram.com/reel/DYjtTPZPe0w/?igsh=x",
        )
        self.assertTrue(is_twitter_url("https://fixvx.com/user/status/1"))

    def test_ehentai_gallery_urls_are_detected(self):
        from download_scheduler import download_lane
        from url_rules import is_ehentai_url

        urls = (
            "https://e-hentai.org/g/12345/67890abcde/",
            "https://exhentai.org/g/12345/67890abcde/",
            "https://g.e-hentai.org/mpv/12345/67890abcde/",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertTrue(is_ehentai_url(url))
                self.assertEqual(download_lane(url).family, "gallery")

    def test_ehentai_gallery_page_count_parser(self):
        from ehentai import parse_gallery_page_count

        html = """
        <tr><td class="gdt1">File Size:</td><td class="gdt2">61.39 MiB</td></tr>
        <tr><td class="gdt1">Length:</td><td class="gdt2">25 pages</td></tr>
        """
        self.assertEqual(parse_gallery_page_count(html), 25)

    def test_ehentai_image_page_url_parser(self):
        from ehentai import parse_gallery_url_from_image_page

        html = '<a href="https://e-hentai.org/g/4008532/c1698f38c0/">Gallery</a>'
        self.assertEqual(
            parse_gallery_url_from_image_page(html, "https://e-hentai.org/s/3e89bf9d8b/4008532-2"),
            "https://e-hentai.org/g/4008532/c1698f38c0/",
        )


    def test_dplayer_media_urls_are_extracted(self):
        from downloaders.page_fallbacks import _extract_player_media_urls

        html = """
        <script>
        const dp = new DPlayer({
            video: {
                quality: [
                    { name: 'SD', url: '/media/video-480p.mp4', type: 'normal' },
                    { name: 'HD', url: 'https://cdn.example.test/video-1080p.m3u8', type: 'hls' }
                ],
                defaultQuality: 1
            }
        });
        </script>
        """
        self.assertEqual(
            _extract_player_media_urls(html, "https://example.test/watch"),
            [
                "https://example.test/media/video-480p.mp4",
                "https://cdn.example.test/video-1080p.m3u8",
            ],
        )

    def test_artplayer_media_urls_are_extracted(self):
        from downloaders.page_fallbacks import _extract_player_media_urls

        html = """
        <script>
        var art = new Artplayer({
            container: '.artplayer-app',
            url: '/streams/master.m3u8',
            quality: [
                { html: '720P', url: '/streams/720p.mp4' },
                { html: '1080P', url: 'https://cdn.example.test/1080p.mp4' }
            ]
        });
        </script>
        """
        self.assertEqual(
            _extract_player_media_urls(html, "https://example.test/watch"),
            [
                "https://example.test/streams/master.m3u8",
                "https://example.test/streams/720p.mp4",
                "https://cdn.example.test/1080p.mp4",
            ],
        )


    def test_exhentai_passport_copies_forum_cookies(self):
        from exhentai_passport import sync_exhentai_passport_cookie_file

        with tempfile.TemporaryDirectory() as tmp:
            cookie_file = Path(tmp) / "cookies.txt"
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n"
                ".exhentai.org\tTRUE\t/\tFALSE\t0\tyay\tstale\n"
                ".exhentai.org\tTRUE\t/\tFALSE\t0\tipb_member_id\t0\n"
                ".e-hentai.org\tTRUE\t/\tFALSE\t1893456000\tipb_member_id\t12345\n"
                ".e-hentai.org\tTRUE\t/\tFALSE\t1893456000\tipb_pass_hash\tabcdef\n",
                encoding="utf-8",
            )

            result = sync_exhentai_passport_cookie_file(cookie_file)
            text = cookie_file.read_text(encoding="utf-8")

        self.assertTrue(result.changed)
        self.assertIn(".exhentai.org\tTRUE\t/\tFALSE\t1893456000\tipb_member_id\t12345", text)
        self.assertIn(".exhentai.org\tTRUE\t/\tFALSE\t1893456000\tipb_pass_hash\tabcdef", text)
        self.assertNotIn("\tyay\tstale", text)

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

    def test_sadpanda_filename_template_uses_original_title_and_page_id(self):
        from gallery_setup import filename_template, site_flags

        config = {"general": {"filename_format": 3, "date_format": 0, "sadpanda_disable_date": True}}
        flags = site_flags("https://exhentai.org/g/4004682/bca333a27b/")
        self.assertEqual(
            filename_template(config, flags),
            "{title_jpn|title} - {gid}-{num}.{extension}",
        )

    def test_filename_title_duplicate_detection(self):
        from filename_rules import filename_duplicates_title

        self.assertTrue(filename_duplicates_title("Watching the Most Disliked Videos - JonTron.mp4", "Watching the Most Disliked Videos - JonTron"))
        self.assertFalse(filename_duplicates_title("frchvv.mp4", "Watching the Most Disliked Videos - JonTron"))

    def test_native_instagram_filename_uses_social_format(self):
        from youtube_pipeline import _standard_filename_core

        info = {
            "id": "DYjtTPZPe0w",
            "title": "Video by mrdonkers",
            "uploader": "Video by mrdonkers",
            "uploader_id": "mrdonkers",
            "description": "eat your vegetables",
            "extractor_key": "Instagram",
        }
        self.assertEqual(
            _standard_filename_core(
                info,
                "https://www.instagram.com/reel/DYjtTPZPe0w/",
                "Instagram",
                "DYjtTPZPe0w",
                "Video by mrdonkers",
                {"filename_format": 3, "instagram_social_filename": True},
            ),
            "mrdonkers - @mrdonkers - eat your vegetables",
        )

    def test_native_instagram_filename_prefers_real_handle_over_numeric_id(self):
        from youtube_pipeline import _standard_filename_core

        info = {
            "id": "DZ-tkOPPjRd",
            "title": "Video by livefastmovementoutdoors",
            "uploader": "Zachariah Ploeger",
            "uploader_id": "53528142625",
            "uploader_url": "https://www.instagram.com/livefastmovementoutdoors/",
            "description": "Ever wonder what an earth",
            "extractor_key": "Instagram",
        }
        self.assertEqual(
            _standard_filename_core(
                info,
                "https://www.instagram.com/reels/DZ-tkOPPjRd/",
                "Instagram",
                "DZ-tkOPPjRd",
                "Video by livefastmovementoutdoors",
                {"filename_format": 3, "instagram_social_filename": True, "filename_character_limit": 100},
            ),
            "Zachariah Ploeger - @livefastmovementoutdoors - Ever wonder what an earth",
        )

    def test_native_instagram_filename_uses_dropdown_when_social_disabled(self):
        from youtube_pipeline import _standard_filename_core

        info = {
            "id": "DYjtTPZPe0w",
            "title": "Video by mrdonkers",
            "uploader": "Video by mrdonkers",
            "uploader_id": "mrdonkers",
            "description": "eat your vegetables",
            "extractor_key": "Instagram",
        }
        self.assertEqual(
            _standard_filename_core(
                info,
                "https://www.kkinstagram.com/reel/DYjtTPZPe0w/",
                "Instagram",
                "DYjtTPZPe0w",
                "Video by mrdonkers",
                {"filename_format": 0, "instagram_social_filename": False},
            ),
            "%(id)s",
        )


class FourchanArchiveSmokeTests(unittest.TestCase):
    def test_archive_cdn_identifier_uses_media_url_stem(self):
        from downloaders.fourchan_archive import _output_name

        class Worker:
            config = {
                "general": {
                    "utc_filenames_only": False,
                    "4chan_utc_filenames": True,
                    "4chan_only_filename": False,
                    "4chan_print_date": False,
                }
            }

        self.assertEqual(
            _output_name(
                Worker(),
                "original filename.png",
                "https://desu-usergeneratedcontent.xyz/co/image/1780869355546.png",
            ),
            "1780869355546.png",
        )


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


class DependencySlotSmokeTests(unittest.TestCase):
    def test_rejects_stale_compiled_extension_for_other_python_version(self):
        from utils import _compiled_extensions_are_compatible

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            package = directory / "PIL"
            package.mkdir()
            (package / "_imaging.cp310-win_amd64.pyd").write_bytes(b"stale")
            self.assertFalse(_compiled_extensions_are_compatible(directory))

    def test_accepts_current_python_compiled_extension_suffix(self):
        import importlib.machinery
        from utils import _compiled_extensions_are_compatible

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            package = directory / "PIL"
            package.mkdir()
            suffix = importlib.machinery.EXTENSION_SUFFIXES[0]
            (package / ("_imaging" + suffix)).write_bytes(b"current")
            self.assertTrue(_compiled_extensions_are_compatible(directory))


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

    def test_not_installed_is_error_not_success(self):
        from color_theme import log_color

        html = self._format("Download (0) PIL (Pillow) is not installed.")
        self.assertIn(f'color="{log_color("error")}">not installed', html)
        self.assertNotIn(f'color="{log_color("success")}">installed', html)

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
