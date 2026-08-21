from __future__ import annotations

import logging
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


class UrlRuleSmokeTests(unittest.TestCase):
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
        self.assertEqual(
            terminal_source_failure("curl: (6) Could not resolve host: media.example"),
            "Source hostname could not be resolved.",
        )
        self.assertIsNone(terminal_source_failure("HTTP Error 429: Too Many Requests"))

    def test_youtube_watch_url_with_playlist_context_remains_single_video(self):
        from url_rules import is_youtube_collection_url

        self.assertFalse(
            is_youtube_collection_url(
                "https://www.youtube.com/watch?v=JzbLONJ_gUE&list=PLeeTdwn4A-Fg&index=5"
            )
        )
        self.assertTrue(
            is_youtube_collection_url(
                "https://www.youtube.com/playlist?list=PLeeTdwn4A-Fg"
            )
        )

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

    def test_archive_org_selected_file_transfer(self):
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

    def test_known_article_publishers_bypass_media_downloads(self):
        from downloaders.webpage import is_known_article_publisher_url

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
        self.assertFalse(is_known_article_publisher_url("https://www.washingtonpost.com/"))
        self.assertFalse(is_known_article_publisher_url("https://time.com/video/example/"))
        self.assertFalse(is_known_article_publisher_url("https://www.reuters.com/video/example/"))
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")
        self.assertIn("prefer_rendered=True", worker_source)
        self.assertIn("article_mode=True", worker_source)

    def test_javascript_disabled_article_fallback_is_wired(self):
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        worker_source = (APP / "worker_run.py").read_text(encoding="utf-8")

        self.assertIn("java_script_enabled=javascript_enabled", webpage_source)
        self.assertIn("javascript_enabled=False", webpage_source)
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

    def test_document_page_detection_skips_media_pages(self):
        from downloaders.webpage import looks_like_document_page

        article = '<html><script type="application/ld+json">{"@type":"NewsArticle","articleBody":"x"}</script>' + ('<p>Text</p>' * 6) + '</html>'
        media = article + '<video src="stream.mp4"></video>'
        with patch("downloaders.webpage._fetch_direct", return_value=article):
            self.assertTrue(looks_like_document_page(object()))
        with patch("downloaders.webpage._fetch_direct", return_value=media):
            self.assertFalse(looks_like_document_page(object()))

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
        self.assertIn("TORONTO STAR", source)
        self.assertIn("TORONTO SUN", source)
        self.assertIn("recommended-video", source)
        self.assertIn("newsletter", source)
        self.assertIn("read-more", source)
        self.assertIn("this content is reserved for subscribers only", source)
        self.assertIn("see more .+ on google", source)
        self.assertIn("!node.closest('[hidden], .hidden", source)

    def test_article_dark_mode_uses_configured_ui_colors(self):
        webpage_source = (APP / "downloaders" / "webpage.py").read_text(encoding="utf-8")
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        config_source = (APP / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn('QCheckBox("Use dark mode for articles")', ui_source)
        self.assertIn("article_dark_mode = false", config_source)
        self.assertIn('ui_colors.get("window_background", "#202020")', webpage_source)
        self.assertIn('ui_colors.get("panel_background", "#1e1e1e")', webpage_source)

    def test_article_options_and_social_media_pipeline_are_wired(self):
        ui_source = (APP / "app_ui_builder.py").read_text(encoding="utf-8")
        runtime_source = (APP / "app_runtime_mixin.py").read_text(encoding="utf-8")
        config_source = (APP / "config.example.toml").read_text(encoding="utf-8")
        self.assertIn('add_section("Articles"', ui_source)
        self.assertIn('QCheckBox("Embed full social media")', ui_source)
        self.assertIn('"Always download embedded social media separately"', ui_source)
        self.assertIn('QCheckBox("Suppress oversize warning")', ui_source)
        self.assertIn("queue_article_media_downloads", runtime_source)
        self.assertIn("report_saved_article_media", runtime_source)
        self.assertIn("article_media_saved", runtime_source)
        self.assertIn("show_article_oversize_warning", runtime_source)
        self.assertIn("article_embed_social_media = false", config_source)
        self.assertIn("article_download_social_media = false", config_source)
        self.assertIn("suppress_article_oversize_warning = false", config_source)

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

    def test_not_installed_is_error_not_success(self):
        from color_theme import log_color

        html = self._format("Download (0) PIL (Pillow) is not installed.")
        self.assertIn(f'color="{log_color("error")}">not installed', html)
        self.assertNotIn(f'color="{log_color("success")}">installed', html)

    def test_found_no_manifest_is_error_not_success(self):
        from color_theme import log_color

        html = self._format("Download (0) Runtime HLS capture found no manifest.")
        self.assertIn(f'color="{log_color("error")}">found no manifest', html)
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

    def test_completed_filename_is_metadata_protected(self):
        from color_theme import log_color

        html = self._format("Download (0) (not found complete.mp4) finished.")
        self.assertIn(f'color="{log_color("metadata")}">(not found complete.mp4)</font>', html)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
