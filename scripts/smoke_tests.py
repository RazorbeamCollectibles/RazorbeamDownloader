from __future__ import annotations

import logging
import json
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


class UrlRuleSmokeTests(unittest.TestCase):
    def test_output_directory_history_is_editable_persistent_mru(self):
        from queue_actions_mixin import (
            removed_output_directory_history,
            updated_output_directory_history,
        )

        history = [f"C:\\Output\\{index}" for index in range(10)]
        updated = updated_output_directory_history(history, "C:/Output/5")
        self.assertEqual(updated[0], "C:\\Output\\5")
        self.assertEqual(len(updated), 10)
        self.assertTrue(all("/" not in path for path in updated))
        self.assertEqual(sum(path.casefold() == "c:\\output\\5" for path in updated), 1)
        self.assertIn("C:\\Output\\9", updated)
        updated = updated_output_directory_history(updated, "C:\\Output\\10")
        self.assertEqual(updated[0], "C:\\Output\\10")
        self.assertEqual(len(updated), 10)
        self.assertNotIn("C:\\Output\\9", updated)
        updated = removed_output_directory_history(updated, "c:/output/5")
        self.assertFalse(any(path.casefold() == "c:\\output\\5" for path in updated))

        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        bindings_source = (APP / "app_bindings_mixin.py").read_text(encoding="utf-8")
        state_source = (APP / "app_state_mixin.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")
        config_source = (APP / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn("self.le_path.setReadOnly(False)", ui_source)
        self.assertIn("self.pb_path_history = QtWidgets.QToolButton", ui_source)
        self.assertIn("ToolButtonPopupMode.InstantPopup", ui_source)
        color_theme_source = (APP / "color_theme.py").read_text(encoding="utf-8")
        self.assertIn("QToolButton#pb_path_history::menu-indicator { image: none;", color_theme_source)
        self.assertIn("QToolButton#pb_path_history { padding: 0px; }", color_theme_source)
        self.assertLess(
            color_theme_source.index("+ button_style"),
            color_theme_source.index('QToolButton#pb_path_history { padding: 0px; }'),
        )
        self.assertGreaterEqual(
            color_theme_source.count("QPushButton, QToolButton#pb_path_history"),
            2,
        )
        self.assertIn("if legacy_buttons:", color_theme_source)
        self.assertIn("QtCore.Qt.LayoutDirection.RightToLeft", ui_source)
        self.assertIn("QtCore.Qt.ContextMenuPolicy.CustomContextMenu", ui_source)
        self.assertIn("self.gridLayout.addWidget(self.pb_path_history, 2, 4, 1, 1)", ui_source)
        self.assertIn("self.gridLayout.addWidget(self.pb_path, 2, 5, 1, 1)", ui_source)
        self.assertIn("self.le_path.editingFinished.connect(self.commit_output_directory)", bindings_source)
        self.assertIn("self.show_output_directory_history_context_menu", bindings_source)
        queue_source = (APP / "queue_actions_mixin.py").read_text(encoding="utf-8")
        self.assertIn('delete_action = context_menu.addAction("Delete")', queue_source)
        self.assertIn('replace("/", "\\\\")', queue_source)
        self.assertIn("browse_hint = browse.sizeHint()", state_source)
        self.assertIn("pixmap.copy(bounds)", state_source)
        self.assertIn(
            "button.setFixedSize(browse_hint.height(), browse_hint.height())",
            state_source,
        )
        self.assertIn("self.update_output_directory_history_button_size()", runtime_source)
        self.assertIn("self.remember_output_directory(path)", state_source)
        self.assertIn("output_directory_history = []", config_source)

    def test_youtube_timestamp_thumbnail_option_and_tooltips(self):
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        bindings_source = (APP / "app_bindings_mixin.py").read_text(encoding="utf-8")

        self.assertIn('QCheckBox("Timestamp thumbnail")', ui_source)
        self.assertIn(
            "When a timestamped URL is sent to queue, that frame will be the thumbnail.",
            ui_source,
        )
        self.assertLess(
            ui_source.index("option_row(self.cb_youtube_timestamp_thumbnail)"),
            ui_source.index("two_item_row(self.lbl_youtube_thumbnail, self.dd_youtube_thumbnail)"),
        )
        self.assertIn("self.lbl_youtube_thumbnail.setEnabled(True)", bindings_source)
        self.assertIn("self.dd_youtube_thumbnail.setEnabled(True)", bindings_source)
        self.assertNotIn("Thumbnail options disabled by timestamp thumbnail", bindings_source)
        self.assertIn(
            "apply_youtube_timestamp_thumbnail_style()",
            (APP / "app_runtime_mixin.py").read_text(encoding="utf-8"),
        )

    def test_global_utc_filename_override_disables_conflicting_options(self):
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        bindings_source = (APP / "app_bindings_mixin.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")
        state_source = (APP / "app_state_mixin.py").read_text(encoding="utf-8")

        self.assertNotIn("Not working? Uncheck 'Global UTC filenames'", ui_source)
        self.assertIn(
            'Disable "Options > Filenames > Global UTC filename" to enable this.',
            bindings_source,
        )
        self.assertIn('else "Overrides the options below."', bindings_source)
        self.assertIn("self.cb_utc_filename.toggled.connect(self.on_global_utc_filename_toggled)", bindings_source)
        self.assertIn("self.cb_4chan_filename, self.global_utc_4chan_tooltip_filter", bindings_source)
        self.assertIn("self.cb_booru_md5_filename, self.global_utc_booru_tooltip_filter", bindings_source)
        self.assertIn("widget.setEnabled(not checked)", bindings_source)
        self.assertIn("ui_color('disabled_control')", bindings_source)
        self.assertIn("apply_global_utc_filename_override()", runtime_source)
        self.assertIn("apply_global_utc_filename_override(self.cb_utc_filename.isChecked())", state_source)
        self.assertNotIn("self.dd_youtube_thumbnail.setToolTip(tooltip)", bindings_source)

    def test_youtube_timestamp_url_formats(self):
        from downloaders.youtube_thumbnail import youtube_url_timestamp

        self.assertEqual(youtube_url_timestamp("https://youtu.be/abc?t=90"), 90)
        self.assertEqual(youtube_url_timestamp("https://youtu.be/abc?t=1m30s"), 90)
        self.assertEqual(
            youtube_url_timestamp("https://www.youtube.com/watch?v=abc&start=1h2m3s"),
            3723,
        )
        self.assertEqual(youtube_url_timestamp("https://youtu.be/abc#t=01:30"), 90)
        self.assertIsNone(youtube_url_timestamp("https://youtu.be/abc"))

    def test_timestamp_thumbnail_preserves_uploader_fallback_without_timestamp(self):
        import youtube_pipeline

        parsed = SimpleNamespace(ydl_opts={
            "writethumbnail": True,
            "postprocessors": [{"key": "EmbedThumbnail"}],
        })
        fake_ytdlp = SimpleNamespace(parse_options=Mock(return_value=parsed))
        config = {"general": {
            "youtube_timestamp_thumbnail": True,
            "youtube_thumbnail_option": "uploader",
            "sponsorblock_mode": "disabled",
            "sponsorblock_categories": [],
        }}
        with patch.object(youtube_pipeline, "_yt_dlp", return_value=fake_ytdlp), patch.object(
            youtube_pipeline, "_segment_count", return_value=0
        ):
            no_timestamp = {}
            youtube_pipeline.configure_youtube_postprocessors(
                no_timestamp,
                "https://youtu.be/example",
                config,
                set(),
            )
            timestamped = {}
            youtube_pipeline.configure_youtube_postprocessors(
                timestamped,
                "https://youtu.be/example?t=30",
                config,
                set(),
            )
        self.assertTrue(no_timestamp["writethumbnail"])
        self.assertNotIn("writethumbnail", timestamped)

    def test_timestamp_thumbnail_preserves_community_fallback_without_timestamp(self):
        from downloaders import youtube_thumbnail

        messages = []
        logger = SimpleNamespace(info=messages.append, warning=messages.append)
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "video.mp4"
            thumbnail = Path(directory) / "video.thumbnail.jpg"
            video.write_bytes(b"video")
            thumbnail.write_bytes(b"image")
            worker = SimpleNamespace(
                _stop=False,
                id=9,
                link="https://youtu.be/example",
                source_link="https://youtu.be/example",
                config={"general": {
                    "youtube_timestamp_thumbnail": True,
                    "youtube_thumbnail_option": "community",
                }},
                _created_files=[video],
                _last_saved_path=video,
            )
            with patch.object(
                youtube_thumbnail, "track_final_video_candidate", return_value=video
            ), patch.object(
                youtube_thumbnail, "probe_video_duration", return_value=180.0
            ), patch.object(
                youtube_thumbnail, "dearrow_thumbnail_selection", return_value=(30.0, False)
            ) as select_community, patch.object(
                youtube_thumbnail, "fetch_dearrow_thumbnail", return_value=thumbnail
            ), patch.object(
                youtube_thumbnail, "embed_thumbnail_image", return_value=True
            ) as embed_image:
                youtube_thumbnail.apply_youtube_generated_thumbnail(worker, logger)
            select_community.assert_called_once_with(worker, "example", 180.0)
            embed_image.assert_called_once_with(worker, video, thumbnail, 180.0)

    def test_timestamp_thumbnail_extracts_and_embeds_requested_frame(self):
        from downloaders import youtube_thumbnail

        messages = []
        logger = SimpleNamespace(info=messages.append, warning=messages.append)
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "video.mp4"
            thumbnail = Path(directory) / "video.thumbnail.jpg"
            video.write_bytes(b"video")
            thumbnail.write_bytes(b"image")
            worker = SimpleNamespace(
                _stop=False,
                id=8,
                link="https://youtu.be/example?t=1m30s",
                source_link="https://youtu.be/example?t=1m30s",
                config={"general": {
                    "youtube_timestamp_thumbnail": True,
                    "youtube_thumbnail_option": "community",
                }},
                _created_files=[video],
                _last_saved_path=video,
            )
            with patch.object(
                youtube_thumbnail, "track_final_video_candidate", return_value=video
            ), patch.object(
                youtube_thumbnail, "probe_video_duration", return_value=180.0
            ), patch.object(
                youtube_thumbnail, "extract_thumbnail_frame", return_value=thumbnail
            ) as extract_frame, patch.object(
                youtube_thumbnail, "embed_thumbnail_image", return_value=True
            ) as embed_image:
                youtube_thumbnail.apply_youtube_generated_thumbnail(worker, logger)
            staged_video = extract_frame.call_args.args[1]
            self.assertEqual(staged_video.parent.name, ".rbd-processing")
            extract_frame.assert_called_once_with(worker, staged_video, 90.0)
            embed_image.assert_called_once_with(worker, staged_video, thumbnail, 180.0)
            self.assertTrue(video.is_file())
            self.assertFalse(staged_video.exists())
            self.assertEqual(worker._last_saved_path, video)
        self.assertTrue(any("90.0s" in message for message in messages))

    def test_timestamp_thumbnail_uses_non_attached_video_stream_and_timeout(self):
        source = (APP / "downloaders" / "youtube_thumbnail.py").read_text(encoding="utf-8")
        self.assertIn('"-map", "0:V:0"', source)
        self.assertIn('"-threads", str(min(8, os.cpu_count() or 4))', source)
        self.assertIn("time.monotonic() + 30.0", source)
        self.assertIn("stage_timestamp_video", source)
        self.assertIn("publish_timestamp_video", source)

    def test_timestamp_thumbnail_log_label_uses_amber_rule(self):
        source = (APP / "ui" / "logging_widgets.py").read_text(encoding="utf-8")
        self.assertIn("(r'(?i:Timestamp thumbnail)', alert_color)", source)

    def test_open_video_does_not_fail_preview_replacement(self):
        from downloaders.video_preview import _install_preview_output
        from utils import ItemRoles

        messages = []
        updates = []
        logger = SimpleNamespace(
            info=messages.append,
            warning=messages.append,
        )
        worker = SimpleNamespace(
            id=3,
            _stop=False,
            item=object(),
            signals=SimpleNamespace(
                progress=SimpleNamespace(emit=lambda _item, values: updates.extend(values))
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "video.mp4"
            replacement = root / "video.preview-replace-temp.mp4"
            original.write_bytes(b"original")
            replacement.write_bytes(b"replacement")
            with patch(
                "downloaders.video_preview.os.replace",
                side_effect=PermissionError(5, "Access is denied"),
            ), patch("downloaders.video_preview.time.sleep"):
                self.assertFalse(
                    _install_preview_output(worker, logger, replacement, original)
                )
            self.assertEqual(original.read_bytes(), b"original")
            self.assertTrue(replacement.exists())
            self.assertEqual(updates[0][0], ItemRoles.PreviewReplacementRole)
            self.assertEqual(updates[0][1]["temporary"], str(replacement))
            self.assertEqual(updates[0][1]["target"], str(original))
        self.assertTrue(any("Continue preview replacement" in message for message in messages))

    def test_preview_replacement_recovery_is_scenario_specific(self):
        source = (APP / "download_list_mixin.py").read_text(encoding="utf-8")

        self.assertIn('menu.addAction("Continue preview replacement")', source)
        self.assertIn("pending_preview_replacement is not None", source)
        self.assertIn("ItemRoles.PreviewReplacementRole", source)

    def test_twitter_thumbnail_uses_early_attached_cover_without_video_reencode(self):
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")
        run_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        preview_source = (APP / "downloaders" / "video_preview.py").read_text(encoding="utf-8")
        youtube_source = (APP / "downloaders" / "youtube_thumbnail.py").read_text(encoding="utf-8")

        self.assertNotIn("fix_black_first_frame", worker_source)
        self.assertNotIn("_fix_black_first_frame", run_source)
        self.assertIn("attach_twitter_preview_cover(self, logger)", worker_source)
        cover_method = preview_source.split("def attach_twitter_preview_cover", 1)[1]
        self.assertIn('for timestamp in (1.0, 2.0, 3.0):', cover_method)
        self.assertIn('"-c",\n            "copy"', cover_method)
        self.assertIn('"-disposition:v:1",\n            "attached_pic"', cover_method)
        self.assertNotIn('"libx264"', cover_method)
        self.assertIn('"-threads",\n                str(min(8, os.cpu_count() or 4))', preview_source)
        self.assertIn('"-threads", str(min(8, os.cpu_count() or 4))', youtube_source)

    def test_terminal_url_preflight_and_dns_classification(self):
        from url_rules import preflight_url_failure, terminal_source_failure

        self.assertIn(
            "original target URL is missing",
            preflight_url_failure("https://web.archive.org/web/20181115000917/"),
        )
        self.assertIsNone(
            preflight_url_failure(
                "https://web.archive.org/web/20181115000917/https://example.com/video"
            )
        )
        self.assertIn(
            "retired",
            preflight_url_failure("https://gfycat.com/example").lower(),
        )
        self.assertIn(
            "retired",
            preflight_url_failure("https://thumbs.gfycat.com/example.mp4").lower(),
        )
        self.assertIn(
            "discord message links",
            preflight_url_failure(
                "https://discord.com/channels/210868865381433345/737667182020001893/1541240844256808990"
            ).lower(),
        )
        self.assertIsNone(
            preflight_url_failure(
                "https://cdn.discordapp.com/attachments/123/456/example.mp4"
            )
        )
        self.assertEqual(
            terminal_source_failure("curl: (6) Could not resolve host: media.example"),
            "Source hostname could not be resolved.",
        )
        self.assertIsNone(terminal_source_failure("HTTP Error 429: Too Many Requests"))

    def test_youtube_watch_url_with_playlist_context_remains_single_video(self):
        from url_rules import is_youtube_collection_url, is_youtube_playlist_context_url

        contextual = "https://www.youtube.com/watch?v=JzbLONJ_gUE&list=PLeeTdwn4A-Fg&index=5"
        self.assertFalse(
            is_youtube_collection_url(contextual)
        )
        self.assertTrue(is_youtube_playlist_context_url(contextual))
        self.assertTrue(
            is_youtube_collection_url(
                "https://www.youtube.com/playlist?list=PLeeTdwn4A-Fg"
            )
        )

        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        config_source = (APP / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn('"Download full playlist when found in URL"', ui_source)
        self.assertLess(
            ui_source.index("option_row(self.cb_youtube_download_full_playlist)"),
            ui_source.index("option_row(self.cb_youtube_retrieve_subtitles)"),
        )
        self.assertIn("playlist_context_enabled and is_youtube_playlist_context_url", worker_source)
        self.assertIn("download_full_playlist_from_url = false", config_source)

    def test_catalog_double_click_opens_browser_or_archive_selector_without_checking(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        method = source.split("def _double_clicked", 1)[1].split("def _refresh", 1)[0]
        self.assertIn("self._open_item_in_browser(item, prefer_social_post=prefer_social_post)", method)
        self.assertNotIn("setCheckState", method)
        self.assertIn("self._open_archive()", method)
        self.assertIn('get("double_click_social_full_post", True)', method)

    def test_failed_article_youtube_embed_does_not_create_child_row(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn('embed.provider != "youtube"', source)

    def test_known_media_hosts_do_not_enter_early_webpage_fallback(self):
        from url_rules import is_known_media_host_url

        for url in (
            "https://www.youtube.com/watch?v=abc",
            "https://www.instagram.com/reel/abc/",
            "https://www.tiktok.com/@example/video/123",
            "https://vimeo.com/123",
            "https://www.dailymotion.com/video/abc",
            "https://cdn.example.com/movie/index.m3u8",
        ):
            self.assertTrue(is_known_media_host_url(url), url)
        self.assertFalse(is_known_media_host_url("https://example.com/news/story"))
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn("Generic non-media host detected", worker_source)
        self.assertIn("Trying webpage archive before media fallbacks", worker_source)

    def test_shopping_product_pages_use_dedicated_offline_capture(self):
        from downloaders.product_page import is_product_page_url, shopping_platform

        urls = (
            ("https://ca.store.bambulab.com/products/pla-matte?id=43135540068592", "Bambu Lab Store"),
            ("https://us.store.bambulab.com/bundles/example-bundle", "Bambu Lab Store"),
            ("https://ca.store.bambulab.com/pages/promotions/filament-bulk-sale?tab=PLA+Silk%2B", "Bambu Lab Store"),
            ("https://eu.store.bambulab.com/collections/filament", "Bambu Lab Store"),
            ("https://www.aliexpress.com/item/1005006431208479.html", "AliExpress"),
            ("https://www.temu.com/example-g-601099.html", "Temu"),
            ("https://www.ebay.co.uk/itm/123456789", "eBay"),
            ("https://www.amazon.com/dp/B000000001", "Amazon"),
            ("https://www.amazon.ca/gp/product/B000000001", "Amazon"),
            ("https://www.amazon.co.jp/gp/aw/d/B000000001", "Amazon"),
            ("https://www.amazon.com.be/dp/B000000001", "Amazon"),
            ("https://www.etsy.com/listing/123456/example", "Etsy"),
            ("https://www.walmart.com/ip/Example/123456", "Walmart"),
            ("https://www.bestbuy.ca/en-ca/product/example/123456", "Best Buy"),
            ("https://www.newegg.com/p/N82E16800000000", "Newegg"),
        )
        for url, platform in urls:
            self.assertTrue(is_product_page_url(url), url)
            self.assertEqual(shopping_platform(url), platform)
        self.assertFalse(is_product_page_url("https://ca.store.bambulab.com/cart"))
        self.assertFalse(is_product_page_url("https://ca.store.bambulab.com/account/orders"))
        self.assertFalse(is_product_page_url("https://ca.store.bambulab.com/pages/about-us"))
        self.assertFalse(is_product_page_url("https://ca.store.bambulab.com/search?q=filament"))
        self.assertFalse(is_product_page_url("https://ca.store.bambulab.com/"))

        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        product_source = (APP / "downloaders" / "product_page.py").read_text(encoding="utf-8")
        self.assertIn("if is_product_page_url(self.link):", worker_source)
        self.assertIn("product_mode=True", worker_source)
        self.assertIn("PRODUCT_CAPTURE_SCRIPT", webpage_source)
        self.assertIn("Cloudflare-compatible browser impersonation before isolated rendering", webpage_source)
        self.assertIn('page.route("**/*", lambda route: route.abort())', webpage_source)
        self.assertIn('headers.pop("User-Agent", None)', webpage_source)
        self.assertIn('impersonation = "firefox" if "firefox" in cookie_source else "chrome"', webpage_source)
        self.assertIn("Capturing storefront content conservatively", worker_source)
        self.assertIn("data-rbd-product-captures", product_source)
        self.assertIn("rbd-best-value", product_source)
        self.assertIn("data-rbd-offline-script", product_source)
        self.assertNotIn("Captured purchase options", product_source)
        self.assertIn("strip_or_preserve_script", webpage_source)
        self.assertIn("script-src 'nonce-", webpage_source)
        self.assertIn("'amazon.ca': 'CAD'", product_source)
        self.assertIn("metadataCurrency || visibleCurrency || amazonCurrencies[sourceHost]", product_source)
        self.assertIn(".a-price-fraction", product_source)
        self.assertIn("platform === 'Amazon' ? readAmazonPrice()", product_source)
        self.assertIn("if (!options.includeReviews)", product_source)
        self.assertIn("customers who bought this item also bought", product_source)
        self.assertIn("if (node.matches('a[href]')) node.removeAttribute('href')", product_source)
        self.assertIn("maxCombinations\": 1000", webpage_source)

    def test_threads_media_url_is_actionable_and_not_page_chrome(self):
        from catalog import platform_from_url
        from clipboard_url_mixin import ClipboardUrlMixin
        from url_rules import (
            canonical_threads_post_url,
            is_known_media_host_url,
            is_threads_post_url,
        )

        media_url = "https://www.threads.com/@vikaa.nazarenko/post/DbfQusCDHpD/media"
        canonical = "https://www.threads.com/@vikaa.nazarenko/post/DbfQusCDHpD"
        self.assertTrue(is_threads_post_url(media_url))
        self.assertEqual(canonical_threads_post_url(media_url), canonical)
        self.assertTrue(is_known_media_host_url(media_url))
        self.assertFalse(ClipboardUrlMixin.is_page_chrome_url(None, media_url))
        checker = object.__new__(ClipboardUrlMixin)
        self.assertEqual(
            checker.canonical_download_key(media_url),
            checker.canonical_download_key(canonical),
        )
        self.assertTrue(ClipboardUrlMixin.is_page_chrome_url(None, "https://www.threads.com/"))
        self.assertTrue(ClipboardUrlMixin.is_page_chrome_url(None, "https://www.threads.com/@example"))
        self.assertEqual(platform_from_url(media_url), "threads")

    def test_threads_parser_matches_exact_shortcode_and_best_assets(self):
        from downloaders.threads import extract_threads_post

        payload = {
            "recommendation": {
                "code": "WrongPost",
                "media_type": 2,
                "video_versions": [{"url": "https://cdn.example/wrong.mp4", "width": 1920, "height": 1080}],
            },
            "sparse_target": {"code": "DbfQusCDHpD", "media_type": 2},
            "target": {
                "code": "DbfQusCDHpD",
                "taken_at": 1700000000,
                "caption": {"text": "Requested caption"},
                "user": {"username": "vikaa.nazarenko", "full_name": "Vika"},
                "carousel_media": [
                    {
                        "video_versions": [
                            {"url": "https://cdn.example/video.mp4?small=1", "width": 320, "height": 180},
                            {"url": "https://cdn.example/video.mp4?large=1", "width": 1280, "height": 720},
                        ]
                    },
                    {
                        "image_versions2": {"candidates": [
                            {"url": "https://cdn.example/small.jpg", "width": 200, "height": 200},
                            {"url": "https://cdn.example/large.jpg", "width": 1200, "height": 900},
                        ]}
                    },
                ],
            },
        }
        page = '<script type="application/json">' + __import__("json").dumps(payload) + "</script>"
        post = extract_threads_post(
            page,
            "https://www.threads.com/@vikaa.nazarenko/post/DbfQusCDHpD/media",
        )
        self.assertEqual(post.code, "DbfQusCDHpD")
        self.assertEqual(post.username, "vikaa.nazarenko")
        self.assertEqual(post.caption, "Requested caption")
        self.assertEqual(len(post.assets), 2)
        self.assertIn("large=1", post.assets[0].url)
        self.assertTrue(post.assets[1].url.endswith("large.jpg"))
        self.assertNotIn("wrong", " ".join(asset.url for asset in post.assets))

    def test_profile_post_media_routing_and_content_selection(self):
        from downloaders.profile_post_media import (
            extract_next_page,
            extract_post_links,
            extract_primary_media_url,
        )
        from url_rules import is_profile_post_media_url

        encoded_host = "".join(chr(code) for code in (97, 110, 97, 99, 97, 109, 115, 46, 99, 111, 109))
        self.assertTrue(is_profile_post_media_url(f"https://{encoded_host}/user/example/"))
        self.assertTrue(is_profile_post_media_url(f"https://{encoded_host}/post/123-example/"))
        self.assertFalse(is_profile_post_media_url("https://example.com/user/example/"))

        profile_html = '''
            <a href="/post/123-first/"></a>
            <a href="/post/124-second/"></a>
            <a class="page-link" href="/user/example/2/">Next</a>
        '''
        self.assertEqual(extract_post_links(profile_html, "https://example.com/user/example/"), [
            "https://example.com/post/123-first/",
            "https://example.com/post/124-second/",
        ])
        self.assertEqual(
            extract_next_page(profile_html, "https://example.com/user/example/"),
            "https://example.com/user/example/2/",
        )

        page_html = '''
            <video poster="https://img.example/content/1000/real.jpg">
              <source src="https://cdn.example/content/1000/real.mp4?md5=token&amp;expires=99">
            </video>
            <video id="explainer"><source src="https://cdn.example/explainer.mp4"></video>
        '''
        self.assertEqual(
            extract_primary_media_url(page_html, "https://example.com/post/123-first/"),
            "https://cdn.example/content/1000/real.mp4?md5=token&expires=99",
        )

    def test_archive_org_catalog_and_direct_file_routing(self):
        from archive_org import (
            archive_creator_query,
            archive_direct_file_urls,
            archive_item_identifier,
            group_archive_files,
            is_archive_catalog_url,
            is_archive_direct_file_url,
        )

        item_url = "https://archive.org/details/OA-2009-11/"
        creator_url = "https://archive.org/search?query=creator%3A%22Opie+and+Anthony%22"
        generic_search = "https://archive.org/search?query=radio"
        direct_mp3 = "https://archive.org/download/OA-2009-11/O%26A-2009-11-02.mp3"

        self.assertEqual(archive_item_identifier(item_url), "OA-2009-11")
        self.assertEqual(archive_creator_query(creator_url), 'creator:"Opie and Anthony"')
        self.assertTrue(is_archive_catalog_url(item_url))
        self.assertTrue(is_archive_catalog_url(creator_url))
        self.assertFalse(is_archive_catalog_url(generic_search))
        self.assertTrue(is_archive_direct_file_url(direct_mp3))
        self.assertFalse(is_archive_direct_file_url(item_url))

        metadata = {
            "dir": "/19/items/OA-2009-11",
            "workable_servers": ["ia601901.us.archive.org"],
            "d2": "ia801901.us.archive.org",
        }
        with patch("archive_org._fetch_json", return_value=metadata):
            candidates = archive_direct_file_urls(direct_mp3)
        self.assertEqual(
            candidates[0],
            "https://ia601901.us.archive.org/19/items/OA-2009-11/O%26A-2009-11-02.mp3",
        )
        self.assertEqual(candidates[-1], direct_mp3)

        groups = group_archive_files([
            {"name": "track.mp3", "format": "VBR MP3"},
            {"name": "track.ogg", "format": "Ogg Vorbis"},
            {"name": "item_archive.torrent", "format": "Archive BitTorrent"},
        ])
        self.assertEqual([label for label, _files in groups], ["OGG VORBIS", "TORRENT", "VBR MP3"])

    def test_runtime_memory_files_use_dependency_subfolders(self):
        import resolver_memory
        import tv_movies
        from utils import BIN_DIR

        self.assertEqual(
            resolver_memory._CACHE_PATH,
            BIN_DIR / "memory" / "resolver_memory.json",
        )
        self.assertEqual(
            tv_movies.LAST_METADATA_PATH,
            BIN_DIR / "tv_movies" / "last_metadata.json",
        )

    def test_archive_catalog_registry_round_trip(self):
        import archive_org

        source_url = "https://archive.org/details/test-catalog"
        catalog = {
            "mode": "item",
            "source_url": source_url,
            "items": [{
                "identifier": "test-catalog",
                "title": "Test Catalog",
                "creator": "Example",
                "files": [{"name": "track.mp3", "size": 123, "format": "VBR MP3"}],
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory) / "catalogs"
            with patch.object(archive_org, "CATALOG_CACHE_DIR", cache_dir), patch.object(
                archive_org, "CATALOG_INDEX_PATH", cache_dir / "index.json"
            ), patch.object(archive_org, "CREATOR_CACHE_DIR", Path(directory) / "creators"):
                saved = archive_org.remember_archive_catalog(source_url, catalog)
                self.assertTrue(saved and saved.is_file())
                self.assertEqual(
                    archive_org.load_remembered_archive_catalog(source_url)["items"][0]["title"],
                    "Test Catalog",
                )
                rows = archive_org.list_remembered_archive_catalogs()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["source_url"], source_url)
                self.assertEqual(rows[0]["file_count"], 1)
                self.assertTrue(archive_org.forget_archive_catalog(source_url))
                self.assertIsNone(archive_org.load_remembered_archive_catalog(source_url))
                self.assertEqual(archive_org.list_remembered_archive_catalogs(), [])

    def test_unified_catalog_shortcut_ui_wiring(self):
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        bindings_source = (APP / "app_bindings_mixin.py").read_text(encoding="utf-8")
        state_source = (APP / "app_state_mixin.py").read_text(encoding="utf-8")
        dialogs_source = (APP / "site_dialogs_mixin.py").read_text(encoding="utf-8")

        self.assertIn('QPushButton("Catalog")', ui_source)
        self.assertIn('QCheckBox("Enable catalog")', ui_source)
        self.assertNotIn('QPushButton("Forget download history")', ui_source)
        self.assertIn('add_section("Catalog"', ui_source)
        self.assertLess(ui_source.index("btn_layout.addWidget(self.pb_catalog)"), ui_source.index("btn_layout.addWidget(self.pb_clear_urls)"))
        self.assertIn("open_catalog", bindings_source)
        self.assertIn('ensure_catalog_config(self.config)', state_source)
        self.assertIn("catalog_became_available", dialogs_source)

    def test_catalog_storage_statuses_and_platform_names(self):
        import catalog

        self.assertEqual(catalog.platform_label("twitter"), "Twitter")
        self.assertEqual(catalog.platform_from_url("https://ww1.lookmovie.pn/shows/play/example#S1-E2"), "lookmovie")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entries = root / "entries"
            icons = root / "icons"
            index = root / "index.json"
            with patch.object(catalog, "CATALOG_DATA_DIR", root), patch.object(
                catalog, "CATALOG_ENTRIES_DIR", entries
            ), patch.object(catalog, "CATALOG_ICONS_DIR", icons), patch.object(
                catalog, "CATALOG_INDEX_PATH", index
            ), patch.object(catalog, "_favicon_for", return_value=""), patch.object(
                catalog, "_scan_profile", return_value=([{
                    "id": "video-2",
                    "title": "Known online",
                    "webpage_url": "https://www.youtube.com/watch?v=video-2",
                    "upload_date": "20260828",
                }], True)
            ), patch.object(catalog, "_probe_url", return_value="unlisted"):
                captured = [{
                    "id": "video-1",
                    "title": "Downloaded video",
                    "webpage_url": "https://www.youtube.com/watch?v=video-1",
                    "channel": "Readable Channel",
                    "channel_url": "https://www.youtube.com/channel/test-channel",
                }]
                config = {"general": {"cookies": "None"}, "catalog": {"enabled": True, "platforms": {}}}
                self.assertTrue(catalog._update_catalog(captured[0]["webpage_url"], captured, config))
                rows = catalog.catalog_snapshot()
                youtube = next(row for row in rows if row.get("platform") == "youtube")
                self.assertEqual(youtube["uploader_name"], "Readable Channel")
                self.assertTrue(youtube["items"][captured[0]["webpage_url"]]["downloaded"])
                self.assertEqual(youtube["items"]["https://www.youtube.com/watch?v=video-2"]["status"], "available")
                self.assertEqual(catalog.MISSING_TOOLTIP, "Video missing; the uploader has either deleted it, or rendered it private.")
                self.assertEqual(catalog.UNLISTED_TOOLTIP, "This video has been unlisted since last scan.")

    def test_lookmovie_download_is_recorded_without_profile_metadata(self):
        import catalog

        source_url = "https://ww1.lookmovie.pn/shows/play/1693155113-bojack-horseman-2014#S3-E7-16866"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "BoJack Horseman - E07 - S03 - Stop the Presses.mp4"
            output.write_bytes(b"video")
            worker = SimpleNamespace(
                id=4,
                source_link=source_url,
                link=source_url,
                _last_saved_path=output,
                _created_files=[output],
                _catalog_info={},
            )
            with patch.object(catalog, "CATALOG_DATA_DIR", root), patch.object(
                catalog, "CATALOG_ENTRIES_DIR", root / "entries"
            ), patch.object(catalog, "CATALOG_ICONS_DIR", root / "icons"), patch.object(
                catalog, "CATALOG_INDEX_PATH", root / "index.json"
            ):
                self.assertTrue(catalog._record_lookmovie_download(worker))
                entry = next(
                    row for row in catalog.catalog_snapshot() if row.get("platform") == "lookmovie"
                )
                self.assertEqual(entry["platform"], "lookmovie")
                self.assertEqual(entry["uploader_name"], "BoJack Horseman")
                item = next(iter(entry["items"].values()))
                self.assertEqual(item["url"], source_url)
                self.assertEqual(item["title"], output.stem)
                self.assertTrue(item["downloaded"])

    def test_catalog_uses_bundled_platform_icons(self):
        import catalog

        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        twitter_icon = APP / "assets" / "twitter.png"
        archive_icon = APP / "assets" / "internetarchive.jpg"

        self.assertTrue(twitter_icon.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(archive_icon.read_bytes().startswith(b"\xff\xd8\xff"))
        self.assertEqual(catalog.bundled_platform_icon("archive_org"), str(archive_icon))
        self.assertEqual(catalog.bundled_platform_icon("twitter"), str(twitter_icon))
        self.assertIn("bundled_platform_icon(platform)", source)

    def test_catalog_favicons_convert_to_png_without_replacing_existing_icons(self):
        import catalog
        from io import BytesIO
        from PIL import Image

        with tempfile.TemporaryDirectory() as directory:
            icons = Path(directory)
            source_image = Image.new("RGBA", (32, 32), (80, 20, 180, 255))
            payload = BytesIO()
            source_image.save(payload, format="ICO")
            with patch.object(catalog, "CATALOG_ICONS_DIR", icons):
                converted = Path(catalog._favicon_png("lookmovie", payload.getvalue()))
                self.assertEqual(converted.suffix, ".png")
                self.assertTrue(converted.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

                existing = icons / "lookmovie.ico"
                converted.unlink()
                existing.write_bytes(b"existing-icon")
                with patch.object(catalog, "urlopen", side_effect=AssertionError("network used")):
                    self.assertEqual(catalog._favicon_for("lookmovie", "https://lookmovie.pn"), str(existing))
                self.assertEqual(existing.read_bytes(), b"existing-icon")

                existing.unlink()

                class IconResponse:
                    def __enter__(self):
                        return self

                    def __exit__(self, *_args):
                        return False

                    def read(self, _limit=-1):
                        return payload.getvalue()

                def favicon_only(request, **_kwargs):
                    if request.full_url.endswith("/favicon.ico"):
                        return IconResponse()
                    raise OSError("profile page unavailable")

                with patch.object(catalog, "urlopen", side_effect=favicon_only):
                    fallback = Path(catalog._favicon_for("lookmovie", "https://lookmovie.pn/show"))
                self.assertTrue(fallback.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_catalog_platform_order_groups_iconless_entries_before_sensitive_section(self):
        import catalog

        icon_state = {
            "youtube": True,
            "twitter": True,
            "lookmovie": False,
            "vimeo": False,
            "profile_media": False,
        }
        ordered = sorted(
            icon_state,
            key=lambda platform: catalog.platform_sort_key(platform, icon_state[platform]),
        )
        self.assertEqual(ordered, ["twitter", "youtube", "lookmovie", "vimeo", "profile_media"])

    def test_catalog_favicons_are_fetched_on_download_not_catalog_population(self):
        catalog_source = (APP / "catalog.py").read_text(encoding="utf-8")
        dialog_source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertNotIn("refresh_missing_favicons", dialog_source)
        self.assertIn("not force_scan", catalog_source)
        self.assertIn("_refresh_entry_favicon(key, platform, profile_url)", catalog_source)

    def test_catalog_download_selected_stays_open(self):
        dialog_source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        site_source = (APP / "site_dialogs_mixin.py").read_text(encoding="utf-8")
        selection_method = dialog_source.split("def _accept_social_selection", 1)[1].split(
            "def _clear_download_selection", 1
        )[0]

        self.assertIn("selection_requested = QtCore.Signal", dialog_source)
        self.assertIn("self.selection_requested.emit", selection_method)
        self.assertNotIn("self.accept()", selection_method)
        self.assertIn("library.selection_requested.connect(queue_selection)", site_source)

    def test_archive_cached_selection_is_actionable_during_refresh(self):
        source = (APP / "ui" / "archive_dialog.py").read_text(encoding="utf-8")

        self.assertIn("self.download_button.setEnabled(bool(selected))", source)
        self.assertIn("self.download_button.clicked.connect(self._accept_selection)", source)
        self.assertIn("self._cancel_event.set()\n        self.accept()", source)

    def test_catalog_library_uses_one_large_window(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        dialogs_source = (APP / "site_dialogs_mixin.py").read_text(encoding="utf-8")

        self.assertIn("self.resize(1040, 700)", source)
        self.assertIn('self.status_label.setText("Retrieving metadata...")', source)
        self.assertIn("self.archive_holder_layout.addWidget(view)", source)
        self.assertIn("view.setWindowFlags(QtCore.Qt.WindowType.Widget)", source)
        self.assertNotIn("selection = ArchiveSelectionDialog(", dialogs_source)

    def test_catalog_uploader_checkbox_controls_batch_selection(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertIn("self._make_checkable(uploader)", source)
        self.assertIn("def _checkable_children", source)
        self.assertIn("def _sync_check_state", source)
        self.assertIn("QtCore.Qt.CheckState.PartiallyChecked", source)
        self.assertIn("self._set_descendant_checks(item, state)", source)
        self.assertIn("checked_urls", source)

    def test_catalog_status_header_cycles_color_categories(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertIn('_STATUS_SORT_CYCLE = ("downloaded", "available", "missing", "unlisted")', source)
        self.assertIn("header().sectionClicked.connect(self._header_clicked)", source)
        self.assertIn("def _apply_status_sort", source)
        self.assertIn('f"Status: {_STATUS_SORT_LABELS[preferred]} first"', source)
        self.assertIn("def _status_counts", source)
        self.assertIn("def _status_sort_key", source)
        self.assertIn("self._sort_all_levels(lambda item: self._status_sort_key(item, preferred))", source)

    def test_catalog_platform_header_sorts_every_tree_level(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertIn("if column == 0:", source)
        self.assertIn("def _apply_text_sort", source)
        self.assertIn("def _sort_all_levels", source)
        self.assertIn("sort_descendants(child)", source)
        self.assertIn("regular.sort(key=key, reverse=reverse)", source)
        self.assertIn('!= "profile_media"', source)

    def test_catalog_finalization_never_renders_temporary_expansion_state(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        finalize = source.split("def _finalize_population_rows", 1)[1].split(
            "def _finish_population", 1
        )[0]
        filtering = source.split("def _filter_catalog", 1)[1].split(
            "def _toggle_show_all", 1
        )[0]

        self.assertNotIn("expandToDepth(0)", source)
        self.assertIn("self._showing_all", finalize)
        self.assertIn('in {"platform", "uploader", "archive"}', finalize)
        self.assertIn('tree_state.get("expanded"', finalize)
        self.assertNotIn("self._apply_expansion_mode()", filtering)
        self.assertNotIn("item.setExpanded(False)", filtering)

        archive_expand = source.split("def _archive_item_expanded", 1)[1].split(
            "def _display_date", 1
        )[0]
        self.assertIn("item.setExpanded(True)", archive_expand)
        self.assertIn("if search_text.strip():", archive_expand)
        self.assertNotIn(
            "self._filter_catalog(self.search_edit.text())",
            archive_expand,
        )

    def test_filenames_is_second_options_category(self):
        source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        section_positions = {
            title: source.index(f'add_section("{title}"')
            for title in ("General", "Filenames", "Catalog")
        }

        self.assertLess(section_positions["General"], section_positions["Filenames"])
        self.assertLess(section_positions["Filenames"], section_positions["Catalog"])

    def test_catalog_date_headers_toggle_and_persist_sorting(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertIn("self._active_sort_column = -1", source)
        self.assertIn("self._date_sort_descending = {2: True, 3: True}", source)
        self.assertIn("if column not in {2, 3}", source)
        self.assertIn("def _apply_date_sort", source)
        self.assertIn('direction = "newest first" if descending else "oldest first"', source)
        self.assertIn("self._apply_active_sort()", source)

    def test_archive_catalog_item_opens_its_own_file_selector(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertNotIn('QPushButton("Open catalog"', source)
        self.assertIn('if item.data(0, _KIND_ROLE) in {"archive", "archive_item"}', source)
        self.assertIn("self._open_archive()", source)
        self.assertIn('self.selected_source_url = str(item_data.get("url") or "")', source)
        self.assertNotIn('selected_item = selected_item.parent()', source)
        self.assertIn("Use the checkboxes below or double-click to refresh metadata.", source)

    def test_catalog_summary_fraction_and_date_columns(self):
        catalog_source = (APP / "catalog.py").read_text(encoding="utf-8")
        dialog_source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertIn('("Platform", "Status", "Upload date", "Date downloaded")', dialog_source)
        self.assertIn('f"{downloaded}/{total}"', dialog_source)
        self.assertIn('f"{item_downloaded}/{item_total}"', dialog_source)
        self.assertNotIn('f"{len(items) or int(catalog.get', dialog_source)
        self.assertIn('_yt_dlp_options(config, flat=True)', catalog_source)
        self.assertIn('datetime.fromtimestamp(float(timestamp), timezone.utc)', catalog_source)
        self.assertIn('if not item.get("upload_date") and previous.get("upload_date")', catalog_source)

    def test_youtube_catalog_scan_uses_flat_channel_index(self):
        import catalog

        captured = {}

        class FakeYDL:
            def __init__(self, options):
                captured["options"] = options

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, url, download=False):
                captured["url"] = url
                captured["download"] = download
                return {
                    "entries": [
                        {"id": "one", "title": "One", "upload_date": "20260101"},
                        {"id": "two", "title": "Two", "upload_date": "20260102"},
                        {"id": "three", "title": "Three", "upload_date": "20260103"},
                    ]
                }

        fake_module = SimpleNamespace(YoutubeDL=FakeYDL)
        with patch.dict(__import__("sys").modules, {"yt_dlp": fake_module}):
            rows, complete = catalog._scan_with_ytdlp(
                "https://www.youtube.com/channel/example",
                "youtube",
                {"general": {"cookies": "None"}},
            )

        self.assertTrue(complete)
        self.assertEqual(len(rows), 3)
        self.assertEqual(captured["url"], "https://www.youtube.com/channel/example/videos")
        self.assertEqual(captured["options"]["extract_flat"], "in_playlist")
        self.assertIsNone(captured["options"]["playlist_items"])
        self.assertFalse(captured["download"])

    def test_catalog_profile_download_marks_every_scanned_item_downloaded(self):
        import catalog

        profile_url = "https://www.instagram.com/example/"
        captured = [{
            "fullname": "Example User",
            "username": "example",
            "uploader_url": profile_url,
            "post_shortcode": "FIRST",
            "post_url": "https://www.instagram.com/p/FIRST/",
            "title": "First post",
        }]
        scanned = [
            {
                "shortcode": "FIRST",
                "post_url": "https://www.instagram.com/p/FIRST/",
                "title": "First post",
            },
            {
                "shortcode": "SECOND",
                "post_url": "https://www.instagram.com/p/SECOND/",
                "title": "Second post",
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(catalog, "CATALOG_DATA_DIR", root), patch.object(
                catalog, "CATALOG_ENTRIES_DIR", root / "entries"
            ), patch.object(catalog, "CATALOG_ICONS_DIR", root / "icons"), patch.object(
                catalog, "CATALOG_INDEX_PATH", root / "index.json"
            ), patch.object(catalog, "_scan_profile", return_value=(scanned, True)), patch.object(
                catalog, "_favicon_for", return_value=""
            ):
                catalog._ACTIVE_SCANS.clear()
                catalog._PENDING_CAPTURES.clear()
                self.assertTrue(catalog._update_catalog(
                    profile_url,
                    captured,
                    {"catalog": {"enabled": True, "platforms": {}}, "general": {}},
                ))
                entry = catalog._catalog_files()[0]
        self.assertEqual(len(entry["items"]), 2)
        self.assertTrue(all(item.get("downloaded") for item in entry["items"].values()))
        self.assertTrue(all(item.get("downloaded_at") for item in entry["items"].values()))

    def test_catalog_recent_full_scan_is_reused_for_same_account_batch(self):
        import catalog

        profile_url = "https://www.instagram.com/example/"
        captured = [{
            "fullname": "Example User",
            "username": "example",
            "uploader_url": profile_url,
            "post_shortcode": "SECOND",
            "post_url": "https://www.instagram.com/p/SECOND/",
            "title": "Second post",
        }]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = catalog._new_entry("instagram", "Example User", profile_url, "example")
            existing["last_scanned_at"] = catalog._utc_now()
            existing["items"] = {
                "instagram:FIRST": {
                    "id": "FIRST",
                    "url": "https://www.instagram.com/p/FIRST/",
                    "title": "First post",
                    "status": "available",
                }
            }
            with patch.object(catalog, "CATALOG_DATA_DIR", root), patch.object(
                catalog, "CATALOG_ENTRIES_DIR", root / "entries"
            ), patch.object(catalog, "CATALOG_ICONS_DIR", root / "icons"), patch.object(
                catalog, "CATALOG_INDEX_PATH", root / "index.json"
            ), patch.object(catalog, "_favicon_for", return_value=""), patch.object(
                catalog, "_scan_profile"
            ) as scan_profile:
                catalog._save_entry(existing)
                catalog._ACTIVE_SCANS.clear()
                catalog._PENDING_CAPTURES.clear()
                self.assertTrue(catalog._update_catalog(
                    captured[0]["post_url"],
                    captured,
                    {"catalog": {"enabled": True, "platforms": {}}, "general": {}},
                ))
                scan_profile.assert_not_called()
                entry = catalog._catalog_files()[0]
        self.assertEqual(len(entry["items"]), 2)
        self.assertTrue(entry["items"]["instagram:SECOND"]["downloaded"])

    def test_twitter_download_records_post_without_background_timeline_scan(self):
        import catalog

        status_url = "https://x.com/eruphim/status/2113805980483907615"
        captured = [{
            "id": "2113805980483907615",
            "tweet_id": "2113805980483907615",
            "username": "eruphim",
            "uploader": "eru",
            "title": "tyshii",
            "webpage_url": status_url,
            "tweet_url": status_url,
        }]
        config = {"catalog": {"enabled": True, "platforms": {}}, "general": {}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(catalog, "CATALOG_DATA_DIR", root), patch.object(
                catalog, "CATALOG_ENTRIES_DIR", root / "entries"
            ), patch.object(catalog, "CATALOG_ICONS_DIR", root / "icons"), patch.object(
                catalog, "CATALOG_INDEX_PATH", root / "index.json"
            ), patch.object(catalog, "_favicon_for", return_value=""), patch.object(
                catalog, "_scan_profile", return_value=([], True)
            ) as scan_profile:
                catalog._ACTIVE_SCANS.clear()
                catalog._PENDING_CAPTURES.clear()
                self.assertTrue(catalog._update_catalog(status_url, captured, config))
                scan_profile.assert_not_called()
                entry = catalog._catalog_files()[0]
                self.assertEqual(len(entry["items"]), 1)
                self.assertTrue(next(iter(entry["items"].values()))["downloaded"])

                self.assertTrue(catalog._update_catalog(
                    entry["profile_url"], captured, config, force_scan=True
                ))
                scan_profile.assert_called_once()

    def test_instagram_count_avoids_retired_json_probe(self):
        import instagram

        self.assertEqual(
            instagram.count_media_from_url("https://www.instagram.com/reel/EXAMPLE/"),
            1,
        )
        self.assertIsNone(
            instagram.count_media_from_url("https://www.instagram.com/p/CAROUSEL/")
        )

    def test_in_app_log_hides_debug_chatter_but_export_keeps_it(self):
        source = (APP / "ui" / "logging_widgets.py").read_text(encoding="utf-8")

        self.assertIn("def _is_third_party_debug_noise", source)
        self.assertIn('module in {\n        "connectionpool",\n        "output",', source)
        self.assertEqual(source.count("if _is_third_party_debug_noise(record):"), 1)
        visible_handler = source.split("class LogStringHandler", 1)[1].split(
            "class SessionTextLogHandler", 1
        )[0]
        export_handler = source.split("class SessionTextLogHandler", 1)[1].split(
            "class LogTextBrowser", 1
        )[0]
        self.assertIn("if _is_third_party_debug_noise(record):", visible_handler)
        self.assertNotIn("_is_third_party_debug_noise", export_handler)

    def test_catalog_successful_probe_is_available_unless_explicitly_unlisted(self):
        import catalog

        class FakeYDL:
            def __init__(self, _options, availability="public"):
                self.availability = availability

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, _url, download=False):
                self.assert_download = download
                return {"id": "post", "availability": self.availability}

        with patch("yt_dlp.YoutubeDL", side_effect=lambda options: FakeYDL(options)):
            self.assertEqual(catalog._probe_url("https://example.test/post", {}), "available")
        with patch(
            "yt_dlp.YoutubeDL", side_effect=lambda options: FakeYDL(options, "unlisted")
        ):
            self.assertEqual(catalog._probe_url("https://example.test/post", {}), "unlisted")

    def test_instagram_catalog_never_invents_post_permalink(self):
        import catalog

        item = catalog._normalized_item("instagram", {
            "post_shortcode": "STORY_ID",
            "title": "Authenticated story",
        })
        self.assertIsNotNone(item)
        self.assertEqual(item["url"], "")
        self.assertFalse(item["actionable"])

        reel = catalog._normalized_item("instagram", {
            "post_shortcode": "REAL_REEL",
            "post_url": "https://www.instagram.com/reel/REAL_REEL/?utm_source=test",
        })
        self.assertEqual(reel["url"], "https://www.instagram.com/reel/REAL_REEL/")

    def test_twitter_catalog_prefers_tweet_text_over_media_alt_text_and_id(self):
        import catalog

        tweet = catalog._normalized_item("twitter", {
            "id": "1983197920464908609",
            "tweet_id": "1983197920464908609",
            "username": "example",
            "content": "Actual tweet text https://t.co/example",
            "description": "Media alt text",
        })
        self.assertEqual(tweet["title"], "Actual tweet text https://t.co/example")

        alt_only = catalog._normalized_item("twitter", {
            "id": "1983197920464908610",
            "username": "example",
            "description": "Useful media alt text",
        })
        self.assertEqual(alt_only["title"], "Useful media alt text")

        id_only = catalog._normalized_item("twitter", {
            "id": "1983197920464908611",
            "username": "example",
        })
        self.assertEqual(id_only["title"], "1983197920464908611")

    def test_catalog_refresh_replaces_numeric_twitter_title(self):
        import catalog

        previous = {"id": "123", "title": "123", "downloaded": True}
        incoming = {"id": "123", "title": "Readable tweet text", "downloaded": False}
        merged = catalog._merge_item(previous, incoming)

        self.assertEqual(merged["title"], "Readable tweet text")
        self.assertTrue(merged["downloaded"])

        source = (APP / "catalog.py").read_text(encoding="utf-8")
        self.assertIn("force_scan: bool = False", source)
        self.assertIn("not force_scan and _scan_is_recent", source)
        self.assertIn("_update_catalog(profile_url, [seed], config, force_scan=True)", source)

    def test_instagram_catalog_merges_post_and_reel_aliases_by_media_id(self):
        import catalog

        entry = {
            "items": {
                "https://www.instagram.com/p/SAME/": {
                    "id": "SAME",
                    "url": "https://www.instagram.com/p/SAME/",
                    "title": "Readable title",
                    "downloaded": True,
                },
                "https://www.instagram.com/reel/SAME/": {
                    "id": "SAME",
                    "url": "https://www.instagram.com/reel/SAME/",
                    "title": "SAME",
                    "downloaded": False,
                },
            },
        }
        catalog._migrate_entry_items(entry, "instagram")
        self.assertEqual(set(entry["items"]), {"instagram:SAME"})
        merged = entry["items"]["instagram:SAME"]
        self.assertEqual(merged["url"], "https://www.instagram.com/reel/SAME/")
        self.assertEqual(merged["title"], "Readable title")
        self.assertTrue(merged["downloaded"])

    def test_instagram_catalog_reads_private_account_metadata(self):
        import catalog

        self.assertTrue(catalog._private_from_rows([{"user": {"is_private": True}}]))
        self.assertFalse(catalog._private_from_rows([{"user": {"is_private": False}}]))
        self.assertIsNone(catalog._private_from_rows([{"user": {}}]))

        dialog_source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        self.assertEqual(
            __import__("ui.catalog_dialog", fromlist=["CatalogDialog"]).CatalogDialog._uploader_label(
                {"uploader_name": "Arienne Scott", "profile_handle": "arienneeee", "private": True},
                "instagram",
            ),
            "Arienne Scott (arienneeee, \U0001f512)",
        )
        self.assertEqual(
            __import__("ui.catalog_dialog", fromlist=["CatalogDialog"]).CatalogDialog._uploader_label(
                {"uploader_name": "Olivia Landriault", "profile_handle": "literaly.liv", "private": False},
                "instagram",
            ),
            "Olivia Landriault (literaly.liv)",
        )
        self.assertNotIn("\\U0001f513", dialog_source)

    def test_catalog_privacy_controls_are_scoped_to_encountered_entries(self):
        import catalog

        config = {}
        table = catalog.ensure_catalog_config(config)
        self.assertEqual(table["privacy_overrides"], {})
        self.assertFalse(table["blur_sensitive_entries_by_default"])
        self.assertEqual(table["privacy_defaults_version"], 2)
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        self.assertIn('QPushButton("Blurred content..."', source)
        self.assertIn("_set_items_privacy(targets, not blurred)", source)
        self.assertIn("_item_and_descendants", source)
        self.assertIn("ExtendedSelection", source)
        self.assertIn("catalog_entry_is_sensitive(catalog)", source)
        self.assertIn('"blur_sensitive_entries_by_default", False', source)
        self.assertIn("self._apply_privacy_masks()", source)
        self.assertNotIn("self._populate()\n\n    def _manage_blurred_content", source)
        self.assertNotIn("PRIVACY_SENSITIVE_HOSTS", source)
        self.assertIn("PRIVATE_TOOLTIP", source)

    def test_archive_remembered_creator_catalog_never_shrinks_on_partial_refresh(self):
        import archive_org

        source_url = "https://archive.org/search?query=creator%3A%22Example%22"

        def item(number):
            return {
                "identifier": f"item-{number}",
                "title": f"Item {number}",
                "creator": "Example",
                "files": [{"name": f"track-{number}.mp3", "size": number + 1}],
            }

        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory) / "catalogs"
            creator_dir = Path(directory) / "creators"
            with patch.object(archive_org, "CATALOG_CACHE_DIR", cache_dir), patch.object(
                archive_org, "CATALOG_INDEX_PATH", cache_dir / "index.json"
            ), patch.object(archive_org, "CREATOR_CACHE_DIR", creator_dir):
                archive_org.remember_archive_catalog(
                    source_url, {"mode": "creator", "items": [item(1), item(2), item(3)]}
                )
                archive_org.remember_archive_catalog(
                    source_url, {"mode": "creator", "items": [item(1)]}
                )
                remembered = archive_org.load_remembered_archive_catalog(source_url)
                summary = archive_org.list_remembered_archive_catalogs()[0]
        self.assertEqual(len(remembered["items"]), 3)
        self.assertEqual(summary["item_count"], 3)

    def test_archive_catalog_snapshot_contains_expandable_item_rows(self):
        import archive_org
        import catalog

        source_url = "https://archive.org/search?query=creator%3A%22Expandable%22"
        archive_items = [
            {
                "identifier": "expandable-one",
                "title": "Expandable One",
                "creator": "Expandable",
                "files": [{"name": "one.mp3", "size": 1}],
            },
            {
                "identifier": "expandable-two",
                "title": "Expandable Two",
                "creator": "Expandable",
                "files": [{"name": "two.mp3", "size": 2}],
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive_root = root / "archive"
            catalog_root = root / "catalog"
            with patch.object(archive_org, "CATALOG_CACHE_DIR", archive_root / "catalogs"), patch.object(
                archive_org, "CATALOG_INDEX_PATH", archive_root / "catalogs" / "index.json"
            ), patch.object(archive_org, "CREATOR_CACHE_DIR", archive_root / "creators"), patch.object(
                catalog, "CATALOG_DATA_DIR", catalog_root
            ), patch.object(catalog, "CATALOG_ENTRIES_DIR", catalog_root / "entries"), patch.object(
                catalog, "CATALOG_ICONS_DIR", catalog_root / "icons"
            ), patch.object(catalog, "CATALOG_INDEX_PATH", catalog_root / "index.json"):
                archive_org.remember_archive_catalog(
                    source_url, {"mode": "creator", "items": archive_items}
                )
                snapshot = catalog.catalog_snapshot()
        self.assertEqual(len(snapshot), 1)
        self.assertEqual(set(snapshot[0]["items"]), {"expandable-one", "expandable-two"})
        self.assertEqual(
            snapshot[0]["items"]["expandable-one"]["url"],
            "https://archive.org/details/expandable-one",
        )
        self.assertEqual(
            snapshot[0]["items"]["expandable-one"]["files"][0]["identifier"],
            "expandable-one",
        )

        dialog_source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")
        self.assertIn('child.setData(0, _KIND_ROLE, "archive_item")', dialog_source)
        self.assertIn('group.setData(0, _KIND_ROLE, "archive_format")', dialog_source)
        self.assertIn('file_row.setData(0, _KIND_ROLE, "archive_file")', dialog_source)
        self.assertIn("archive_selected_files", (APP / "site_dialogs_mixin.py").read_text(encoding="utf-8"))
        self.assertIn('in {"archive", "archive_item"}', dialog_source)

    def test_remove_catalog_deletes_storage_without_touching_downloads(self):
        import catalog

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(catalog, "CATALOG_DATA_DIR", root), patch.object(
                catalog, "CATALOG_ENTRIES_DIR", root / "entries"
            ), patch.object(catalog, "CATALOG_ICONS_DIR", root / "icons"), patch.object(
                catalog, "CATALOG_INDEX_PATH", root / "index.json"
            ):
                entry = catalog._new_entry("youtube", "Example", "https://youtube.com/@example")
                entry["items"]["one"] = {
                    "id": "one",
                    "url": "https://youtube.com/watch?v=one",
                    "title": "One",
                    "status": "unlisted",
                    "downloaded": True,
                    "downloaded_at": "2026-08-28T00:00:00Z",
                }
                catalog._save_entry(entry)
                downloaded_file = root / "downloaded.mp4"
                downloaded_file.write_bytes(b"media")
                self.assertEqual(catalog.remove_catalogs([entry]), 1)
                self.assertEqual(catalog._catalog_files(), [])
                self.assertTrue(downloaded_file.is_file())

    def test_catalog_populates_live_and_removes_owners_from_context_menu(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertIn('QtCore.QTimer.singleShot(50, self._populate)', source)
        self.assertIn('name="rbd-catalog-snapshot"', source)
        self.assertIn('QtCore.QTimer.singleShot(0, self._drain_population_batch)', source)
        self.assertIn('menu.addAction(\n                "Remove selected catalog"', source)
        self.assertIn('menu.addAction("Open in browser")', source)
        self.assertIn("QDesktopServices.openUrl", source)
        self.assertIn('self.search_edit.setPlaceholderText("Search catalog")', source)
        self.assertIn("self.search_edit.textChanged.connect(self._filter_catalog)", source)
        self.assertIn('QtWidgets.QPushButton("Show all"', source)
        self.assertIn("self._refresh(silent=True)", source)
        self.assertNotIn('setText("Refreshing catalog availability...")', source)
        self.assertIn("_INLINE_ARCHIVE_FILE_LIMIT = 1500", source)
        self.assertIn('placeholder.setData(0, _KIND_ROLE, "archive_placeholder")', source)
        self.assertIn("QtCore.QTimer.singleShot(0, scan_batch)", source)
        self.assertNotIn("self.tree.expandAll()", source)
        self.assertNotIn("self.tree.collapseAll()", source)

    def test_offline_webpage_assets_extract_separately_and_deduplicate(self):
        import base64
        from webpage_assets import extract_offline_webpage_assets

        image = base64.b64encode(b"same-image").decode("ascii")
        font = base64.b64encode(b"font-data").decode("ascii")
        document = (
            "<html><head><style>body { color: white; }</style></head><body>"
            f'<img src="data:image/png;base64,{image}">'
            f'<img src="data:image/png;base64,{image}">'
            f'<style>@font-face {{ src: url(data:font/woff2;base64,{font}); }}</style>'
            "</body></html>"
        )
        with tempfile.TemporaryDirectory() as directory:
            html_path = Path(directory) / "article.html"
            html_path.write_text(document, encoding="utf-8")
            output, count = extract_offline_webpage_assets(
                html_path,
                logging.getLogger("smoke"),
            )
            self.assertEqual(count, 4)
            self.assertEqual(len(list(output.glob("image-*.png"))), 1)
            self.assertEqual(len(list(output.glob("font-*.woff2"))), 1)
            self.assertEqual(len(list(output.glob("stylesheet-*.css"))), 2)
            manifest = __import__("json").loads(
                (output / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["asset_count"], 4)

    def test_offline_article_skips_webfonts_and_expands_carousels(self):
        from downloaders.webpage import _offline_document

        class Response:
            def __init__(self, content, content_type):
                self.content = content
                self.text = content.decode("utf-8", errors="replace")
                self.headers = {"content-type": content_type}

            def raise_for_status(self):
                return None

            def close(self):
                return None

        class Session:
            def get(self, url, **_kwargs):
                if url.endswith("article.css"):
                    return Response(
                        b"@font-face{src:url(font.woff2)} .hero{background:url(hero.jpg)}",
                        "text/css",
                    )
                if url.endswith("hero.jpg"):
                    return Response(b"jpeg-image", "image/jpeg")
                if url.endswith("font.woff2"):
                    raise AssertionError("webfont should not be requested")
                raise AssertionError(url)

        worker = SimpleNamespace(
            link="https://example.test/story",
            config={"general": {}},
            id=7,
        )
        document = '<html><head><link rel="stylesheet" href="article.css"></head><body></body></html>'
        with patch("downloaders.webpage.chrome_session", return_value=Session()), patch(
            "downloaders.webpage.add_browser_cookie_header"
        ):
            output, fetched, failed = _offline_document(worker, document, logging.getLogger("smoke"))
        self.assertNotIn("font-data", output)
        self.assertNotIn("font/woff2;base64", output)
        self.assertIn("data:image/jpeg;base64", output)
        self.assertEqual((fetched, failed), (1, 0))

        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("clone.querySelectorAll('picture source')", webpage_source)
        self.assertIn("rbd-offline-carousel-track", webpage_source)
        self.assertIn("rbd-offline-carousel-slide", webpage_source)

    def test_completed_article_context_menu_and_overlay_cleanup_are_wired(self):
        list_source = (APP / "download_list_mixin.py").read_text(encoding="utf-8")
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("Download all web page assets separately", list_source)
        self.assertIn("_completed_webpage_path", list_source)
        self.assertIn("rbd-ambient-layer", webpage_source)
        self.assertIn("z-index: 0 !important", webpage_source)
        self.assertIn("backdrop-filter: none !important", webpage_source)

    def test_interrupted_failed_rows_keep_both_recovery_actions(self):
        source = (APP / "download_list_mixin.py").read_text(encoding="utf-8")
        halted_block = source[source.index("row_is_halted = ("):source.index("cancel_row_action = None")]

        self.assertIn("ItemRoles.HaltedProgressRole", halted_block)
        self.assertIn("and not row_is_active", halted_block)
        self.assertNotIn("TreeColumn.STATUS", halted_block)
        self.assertIn('menu.addAction("Continue (interrupted) download")', source)
        self.assertIn('else "Retry as webpage/article"', source)
        self.assertIn("webpage_retry_action.setEnabled(not row_is_active)", source)
        self.assertIn("and not as_webpage", source)

    def test_catalog_context_menu_resolves_every_tree_depth_to_browser_url(self):
        from ui.catalog_dialog import CatalogDialog, _DATA_ROLE

        class Item:
            def __init__(self, data=None, parent=None):
                self.payload = data or {}
                self._parent = parent
                self.children = []
                if parent is not None:
                    parent.children.append(self)

            def data(self, _column, role):
                return self.payload if role == _DATA_ROLE else None

            def parent(self):
                return self._parent

            def childCount(self):
                return len(self.children)

            def child(self, index):
                return self.children[index]

        platform = Item({"platform": "archive_org"})
        uploader = Item({"profile_url": "https://archive.org/details/@creator"}, platform)
        archive_item = Item({"url": "https://archive.org/details/example"}, uploader)
        archive_format = Item({"status": "available"}, archive_item)
        archive_file = Item(
            {"_file": {"url": "https://archive.org/download/example/file.mp3"}},
            archive_format,
        )

        self.assertEqual(CatalogDialog._browser_url_for_item(platform), "https://archive.org/")
        self.assertEqual(
            CatalogDialog._browser_url_for_item(uploader),
            "https://archive.org/details/@creator",
        )
        self.assertEqual(
            CatalogDialog._browser_url_for_item(archive_format),
            "https://archive.org/details/example",
        )
        self.assertEqual(
            CatalogDialog._browser_url_for_item(archive_file),
            "https://archive.org/download/example/file.mp3",
        )
        twitter = Item({
            "platform": "twitter",
            "profile_handle": "NeetChud888",
            "profile_url": "https://x.com/943460643184758784",
        })
        self.assertEqual(
            CatalogDialog._browser_url_for_item(twitter),
            "https://twitter.com/NeetChud888",
        )

    def test_catalog_social_double_click_can_prefer_full_post(self):
        from ui.catalog_dialog import CatalogDialog, _DATA_ROLE, _KIND_ROLE

        class Item:
            def __init__(self, payload, kind):
                self.payload = payload
                self.kind = kind

            def data(self, _column, role):
                if role == _DATA_ROLE:
                    return self.payload
                if role == _KIND_ROLE:
                    return self.kind
                return None

            def parent(self):
                return None

            def childCount(self):
                return 0

        item = Item(
            {
                "url": "https://pbs.twimg.com/media/example.jpg",
                "post_url": "https://twitter.com/example/status/123",
            },
            "item",
        )
        self.assertEqual(
            CatalogDialog._browser_url_for_item(item),
            "https://pbs.twimg.com/media/example.jpg",
        )
        self.assertEqual(
            CatalogDialog._browser_url_for_item(item, prefer_social_post=True),
            "https://twitter.com/example/status/123",
        )

    def test_catalog_repairs_twitter_post_urls_and_keeps_sensitive_platform_last(self):
        import catalog

        entry = {
            "platform": "twitter",
            "profile_handle": "example",
            "profile_url": "https://twitter.com/example",
            "items": {
                "media": {
                    "id": "1234567890",
                    "url": "https://pbs.twimg.com/media/example.jpg",
                }
            },
        }
        self.assertTrue(catalog._repair_catalog_urls(entry))
        self.assertEqual(
            entry["items"]["media"]["post_url"],
            "https://twitter.com/example/status/1234567890",
        )
        ordered = sorted(["profile_media", "youtube", "twitter"], key=catalog.platform_sort_key)
        self.assertEqual(ordered[-1], "profile_media")
        self.assertEqual(catalog.platform_label("profile_media"), "\U0001f51e")

    def test_catalog_full_post_option_defaults_enabled_and_tooltips_are_exact(self):
        import catalog

        config = {}
        self.assertTrue(catalog.ensure_catalog_config(config)["double_click_social_full_post"])
        source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        self.assertIn("Double-click social media entry to see full post", source)
        self.assertIn(
            "When disabled, double-clicking shows the media alone with no context.",
            source,
        )
        self.assertIn(
            "Automatically blur sensitive catalog entries when they are first displayed.",
            source,
        )
        self.assertNotIn(
            "Automatically blur sensitive Catalog entries when they are first displayed.",
            source,
        )

    def test_twitter_profile_identity_prefers_screen_name_over_numeric_account_id(self):
        import catalog

        profile = catalog._profile_from_info(
            "https://x.com/NeetChud888/status/2096262688166838377",
            {
                "uploader": "NEET CHUD",
                "uploader_id": "943460643184758784",
                "username": "NeetChud888",
                "webpage_url": "https://x.com/NeetChud888/status/2096262688166838377",
            },
        )
        self.assertEqual(
            profile,
            ("twitter", "NEET CHUD", "https://twitter.com/NeetChud888", "NeetChud888"),
        )

    def test_catalog_url_repair_uses_child_handles_and_canonical_hosts(self):
        import catalog

        self.assertEqual(catalog._twitter_handle("1246171500"), "")

        twitter = {
            "platform": "twitter",
            "uploader_name": "NEET CHUD",
            "profile_handle": "943460643184758784",
            "profile_url": "https://x.com/943460643184758784",
            "items": {
                "tweet": {
                    "url": "https://x.com/NeetChud888/status/2096262688166838377/video/1"
                }
            },
        }
        self.assertTrue(catalog._repair_catalog_urls(twitter))
        self.assertEqual(twitter["profile_handle"], "NeetChud888")
        self.assertEqual(twitter["profile_url"], "https://twitter.com/NeetChud888")
        self.assertEqual(
            twitter["items"]["tweet"]["url"],
            "https://twitter.com/NeetChud888/status/2096262688166838377/video/1",
        )

        instagram = {
            "platform": "instagram",
            "uploader_name": "breezydollssss",
            "profile_handle": "77888896379",
            "profile_url": "https://www.instagram.com/77888896379/",
            "items": {},
        }
        self.assertTrue(catalog._repair_catalog_urls(instagram))
        self.assertEqual(instagram["profile_handle"], "breezydollssss")
        self.assertEqual(
            instagram["profile_url"], "https://www.instagram.com/breezydollssss/"
        )

        captured_instagram = catalog._profile_from_info(
            "https://www.instagram.com/reel/Da5KpoeBE7W/",
            {
                "uploader": "breezydollssss",
                "uploader_id": "77888896379",
                "webpage_url": "https://www.instagram.com/reel/Da5KpoeBE7W/",
            },
        )
        self.assertEqual(
            captured_instagram,
            (
                "instagram",
                "breezydollssss",
                "https://www.instagram.com/breezydollssss/",
                "breezydollssss",
            ),
        )

    def test_catalog_gallery_scan_and_download_share_global_lock(self):
        catalog_source = (APP / "catalog.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")
        runtime_source = (APP / "gallery_runtime.py").read_text(encoding="utf-8")

        self.assertIn("GALLERY_OPERATION_LOCK = threading.Lock()", runtime_source)
        self.assertIn("with GALLERY_OPERATION_LOCK:", catalog_source)
        self.assertIn("fallback_gallery_dl(self, logger, GALLERY_OPERATION_LOCK)", worker_source)

    def test_webp_conversion_replaces_tracked_source_paths(self):
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")
        state_source = (APP / "app_state_mixin.py").read_text(encoding="utf-8")

        self.assertIn("replacements[item] = jpg_path", worker_source)
        self.assertIn("replacements.get(Path(path), Path(path))", worker_source)
        self.assertIn('status not in ("\\u2705", "Finished", "\\u2753")', runtime_source)
        self.assertIn("item.setData(0, ItemRoles.MissingFilesRole, [])", state_source)

    def test_catalog_unlisted_orange_uses_stronger_default(self):
        import color_theme

        defaults = color_theme.default_colors()
        self.assertEqual(defaults["ui"]["catalog_unlisted"], "#de6b00")
        config = {"colors": {"ui": {"catalog_unlisted": "#ff9600"}}}
        color_theme.sync_active_colors(config)
        self.assertEqual(config["colors"]["ui"]["catalog_unlisted"], "#de6b00")

    def test_archive_org_selected_file_transfer(self):
        import downloaders.archive_org as archive_downloader
        from downloaders.archive_org import download_archive_selection

        payload = b"archive-audio"
        progress_updates = []
        attempted_urls = []

        class Response:
            status_code = 200
            headers = {"Content-Length": str(len(payload))}

            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size):
                del chunk_size
                yield payload

            def close(self):
                return None

        class FailedResponse(Response):
            def raise_for_status(self):
                raise RuntimeError("storage endpoint unavailable")

        with tempfile.TemporaryDirectory() as directory:
            worker = SimpleNamespace(
                id=3,
                item=object(),
                path=directory,
                link="https://archive.org/details/test-item/",
                source_link="https://archive.org/details/test-item/",
                config={"general": {
                    "archive_catalog_mode": "item",
                    "archive_org_disable_date": True,
                    "archive_selected_files": [{
                        "identifier": "test-item",
                        "name": "audio/example.mp3",
                        "size": len(payload),
                        "url": "https://archive.org/download/test-item/audio/example.mp3",
                        "urls": [
                            "https://bad-storage.example/audio/example.mp3",
                            "https://good-storage.example/audio/example.mp3",
                        ],
                    }],
                }},
                signals=SimpleNamespace(
                    progress=SimpleNamespace(
                        emit=lambda item, updates: progress_updates.append((item, updates))
                    )
                ),
                _stop=False,
                _had_error=False,
                _completion_logged=False,
                _created_files=[],
                _last_saved_path=None,
                sleep_seconds=0,
                _format_file_size=lambda size: f"{size} bytes",
                _set_active_response=lambda response: None,
                _clear_active_response=lambda: None,
                _sleep_between_downloads=lambda: None,
            )
            def get(url, *args, **kwargs):
                del args, kwargs
                attempted_urls.append(url)
                return FailedResponse() if "bad-storage" in url else Response()

            session = SimpleNamespace(get=get)
            with patch("downloaders.archive_org.curl_requests", return_value=session), patch(
                "downloaders.archive_org.chrome_media_headers", return_value={}
            ), patch.object(
                archive_downloader, "RECEIPT_DIR", Path(directory) / "receipts"
            ), patch.object(
                archive_downloader, "RECOVERY_DIR", Path(directory) / "recovery"
            ):
                self.assertTrue(download_archive_selection(worker, logging.getLogger("smoke")))

            destination = Path(directory) / "audio" / "example.mp3"
            self.assertEqual(destination.read_bytes(), payload)
            self.assertTrue(worker._completion_logged)
            self.assertTrue(progress_updates)
            self.assertEqual(attempted_urls, [
                "https://bad-storage.example/audio/example.mp3",
                "https://good-storage.example/audio/example.mp3",
            ])

    def test_archive_org_direct_file_uses_storage_mirror_fallback(self):
        from downloaders.direct import direct_download

        payload = b"ID3direct-audio"
        attempted_urls = []

        class Response:
            status_code = 200
            headers = {"Content-Length": str(len(payload))}

            def __init__(self, failed=False):
                self.failed = failed

            def raise_for_status(self):
                if self.failed:
                    raise RuntimeError("storage endpoint unavailable")

            def iter_content(self, chunk_size):
                del chunk_size
                yield payload

            def close(self):
                return None

        with tempfile.TemporaryDirectory() as directory:
            worker = SimpleNamespace(
                id=4,
                item=object(),
                link="https://archive.org/download/test-item/example.mp3",
                path=directory,
                config={"general": {"date_format": 0, "filesize_format": "binary"}},
                signals=SimpleNamespace(
                    progress=SimpleNamespace(emit=lambda *_args, **_kwargs: None)
                ),
                _stop=False,
                sleep_seconds=0,
                _created_files=[],
                _last_saved_path=None,
                _track_partial_file=lambda _path: None,
                _untrack_partial_file=lambda _path: None,
                _set_active_response=lambda _response: None,
                _clear_active_response=lambda: None,
                _cleanup_partial_files=lambda: None,
            )

            def get(url, *args, **kwargs):
                del args, kwargs
                attempted_urls.append(url)
                return Response(failed="bad-storage" in url)

            candidates = [
                "https://bad-storage.example/example.mp3",
                "https://good-storage.example/example.mp3",
            ]
            with patch("downloaders.direct.archive_direct_file_urls", return_value=candidates), patch(
                "downloaders.direct.curl_requests",
                return_value=SimpleNamespace(get=get),
            ), patch("downloaders.direct.chrome_media_headers", return_value={}):
                self.assertTrue(
                    direct_download(worker, threading.Lock(), logging.getLogger("smoke"))
                )

            self.assertEqual(attempted_urls, candidates)
            self.assertEqual(next(Path(directory).glob("*.mp3")).read_bytes(), payload)

    def test_archive_creator_cache_tracks_removed_files(self):
        from archive_org import (
            cached_archive_items,
            finalize_archive_creator_cache,
            load_archive_creator_cache,
            merge_archive_creator_cache,
            new_archive_creator_cache,
            write_archive_creator_cache,
        )

        creator_url = "https://archive.org/search?query=creator%3A%22Test+Creator%22"
        with tempfile.TemporaryDirectory() as directory, patch(
            "archive_org.CREATOR_CACHE_DIR", Path(directory)
        ):
            cache = new_archive_creator_cache(creator_url)
            self.assertTrue(merge_archive_creator_cache(cache, {
                "identifier": "test-item",
                "title": "Test Item",
                "files": [
                    {"name": "active.mp3", "size": 10},
                    {"name": "removed.mp3", "size": 20},
                ],
            }, observed_at="2026-08-09T18:45:32Z"))
            self.assertIsNotNone(write_archive_creator_cache(creator_url, cache))
            finalize_archive_creator_cache(
                creator_url,
                {"test-item"},
                {"test-item"},
                {"test-item": {"active.mp3"}},
            )
            items = cached_archive_items(load_archive_creator_cache(creator_url))

        self.assertEqual(len(items), 1)
        files = {entry["name"]: entry for entry in items[0]["files"]}
        self.assertFalse(files["active.mp3"]["_cache_stale"])
        self.assertTrue(files["removed.mp3"]["_cache_stale"])
        self.assertEqual(files["removed.mp3"]["_cache_last_seen"], "2026-08-09T18:45:32Z")

    def test_archive_selected_filename_date_override(self):
        from downloaders.archive_org import _destination_path

        with tempfile.TemporaryDirectory() as directory:
            worker = SimpleNamespace(
                path=directory,
                config={"general": {"date_format": 0, "archive_org_disable_date": False}},
            )
            dated = _destination_path(worker, {"name": "track.mp3"}, False)
            worker.config["general"]["archive_org_disable_date"] = True
            unchanged = _destination_path(worker, {"name": "track.mp3"}, False)

        self.assertNotEqual(dated.name, "track.mp3")
        self.assertTrue(dated.name.endswith(".mp3"))
        self.assertEqual(unchanged.name, "track.mp3")

    def test_redirected_host_signed_media_url(self):
        from downloaders.page_fallbacks import _build_signed_media_url, _signed_media_endpoint

        page = "$.get('/pass_md5/abc123/media-token', function(data) { return data; });"
        endpoint = _signed_media_endpoint(page)
        self.assertEqual(endpoint, "/pass_md5/abc123/media-token")
        self.assertEqual(
            _build_signed_media_url(
                "https://cdn.example/video/",
                endpoint,
                nonce="AbC123xYz0",
                expiry_ms=123456789,
            ),
            "https://cdn.example/video/AbC123xYz0?token=media-token&expiry=123456789",
        )

    def test_youtube_collection_accepts_only_completed_outputs(self):
        from youtube_pipeline import collection_has_completed_output

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / "existing.mp4"
            baseline.write_bytes(b"existing")
            component = root / "playlist-entry.f399.mp4"
            component.write_bytes(b"video-stream")
            partial = root / "playlist-entry.mp4.part"
            partial.write_bytes(b"partial")
            baseline_paths = {str(baseline.resolve())}
            self.assertFalse(collection_has_completed_output(
                [], output_dir=root, baseline_paths=baseline_paths
            ))
            completed = root / "playlist-entry.mp4"
            completed.write_bytes(b"merged")
            self.assertTrue(collection_has_completed_output(
                [], output_dir=root, baseline_paths=baseline_paths
            ))

    def test_youtube_existing_playlist_outputs_stop_retry_cascade(self):
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")
        run_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn('"already been downloaded" in clean.lower()', worker_source)
        self.assertIn("allow_existing and self._native_existing_output_seen", run_source)
        self.assertIn("accept_partial_collection_success(allow_existing=True)", run_source)

    def test_known_article_publishers_bypass_media_downloads(self):
        from downloaders.webpage import _prefer_direct_article_fetch, is_known_article_publisher_url

        self.assertTrue(is_known_article_publisher_url("https://www.404media.co/example-story/"))
        self.assertTrue(is_known_article_publisher_url("https://time.com/1234567/example-story/"))
        self.assertTrue(is_known_article_publisher_url("https://www.esquire.com/news/example-story/"))
        self.assertTrue(is_known_article_publisher_url("https://www.nytimes.com/2026/08/02/us/example.html"))
        self.assertTrue(is_known_article_publisher_url("https://www.washingtonpost.com/politics/2026/08/02/example/"))
        self.assertTrue(is_known_article_publisher_url("https://www.reuters.com/world/example-story-2026-08-02/"))
        self.assertTrue(is_known_article_publisher_url("https://www.cbc.ca/news/canada/example-1.1234567"))
        self.assertTrue(is_known_article_publisher_url("https://www.theguardian.com/world/2026/aug/02/example"))
        self.assertTrue(is_known_article_publisher_url("https://www.theverge.com/news/123456/example"))
        self.assertTrue(is_known_article_publisher_url("https://www.hindustantimes.com/trending/example-story-101.html"))
        self.assertTrue(is_known_article_publisher_url("https://www3.nhk.or.jp/news/html/20260828/example.html"))
        self.assertTrue(is_known_article_publisher_url("https://www.nhk.or.jp/nhkworld/en/news/123456/"))
        self.assertTrue(is_known_article_publisher_url(
            "https://www.gsmarena.com/samsung_galaxy_s7-7821.php"
        ))
        self.assertTrue(is_known_article_publisher_url(
            "https://www.phonearena.com/phones/Samsung-Galaxy-S7_id9817"
        ))
        self.assertTrue(is_known_article_publisher_url(
            "https://www.tomshardware.com/pc-components/example"
        ))
        self.assertTrue(is_known_article_publisher_url(
            "https://retrocomputing.stackexchange.com/questions/123/example"
        ))
        self.assertTrue(is_known_article_publisher_url(
            "https://stackoverflow.com/questions/123/example"
        ))
        self.assertTrue(is_known_article_publisher_url(
            "https://makerworld.com/en/models/380130-minecraft-portal-style-phone-charging-base"
        ))
        self.assertTrue(is_known_article_publisher_url(
            "https://variety.com/2026/tv/news/spider-noir-canceled-amazon-prime-video-1236852049/"
        ))
        daily_mail_url = "https://www.dailymail.com/news/article-16168843/example.html"
        self.assertTrue(is_known_article_publisher_url(daily_mail_url))
        self.assertTrue(_prefer_direct_article_fetch(daily_mail_url))
        self.assertFalse(is_known_article_publisher_url("https://www.washingtonpost.com/"))
        self.assertFalse(is_known_article_publisher_url("https://time.com/video/example/"))
        self.assertFalse(is_known_article_publisher_url("https://www.reuters.com/video/example/"))
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn('"phonearena.com",', webpage_source)
        self.assertIn("initial_render_document = _fetch_direct(worker)", webpage_source)
        self.assertIn("initial_document=initial_render_document", webpage_source)
        self.assertIn("contentBlockCount: contentBlocks(clone)", webpage_source)
        self.assertIn('headers["Referer"] = "https://www.google.com/"', webpage_source)
        self.assertIn('headers.pop("User-Agent", None)', webpage_source)
        self.assertIn('[itemprop="articleBody" i]', webpage_source)
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")
        self.assertIn("prefer_rendered=True", worker_source)
        self.assertIn("article_mode=True", worker_source)
        self.assertIn('getattr(worker, "_webpage_retry", False)', runtime_source)
        self.assertIn("or is_known_article_publisher_url(", runtime_source)
        self.assertIn("worker.link\n        )", runtime_source)
        self.assertLess(
            runtime_source.index('getattr(worker, "_webpage_retry", False)'),
            runtime_source.index("prepare_youtube_subtitle_config(self, worker.link, worker.config)"),
        )

    def test_webpage_access_failures_stop_at_explicit_site_blocks(self):
        from downloaders.webpage import WebpageAccessBlocked, _webpage_access_failure, save_webpage

        self.assertIn("rate-limiting", _webpage_access_failure(429, "<h1>Too Many Requests</h1>"))
        self.assertIn("denied access", _webpage_access_failure(403, "<h1>Access Denied</h1>"))
        self.assertEqual(_webpage_access_failure(200, "<main>Normal webpage</main>"), "")

        failures = []
        worker = SimpleNamespace(
            id=8,
            item=object(),
            link="https://www.gsmarena.com/example.php",
            path=tempfile.gettempdir(),
            config={"general": {}},
            signals=SimpleNamespace(
                progress=SimpleNamespace(emit=lambda *_args: None),
            ),
            _created_files=[],
            _last_saved_path=None,
            _had_error=False,
            _record_terminal_source_failure=lambda reason, detail: failures.append((reason, detail)),
        )
        with patch(
            "downloaders.webpage._fetch_rendered",
            side_effect=WebpageAccessBlocked("Source website is rate-limiting requests. Try again later."),
        ) as rendered:
            self.assertFalse(save_webpage(worker, logging.getLogger("smoke"), prefer_rendered=True, article_mode=True))
        self.assertEqual(rendered.call_count, 1)
        self.assertEqual(len(failures), 1)

    def test_article_social_scanner_recognizes_youtube_embeds(self):
        from downloaders.article_social import (
            SocialEmbed,
            canonical_social_embed,
            canonical_social_embeds,
            embed_social_media,
        )

        expected = "https://www.youtube.com/watch?v=1KkD1FlIYVA"
        for value in (
            "https://www.youtube.com/watch?v=1KkD1FlIYVA",
            "https://www.youtube.com/embed/1KkD1FlIYVA?feature=oembed",
            "https://www.youtube-nocookie.com/embed/1KkD1FlIYVA",
            "https://youtu.be/1KkD1FlIYVA?t=10",
        ):
            embed = canonical_social_embed(value)
            self.assertIsNotNone(embed)
            self.assertEqual((embed.provider, embed.url), ("youtube", expected))

        document = (
            '<iframe src="https://www.youtube.com/embed/1KkD1FlIYVA"></iframe>'
            '<a href="https://youtu.be/1KkD1FlIYVA">duplicate</a>'
        )
        self.assertEqual(canonical_social_embeds(document), [canonical_social_embed(expected)])

        embeds = [
            SocialEmbed("twitter", "https://x.com/example/status/123"),
            SocialEmbed("youtube", expected),
        ]
        placeholders = (
            '<div class="rbd-social-placeholder">RBD_SOCIAL_PLACEHOLDER_0</div>'
            '<div class="rbd-social-placeholder">RBD_SOCIAL_PLACEHOLDER_1</div>'
        )
        attempted = []

        def fake_media(_worker, embed, _logger):
            attempted.append(embed.provider)
            return [("video/mp4", b"video", ".mp4")], {
                "id": "1KkD1FlIYVA",
                "title": "Embedded video",
                "uploader": "Example",
            }

        with patch("downloaders.article_social.social_media_files", side_effect=fake_media):
            embedded, posts = embed_social_media(
                SimpleNamespace(_stop=False, id=9),
                placeholders,
                embeds,
                logging.getLogger("smoke"),
                providers={"youtube"},
            )
        self.assertEqual(attempted, ["youtube"])
        self.assertEqual([post["embed"].provider for post in posts], ["youtube"])
        self.assertIn("data:video/mp4;base64,", embedded)
        self.assertNotIn("RBD_SOCIAL_PLACEHOLDER", embedded)

        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn('iframe[src*="youtube.com/embed/"]', webpage_source)
        self.assertIn("provider: 'youtube'", webpage_source)
        self.assertIn('"embedSocial": True', webpage_source)
        self.assertIn('embed_providers = None if embed_social else {"youtube"}', webpage_source)
        self.assertIn("if social_embeds and download_social:", webpage_source)

    def test_article_youtube_uses_dedicated_pipeline_and_reports_child_row(self):
        from downloaders.article_social import SocialEmbed, save_social_media_separately
        from youtube_pipeline import _clean_youtube_info

        cleaned = _clean_youtube_info(
            {"id": "%(id)s", "title": "%(title)s"},
            "https://www.youtube.com/watch?v=1KkD1FlIYVA",
        )
        self.assertEqual(cleaned["id"], "1KkD1FlIYVA")
        self.assertNotIn("%(", cleaned["title"])

        with tempfile.TemporaryDirectory() as directory:
            emitted = []
            messages = []

            class EventLogger:
                def info(self, message):
                    messages.append(message)

            worker = SimpleNamespace(
                id=2,
                path=directory,
                config={"general": {"filename_format": 3, "date_format": 2}},
                _created_files=[],
                signals=SimpleNamespace(
                    article_media_saved=SimpleNamespace(emit=lambda entries: emitted.append(entries)),
                ),
            )
            posts = [{
                "embed": SocialEmbed("youtube", "https://www.youtube.com/watch?v=1KkD1FlIYVA"),
                "info": cleaned,
                "assets": [("video/mp4", b"video", ".mp4")],
            }]
            saved = save_social_media_separately(worker, posts, EventLogger())
            self.assertEqual(len(saved), 1)
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][0]["parent_id"], 2)
            self.assertTrue(any("article setting is enabled" in message for message in messages))

        article_source = (APP / "downloaders" / "article_social.py").read_text(encoding="utf-8")
        youtube_source = (APP / "youtube_pipeline.py").read_text(encoding="utf-8")
        self.assertIn("download_article_youtube_media", article_source)
        self.assertIn("install_prepare_filename_hook", youtube_source)
        self.assertIn("configure_youtube_postprocessors", youtube_source)

    def test_offline_article_removes_inert_search_controls(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("'input', 'textarea', 'select', 'option', '[contenteditable]'", source)
        self.assertIn("'[role=\"search\"]', '[role=\"searchbox\"]'", source)
        self.assertIn("host === 'makerworld.com'", source)

    def test_article_comment_option_is_explicit_and_cookie_aware(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        bindings_source = (APP / "app_bindings_mixin.py").read_text(encoding="utf-8")
        self.assertIn('"includeComments": bool(general.get("article_include_comments", False))', source)
        self.assertIn("Article download: comment section ignored as per options.", source)
        self.assertIn("launch cookies were used to retrieve the comment section", source)
        self.assertIn("comment section requires login; ignoring", source)
        self.assertIn('"article_include_comments"', bindings_source)
        self.assertIn('"article_comment_limit"', bindings_source)
        self.assertIn("node.dataset.rbdCommentRole = isReply ? 'reply' : 'parent'", source)
        self.assertIn("node.dataset.rbdCommentGroup = String(currentGroup)", source)
        self.assertIn("if (group >= commentLimit) node.remove()", source)
        self.assertIn("label.textContent = role === 'reply' ? 'Reply' : 'Comment'", source)
        self.assertIn("parentCommentsIncluded", source)
        self.assertIn("repliesIncluded", source)

    def test_bounded_article_dialog_reports_values_above_99_inline(self):
        source = (APP / "ui" / "bounded_content_dialog.py").read_text(encoding="utf-8")

        self.assertIn('LIMIT_MESSAGE = "Cannot exceed 99 due to API conflict"', source)
        self.assertIn("self.setMinimumHeight(165)", source)
        self.assertLess(source.index("self.limit_message"), source.index("QDialogButtonBox"))
        self.assertIn("self.count.valueChanged.connect(self._enforce_count_limit)", source)
        self.assertIn("self.count.setValue(MAXIMUM_ENTRY_COUNT)", source)
        self.assertIn("return min(MAXIMUM_ENTRY_COUNT, self.count.value())", source)

    def test_article_cleanup_detects_makerworld_review_comments(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")

        self.assertIn('[data-id*="reviews-ratings" i]', source)
        self.assertIn('[class*="comment-and-rating" i]', source)
        self.assertIn('[data-trackid$="_design_comments" i]', source)
        self.assertIn("const commentHeadingText =", source)
        self.assertIn(
            "const avatarCluster = images.length >= 3 && smallAvatarImages.length >= 3",
            source,
        )
        self.assertIn("const clonedCommentNodes = commentNodesFor(clone)", source)
        self.assertIn("clonedCommentNodes.forEach(node => node.remove())", source)

    def test_javascript_disabled_article_fallback_is_wired(self):
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")

        self.assertIn("java_script_enabled=javascript_enabled", webpage_source)
        self.assertIn("refresh_once=True", webpage_source)
        self.assertIn("page.reload(wait_until=\"domcontentloaded\"", webpage_source)
        self.assertIn("javascript_enabled=False", webpage_source)
        self.assertIn("output_directory.mkdir(parents=True, exist_ok=True)", webpage_source)
        self.assertIn("except FileNotFoundError:", webpage_source)
        self.assertIn("javascript_disabled_only=True", worker_source)
        self.assertIn("Media methods exhausted; checking final webpage fallback", worker_source)

    def test_webpage_archive_is_self_contained(self):
        from downloaders.webpage import _offline_document, _page_title

        class Response:
            content = b"image"
            headers = {"content-type": "image/png"}

            def raise_for_status(self):
                return None

        class Session:
            def get(self, *_args, **_kwargs):
                return Response()

        url = "https://example.com/news/test-story/"
        document = (
            '<!doctype html><html><head><title>Test: Story</title><base href="https://example.com/">'
            '<script src="/tracking.js"></script></head><body><img src="/image.png"></body></html>'
        )
        worker = SimpleNamespace(id=1, link=url, config={})
        with patch("downloaders.webpage.chrome_session", return_value=Session()), patch(
            "downloaders.webpage.add_browser_cookie_header"
        ):
            portable, fetched, failed = _offline_document(worker, document, logging.getLogger(__name__))
        self.assertEqual(_page_title(document, url), "Test - Story")
        self.assertNotIn("<base", portable)
        self.assertNotIn("<script", portable)
        self.assertIn("Content-Security-Policy", portable)
        self.assertIn("data:image/png;base64,", portable)
        self.assertEqual((fetched, failed), (1, 0))

    def test_webpage_aliases_reuse_existing_canonical_archive(self):
        from downloaders.webpage import (
            _canonical_webpage_identity,
            _embed_webpage_identity,
            _find_existing_webpage,
        )

        canonical = (
            "https://makerworld.com/en/models/"
            "2827339-mason-jar-candy-dispenser-threaded-jar"
        )
        legacy_document = (
            '<html><head><link rel="canonical" href="'
            + canonical
            + '"><title>Mason Jar</title></head><body>saved</body></html>'
        )
        incoming = (
            '<html><head><link href="'
            + canonical
            + '" rel="canonical"><title>Mason Jar</title></head><body>new</body></html>'
        )
        self.assertEqual(
            _canonical_webpage_identity(
                incoming,
                "https://makerworld.com/models/2827339#profileId-3195785",
            ),
            canonical,
        )
        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / "Mason Jar - 2026-09-15.html"
            existing.write_text(legacy_document, encoding="utf-8")
            self.assertEqual(
                _find_existing_webpage(Path(directory), canonical, "Mason Jar"),
                existing,
            )

        marked = _embed_webpage_identity("<html><head></head></html>", canonical)
        self.assertIn('name="rbd-source-url"', marked)
        self.assertEqual(_canonical_webpage_identity(marked), canonical)

    def test_webpage_rechecks_for_duplicate_after_asset_processing(self):
        from downloaders.webpage import save_webpage

        canonical = "https://makerworld.com/en/models/380130-test-model"
        document = (
            '<html><head><link rel="canonical" href="'
            + canonical
            + '"><title>Test Model</title></head><body>'
            + ("article text " * 20)
            + "</body></html>"
        )
        progress = []
        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / "Test Model - existing.html"
            worker = SimpleNamespace(
                id=7,
                item=object(),
                link="https://makerworld.com/models/380130",
                path=directory,
                config={"general": {}},
                signals=SimpleNamespace(
                    progress=SimpleNamespace(emit=lambda item, updates: progress.append((item, updates))),
                    article_oversize=SimpleNamespace(emit=lambda *_args: None),
                    article_media_requested=SimpleNamespace(emit=lambda *_args: None),
                ),
                _created_files=[],
                _last_saved_path=None,
                _had_error=False,
            )

            def finish_assets(*_args):
                existing.write_text(document, encoding="utf-8")
                return document, 0, 0

            with patch("downloaders.webpage._fetch_direct", return_value=document), patch(
                "downloaders.webpage._offline_document", side_effect=finish_assets
            ):
                self.assertTrue(save_webpage(worker, logging.getLogger("smoke")))

            self.assertEqual(list(Path(directory).glob("*.html")), [existing])
            self.assertEqual(worker._last_saved_path, existing)
            self.assertEqual(worker._created_files, [existing])
            self.assertTrue(progress)

    def test_document_page_detection_skips_media_pages(self):
        from downloaders.webpage import looks_like_document_page

        article = '<html><script type="application/ld+json">{"@type":"NewsArticle","articleBody":"x"}</script>' + ('<p>Text</p>' * 6) + '</html>'
        article_with_youtube = article + '<iframe src="https://www.youtube.com/embed/1KkD1FlIYVA"></iframe>'
        media = '<html><video src="stream.mp4"></video></html>'
        with patch("downloaders.webpage._fetch_direct", return_value=article):
            self.assertTrue(looks_like_document_page(object()))
        with patch("downloaders.webpage._fetch_direct", return_value=article_with_youtube):
            self.assertTrue(looks_like_document_page(object()))
        with patch("downloaders.webpage._fetch_direct", return_value=media):
            self.assertFalse(looks_like_document_page(object()))

        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertLess(
            worker_source.index("document_page = bool(probe_for_article"),
            worker_source.index("starting native execution"),
        )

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
            "https://www.instagram.com/reel/DYjtTPZPe0w/",
        )
        self.assertEqual(
            normalize_mirror_url(
                "https://kkclip.com/open/ig/3991633593116251005/DdlIZq3NdN9"
            ),
            "https://www.instagram.com/reel/DdlIZq3NdN9/",
        )
        self.assertEqual(
            normalize_mirror_url(
                "https://www.kkclip.com/open/ig/3991633593116251005/DdlIZq3NdN9/"
                "?stkn=ZGF2a2VrMG5nZmRr"
            ),
            "https://www.instagram.com/reel/DdlIZq3NdN9/",
        )
        self.assertTrue(is_twitter_url("https://fixvx.com/user/status/1"))

    def test_instagram_post_urls_drop_disposable_query_tokens(self):
        from url_rules import normalize_mirror_url

        self.assertEqual(
            normalize_mirror_url(
                "https://www.instagram.com/reel/DdO8arWRgrM/"
                "?stkn=MWVoamVpYzZ2a3c3dQ%3D%3D"
            ),
            "https://www.instagram.com/reel/DdO8arWRgrM/",
        )
        self.assertEqual(
            normalize_mirror_url(
                "https://www.instagram.com/p/DdOOJWNDoEf/?img_index=8&stkn=token"
            ),
            "https://www.instagram.com/p/DdOOJWNDoEf/",
        )

    def test_tiktok_audio_recovery_url_detection(self):
        from downloaders.tiktok_audio import _is_tiktok_url

        self.assertTrue(_is_tiktok_url("https://www.tiktok.com/@user/video/123"))
        self.assertTrue(_is_tiktok_url("https://m.tiktok.com/v/123"))
        self.assertFalse(_is_tiktok_url("https://not-tiktok.example/video/123"))

    def test_tiktok_profile_url_detection(self):
        from downloaders.tiktok_profile import is_tiktok_profile_url, parse_tiktok_profile_url

        self.assertTrue(is_tiktok_profile_url("https://www.tiktok.com/@literaly.liv"))
        self.assertTrue(is_tiktok_profile_url("https://tiktok.com/@literaly.liv/?lang=en"))
        self.assertFalse(is_tiktok_profile_url("https://www.tiktok.com/@literaly.liv/video/123"))
        self.assertFalse(is_tiktok_profile_url("https://not-tiktok.example/@literaly.liv"))
        self.assertEqual(
            parse_tiktok_profile_url("https://www.tiktok.com/@literaly.liv"),
            ("literaly.liv", "https://www.tiktok.com/@literaly.liv"),
        )

    def test_tiktok_profile_secondary_id_parser(self):
        from downloaders.tiktok_profile import extract_tiktok_sec_uid

        sec_uid = "MS4wLjABAAAA" + ("a" * 64)
        webpage = (
            '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'
            '{"__DEFAULT_SCOPE__":{"webapp.user-detail":{"userInfo":{"user":'
            f'{{"uniqueId":"literaly.liv","secUid":"{sec_uid}"}}'
            '}}}}</script>'
        )
        self.assertEqual(extract_tiktok_sec_uid(webpage, "literaly.liv"), sec_uid)

        nested = (
            '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'
            '{"scope":{"nested":{"uniqueId":"literaly.liv","secUid":"'
            + sec_uid
            + '"}}}</script>'
        )
        self.assertEqual(extract_tiktok_sec_uid(nested, "literaly.liv"), sec_uid)

    def test_profile_collections_are_media_routes_and_privacy_sensitive(self):
        from downloaders.profile_collections import _matches_item, _matches_pagination
        from url_rules import PROFILE_COLLECTION_RULES, is_known_media_host_url
        from url_rules import is_privacy_sensitive_url, is_profile_collection_url

        for host, profile_parts, _item_parts in PROFILE_COLLECTION_RULES:
            link = f"https://{host}/{profile_parts[0]}/sample"
            self.assertTrue(is_profile_collection_url(link))
            self.assertTrue(is_known_media_host_url(link))
            self.assertTrue(is_privacy_sensitive_url(link))
            self.assertTrue(
                _matches_item(
                    (
                        f"https://{host}/{_item_parts[0]}sample-item"
                        if _item_parts[0].endswith("-")
                        else f"https://{host}/{_item_parts[0]}/sample-item"
                    ),
                    host,
                    _item_parts,
                )
            )
            self.assertTrue(_matches_pagination(f"{link}/2", link, host))
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn("Profile collection extractor paths exhausted", worker_source)
        self.assertIn("or is_tiktok_profile", worker_source)
        self.assertIn("record_profile_collection_discovery", worker_source)

    def test_sensitive_catalogs_register_discovery_and_keep_sites_separate(self):
        import catalog
        from catalog import _existing_entry_for_profile, _profile_from_info

        direct_url = "https://x-video.tube/video/123/example/"
        profile = _profile_from_info(direct_url, {"webpage_url": direct_url})
        self.assertIsNotNone(profile)
        self.assertEqual(profile[0], "profile_media")
        self.assertEqual(profile[2], "https://x-video.tube/")

        entries = [
            {
                "platform": "profile_media",
                "profile_handle": "sample",
                "profile_url": "https://thothub.vip/models/sample/",
            },
            {
                "platform": "profile_media",
                "profile_handle": "sample",
                "profile_url": "https://ebonybaddies.com/model/sample/",
            },
        ]
        with patch("catalog._catalog_files", return_value=entries):
            selected = _existing_entry_for_profile(
                "profile_media",
                "sample",
                "https://ebonybaddies.com/model/sample/",
            )
        self.assertEqual(selected["profile_url"], entries[1]["profile_url"])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(catalog, "CATALOG_INDEX_PATH", root / "index.json"), patch.object(
                catalog, "CATALOG_ENTRIES_DIR", root / "entries"
            ):
                source = "https://www.erome.com/search?q=sample"
                worker = SimpleNamespace(
                    source_link=source,
                    link=source,
                    id=7,
                    config={"catalog": {"enabled": True, "platforms": {}}},
                    signals=SimpleNamespace(catalog_updated=SimpleNamespace(emit=Mock())),
                )
                urls = ["https://www.erome.com/a/album-one"]
                self.assertTrue(catalog.record_profile_collection_discovery(worker, urls))
                rows = [
                    row for row in catalog.catalog_snapshot()
                    if row.get("platform") == "profile_media"
                ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["profile_url"], source)
        self.assertIn(urls[0], rows[0]["items"])

    def test_xhamster_catalog_uses_stable_ids_and_checks_destination(self):
        import catalog

        first = "https://xhamster.com/videos/old-slug-xhAbC123"
        second = "https://xhamster.com/videos/new-slug-xhabc123?source=profile"
        self.assertEqual(catalog._profile_media_item_identity(first), "xhabc123")
        self.assertEqual(catalog._profile_media_item_identity(second), "xhabc123")
        self.assertEqual(
            catalog._item_storage_key("profile_media", {"url": first}),
            "profile_media:xhabc123",
        )

        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "Downloaded title - xhAbC123 - 2026-11-02.mp4").touch()
            self.assertTrue(catalog.destination_contains_catalog_item(second, directory))
            self.assertEqual(catalog.destination_profile_media_identities(directory), {"xhabc123"})

        entries = [
            {
                "key": "creator",
                "platform": "profile_media",
                "items": {first: {"url": first, "downloaded": True, "downloaded_at": "2026-11-02"}},
            },
            {
                "key": "uploader",
                "platform": "profile_media",
                "items": {second: {"url": second, "downloaded": False}},
            },
        ]
        with patch("catalog._save_entry") as save_entry:
            catalog._reconcile_profile_media_downloads(entries)
        self.assertTrue(entries[1]["items"]["profile_media:xhabc123"]["downloaded"])
        self.assertTrue(save_entry.called)

        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn("catalog_item_is_downloaded(self.link)", worker_source)
        self.assertIn("destination_contains_catalog_item(self.link, self.path)", worker_source)
        self.assertIn("known_profile_media_ids = profile_media_downloaded_identities()", worker_source)
        self.assertIn("identity in known_profile_media_ids", worker_source)

    def test_catalog_progress_is_stationary_and_empty_when_idle(self):
        source = (APP / "ui" / "catalog_dialog.py").read_text(encoding="utf-8")

        self.assertIn("self._refresh_after_initial_population = False", source)
        idle = source.split("def _set_load_progress_idle", 1)[1].split("def _populate", 1)[0]
        self.assertIn("self.load_progress.setRange(0, 100)", idle)
        self.assertIn("self.load_progress.setValue(0)", idle)
        self.assertNotIn("setRange(0, 0)", idle)

    def test_requested_search_and_tag_collection_routes(self):
        from download_scheduler import can_start, download_lane
        from url_rules import is_profile_collection_url

        collection_urls = (
            "https://www.erome.com/search?q=mixxedbaby503",
            "https://x-video.tube/tags/mixxedbaby503/videos/",
            "https://x-tg.tube/tags/longmint9-porn/videos/",
            "https://thothub.vip/models/mixxedbaby503/",
            "https://ebonybaddies.com/model/hikeyvip/",
            "https://turbo.cr/a/g-QanGJIBvk",
        )
        for link in collection_urls:
            self.assertTrue(is_profile_collection_url(link))
            self.assertEqual(download_lane(link).family, "collection")
        self.assertTrue(can_start(collection_urls[0], []))
        self.assertFalse(can_start(collection_urls[1], [collection_urls[0]]))
        erome_album = "https://www.erome.com/a/KoXbMsQN"
        self.assertEqual(download_lane(erome_album).family, "collection")
        self.assertFalse(can_start(erome_album, [collection_urls[0]]))
        self.assertFalse(is_profile_collection_url("https://example.com/models/gundam/"))

        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        direct_gallery_block = worker_source.split(
            "# Custom gallery-dl primary intercept branch", 1
        )[1].split("if use_direct_gdl:", 1)[0]
        self.assertNotIn("or is_profile_collection", direct_gallery_block)

    def test_turbo_album_parser_and_direct_route(self):
        from downloaders.direct import direct_source_filename
        from downloaders.turbo import parse_turbo_album
        from url_rules import is_turbo_album_url, is_turbo_video_url

        document = '''
            <h1 class="truncate">Sample Album</h1>
            <script>const FILES = [
              { id:"t5MWHOL5mha5Z", name:"013102910.mp4", size: 16672101, views: 0, thumb:"x", dur: 41 },
              { id:"7rPrKDeLRHesv", name:"003113771.mp4", size: 3398953, views: 0, thumb:"y", dur: 5 }
            ];</script>
        '''
        title, items = parse_turbo_album(document)
        self.assertEqual(title, "Sample Album")
        self.assertEqual([item.media_id for item in items], [
            "7rPrKDeLRHesv", "t5MWHOL5mha5Z",
        ])
        self.assertEqual([item.filename for item in items], [
            "003113771.mp4", "013102910.mp4",
        ])
        self.assertTrue(is_turbo_album_url("https://turbo.cr/a/g-QanGJIBvk"))
        self.assertTrue(is_turbo_video_url("https://turbo.cr/v/7rPrKDeLRHesv"))
        self.assertEqual(
            direct_source_filename(
                "https://dl100.turbocdn.st/turbo/data/id.mp4?token=x&fn=003113771.mp4"
            ),
            "003113771.mp4",
        )
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn("download_turbo(self, logger)", worker_source)

    def test_b4k_dev_uses_archive_module_without_blocking_youtube_lane(self):
        from download_scheduler import can_start, download_lane
        from fourchan import archive_thread_parts, is_archive_url

        archive = "https://arch.b4k.dev/v/thread/748755185/#748755397"
        youtube = "https://www.youtube.com/live/ENtwysTwgoo"
        self.assertTrue(is_archive_url(archive))
        self.assertEqual(archive_thread_parts(archive), ("https", "v", "748755185"))
        self.assertEqual(download_lane(archive).family, "4chan")
        self.assertTrue(can_start(youtube, [archive]))
        self.assertTrue(can_start(archive, [youtube]))

    def test_youtube_track_completion_waits_for_finished_hook_and_warns_once(self):
        import worker as worker_module

        fake = SimpleNamespace(
            id=4,
            link="https://www.youtube.com/live/ENtwysTwgoo",
            _last_progress_log_key=None,
            _last_progress_log_bucket=0,
            _long_video_notice_logged=False,
            _progress_phase_label=lambda _data: "Video track",
        )
        progress = {
            "filename": "recording.f137.mp4",
            "info_dict": {"duration": 5 * 3600, "ext": "mp4", "vcodec": "avc1"},
            "downloaded_bytes": 100,
            "total_bytes": 100,
        }
        with patch.object(worker_module.logger, "info") as info_log:
            worker_module.DownloadWorker._maybe_log_download_percent(fake, progress, "100.0%")
            info_log.assert_not_called()
            worker_module.DownloadWorker._maybe_log_long_video(fake, progress["info_dict"])
            worker_module.DownloadWorker._maybe_log_long_video(fake, progress["info_dict"])
            worker_module.DownloadWorker._log_download_phase_finished(fake, progress)
        messages = [call.args[0] for call in info_log.call_args_list]
        self.assertEqual(sum("Long video detected" in message for message in messages), 1)
        self.assertEqual(sum("Video track 100% downloaded" in message for message in messages), 1)

    def test_direct_video_downloads_reject_non_video_success_responses(self):
        source = (APP / "downloaders" / "direct.py").read_text(encoding="utf-8")

        self.assertIn('"html" in content_type', source)
        self.assertIn("Downloaded response is not a playable video.", source)
        self.assertIn("Existing file is not playable; preserving it", source)

    def test_cancelled_fallbacks_stop_without_trying_more_candidates(self):
        plain_source = (APP / "downloaders" / "plain_mp4.py").read_text(encoding="utf-8")
        kvs_source = (APP / "downloaders" / "script_fallbacks.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")

        self.assertIn("if self._stop:\n                    raise", plain_source)
        self.assertIn("if self._stop:\n                    raise", kvs_source)
        self.assertIn("def abort_fallback_if_stopped", worker_source)
        self.assertIn("ensure_not_cancelled()", webpage_source)

        download_list_source = (APP / "download_list_mixin.py").read_text(encoding="utf-8")
        self.assertIn("pending_workers = list(self.to_dl.items())", download_list_source)
        self.assertIn("self.to_dl.clear()", download_list_source)
        self.assertIn("cancelled before its download lane started", download_list_source)
        self.assertIn(
            "if self._stop:\n                    self.emit_finished()",
            worker_source,
        )
        self.assertIn("the listing page itself is excluded", worker_source)

    def test_collection_discovery_enumerates_leaf_pages_and_warns_above_25(self):
        from downloaders.profile_collections import discover_profile_collection_urls

        profile = "https://x-video.tube/tags/mixxedbaby503/videos/"
        links = "".join(
            f'<a href="/video/{number}/sample-{number}/">Video</a>'
            for number in range(1, 27)
        )
        response = MagicMock()
        response.status_code = 200
        response.text = links
        response.url = profile
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = response
        log = Mock()
        with patch("downloaders.profile_collections.chrome_session", return_value=session):
            found = discover_profile_collection_urls(profile, {}, log, 7)
        self.assertEqual(len(found), 26)
        self.assertTrue(all("/video/" in url for url in found))
        self.assertTrue(
            any("exceeds 25 downloads" in call.args[0] for call in log.info.call_args_list)
        )

    def test_profile_collection_ignores_external_next_link(self):
        from downloaders.profile_collections import discover_profile_collection_urls
        from url_rules import PROFILE_COLLECTION_RULES

        host, profile_parts, _ = PROFILE_COLLECTION_RULES[0]
        profile = f"https://{host}/{profile_parts[0]}/sample"
        response = MagicMock()
        response.text = '<a rel="next" href="https://unrelated.example/page/2">Next</a>'
        response.url = profile
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = response
        with patch("downloaders.profile_collections.chrome_session", return_value=session):
            self.assertEqual(discover_profile_collection_urls(profile, {}, Mock(), 0), [])
        self.assertEqual(session.get.call_count, 1)
        session.__exit__.assert_called_once()

    def test_catalog_gallery_scan_suppresses_internal_pagination_chatter(self):
        source = (APP / "catalog.py").read_text(encoding="utf-8")
        self.assertIn("with GalleryQuietContext():", source)

    def test_twitter_mirror_status_url_parser(self):
        from downloaders.twitter_mirror import parse_twitter_status_url

        self.assertEqual(
            parse_twitter_status_url("https://x.com/Discussingfoot/status/2081064431052530033/video/1"),
            ("Discussingfoot", "2081064431052530033"),
        )
        self.assertEqual(
            parse_twitter_status_url("https://x.com/i/status/2060021301679477145"),
            ("", "2060021301679477145"),
        )

    def test_twitter_mirror_media_candidates_prefer_best_video(self):
        from downloaders.twitter_mirror import _collect_media_candidates, _candidate_score

        status = {
            "media": {
                "videos": [
                    {
                        "type": "video",
                        "formats": [
                            {"container": "mp4", "url": "https://video.example/360.mp4", "width": 640, "height": 360, "bitrate": 800},
                            {"container": "mp4", "url": "https://video.example/1080.mp4", "width": 1920, "height": 1080, "bitrate": 4500},
                            {"container": "m3u8", "url": "https://video.example/master.m3u8", "width": 1920, "height": 1080},
                        ],
                    }
                ]
            }
        }
        candidates = _collect_media_candidates(status)
        self.assertEqual(max(candidates, key=_candidate_score)["url"], "https://video.example/1080.mp4")

    def test_twitter_mirror_metadata_preserves_social_filename(self):
        from downloaders.twitter_mirror import _metadata_from_status
        from youtube_pipeline import _filename_core

        status = {
            "id": "2081064431052530033",
            "text": "Long match archive",
            "author": {"name": "Discussing Foot", "screen_name": "Discussingfoot"},
            "url": "https://x.com/Discussingfoot/status/2081064431052530033",
        }
        metadata = _metadata_from_status(
            status,
            "Discussingfoot",
            "2081064431052530033",
            "https://x.com/Discussingfoot/status/2081064431052530033/video/1",
        )
        self.assertEqual(
            _filename_core(
                metadata,
                "https://x.com/Discussingfoot/status/2081064431052530033/video/1",
                {"general": {"twitter_social_filename": True, "filename_character_limit": 100, "date_format": 2}},
                "utc",
            ),
            "Discussing Foot - @Discussingfoot - Long match archive",
        )

    def test_reddit_urls_are_detected(self):
        from url_rules import is_reddit_url

        urls = (
            "https://old.reddit.com/r/Palworld/comments/1s60lao/complete_look_at_the_tcg/",
            "https://www.reddit.com/gallery/abc123",
            "https://redd.it/abc123",
            "https://i.redd.it/example.jpg",
            "https://preview.redd.it/example.jpg",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertTrue(is_reddit_url(url))
        self.assertFalse(is_reddit_url("https://notreddit.com/r/test"))

    def test_reddit_gallery_ids_are_extracted_in_page_order(self):
        from downloaders.reddit import extract_reddit_gallery_ids, is_reddit_post_url

        document = """
            <li data-media-id="first123"></li>
            <li data-media-id="second456"></li>
            <li data-media-id="first123"></li>
        """
        self.assertEqual(extract_reddit_gallery_ids(document), ["first123", "second456"])
        self.assertTrue(
            is_reddit_post_url(
                "https://old.reddit.com/r/Brampton/comments/1cttqed/example/"
            )
        )
        self.assertFalse(is_reddit_post_url("https://i.redd.it/example.jpg"))

    def test_reddit_media_wrapper_unwraps_to_target_url(self):
        from url_rules import normalize_mirror_url

        wrapped = (
            "https://www.reddit.com/media?"
            "url=https%3A%2F%2Fv.redd.it%2Fb1cscqbm7rah1%2FHLSPlaylist.m3u8"
            "&utm_source=reddit&utm_medium=usertext&utm_name=Palworld"
        )
        self.assertEqual(
            normalize_mirror_url(wrapped),
            "https://v.redd.it/b1cscqbm7rah1/HLSPlaylist.m3u8",
        )

    def test_reddit_media_wrapper_keeps_source_title_for_native_filename(self):
        from youtube_pipeline import _filename_core

        config = {"general": {"filename_format": 3, "date_format": 2}}
        info = {"id": "b1cscqbm7rah1", "title": "Palworld TCG Trial Decks", "ext": "mp4"}
        self.assertEqual(
            _filename_core(
                info,
                "https://www.reddit.com/media?url=https%3A%2F%2Fv.redd.it%2Fb1cscqbm7rah1%2FHLSPlaylist.m3u8",
                config,
                "utc",
            ),
            "Palworld TCG Trial Decks - b1cscqbm7rah1",
        )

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


class ArchiveResumeSmokeTests(unittest.TestCase):
    def _worker(self, directory: str, entry: dict):
        return SimpleNamespace(
            id=7,
            item=object(),
            path=directory,
            link="https://archive.org/details/test-item/",
            source_link="https://archive.org/details/test-item/",
            config={"general": {
                "archive_catalog_mode": "item",
                "archive_org_disable_date": True,
                "archive_selected_files": [entry],
            }},
            signals=SimpleNamespace(progress=SimpleNamespace(emit=Mock())),
            _stop=False,
            _had_error=False,
            _completion_logged=False,
            _created_files=[],
            _last_saved_path=None,
            sleep_seconds=0,
            _format_file_size=lambda size: f"{size} bytes",
            _set_active_response=lambda response: None,
            _clear_active_response=lambda: None,
            _sleep_between_downloads=lambda: None,
        )

    def test_collision_and_orphan_partial_are_preserved(self):
        import downloaders.archive_org as archive_downloader

        payload = b"archive-payload"
        entry = {
            "identifier": "test-item", "name": "example.mp3", "size": len(payload),
            "url": "https://archive.org/download/test-item/example.mp3",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "example.mp3").write_bytes(b"unrelated")
            (root / "example.mp3.part").write_bytes(b"orphaned bytes")
            response = Mock()
            response.status_code = 200
            response.headers = {"Content-Length": str(len(payload))}
            response.iter_content.return_value = iter((payload,))
            session = Mock()
            session.get.return_value = response
            logger = Mock()
            with patch.object(archive_downloader, "RECOVERY_DIR", root / "recovery"), \
                 patch.object(archive_downloader, "RECEIPT_DIR", root / "receipts"), \
                 patch.object(archive_downloader, "curl_requests", return_value=session), \
                 patch.object(archive_downloader, "chrome_media_headers", return_value={}):
                worker = self._worker(directory, entry)
                self.assertTrue(archive_downloader.download_archive_selection(worker, logger))
                self.assertEqual((root / "example.mp3").read_bytes(), b"unrelated")
                self.assertEqual((root / "example (1).mp3").read_bytes(), payload)
                recovered = list((root / "recovery").iterdir())
                self.assertEqual(len(recovered), 1)
                self.assertEqual(recovered[0].read_bytes(), b"orphaned bytes")
                self.assertTrue(any("moved to AppData" in str(call) for call in logger.warning.call_args_list))

                session.get.reset_mock()
                second = self._worker(directory, entry)
                self.assertTrue(archive_downloader.download_archive_selection(second, logger))
                session.get.assert_not_called()
                self.assertEqual(second._last_saved_path, root / "example (1).mp3")

    def test_bad_content_range_does_not_append_to_verified_partial(self):
        import downloaders.archive_org as archive_downloader

        entry = {
            "identifier": "test-item", "name": "example.mp3", "size": 10,
            "url": "https://archive.org/download/test-item/example.mp3",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            partial = root / "example.mp3.part"
            partial.write_bytes(b"abc")
            archive_downloader._write_receipt(
                archive_downloader._part_receipt_path(partial),
                {"version": 1, "identity": archive_downloader._identity(entry, 10),
                 "source_key": archive_downloader._source_key(entry["url"]), "etag": '"version-1"'},
            )
            response = Mock()
            response.status_code = 206
            response.headers = {"Content-Range": "bytes 2-9/10", "Content-Length": "8"}
            session = Mock()
            session.get.return_value = response
            with patch.object(archive_downloader, "RECOVERY_DIR", root / "recovery"), \
                 patch.object(archive_downloader, "RECEIPT_DIR", root / "receipts"), \
                 patch.object(archive_downloader, "curl_requests", return_value=session), \
                 patch.object(archive_downloader, "chrome_media_headers", return_value={}):
                self.assertFalse(archive_downloader.download_archive_selection(
                    self._worker(directory, entry), Mock()
                ))
            self.assertEqual(partial.read_bytes(), b"abc")
            self.assertEqual(session.get.call_args.kwargs["headers"]["Range"], "bytes=3-")

    def test_verified_partial_resumes_and_publishes(self):
        import downloaders.archive_org as archive_downloader

        payload = b"abcdefghij"
        entry = {
            "identifier": "test-item", "name": "example.mp3", "size": len(payload),
            "url": "https://archive.org/download/test-item/example.mp3",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            partial = root / "example.mp3.part"
            partial.write_bytes(payload[:3])
            archive_downloader._write_receipt(
                archive_downloader._part_receipt_path(partial),
                {"version": 1, "identity": archive_downloader._identity(entry, len(payload)),
                 "source_key": archive_downloader._source_key(entry["url"]), "etag": '"version-1"'},
            )
            response = Mock()
            response.status_code = 206
            response.headers = {
                "Content-Range": "bytes 3-9/10", "Content-Length": "7", "ETag": '"version-1"',
            }
            response.iter_content.return_value = iter((payload[3:],))
            session = Mock()
            session.get.return_value = response
            with patch.object(archive_downloader, "RECOVERY_DIR", root / "recovery"), \
                 patch.object(archive_downloader, "RECEIPT_DIR", root / "receipts"), \
                 patch.object(archive_downloader, "curl_requests", return_value=session), \
                 patch.object(archive_downloader, "chrome_media_headers", return_value={}):
                self.assertTrue(archive_downloader.download_archive_selection(
                    self._worker(directory, entry), Mock()
                ))
            self.assertEqual((root / "example.mp3").read_bytes(), payload)
            self.assertFalse(partial.exists())
            self.assertEqual(session.get.call_args.kwargs["headers"]["If-Range"], '"version-1"')

    def test_checksum_verifies_existing_file_without_receipt(self):
        import hashlib
        import downloaders.archive_org as archive_downloader

        payload = b"archive-payload"
        entry = {
            "identifier": "test-item", "name": "example.mp3", "size": len(payload),
            "sha1": hashlib.sha1(payload).hexdigest(),
        }
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "example.mp3"
            output.write_bytes(payload)
            identity = archive_downloader._identity(entry, len(payload))
            self.assertTrue(archive_downloader._verified_final(output, identity))
            output.write_bytes(b"unrelated-bytes")
            self.assertFalse(archive_downloader._verified_final(output, identity))

    def test_archive_catalog_keeps_remote_checksums(self):
        from archive_org import _catalog_file

        record = _catalog_file(
            "test-item", "Test item",
            {"name": "example.mp3", "size": "4", "md5": "a" * 32, "sha1": "b" * 40},
            {},
        )
        self.assertEqual(record["md5"], "a" * 32)
        self.assertEqual(record["sha1"], "b" * 40)


class FilenameSmokeTests(unittest.TestCase):

    def test_scribd_document_uses_dedicated_download_path(self):
        from downloaders.scribd import is_scribd_document_url

        self.assertTrue(is_scribd_document_url(
            "https://www.scribd.com/document/755204272/Cn-Styleguide-2010"
        ))
        self.assertFalse(is_scribd_document_url("https://www.scribd.com/account"))
        self.assertIn("if is_scribd_document_url(self.link):", (APP / "worker_run.py").read_text(encoding="utf-8"))

    def test_suno_property_defaults_and_wipe_restrictions(self):
        from suno_tags import SOURCE_LABELS, property_sources

        self.assertNotIn("generated_at", SOURCE_LABELS)
        self.assertEqual(SOURCE_LABELS["none"], "(empty)")
        self.assertEqual(property_sources({}), {
            "title": "title", "subtitle": "lyrics", "comments": "style_prompt",
            "artist": "artist", "genre": "style_labels",
        })
        saved = {"general": {"suno_property_sources": {"comments": "watermark"}}}
        self.assertEqual(property_sources(saved)["comments"], "style_prompt")
        saved["general"]["suno_watermark"] = False
        self.assertEqual(property_sources(saved)["comments"], "watermark")

    def test_suno_properties_dialog_wipe_disables_only_sensitive_sources(self):
        import os
        from PySide6 import QtWidgets
        from ui.suno_tags_dialog import SunoPropertiesDialog

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.assertIsNotNone(app)
        dialog = SunoPropertiesDialog(None, {"general": {}})
        combo = dialog.combos["comments"]
        self.assertTrue(combo.isEnabled())
        self.assertEqual(combo.currentData(), "style_prompt")
        for source in ("watermark", "source_url", "song_id"):
            item = combo.model().item(combo.findData(source))
            self.assertFalse(item.isEnabled())
            self.assertEqual(item.toolTip(),
                             'Disabled by "Options > Suno > Wipe Suno watermark" setting.')
        self.assertTrue(combo.model().item(combo.findData("none")).font().italic())
        self.assertLessEqual(dialog.width(), 500)

    def test_suno_retry_option_and_wait_are_wired(self):
        ui = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        downloader = (APP / "downloaders" / "suno.py").read_text(encoding="utf-8")
        self.assertIn('QCheckBox("Retry songs automatically")', ui)
        self.assertIn("Continuously attempts incomplete songs until a full download occurs.", ui)
        self.assertIn('time.sleep(0.25)', downloader)
        self.assertIn('if worker._stop:', downloader)

    def test_suno_ai_art_option_is_directly_below_wiper_and_defaults_off(self):
        ui = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        bindings = (APP / "app_bindings_mixin.py").read_text(encoding="utf-8")
        state = (APP / "app_state_mixin.py").read_text(encoding="utf-8")
        downloader = (APP / "downloaders" / "suno.py").read_text(encoding="utf-8")
        section = ui[ui.index('add_section("Suno"'):ui.index('add_section("4chan"')]
        self.assertLess(section.index("cb_suno_watermark"), section.index("cb_suno_skip_ai_art"))
        self.assertLess(section.index("cb_suno_skip_ai_art"), section.index("cb_suno_retry_songs"))
        self.assertIn('QCheckBox("Do not import AI-generated thumbnail/album art")', ui)
        self.assertIn('{"suno_skip_ai_art": checked}', bindings)
        self.assertIn('get("suno_skip_ai_art", False)', state)
        self.assertIn('if not skip_art:', downloader)

    def test_suno_incomplete_song_retries_until_complete(self):
        from downloaders.suno import download_suno_song

        clip_id = "00000000-0000-4000-8000-000000000001"
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "Example.mp3").write_bytes(b"existing")
            worker = SimpleNamespace(
                link=f"https://suno.com/song/{clip_id}",
                config={"general": {"suno_retry_songs": True}},
                path=directory, id=0, item=object(), _stop=False,
                _created_files=[], _last_saved_path=None,
                signals=SimpleNamespace(progress=SimpleNamespace(emit=Mock())),
            )
            session = Mock()
            session.get.return_value = SimpleNamespace(
                url=worker.link, text="page", raise_for_status=lambda: None,
            )
            clips = iter((
                {"id": clip_id, "status": "pending"},
                {"id": clip_id, "status": "complete", "title": "Example"},
            ))
            with patch("downloaders.suno._existing_suno_file", return_value=Path(directory) / "Example.mp3"), \
                 patch("downloaders.suno.chrome_session", return_value=session), \
                 patch("downloaders.suno.parse_suno_page", side_effect=lambda *_: next(clips)), \
                 patch("downloaders.suno.time.sleep") as sleep:
                self.assertTrue(download_suno_song(worker, logging.getLogger(__name__)))
            self.assertEqual(session.get.call_count, 2)
            self.assertEqual(sleep.call_count, 40)
            self.assertEqual(worker._last_saved_path.name, "Example.mp3")

    def test_suno_same_title_does_not_hide_another_song(self):
        from downloaders.suno import _existing_suno_file

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "Example.mp3").write_bytes(b"first")
            (output / "Example (1).mp3").write_bytes(b"second")
            with patch("downloaders.suno._same_suno_id", side_effect=lambda path, song_id: path.name == "Example (1).mp3"):
                self.assertEqual(
                    _existing_suno_file(output, "Example", "second-id"),
                    output / "Example (1).mp3",
                )

    def test_suno_filename_preserves_browser_title_and_substitutes_windows_glyphs(self):
        from downloaders.suno import _suno_filename_stem

        self.assertEqual(
            _suno_filename_stem("Mithlema 3.0 ChatGPT -  Bleak, grunge-infused death metal"),
            "Mithlema 3.0 ChatGPT -  Bleak, grunge-infused death metal",
        )
        self.assertEqual(
            _suno_filename_stem('Why?: <demo> / test\\name|take*"'),
            "Why？： ＜demo＞ ／ test＼name｜take＊＂",
        )

    def test_suno_transfer_progress_does_not_report_completion(self):
        source = (APP / "downloaders" / "suno.py").read_text(encoding="utf-8")
        transfer = source[source.index("def _transfer"):source.index("def _browser_m4a_capture")]
        self.assertNotIn("99", transfer)
        self.assertIn("* 55", transfer)

    def test_scribd_rejects_webpage_saved_as_pdf(self):
        from downloaders.scribd import _validate_document

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "document.pdf"
            output.write_bytes(b"<html>Login required</html>")
            with self.assertRaisesRegex(RuntimeError, "valid PDF"):
                _validate_document(output, ".pdf")
            output.write_bytes(b"%PDF-1.7\nexample")
            _validate_document(output, ".pdf")

    def test_suno_short_link_and_song_page_route_to_dedicated_module(self):
        from downloaders.suno import is_suno_song_url

        self.assertTrue(is_suno_song_url("https://suno.com/s/AFEbLnRXorstqXDt"))
        self.assertTrue(is_suno_song_url("https://suno.com/song/00000000-0000-4000-8000-000000000001"))
        self.assertFalse(is_suno_song_url("https://suno.com/@artist"))

    def test_suno_flight_data_preserves_full_prompt_and_style(self):
        from downloaders.suno import parse_suno_page

        clip = {
            "clip": {
                "id": "00000000-0000-4000-8000-000000000001",
                "title": "Example",
                "metadata": {"prompt": "$52", "tags": "long style, exactly as written"},
            }
        }
        stream = "52:T7,Line 1\n41:" + json.dumps(["$", "$L51", None, clip])
        html = "<script>self.__next_f.push(" + json.dumps([1, stream]) + ")</script>"
        parsed = parse_suno_page(html, "00000000-0000-4000-8000-000000000001")
        self.assertEqual(parsed["metadata"]["prompt"], "Line 1\n")
        self.assertEqual(parsed["metadata"]["tags"], "long style, exactly as written")

    def test_suno_flight_data_resolves_hexadecimal_lyrics_reference(self):
        from downloaders.suno import parse_suno_page

        clip_id = "00000000-0000-4000-8000-000000000002"
        clip = {
            "clip": {
                "id": clip_id,
                "title": "Example",
                "status": "complete",
                "metadata": {"prompt": "$b6", "tags": "Metal"},
            }
        }
        lyrics = "Line one\nمثلما\n"
        stream = f"b6:T{len(lyrics.encode('utf-8')):x},{lyrics}41:" + json.dumps(["$", "$L51", None, clip])
        html = "<script>self.__next_f.push(" + json.dumps([1, stream]) + ")</script>"
        parsed = parse_suno_page(html, clip_id)
        self.assertEqual(parsed["metadata"]["prompt"], lyrics)

    def test_suno_flight_data_accepts_direct_query_state_clip(self):
        from downloaders.suno import parse_suno_page

        clip_id = "00000000-0000-4000-8000-000000000002"
        clip = {
            "id": clip_id,
            "title": "Direct state song",
            "status": "complete",
            "metadata": {"prompt": "Lyrics", "tags": "Style"},
            "audio_url": "https://studio-api.prod.suno.com/api/forbidden",
            "media_urls": [
                {
                    "content_type": "m4a-opus",
                    "url": f"https://cdn.example/{clip_id}.m4a",
                }
            ],
            "image_url": f"https://cdn.example/{clip_id}.jpeg",
        }
        payload = {
            "prefetched": {
                "dehydratedState": {
                    "queries": [{"state": {"data": clip}}]
                }
            }
        }
        stream = "50:" + json.dumps(["$", None, None, payload])
        html = "<script>self.__next_f.push(" + json.dumps([1, stream]) + ")</script>"
        parsed = parse_suno_page(html, clip_id)
        self.assertEqual(parsed["id"], clip_id)
        self.assertEqual(parsed["title"], "Direct state song")
        self.assertEqual(parsed["media_urls"][0]["content_type"], "m4a-opus")

    def test_suno_shell_page_recovers_from_open_graph_metadata(self):
        from downloaders.suno import _audio_candidates, parse_suno_page

        clip_id = "00000000-0000-4000-8000-000000000003"
        image = f"https://cdn2.suno.ai/image_large_{clip_id}.jpeg"
        html = f'''<html><head>
            <meta property="og:type" content="music.song">
            <meta property="og:title" content="Recovered title">
            <meta property="og:image" content="{image}">
            <meta name="description" content="Recovered title by Artist Name (@artist). Listen on Suno.">
        </head><body><div id="main-container"></div></body></html>'''
        parsed = parse_suno_page(html, clip_id)
        self.assertEqual(parsed["id"], clip_id)
        self.assertEqual(parsed["title"], "Recovered title")
        self.assertEqual(parsed["display_name"], "Artist Name")
        self.assertEqual(parsed["handle"], "artist")
        self.assertTrue(parsed["_rbd_metadata_fallback"])
        self.assertEqual(parsed["image_large_url"], image)
        self.assertIn(
            f"https://d2lwuy8qc234o3.cloudfront.net/1/clip/{clip_id}.m4a",
            _audio_candidates(parsed),
        )

    def test_suno_id3_contains_generation_time_lyrics_style_and_cover(self):
        from downloaders.suno import tag_suno_mp3
        from mutagen.id3 import ID3

        clip = {
            "id": "00000000-0000-4000-8000-000000000001",
            "title": "Example",
            "display_name": "Artist",
            "created_at": "2026-08-13T03:06:16.957Z",
            "display_tags": "emo, numetal",
            "metadata": {"prompt": "Line one\nLine two", "tags": "Full style prompt"},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.mp3"
            ID3().save(path)
            tag_suno_mp3(path, clip, b"\xff\xd8\xff\xe0art", "https://suno.com/song/00000000-0000-4000-8000-000000000001")
            tags = ID3(path)
            self.assertEqual(tags["TXXX:SUNO_GENERATED_AT"].text[0], "2026-08-13T03:06:16.957Z")
            self.assertEqual(tags["TXXX:SUNO_STYLE_PROMPT"].text[0], "Full style prompt")
            self.assertEqual(tags["USLT::eng"].text, "Line one\nLine two")
            self.assertEqual(tags["APIC:Cover"].data, b"\xff\xd8\xff\xe0art")
            self.assertFalse(tags.getall("WOAS"))

    def test_suno_wiper_removes_all_links_and_art_can_be_omitted(self):
        from downloaders.suno import tag_suno_mp3
        from mutagen.id3 import ID3, WXXX

        clip = {
            "id": "00000000-0000-4000-8000-000000000001",
            "title": "Example",
            "metadata": {"prompt": "Lyrics", "tags": "Style"},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.mp3"
            initial = ID3()
            initial.add(WXXX(encoding=1, desc="old", url="https://suno.com/old"))
            initial.save(path)
            config = {"general": {"suno_watermark": True, "suno_skip_ai_art": True}}
            tag_suno_mp3(path, clip, None, "https://suno.com/song/example", config)
            tags = ID3(path)
            self.assertFalse(tags.getall("WOAS"))
            self.assertFalse(tags.getall("WXXX"))
            self.assertFalse(tags.getall("APIC"))
            self.assertNotIn("suno.com", " ".join(str(frame) for frame in tags.values()).lower())

            config["general"]["suno_watermark"] = False
            tag_suno_mp3(path, clip, None, "https://suno.com/song/example", config)
            self.assertEqual(ID3(path).getall("WOAS")[0].url, "https://suno.com/song/example")

    def test_suno_windows_property_mapping_and_watermark_override(self):
        from downloaders.suno import tag_suno_mp3
        from mutagen.id3 import COMM, ID3

        clip = {
            "id": "00000000-0000-4000-8000-000000000004",
            "title": "Example",
            "display_name": "Creator",
            "created_at": "2026-08-13T17:04:03.360Z",
            "metadata": {"prompt": "Full lyrics", "tags": "Full style prompt"},
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "song.mp3"
            initial = ID3()
            initial.add(COMM(encoding=1, lang="eng", desc="old", text="Old comment"))
            initial.save(path)
            settings = {"general": {"suno_property_sources": {
                "subtitle": "style_prompt", "comments": "lyrics",
            }}}
            tag_suno_mp3(path, clip, None, "https://suno.com/song/example", settings)
            tags = ID3(path)
            self.assertEqual(tags.version[1], 3)
            self.assertEqual(tags["TIT3"].text[0], "Full style prompt")
            self.assertFalse(tags.getall("TPUB"))
            self.assertEqual(tags.getall("COMM")[0].text[0], "Full lyrics")
            self.assertEqual(tags.getall("COMM")[0].encoding, 1)

            settings["general"]["suno_watermark"] = True
            with path.open("ab") as handle:
                handle.write(b"TAG" + b" " * 94 + b"Old ID3v1 comment".ljust(30, b" ") + b"\x00")
            tag_suno_mp3(path, clip, None, "https://suno.com/song/example", settings)
            self.assertEqual(ID3(path).getall("COMM")[0].text[0], "Full lyrics")
            settings["general"]["suno_property_sources"]["comments"] = "watermark"
            tag_suno_mp3(path, clip, None, "https://suno.com/song/example", settings)
            self.assertEqual(ID3(path).getall("COMM")[0].text[0], "Full style prompt")
            with path.open("rb") as handle:
                handle.seek(-128, 2)
                self.assertNotEqual(handle.read(3), b"TAG")

    def test_question_mark_uses_fullwidth_filename_character(self):
        from downloaders.filename import sanitize_filename_core

        self.assertEqual(sanitize_filename_core("Are you ready?"), "Are you ready？")

    def test_twitter_filename_removes_shortlink(self):
        from youtube_pipeline import _twitter_filename_core

        info = {
            "uploader": "AnonXIV",
            "uploader_url": "https://x.com/XIVAnonXIV",
            "description": "Are you ready for war, Deployim? https://t.co/6qaJ8iRHm3",
        }
        self.assertEqual(
            _twitter_filename_core(
                info,
                "https://x.com/XIVAnonXIV/status/2101636277753749939/video/1",
                "2101636277753749939",
                "fallback",
                {"filename_character_limit": 100},
            ),
            "AnonXIV - @XIVAnonXIV - Are you ready for war, Deployim？",
        )

    def test_gallery_twitter_filename_removes_shortlink_and_preserves_question_mark(self):
        from gallery_job import _prepare_twitter_filename_fields

        fields = {
            "user": {"name": "XIVAnonXIV", "nick": "AnonXIV"},
            "content": "Are you ready for war, Deployim? https://t.co/6qaJ8iRHm3",
            "id": "2101636277753749939",
        }
        _prepare_twitter_filename_fields(fields, 100)
        self.assertEqual(
            fields["razorbeam_twitter_content"],
            "Are you ready for war, Deployim？",
        )

    def test_gallery_twitter_filename_reserves_per_media_suffix(self):
        from gallery_setup import filename_template, site_flags

        template = filename_template(
            {
                "general": {
                    "twitter_social_filename": True,
                    "filename_character_limit": 100,
                    "date_format": 2,
                }
            },
            site_flags("https://x.com/OrwellDay/status/2103093339428147232"),
        )
        self.assertIn("{razorbeam_twitter_suffix}", template)

    def test_twitter_article_reply_limits_and_media_are_wired(self):
        source = (APP / "downloaders" / "twitter_article.py").read_text(encoding="utf-8")
        bindings = (APP / "app_bindings_mixin.py").read_text(encoding="utf-8")
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")

        self.assertIn('article_social_reply_limit", 5', source)
        self.assertIn("mediaUrls", source)
        self.assertIn("social_media_files", source)
        self.assertIn("declared_media = bool", source)
        self.assertIn("article_media_started.emit", source)
        self.assertIn("article_media_progress.emit", source)
        self.assertIn('name="rbd-social-capture-complete"', source)
        self.assertIn("social_capture_complete", webpage_source)
        self.assertIn("article_media_started = QtCore.Signal(object)", worker_source)
        self.assertIn("article_media_progress = QtCore.Signal(object)", worker_source)
        self.assertIn("begin_article_media_download", runtime_source)
        self.assertIn("update_article_media_download", runtime_source)
        self.assertIn("bar.setValue(100)", runtime_source)
        self.assertIn("This will generate a very large HTML file. Are you sure?", bindings)
        dialog_source = (APP / "ui" / "bounded_content_dialog.py").read_text(encoding="utf-8")
        self.assertIn("MAXIMUM_ENTRY_COUNT = 99", dialog_source)

    def test_twitter_article_image_progress_tracks_streamed_bytes(self):
        from downloaders.twitter_article import _image_assets

        class Response:
            headers = {"content-length": "4", "content-type": "image/jpeg"}

            def raise_for_status(self):
                return None

            def iter_content(self, chunk_size=None):
                self.chunk_size = chunk_size
                yield b"ab"
                yield b"cd"

            def close(self):
                return None

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def get(self, _url, **kwargs):
                self.kwargs = kwargs
                return Response()

        progress = []
        worker = SimpleNamespace(id=3, link="https://x.com/example/status/1", config={"general": {}})
        with patch("downloaders.twitter_article.chrome_session", return_value=Session()), patch(
            "downloaders.twitter_article.add_browser_cookie_header"
        ):
            assets = _image_assets(
                worker,
                ["https://pbs.twimg.com/media/test.jpg?name=small"],
                logging.getLogger("smoke"),
                progress.append,
            )

        self.assertEqual(assets, [("image/jpeg", b"abcd", ".jpg")])
        self.assertEqual(progress, [50, 99, 99])

    def test_native_filename_reserves_space_for_extractor_part_suffixes(self):
        from downloaders.filename import truncate_filename_core

        core = (
            "Miniature cows goats and donkeys for adoption and rehoming - "
            "@cows.andgoats - "
            + ("Meet this handsome little guy! " * 12)
            + " - 2026-09-15"
        )
        trimmed = truncate_filename_core(core)
        temporary_name = f"{trimmed}.fdash-2068714077095426v.mp4.part"
        self.assertLessEqual(len(temporary_name.encode("utf-16-le")) // 2, 255)
        self.assertTrue(trimmed.endswith("..."))

    def test_filename_cap_applies_to_complete_stem_and_output_path(self):
        from downloaders.filename import normalize_output_filename, output_filename_core_limit

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / ("x" * 175 + ".mp4")
            output.write_bytes(b"media")
            general = {"filename_character_limit": 100}
            normalized = normalize_output_filename(output, general)
            self.assertTrue(normalized.is_file())
            self.assertLessEqual(len(normalized.stem.encode("utf-16-le")) // 2, 100)
            self.assertLessEqual(len(str(normalized.absolute()).encode("utf-16-le")) // 2, 240)
            self.assertEqual(output_filename_core_limit(directory, general), 100)

    def test_native_and_gallery_outputs_use_destination_aware_caps(self):
        native = (APP / "youtube_pipeline.py").read_text(encoding="utf-8")
        worker = (APP / "worker_run.py").read_text(encoding="utf-8")
        gallery = (APP / "gallery_job.py").read_text(encoding="utf-8")
        self.assertIn("output_filename_core_limit(", native)
        self.assertIn("output_directory=self.path", worker)
        self.assertIn("output_directory=worker.path", native)
        self.assertIn("normalize_output_filename(", gallery)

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

    def test_reddit_gallery_filename_template_uses_post_title(self):
        from gallery_setup import filename_template, site_flags

        config = {"general": {"filename_format": 3, "date_format": 2}}
        flags = site_flags("https://old.reddit.com/r/Palworld/comments/1ul97dy/palworld_tcg_trial_decks/")
        self.assertTrue(flags.is_reddit)
        self.assertEqual(
            filename_template(config, flags),
            "{title|content|subreddit|reddit} - {filename|id}.{extension}",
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

    def test_twitter_duplicate_adopts_current_clean_filename(self):
        from gallery_job import _adopt_twitter_planned_filename

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            old = directory / "Are you ready for war, Deployim.mp4"
            planned = directory / "Are you ready for war, Deployim？.mp4"
            old.write_bytes(b"same video")
            planned.write_bytes(b"same video")

            result = _adopt_twitter_planned_filename(planned, old)

            self.assertEqual(result, planned)
            self.assertFalse(old.exists())
            self.assertEqual(planned.read_bytes(), b"same video")

    def test_untracked_twitter_alias_is_removed_only_when_identical(self):
        from downloaders.gallery_dl_runner import _remove_untracked_duplicate_outputs

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            original = directory / "clean.mp4"
            alias = directory / "title https - t.co abc.mp4"
            distinct = directory / "distinct.mp4"
            original.write_bytes(b"same video")
            initial_files = {original.resolve()}
            alias.write_bytes(b"same video")
            distinct.write_bytes(b"different video")

            removed = _remove_untracked_duplicate_outputs(
                directory,
                initial_files,
                [original],
                worker_id=0,
            )

            self.assertEqual(removed, 1)
            self.assertFalse(alias.exists())
            self.assertTrue(original.exists())
            self.assertTrue(distinct.exists())


class HeartbeatSmokeTests(unittest.TestCase):
    def test_visible_progress_suppresses_idle_heartbeat_only_while_changing(self):
        from app_runtime_mixin import AppRuntimeMixin
        from utils import TreeColumn

        values = {TreeColumn.SIZE: "10.00 MB", TreeColumn.BATCH: "0/15"}
        item = SimpleNamespace(text=lambda column: values.get(column, ""))
        progress = SimpleNamespace(value=lambda: 20, minimum=lambda: 0, maximum=lambda: 100)
        host = SimpleNamespace(tw=SimpleNamespace(itemWidget=lambda *_args: progress))
        worker = SimpleNamespace(item=item)

        changed = AppRuntimeMixin.worker_visible_progress_changed
        self.assertTrue(changed(host, worker))
        self.assertFalse(changed(host, worker))
        values[TreeColumn.SIZE] = "12.00 MB"
        self.assertTrue(changed(host, worker))
        self.assertFalse(changed(host, worker))

    def test_zero_percent_does_not_hide_idle_heartbeat(self):
        from app_runtime_mixin import AppRuntimeMixin

        item = SimpleNamespace(text=lambda _column: "-")
        progress = SimpleNamespace(value=lambda: 0, minimum=lambda: 0, maximum=lambda: 100)
        host = SimpleNamespace(tw=SimpleNamespace(itemWidget=lambda *_args: progress))
        worker = SimpleNamespace(item=item)

        self.assertFalse(AppRuntimeMixin.worker_visible_progress_changed(host, worker))


class OutputValidationSmokeTests(unittest.TestCase):
    def test_success_without_output_is_rejected(self):
        from worker import DownloadWorker

        worker = type("WorkerStub", (), {})()
        worker.id = 7
        worker._created_files = []
        worker._last_saved_path = None
        worker._reject_unknown_video_files = lambda: False
        self.assertFalse(DownloadWorker._validate_created_media(worker))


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
    def test_log_context_menu_uses_actionable_copy_fallbacks(self):
        source = (APP / "ui" / "logging_widgets.py").read_text(encoding="utf-8")
        self.assertIn('menu.addAction("Copy")', source)
        self.assertIn('menu.addAction("Copy Link Location")', source)
        self.assertIn("SelectionType.LineUnderCursor", source)
        self.assertIn("probe.charFormat().anchorHref()", source)

    def test_cookie_dialog_uses_universal_rbd_wording(self):
        source = (APP / "ui" / "dialogs.py").read_text(encoding="utf-8")
        self.assertIn("RBD could not complete this download anonymously.", source)
        self.assertNotIn(
            'f"{site_name} could not complete this download anonymously.',
            source,
        )

    def test_truncated_log_marker_is_attention_text(self):
        source = (APP / "ui" / "logging_widgets.py").read_text(encoding="utf-8")
        self.assertIn(r"\[truncated; print log to output for full line\]", source)

    def test_article_cleanup_does_not_remove_subscriber_content(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertNotIn("[class*=\"subscribe\" i]", source)
        self.assertIn("[class~=\"subscribe\"]", source)

    def test_article_cleanup_removes_embedded_ads_before_packaging(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("article|story|content", source)
        self.assertIn("continues below", source)
        self.assertIn("data-ad-slot", source)

    def test_article_cleanup_prefers_article_and_removes_media_modules(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("viableArticles", source)
        self.assertIn("video|player|playlist|trending|popular|most-read|most-viewed|recirculation", source)
        self.assertIn("'show full article'", source)
        self.assertIn("stable_rounds", source)
        self.assertIn("reachedNextStory", source)
        self.assertIn("window.scrollBy", source)
        self.assertIn("def _fetch_rendered(\n    worker,\n    logger: logging.Logger", source)
        self.assertIn("_fetch_rendered(worker, logger, article_mode=article_mode)", source)
        self.assertIn("raw webpage response rejected", source)
        self.assertIn("if javascript_disabled_only:\n                        logger.error", source)
        self.assertIn("truncated structured article content", source)
        self.assertNotIn("gallery + \"</article>\"", source)

    def test_article_cleanup_removes_publisher_prose_clipping(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("node.style.setProperty('max-height', 'none', 'important')", source)
        self.assertIn("node.style.setProperty('overflow-y', 'visible', 'important')", source)
        self.assertIn("node.style.setProperty('content-visibility', 'visible', 'important')", source)
        self.assertIn("clippedProseCount", source)
        self.assertIn("rendered article cleanup retained clipped prose", source)

    def test_article_cleanup_preserves_branding_and_removes_promotional_modules(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("rbd-offline-masthead", source)
        self.assertIn("const mastheadColor = '#303030'", source)
        self.assertIn("masthead.style.backgroundColor = mastheadColor", source)
        self.assertNotIn("masthead.style.backgroundColor = brandColor", source)
        self.assertIn("TORONTO STAR", source)
        self.assertIn("TORONTO SUN", source)
        self.assertIn("recommended-video", source)
        self.assertIn("newsletter", source)
        self.assertIn("read-more", source)
        self.assertIn("this content is reserved for subscribers only", source)
        self.assertIn("see more .+ on google", source)
        self.assertIn("!node.closest('[hidden], .hidden", source)

    def test_article_cleanup_removes_variety_comments_and_story_grid(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")

        self.assertIn('[class*="comments-link" i]', source)
        self.assertIn("jump to comments?", source)
        self.assertIn("if (host === 'variety.com')", source)
        self.assertIn("clone.querySelectorAll('.story-grid')", source)

    def test_article_cleanup_removes_nhk_recirculation_and_live_links(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")

        self.assertIn('"nhk.or.jp"', source)
        self.assertIn("recirculationToken", source)
        self.assertIn("latest-news", source)
        self.assertIn("more-stories", source)
        self.assertIn("clone.querySelectorAll('a')", source)
        self.assertIn("anchor.replaceWith", source)


class ApplicationUpdateSmokeTests(unittest.TestCase):
    def test_holiday_progress_stripes_are_45_degrees_and_soft_edged(self):
        from datetime import date

        from color_theme import _seasonal_progress_chunk

        for holiday in (date(2026, 10, 31), date(2026, 12, 25)):
            gradient = _seasonal_progress_chunk(holiday)
            self.assertIn("spread:repeat", gradient)
            self.assertIn("x1:0, y1:0.016, x2:0.12, y2:0", gradient)
            self.assertIn("stop:0.04", gradient)
            self.assertIn("stop:0.08", gradient)
            self.assertIn("stop:0.46", gradient)
            self.assertIn("stop:0.54", gradient)
            self.assertNotIn("y1:1", gradient)

    def test_release_bundles_runtime_javascript_helpers(self):
        workflow = (ROOT / ".github" / "workflows" / "release.yaml").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")

        for helper in ("http_toolkit_proxy_helper.js", "suno_capture.js"):
            self.assertIn(helper, workflow)
            self.assertIn(helper, readme)
            self.assertTrue((APP / "downloaders" / helper).is_file())

    def test_jwplayer_fallback_receives_worker_logger(self):
        fallback_source = (APP / "downloaders" / "page_fallbacks.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")

        self.assertIn("def download_jwplayer_sources(worker, logger, worker_logger_cls,", fallback_source)
        self.assertIn("download_jwplayer_sources(self, logger, MyLogger,", worker_source)

    def test_semantic_versions_and_release_asset_selection(self):
        from application_updater import release_asset, semantic_version, update_is_newer

        self.assertEqual(semantic_version("v1.5.0"), (1, 5, 0))
        self.assertTrue(update_is_newer("1.5.0", "v1.6.0"))
        self.assertFalse(update_is_newer("1.5.0", "v1.5.0"))
        release = {
            "assets": [
                {"name": "RazorbeamDownloader.exe"},
                {"name": "RazorbeamDownloader-v1.6.0-python-source.zip"},
            ]
        }
        self.assertEqual(release_asset(release, True)["name"], "RazorbeamDownloader.exe")
        self.assertTrue(release_asset(release, False)["name"].endswith("-python-source.zip"))

    def test_update_check_and_powershell_disclosure_are_wired(self):
        mixin_source = (APP / "application_update_mixin.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")

        self.assertIn("start_application_update_check", runtime_source)
        self.assertIn("Click to review and install", mixin_source)
        self.assertIn("visible PowerShell window", mixin_source)
        self.assertIn("application_update_allows_close", (APP / "app_state_mixin.py").read_text(encoding="utf-8"))
        self.assertIn("anchorClicked.connect(self.on_log_anchor_clicked)", (APP / "app_bindings_mixin.py").read_text(encoding="utf-8"))

    def test_article_cleanup_ranks_lead_images_and_rejects_avatar_scale_images(self):
        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("image.naturalWidth", source)
        self.assertIn("image.naturalHeight", source)
        self.assertIn("left.semanticLead ? 1e12", source)
        self.assertIn("right.semanticLead ? 1e12", source)
        self.assertIn("candidate.width >= 480 && candidate.height >= 240", source)
        self.assertIn("candidate.image.dataset.rbdSmallImage = 'true'", source)
        self.assertIn("leadImage.image.dataset.rbdLeadImage = 'true'", source)

    def test_article_dark_mode_uses_configured_ui_colors(self):
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        config_source = (APP / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn('QCheckBox("Use dark mode for articles")', ui_source)
        self.assertIn("article_dark_mode = false", config_source)
        self.assertIn('ui_colors.get("window_background", "#202020")', webpage_source)
        self.assertIn('ui_colors.get("panel_background", "#1e1e1e")', webpage_source)

    def test_article_dark_mode_normalizes_legacy_nbc_article_chrome(self):
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")

        self.assertIn("document.body.dataset.rbdSourceHost = sourceHost", webpage_source)
        self.assertIn('[data-rbd-source-host$="nbcnews.com"]', webpage_source)
        self.assertIn("--article-hero-header-bg-color: transparent !important", webpage_source)
        self.assertIn(".article-hero__bg-container", webpage_source)
        self.assertIn("background: transparent !important", webpage_source)

    def test_article_options_and_social_media_pipeline_are_wired(self):
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")
        config_source = (APP / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn('add_section("Articles && eCommerce"', ui_source)
        self.assertIn('QCheckBox("Embed full social media")', ui_source)
        self.assertIn('"Always download embedded social media separately"', ui_source)
        self.assertIn('QCheckBox("Suppress oversize warning")', ui_source)
        self.assertIn('QPushButton("Comment section: Off")', ui_source)
        self.assertIn('"For articles."', ui_source)
        self.assertIn('QPushButton("Reviews: Off")', ui_source)
        self.assertIn('"For eCommerce sites."', ui_source)
        self.assertIn('QPushButton("Social media replies: 5")', ui_source)
        self.assertIn('QCheckBox("Suppress >25 entry warning")', ui_source)
        self.assertIn("queue_article_media_downloads", runtime_source)
        self.assertIn("report_saved_article_media", runtime_source)
        self.assertIn("article_media_saved", runtime_source)
        self.assertIn("show_article_oversize_warning", runtime_source)
        self.assertIn("article_embed_social_media = false", config_source)
        self.assertIn("article_download_social_media = false", config_source)
        self.assertIn("suppress_article_oversize_warning = false", config_source)
        self.assertIn("article_include_comments = false", config_source)
        self.assertIn("article_include_reviews = false", config_source)
        self.assertIn("ArticleMediaParentRole", runtime_source)
        self.assertIn("sorting ignored for", runtime_source)

    def test_article_cleanup_handles_related_staff_and_social_wrappers(self):
        from downloaders.article_social import (
            SOCIAL_PLACEHOLDER_RE,
            _normalize_fullwidth_ascii,
            canonical_social_embeds,
            embed_social_media,
        )
        from types import SimpleNamespace
        from unittest.mock import patch

        source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        self.assertIn("more-topic", source)
        self.assertIn("about-authors", source)
        self.assertIn("data-twitter-src", source)
        self.assertIn("data-instgrm-permalink", source)
        self.assertIn("currentStoryCandidates", source)
        self.assertIn("enclosingCandidates", source)
        self.assertIn("nodePath === currentPath", source)
        self.assertIn("perpetual|pertual|scroll", source)
        self.assertIn("tbl-read-more", source)
        self.assertIn('a[href*="x.com/"][href*="/status/"]', source)
        self.assertNotIn("'[class*=\"readmore\" i]'", source)
        self.assertNotIn("'[class*=\"taboola\" i]'", source)
        embeds = canonical_social_embeds(
            "<a href='https://twitter.com/example/status/12345?ref=embed'></a>"
            "<a href='https://www.kkinstagram.com/reels/ABC_def-12/?x=1'></a>"
        )
        self.assertEqual(
            [(embed.provider, embed.url) for embed in embeds],
            [
                ("twitter", "https://x.com/example/status/12345"),
                ("instagram", "https://www.instagram.com/reel/ABC_def-12/"),
            ],
        )
        placeholders = (
            '<div class="rbd-social-placeholder">RBD_SOCIAL_PLACEHOLDER_0</div>'
            '<div class="rbd-social-placeholder">RBD_SOCIAL_PLACEHOLDER_1</div>'
        )
        self.assertEqual(SOCIAL_PLACEHOLDER_RE.sub("media", placeholders), "mediamedia")
        self.assertEqual(_normalize_fullwidth_ascii("ＡＢＣ１２３！？ test"), "ABC123!? test")
        worker = SimpleNamespace(_stop=False, id=4)

        def fake_media(_worker, embed, _logger):
            return [(
                "video/mp4",
                b"test",
                ".mp4",
            )], {
                "uploader": "Example User",
                "uploader_id": "A" * 80 if embed.provider == "twitter" else "example.ig",
                "description": "Example post",
            }

        with patch(
            "downloaders.article_social.social_media_files",
            side_effect=fake_media,
        ):
            embedded, successful_posts = embed_social_media(
                worker, placeholders, embeds, logging.getLogger("smoke")
            )
        self.assertIn("<video", embedded)
        self.assertIn("rbd-social-twitter", embedded)
        self.assertIn("rbd-social-instagram", embedded)
        self.assertNotIn("RBD_SOCIAL_PLACEHOLDER", embedded)
        self.assertEqual([post["embed"] for post in successful_posts], embeds)
        self.assertIn("letter-spacing: 0 !important", source)
        self.assertIn("overflow-wrap: anywhere !important", source)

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

    def test_expected_not_found_and_not_detected_are_errors(self):
        from color_theme import log_color

        messages = (
            "Download (0) Subtitle retrieval: matching external subtitle not found.",
            "Download (0) Experimental intro removal: qualifying splash not detected in video.mp4.",
        )
        for message in messages:
            html = self._format(message)
            self.assertNotIn(f'color="{log_color("success")}">found', html)
            self.assertNotIn(f'color="{log_color("success")}">detected', html)
            self.assertIn(f'color="{log_color("error")}">', html)

    def test_not_installed_is_error_not_success(self):
        from color_theme import log_color

        html = self._format("Download (0) PIL (Pillow) is not installed.")
        self.assertIn(f'color="{log_color("error")}">not installed', html)
        self.assertNotIn(f'color="{log_color("success")}">installed', html)

    def test_cannot_be_downloaded_is_error_not_success(self):
        from color_theme import log_color

        html = self._format("Discord message links cannot be downloaded.")
        self.assertIn(f'color="{log_color("error")}">cannot be downloaded', html)
        self.assertNotIn(f'color="{log_color("success")}">downloaded', html)

    def test_found_no_manifest_is_error_not_success(self):
        from color_theme import log_color

        html = self._format("Download (0) Runtime HLS capture found no manifest.")
        self.assertIn(f'color="{log_color("error")}">found no manifest', html)
        self.assertNotIn(f'color="{log_color("success")}">found', html)

    def test_mockttp_capture_status_phrase_colors(self):
        from color_theme import log_color

        html = self._format(
            "Download (0) Mockttp is still capturing complete browser HTTP(S) traffic."
        )
        self.assertIn(f'color="{log_color("alert")}">still capturing', html)
        self.assertNotIn(f'color="{log_color("success")}">complete', html)

    def test_capture_found_no_hls_manifest_is_error_not_success(self):
        from color_theme import log_color

        html = self._format(
            "Download (0) HTTP Toolkit/Mockttp capture found no HLS manifest."
        )
        self.assertIn(
            f'color="{log_color("error")}">capture found no HLS manifest.',
            html,
        )
        self.assertNotIn(f'color="{log_color("success")}">found', html)

    def test_found_no_playable_manifest_is_error_not_success(self):
        from color_theme import log_color

        html = self._format(
            "Download (0) Browser network HLS capture found no playable manifest."
        )
        self.assertIn(
            f'color="{log_color("error")}">found no playable manifest.',
            html,
        )
        self.assertNotIn(f'color="{log_color("success")}">found', html)

    def test_javascript_disabled_retry_is_alert_not_error(self):
        from color_theme import log_color

        html = self._format(
            "Rendered article was unusable; retrying in headless Chromium with JavaScript disabled."
        )
        self.assertIn(f'color="{log_color("alert")}">JavaScript disabled', html)
        self.assertNotIn(f'color="{log_color("error")}">disabled', html)

    def test_article_authentication_gate_detection(self):
        from downloaders.webpage import article_authentication_required

        gated = (
            '<article class="post post-access-paid"><div class="post-sneak-peek">'
            '<p>Preview one.</p><p>Preview two.</p></div>'
            '<div class="post-access-cta paid"><h2>This post is for paid members only</h2></div>'
            '</article>'
        )
        public = '<article><p>' + ('Public article text. ' * 30) + '</p><p>Two.</p><p>Three.</p></article>'
        self.assertTrue(article_authentication_required(gated))
        self.assertFalse(article_authentication_required(public))

    def test_local_path_link_stops_before_already_downloaded_text(self):
        html = self._format(r"C:\Temp\video.mp4 has already been downloaded")
        href = html.split('href="', 1)[1].split('"', 1)[0]
        self.assertIn("video.mp4", href)
        self.assertNotIn("has", href.lower())

    def test_completed_filename_is_semantically_neutral(self):
        from color_theme import log_color

        html = self._format("Download (0) (not found complete.mp4) finished.")
        self.assertIn(f'color="{log_color("text")}">(not found complete.mp4)</font>', html)
        self.assertNotIn(f'color="{log_color("error")}">not found', html)
        self.assertNotIn(f'color="{log_color("success")}">complete', html)

    def test_tv_media_titles_ignore_semantic_color_words(self):
        from color_theme import log_color

        title = "BoJack Horseman - E07 - S03 - Stop the Presses.mp4"
        messages = (
            f"Download (0) Episodic filename applied: {title}",
            f"Download (0) Embedded TV/movie metadata into {title}.",
            f"Download (0) Subtitle retrieval complete: embedded English subtitles into {title}.",
            f"Download (0) Experimental intro removal: qualifying splash not detected in {title}.",
        )
        for message in messages:
            html = self._format(message)
            self.assertIn(f'color="{log_color("text")}">{title}</font>', html)
            self.assertNotIn(f'color="{log_color("error")}">Stop', html)

    def test_structured_player_sources_prefer_content_media(self):
        from downloaders.hls_fallbacks import _structured_player_sources

        source = '''
        <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"VideoObject",
         "contentUrl":"https://media.example/content/master.m3u8",
         "embedUrl":"/player/video.html"}
        </script>
        <script>const vast = "https://adserver.example/preroll.m3u8";</script>
        '''
        media, documents = _structured_player_sources(source, "https://site.example/watch/")
        self.assertEqual(media, ["https://media.example/content/master.m3u8"])
        self.assertEqual(documents, ["https://site.example/player/video.html"])

    def test_structured_player_sources_read_video_source_and_reject_vast(self):
        from downloaders.hls_fallbacks import _structured_player_sources

        source = '''
        <video id="video-id">
          <source src="/streams/main.m3u8" type="application/x-mpegURL">
          <source src="https://adserver.example/vast/preroll.m3u8">
        </video>
        '''
        media, _ = _structured_player_sources(source, "https://site.example/player/")
        self.assertEqual(media, ["https://site.example/streams/main.m3u8"])

    def test_hls_playlist_absolutizes_segments_and_keys(self):
        from downloaders.hls_fallbacks import _absolutize_hls_playlist

        source = '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\nsegments/1.ts\n'
        result = _absolutize_hls_playlist(source, "https://media.example/path/master.m3u8")
        self.assertIn('URI="https://media.example/path/key.bin"', result)
        self.assertIn("https://media.example/path/segments/1.ts", result)

    def test_hls_bridge_rewrites_nested_resources_to_local_proxy(self):
        from downloaders.hls_fallbacks import _proxy_hls_playlist

        source = '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\nsegments/1.ts\n'
        result = _proxy_hls_playlist(
            source,
            "https://media.example/path/master.m3u8",
            lambda value: "http://127.0.0.1/proxy?url=" + __import__("urllib.parse").parse.quote(value, safe=""),
        )
        self.assertIn(
            'URI="http://127.0.0.1/proxy?url=https%3A%2F%2Fmedia.example%2Fpath%2Fkey.bin"',
            result,
        )
        self.assertIn(
            "http://127.0.0.1/proxy?url=https%3A%2F%2Fmedia.example%2Fpath%2Fsegments%2F1.ts",
            result,
        )

    def test_hls_progress_counts_finite_media_resources(self):
        from downloaders.hls_fallbacks import (
            _hls_bridge_progress,
            _register_hls_playlist_resources,
        )

        state = {
            "lock": threading.Lock(),
            "bytes": 300,
            "resource_urls": set(),
            "finite_resource_urls": set(),
            "completed_resource_urls": {"https://media.example/path/1.ts"},
            "resource_bytes": {
                "https://media.example/path/1.ts": 200,
                "https://media.example/path/2.ts": 100,
            },
            "resource_lengths": {
                "https://media.example/path/1.ts": 200,
                "https://media.example/path/2.ts": 200,
            },
        }
        playlist = "#EXTM3U\n#EXTINF:4,\n1.ts\n#EXTINF:4,\n2.ts\n#EXT-X-ENDLIST\n"
        _register_hls_playlist_resources(state, playlist, "https://media.example/path/index.m3u8")
        percent, retrieved, estimated = _hls_bridge_progress(state)
        self.assertEqual(percent, 75.0)
        self.assertEqual(retrieved, 300)
        self.assertEqual(estimated, 400)

    def test_hls_progress_ignores_master_playlist_variants(self):
        from downloaders.hls_fallbacks import _hls_playlist_resource_urls

        playlist = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000\nvideo.m3u8\n"
        self.assertEqual(
            _hls_playlist_resource_urls(playlist, "https://media.example/master.m3u8"),
            [],
        )

    def test_hls_progress_counts_segments_not_keys_or_init_maps(self):
        from downloaders.hls_fallbacks import _hls_playlist_resource_urls

        playlist = (
            '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="key.bin"\n'
            '#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4,\nsegment-1.m4s\n'
        )
        self.assertEqual(
            _hls_playlist_resource_urls(playlist, "https://media.example/path/index.m3u8"),
            ["https://media.example/path/segment-1.m4s"],
        )

    def test_encoded_player_source_values_decode_runtime_assignment_token(self):
        from downloaders.hls_fallbacks import _encoded_player_source_values

        source = '''
        <video><source src=""></video>
        <script>
        const TOKEN = "PT0QfVGdzl2cu9Gaz92YvNmLz9mL6MHc0RHa";
        document.querySelector("video source").src = atob(TOKEN.split("").reverse().join(""));
        </script>
        '''
        self.assertEqual(
            _encoded_player_source_values(source),
            ["PT0QfVGdzl2cu9Gaz92YvNmLz9mL6MHc0RHa"],
        )


class TVMoviesSmokeTests(unittest.TestCase):
    def test_youtube_subtitles_are_isolated_and_failed_attempts_roll_back(self):
        from youtube_pipeline import apply_youtube_subtitle_options

        options = {}
        enabled = apply_youtube_subtitle_options(
            options,
            {"youtube": {"retrieve_subtitles": True, "subtitle_language": "en"}},
            "https://www.youtube.com/watch?v=example",
        )
        self.assertTrue(enabled)
        self.assertEqual(options.get("subtitleslangs"), ["en"])
        non_youtube_options = {}
        self.assertFalse(
            apply_youtube_subtitle_options(
                non_youtube_options,
                {"youtube": {"retrieve_subtitles": True, "subtitle_language": "en"}},
                "https://example.test/video.mp4",
            )
        )
        self.assertNotIn("writesubtitles", non_youtube_options)

        state_source = (APP / "app_state_mixin.py").read_text(encoding="utf-8")
        self.assertNotIn("dd_youtube_subtitle_language.setEnabled", state_source)
        self.assertIn("on_youtube_subtitle_language_changed", state_source)
        self.assertIn('table["subtitle_language"]', state_source)
        source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn("def rollback_failed_subtitles()", source)
        self.assertGreaterEqual(source.count("rollback_failed_subtitles()"), 3)

    def test_gestdown_provider_reads_language_specific_episode_results(self):
        from tv_movies import GestdownSubtitleClient, MediaMetadata

        class Response:
            def __init__(self, payload=None, content=b""):
                self.status_code = 200
                self._payload = payload
                self.content = content

            def json(self):
                return self._payload

        class Session:
            def get(self, url, **_kwargs):
                if "/shows/search/" in url:
                    return Response({"shows": [{"id": "show-id", "name": "Example Show"}]})
                if "/subtitles/get/" in url:
                    return Response({"matchingSubtitles": [{
                        "subtitleId": "subtitle-id",
                        "downloadUri": "/subtitles/download/subtitle-id",
                        "language": "en",
                        "scene": "WEB",
                        "downloadCount": 12,
                    }]})
                if "/subtitles/download/" in url:
                    return Response(content=b"1\n00:00:00,000 --> 00:00:01,000\nHello\n")
                raise AssertionError(url)

        metadata = MediaMetadata(
            source_url="https://example.test/shows/example-show#S1-E2",
            media_kind="tv",
            title="Episode Two",
            series_name="Example Show",
            season_number=1,
            episode_number=2,
        )
        client = GestdownSubtitleClient(session=Session())
        results = client.search(metadata, "en")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].provider, "gestdown")
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "video.mp4"
            video.write_bytes(b"video")
            subtitle = client.download_to_path(results[0], video, "en")
            self.assertIsNotNone(subtitle)
            self.assertEqual(subtitle.suffix, ".srt")

    def test_mp4_subtitle_embedding_is_atomic_and_removes_sidecar(self):
        from tv_movies import embed_subtitle_into_mp4

        class Tracker:
            def run(self, command, **_kwargs):
                Path(command[-1]).write_bytes(b"muxed-video")
                return SimpleNamespace(returncode=0, stderr="")

        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "video.mp4"
            subtitle = Path(directory) / "video.en.srt"
            video.write_bytes(b"original-video")
            subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
            worker = SimpleNamespace(
                id=4,
                _stop=False,
                _process_tracker=Tracker(),
                _created_files=[video, subtitle],
            )
            with patch("tv_movies.installed_or_system_tool", return_value="ffmpeg"):
                self.assertTrue(
                    embed_subtitle_into_mp4(worker, video, subtitle, "en", logging.getLogger())
                )
            self.assertEqual(video.read_bytes(), b"muxed-video")
            self.assertFalse(subtitle.exists())
            self.assertNotIn(subtitle, worker._created_files)

    def test_choice_memory_labels_are_consistent(self):
        sources = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (APP / "site_dialogs_mixin.py", APP / "subtitle_options.py")
        )
        self.assertEqual(sources.count('QCheckBox("Remember selection"'), 2)
        self.assertNotIn("Remember download option", sources)

    def test_episode_url_detection_reads_season_episode_and_title(self):
        from tv_movies import parse_media_hint

        hint = parse_media_hint(
            "https://example.test/shows/play/1692618308-rick-and-morty-2013#S8-E4-326912"
        )
        self.assertEqual(hint.media_kind, "tv")
        self.assertEqual(hint.season_number, 8)
        self.assertEqual(hint.episode_number, 4)
        self.assertEqual(hint.query.lower(), "rick and morty")
        self.assertEqual(hint.year, 2013)

    def test_episode_filename_numbers_are_two_digits(self):
        from tv_movies import MediaMetadata, compose_episodic_filename

        metadata = MediaMetadata(
            source_url="https://example.test/show#S8-E4",
            media_kind="tv",
            title="Episode",
            season_number=8,
            episode_name="Episode Four",
            episode_number=4,
            release_date="2026-04-05",
            year=2026,
        )
        config = {
            "tv_token_order": ["season_number", "episode_number", "year", "date"],
            "tv_active_tokens": ["season_number", "episode_number", "year"],
        }
        self.assertEqual(compose_episodic_filename(metadata, config), "S08 - E04 - 2026")

    def test_browser_hls_master_prefers_720p(self):
        from downloaders.browser_hls_capture import (
            _filter_master_playlist,
            _master_variants,
            _select_master_variant,
        )

        playlist = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=854x480\n480/index.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1600000,RESOLUTION=1280x720\n720/index.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=3500000,RESOLUTION=1920x1080\n1080/index.m3u8\n"
        )
        variants = _master_variants(playlist)
        selected = _select_master_variant(variants, 720)
        self.assertIsNotNone(selected)
        self.assertEqual(selected["height"], 720)
        filtered = _filter_master_playlist(playlist, selected)
        self.assertIn("720/index.m3u8", filtered)
        self.assertNotIn("480/index.m3u8", filtered)
        self.assertNotIn("1080/index.m3u8", filtered)

    def test_browser_hls_fast_path_is_narrow_and_post_extractor(self):
        from resolver_memory import looks_like_streaming_player_url

        self.assertTrue(
            looks_like_streaming_player_url(
                "https://video.example/shows/play/example-series#S8-E4-123"
            )
        )
        self.assertFalse(looks_like_streaming_player_url("https://example.com/article/123"))

        worker_source = (APP / "worker.py").read_text(encoding="utf-8")
        run_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn('and "unsupported url" in lower', worker_source)
        self.assertIn('"falling back on generic information extractor" in lower', worker_source)
        self.assertIn("Nonstandard TV, movie, or anime streaming ", run_source)
        self.assertIn(
            "attempting a browser-assisted Mockttp stream capture.",
            run_source,
        )
        self.assertNotIn("Streaming-player URL/learned host detected; ", run_source)

    def test_expected_stream_handoff_suppresses_native_false_errors(self):
        import worker as worker_module

        fake_worker = SimpleNamespace(
            link="https://video.example/shows/play/series#S3-E7-1",
            _browser_hls_handoff_expected=True,
            _had_error=False,
        )
        signals = SimpleNamespace(progress=MagicMock())
        native_logger = worker_module.MyLogger(signals, None, 0, fake_worker)
        with patch.object(worker_module.logger, "warning") as warning_log:
            native_logger.warning("[generic] Falling back on generic information extractor")
        warning_log.assert_not_called()
        with patch.object(worker_module.logger, "error") as error_log:
            native_logger.error("ERROR: Unsupported URL: https://video.example/show")
        error_log.assert_not_called()
        self.assertTrue(fake_worker._had_error)
        signals.progress.emit.assert_not_called()

    def test_subtitle_log_language_names_are_full_english_names(self):
        from subtitle_options import (
            ASK_SUBTITLE_LANGUAGE,
            SUBTITLE_LANGUAGE_CHOICES,
            subtitle_language_name,
        )

        for label, code in SUBTITLE_LANGUAGE_CHOICES:
            if code != ASK_SUBTITLE_LANGUAGE:
                self.assertEqual(subtitle_language_name(code), label)
        self.assertEqual(subtitle_language_name("ask"), "English")
        tv_source = (APP / "tv_movies.py").read_text(encoding="utf-8")
        hls_source = (APP / "downloaders" / "hls_fallbacks.py").read_text(encoding="utf-8")
        self.assertGreaterEqual(tv_source.count("subtitle_language_name(language)"), 2)
        self.assertIn("subtitle_language_name(selected_language)", hls_source)

    def test_batch_folder_name_priority_and_url_fallbacks(self):
        from downloaders.filename import batch_download_folder_name

        info = {"channel": "Channel Name", "uploader": "Account Name"}
        self.assertEqual(
            batch_download_folder_name("https://example.test/search?q=Search+Name", info),
            "Channel Name",
        )
        self.assertEqual(
            batch_download_folder_name(
                "https://example.test/search?q=Search+Name",
                {"uploader": "Account Name"},
            ),
            "Account Name",
        )
        self.assertEqual(
            batch_download_folder_name("https://example.test/models/account-name/"),
            "account-name",
        )
        self.assertEqual(
            batch_download_folder_name("https://example.test/search?q=Search%20Name"),
            "Search Name",
        )

    def test_batch_folder_name_is_windows_safe(self):
        from downloaders.filename import batch_download_folder_name

        name = batch_download_folder_name(
            "https://example.test/search?q=ignored",
            {"channel": 'Bad/Channel:*?"<>|'},
        )
        self.assertEqual(name, "Bad Channel - ？")
        self.assertFalse(any(character in name for character in '\\/*:"<>|'))

    def test_general_option_order_and_worker_wiring(self):
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        general_section = ui_source[ui_source.index('add_section("General"'):]
        self.assertLess(
            general_section.index("option_row(self.cb_autostart)"),
            general_section.index("option_row(self.cb_batch_download_folders)"),
        )
        self.assertLess(
            general_section.index("option_row(self.cb_batch_download_folders)"),
            general_section.index("option_row(self.cb_remember_window_position)"),
        )
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn("batch_folder_enabled=(", worker_source)
        self.assertIn('get("batch_download_folders", False)', worker_source)

    def test_intro_detector_requires_static_opening_and_early_cut(self):
        from downloaders.intro_trim import (
            _SAMPLE_FRAME_BYTES,
            _detect_intro_end_from_samples,
        )

        static_frame = bytes([20]) * _SAMPLE_FRAME_BYTES
        real_frame = bytes([180]) * _SAMPLE_FRAME_BYTES
        qualifying = static_frame * 6 + real_frame * 6
        self.assertEqual(_detect_intro_end_from_samples(qualifying), 3.0)

        moving_frames = b"".join(
            bytes([index * 15]) * _SAMPLE_FRAME_BYTES for index in range(12)
        )
        self.assertIsNone(_detect_intro_end_from_samples(moving_frames))

    def test_experimental_intro_keeps_original_and_registers_exp_copy(self):
        from downloaders.intro_trim import trim_detected_site_intros

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "video.mp4"
            source.write_bytes(b"original")
            output = Path(directory) / "EXP - video.mp4"
            worker = SimpleNamespace(
                id=9,
                _stop=False,
                config={"general": {"experimental_intro_trim_margin_ms": 500}},
                _created_files=[source],
                _last_saved_path=source,
            )

            def create_experimental(*_args):
                output.write_bytes(b"trimmed")
                return output

            with patch("downloaders.intro_trim.installed_or_system_tool", return_value="ffmpeg"), patch(
                "downloaders.intro_trim._detect_intro_end", return_value=3.0
            ), patch(
                "downloaders.intro_trim._trim_video", side_effect=create_experimental
            ) as trim_mock:
                trim_detected_site_intros(worker, logging.getLogger())

            self.assertTrue(source.is_file())
            self.assertEqual(worker._created_files, [source, output])
            self.assertEqual(worker._last_saved_path, output)
            self.assertEqual(trim_mock.call_args.args[3], 3.5)

    def test_xhamster_downloads_replace_original_after_exact_five_second_cut(self):
        from downloaders.intro_trim import (
            configure_xhamster_format,
            trim_xhamster_file,
            trim_xhamster_openings,
        )

        options = {"format": "best"}
        configure_xhamster_format(options, "https://xhamster.com/videos/example-123")
        self.assertIn("vcodec^=avc", options["format"])
        self.assertIn("height<=1080", options["format"])

        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "video.mp4"
            video.write_bytes(b"original" * 200)
            worker = SimpleNamespace(
                id=8,
                source_link="https://xhamster.com/videos/example-123",
                link="https://cdn.example/video.mp4",
                _stop=False,
                _created_files=[video],
                _last_saved_path=video,
                _probe_video_duration=lambda path: 15.0 if "fixed-opening" in path.name else 20.0,
            )

            def render_trim(command, **_kwargs):
                self.assertEqual(command[command.index("-ss") + 1], "5.000")
                self.assertGreater(command.index("-ss"), command.index("-i"))
                self.assertEqual(command[command.index("-c:v") + 1], "h264_nvenc")
                self.assertEqual(command[command.index("-c:a") + 1], "aac")
                self.assertIn("-avoid_negative_ts", command)
                self.assertNotIn("-c", command)
                Path(command[-1]).write_bytes(b"trimmed" * 200)
                return SimpleNamespace(returncode=0, stderr="")

            with patch("downloaders.intro_trim.installed_or_system_tool", return_value="ffmpeg"), patch(
                "downloaders.intro_trim._ffmpeg_has_encoder", return_value=True
            ), patch(
                "downloaders.intro_trim._video_characteristics", return_value=("h264", 30.0)
            ), patch(
                "downloaders.intro_trim.subprocess.run", side_effect=render_trim
            ):
                self.assertTrue(trim_xhamster_openings(worker, logging.getLogger()))

            self.assertEqual(video.read_bytes(), b"trimmed" * 200)
            self.assertEqual(worker._created_files, [video])
            self.assertEqual(worker._last_saved_path, video)
            self.assertFalse(any(video.parent.glob("*.rbd-fixed-opening-trim*")))

            with patch("downloaders.intro_trim.installed_or_system_tool", return_value="ffmpeg"), patch(
                "downloaders.intro_trim.subprocess.run"
            ) as duplicate_render:
                self.assertTrue(trim_xhamster_file(worker, video, logging.getLogger()))
            duplicate_render.assert_not_called()

        other = SimpleNamespace(
            source_link="https://example.com/video",
            link="https://example.com/video",
        )
        self.assertTrue(trim_xhamster_openings(other, logging.getLogger()))

    def test_ffmpeg_dependency_requires_modern_av1_decoder_bundle(self):
        source = (APP / "dep_dl.py").read_text(encoding="utf-8")

        self.assertIn("ffmpeg-release-essentials.zip", source)
        self.assertIn("MINIMUM_FFMPEG_MAJOR = 7", source)
        self.assertIn("modern_nightly", source)
        self.assertIn("int(library_match.group(1)) >= 59", source)
        self.assertIn('"libdav1d" in decoder_text', source)
        self.assertIn('"av1_cuvid" in decoder_text', source)
        self.assertIn('endswith(f"/bin/{executable}")', source)
        self.assertNotIn("ffmpeg-win64-v4.1.exe", source)

    def test_application_update_timeout_is_neutral(self):
        source = (APP / "application_update_mixin.py").read_text(encoding="utf-8")

        self.assertIn(
            "Application update check skipped: server did not respond in time.",
            source,
        )
        self.assertNotIn("Application update check failed:", source)

    def test_native_xhamster_downloads_trim_each_file_before_batch_completion(self):
        worker_run_source = (APP / "worker_run.py").read_text(encoding="utf-8")

        self.assertIn("ydl.add_post_hook(finalize_native_collection_entry)", worker_run_source)
        self.assertIn("trim_xhamster_file(self, filepath, logger)", worker_run_source)
        self.assertIn("self._mark_native_collection_component_finalized(filepath)", worker_run_source)

    def test_discovered_collections_use_batch_wide_progress(self):
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")
        run_source = (APP / "worker_run.py").read_text(encoding="utf-8")

        self.assertIn("self._configure_native_collection_progress(len(discovered_urls))", run_source)
        self.assertIn('f"0/{self._native_collection_total}"', worker_source)
        self.assertIn("self._native_collection_completed + 1", worker_source)
        self.assertIn("/ self._native_collection_total", worker_source)
        self.assertIn("self._native_collection_urls = list(discovered_urls)", run_source)
        self.assertIn("record_profile_collection_item_downloaded", run_source)

    def test_profile_catalog_marks_only_finalized_collection_items(self):
        catalog_source = (APP / "catalog.py").read_text(encoding="utf-8")

        self.assertIn("def record_profile_collection_item_downloaded(", catalog_source)
        self.assertIn(
            'if platform == "profile_media" and is_profile_collection_url(source_url):',
            catalog_source,
        )

    def test_reddit_defaults_to_media_and_keeps_webpage_as_rmb_action(self):
        run_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        menu_source = (APP / "download_list_mixin.py").read_text(encoding="utf-8")
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")

        self.assertIn("download_reddit_post_media(self, logger)", run_source)
        self.assertIn("Reddit media API was blocked", run_source)
        self.assertIn("use the right-click webpage action", run_source)
        self.assertIn('"Download webpage with embeds"', menu_source)
        self.assertIn('host == "preview.redd.it"', webpage_source)
        self.assertIn('full_size = f"https://i.redd.it{parsed.path}"', webpage_source)

    def test_experimental_intro_margin_options_and_default(self):
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        state_source = (APP / "app_state_mixin.py").read_text(encoding="utf-8")
        config_source = (APP / "config.example.toml").read_text(encoding="utf-8")

        for milliseconds in (250, 500, 750, 1000, 1250):
            self.assertIn(f'("{milliseconds} ms", {milliseconds})', ui_source)
        self.assertIn('experimental_intro_trim_margin_ms = 500', config_source)
        self.assertIn('get("experimental_intro_trim_margin_ms", 500)', state_source)
        self.assertIn(
            "self.apply_experimental_intro_trim_state()",
            state_source,
        )
        self.assertIn(
            "self.dd_experimental_intro_trim_margin = NoWheelComboBox()",
            ui_source,
        )

    def test_experimental_intro_defers_success_until_derivative_finishes(self):
        run_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker.py").read_text(encoding="utf-8")
        self.assertIn(
            '"⏳" if self.config.get("general", {}).get("experimental_intro_trim", False) else "✅"',
            run_source,
        )
        finish_section = worker_source.split("def emit_finished", 1)[1]
        self.assertLess(
            finish_section.index("trim_detected_site_intros(self, logger)"),
            finish_section.index('(TreeColumn.STATUS, "✅")'),
        )

    def test_youtube_prefers_twitter_compatible_h264_aac(self):
        from worker import is_youtube_url as worker_is_youtube_url
        from youtube_pipeline import configure_twitter_compatible_youtube_format

        self.assertTrue(worker_is_youtube_url("https://youtu.be/F6ogBK4NmtE"))

        options = {"format": "old"}
        configure_twitter_compatible_youtube_format(options, "best")
        self.assertIn("[vcodec^=avc]", options["format"])
        self.assertIn("[acodec^=mp4a]", options["format"])
        self.assertEqual(options["merge_output_format"], "mp4")

        audio_options = {"format": "bestaudio"}
        configure_twitter_compatible_youtube_format(audio_options, "mp3")
        self.assertEqual(audio_options, {"format": "bestaudio"})

    def test_twitter_compatibility_rejects_vp9_and_accepts_h264_aac(self):
        from downloaders.twitter_compat import _compatibility_issues

        video = {
            "codec_type": "video",
            "codec_name": "vp9",
            "profile": "Profile 0",
            "pix_fmt": "yuv420p",
            "width": 1920,
            "height": 1080,
            "avg_frame_rate": "30/1",
            "disposition": {},
        }
        audio = {
            "codec_type": "audio",
            "codec_name": "aac",
            "profile": "LC",
            "channels": 2,
            "disposition": {},
        }
        issues = _compatibility_issues(Path("video.mp4"), {"streams": [video, audio]})
        self.assertIn("video codec is vp9, not H.264", issues)

        video.update({"codec_name": "h264", "profile": "High"})
        self.assertEqual(
            _compatibility_issues(Path("video.mp4"), {"streams": [video, audio]}),
            [],
        )

    def test_remove_intros_is_immediately_above_font_size(self):
        source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        general_section = source[source.index('add_section("General"'):]
        intro_position = general_section.index(
            "option_row(self.cb_experimental_intro_trim)"
        )
        margin_position = general_section.index(
            "self.lbl_experimental_intro_trim_margin"
        )
        font_position = general_section.index(
            "two_item_row(self.lbl_font_size, self.dd_font_size)"
        )
        self.assertLess(intro_position, margin_position)
        self.assertLess(margin_position, font_position)
        between_margin_and_font = general_section[margin_position:font_position]
        self.assertNotIn("option_row(", between_margin_and_font)
        self.assertIn('"Remove intros"', source)
        self.assertIn(
            "Edits out any site intros or splashes in the beginning. Safety margin can be increased below.",
            source,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
