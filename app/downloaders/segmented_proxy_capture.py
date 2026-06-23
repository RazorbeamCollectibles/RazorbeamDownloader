from __future__ import annotations

import logging
import time

from http_client import chrome_html_headers
from utils import LOCAL_DATA_DIR


def capture_runtime_media(
    worker,
    logger,
    page_url: str,
    selected_info: dict,
    cookie_jar,
    visible: bool = False,
    known_manifest_urls: list[str] | None = None,
    helpers: dict[str, object] | None = None,
) -> dict[str, list[str]]:
    media = {"manifests": [], "init_segments": [], "media_segments": []}
    helpers = helpers or {}
    classify_media_reference = helpers["classify_media_reference"]
    discover_media = helpers["discover_media"]
    is_signed_proxy_manifest = helpers["is_signed_proxy_manifest"]
    merge_media = helpers["merge_media"]
    m4s_sequence_info = helpers["m4s_sequence_info"]
    selected_id_from_url = helpers["selected_id"]
    try:
        logging.getLogger("asyncio").setLevel(logging.WARNING)
        from playwright.sync_api import sync_playwright
    except Exception as e:
        logger.info(f"Download ({worker.id}) Segmented proxy browser capture unavailable ({type(e).__name__}: {e}).")
        return media

    captured = {"manifests": [], "init_segments": [], "media_segments": []}
    captured_headers: dict[str, dict] = {}
    selected_id = selected_info.get("video_id") or selected_id_from_url(page_url)
    mode = "offscreen headed" if visible else "headless"
    signed_playlist_seen = {"url": ""}
    logger.info(f"Download ({worker.id}) Segmented proxy browser capture starting ({mode}).")

    def record_url(value: str, base_url: str = page_url, media_type: str = "") -> None:
        if not value:
            return
        classify_media_reference(
            value,
            base_url,
            captured["manifests"],
            captured["init_segments"],
            captured["media_segments"],
            media_type,
        )
        if is_signed_proxy_manifest(value, selected_info):
            signed_playlist_seen["url"] = value

    for manifest_url in known_manifest_urls or []:
        record_url(manifest_url)

    def record_request(request) -> None:
        url = request.url
        if not is_relevant(url):
            return
        record_url(url)
        try:
            headers = {
                str(name): str(value)
                for name, value in request.headers.items()
                if name and value and str(name).lower() not in {
                    "accept-encoding",
                    "connection",
                    "content-length",
                    "host",
                    "if-modified-since",
                    "if-none-match",
                }
            }
            if headers:
                captured_headers[url] = headers
        except Exception:
            pass

    def is_relevant(value: str) -> bool:
        if not value:
            return False
        lower = value.lower()
        if selected_id and selected_id.lower() in lower:
            return True
        return any(marker in lower for marker in (".m3u8", ".mpd", ".m4s", "manifest"))

    def has_stream_shape() -> bool:
        if captured["manifests"] or captured["init_segments"]:
            return True
        return any(m4s_sequence_info(url) for url in captured["media_segments"])

    browser = None
    context = None
    try:
        with sync_playwright() as p:
            launch_error = None
            capture_profile = LOCAL_DATA_DIR / "supervised_probe_profile"
            try:
                capture_profile.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            for channel in ("chrome", "msedge"):
                try:
                    launch_args = [
                        "--disable-blink-features=AutomationControlled",
                        "--autoplay-policy=no-user-gesture-required",
                        "--disable-background-timer-throttling",
                        "--disable-backgrounding-occluded-windows",
                        "--disable-renderer-backgrounding",
                    ]
                    if visible:
                        launch_args.extend([
                            "--window-size=1280,720",
                            "--window-position=-32000,-32000",
                            "--start-minimized",
                        ])
                    context = p.chromium.launch_persistent_context(
                        str(capture_profile),
                        channel=channel,
                        headless=not visible,
                        viewport={"width": 1280, "height": 720},
                        user_agent=chrome_html_headers(page_url).get("User-Agent"),
                        extra_http_headers={
                            "Accept-Language": "en-US,en;q=0.9",
                        },
                        args=launch_args,
                    )
                    logger.info(
                        f"Download ({worker.id}) Segmented proxy browser capture using {channel} "
                        f"with persistent profile {capture_profile}."
                    )
                    break
                except Exception as e:
                    launch_error = e
            if context is None:
                logger.info(
                    f"Download ({worker.id}) Segmented proxy browser capture could not launch Chrome or Edge "
                    f"({type(launch_error).__name__}: {launch_error})."
                )
                return media

            try:
                if cookie_jar is not None:
                    cookies = []
                    for cookie in getattr(cookie_jar, "cookiejar", []) or []:
                        domain = getattr(cookie, "domain", "") or ""
                        name = getattr(cookie, "name", "") or ""
                        value = getattr(cookie, "value", "") or ""
                        if not domain or not name:
                            continue
                        cookies.append({
                            "name": name,
                            "value": value,
                            "domain": domain,
                            "path": getattr(cookie, "path", "/") or "/",
                            "httpOnly": bool(getattr(cookie, "httponly", False)),
                            "secure": bool(getattr(cookie, "secure", False)),
                        })
                    if cookies:
                        context.add_cookies(cookies)
            except Exception:
                pass

            try:
                browser = context.browser
            except Exception:
                browser = None

            stale_pages = list(context.pages)
            page = context.new_page()
            for stale_page in stale_pages:
                try:
                    if stale_page != page:
                        stale_page.close()
                except Exception:
                    pass
            cdp_session = None

            def record_cdp_request(event) -> None:
                try:
                    request = event.get("request") or {}
                    url = str(request.get("url") or "")
                    if not is_relevant(url):
                        return
                    record_url(url)
                    headers = {
                        str(name): str(value)
                        for name, value in (request.get("headers") or {}).items()
                        if name and value and str(name).lower() not in {
                            "accept-encoding",
                            "connection",
                            "content-length",
                            "host",
                            "if-modified-since",
                            "if-none-match",
                        }
                    }
                    if headers:
                        captured_headers[url] = headers
                    if selected_id and selected_id.lower() in url.lower():
                        logger.info(f"Download ({worker.id}) Segmented proxy CDP saw request: {url}")
                except Exception:
                    pass

            try:
                cdp_session = context.new_cdp_session(page)
                cdp_session.on("Network.requestWillBeSent", record_cdp_request)
                cdp_session.send("Network.enable")
            except Exception as e:
                logger.info(f"Download ({worker.id}) Segmented proxy CDP network capture unavailable ({type(e).__name__}: {e}).")

            def on_response(response) -> None:
                url = response.url
                content_type = (response.headers.get("content-type") or "").lower()
                if is_relevant(url) or any(token in content_type for token in ("mpegurl", "dash+xml", "video/", "json")):
                    record_url(url, media_type=content_type)

            page.on("request", record_request)
            page.on("response", on_response)
            logger.info(f"Download ({worker.id}) Segmented proxy browser capture loading page.")
            page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
            logger.info(f"Download ({worker.id}) Segmented proxy browser current URL after load: {page.url}")
            logger.info(f"Download ({worker.id}) Segmented proxy browser capture refreshing player session.")
            page.wait_for_timeout(1500)
            try:
                page.reload(wait_until="domcontentloaded", timeout=30000)
                logger.info(f"Download ({worker.id}) Segmented proxy browser current URL after refresh: {page.url}")
                page.wait_for_timeout(1000)
            except Exception as e:
                logger.info(f"Download ({worker.id}) Segmented proxy browser refresh failed ({type(e).__name__}: {e}).")
            if selected_id and selected_id not in (page.url or ""):
                logger.info(
                    f"Download ({worker.id}) Segmented proxy browser lost selected URL after refresh; "
                    "forcing selected page again."
                )
                try:
                    page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
                    logger.info(f"Download ({worker.id}) Segmented proxy browser current URL after forced selected load: {page.url}")
                    page.wait_for_timeout(1000)
                except Exception as e:
                    logger.info(f"Download ({worker.id}) Segmented proxy forced selected load failed ({type(e).__name__}: {e}).")
            if visible:
                logger.info(
                    f"Download ({worker.id}) Segmented proxy offscreen browser capture active."
                )

            try:
                logger.info(f"Download ({worker.id}) Segmented proxy browser input probe starting.")
                page.mouse.move(160, 140, steps=8)
                page.mouse.move(640, 360, steps=14)
                click_point = {"x": 640, "y": 360}
                try:
                    box = page.locator("video").first.bounding_box(timeout=1500)
                    if box:
                        click_point = {
                            "x": int(box["x"] + box["width"] / 2),
                            "y": int(box["y"] + box["height"] / 2),
                        }
                except Exception:
                    pass
                page.mouse.click(click_point["x"], click_point["y"])
                page.keyboard.press("Space")
                page.wait_for_timeout(750)
                logger.info(f"Download ({worker.id}) Segmented proxy browser current URL after input probe: {page.url}")
            except Exception as e:
                logger.info(f"Download ({worker.id}) Segmented proxy browser input probe failed ({type(e).__name__}: {e}).")

            try:
                page.evaluate(
                    """
                    () => {
                        for (const video of Array.from(document.querySelectorAll('video'))) {
                            video.muted = true;
                            video.play().catch(() => {});
                        }
                        const buttons = Array.from(document.querySelectorAll('button,[role=button],.fluid_button_play,.fp_play'));
                        for (const button of buttons.slice(0, 8)) {
                            const text = (button.innerText || button.getAttribute('aria-label') || '').toLowerCase();
                            if (!text || text.includes('play') || button.className.toString().toLowerCase().includes('play')) {
                                try { button.click(); } catch (_) {}
                            }
                        }
                    }
                    """
                )
            except Exception:
                pass

            for manifest_url in known_manifest_urls or []:
                try:
                    page.evaluate(
                        """
                        async (url) => {
                            try {
                                await fetch(url, {
                                    credentials: 'include',
                                    cache: 'no-store',
                                    mode: 'cors',
                                });
                            } catch (_) {}
                        }
                        """,
                        manifest_url,
                    )
                except Exception:
                    pass

            try:
                resource_urls = page.evaluate(
                    "() => performance.getEntriesByType('resource').map(entry => entry.name).filter(Boolean)"
                )
                for resource_url in resource_urls or []:
                    if is_relevant(str(resource_url)):
                        record_url(str(resource_url))
                for frame in page.frames:
                    record_url(frame.url)
                    try:
                        discovered = discover_media(frame.content(), frame.url or page_url)
                        merge_media(captured, discovered)
                    except Exception:
                        pass
            except Exception:
                pass

            deadline = time.monotonic() + (45 if visible else 12)
            last_count = -1
            stable_ticks = 0
            while time.monotonic() < deadline and not worker._stop:
                total = sum(len(captured[key]) for key in captured)
                if total == last_count:
                    stable_ticks += 1
                else:
                    stable_ticks = 0
                    last_count = total
                if signed_playlist_seen["url"]:
                    logger.info(
                        f"Download ({worker.id}) Segmented proxy signed playlist captured; "
                        "stopping browser capture."
                    )
                    break
                if total and not visible and stable_ticks >= 4 and has_stream_shape():
                    break
                page.wait_for_timeout(500)

            context.close()
    except Exception as e:
        logger.info(f"Download ({worker.id}) Segmented proxy browser capture failed ({type(e).__name__}: {e}).")
    finally:
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass

    merge_media(media, captured)
    if captured_headers:
        try:
            general = worker.config.setdefault("general", {})
            existing = general.get("segmented_capture_headers") or {}
            if not isinstance(existing, dict):
                existing = {}
            existing.update(captured_headers)
            general["segmented_capture_headers"] = existing
            logger.info(
                f"Download ({worker.id}) Segmented proxy browser capture stored "
                f"{len(captured_headers)} request header set(s)."
            )
        except Exception:
            pass
    logger.info(
        f"Download ({worker.id}) Segmented proxy browser capture found "
        f"{len(media['manifests'])} manifest(s), "
        f"{len(media['init_segments'])} init segment(s), "
        f"{len(media['media_segments'])} media candidate(s)."
    )
    return media
