from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import urllib.parse
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

from http_client import browser_cookie_header, chrome_html_headers
from http_toolkit_capture_runtime import ensure_runtime

_CAPTURE_SECONDS = 24.0
_CAPTURE_GRACE_SECONDS = 3.0


def _playwright_cookies_from_header(cookie_header: str | None, page_url: str) -> list[dict[str, Any]]:
    """Convert RBD's URL-filtered Cookie header into Playwright-safe host cookies."""
    if not cookie_header:
        return []
    try:
        parsed_url = urllib.parse.urlsplit(page_url)
        if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.netloc:
            return []
        cookie_url = urllib.parse.urlunsplit(
            (parsed_url.scheme, parsed_url.netloc, "/", "", "")
        )
        parsed = SimpleCookie()
        parsed.load(cookie_header)
        return [
            {"name": name, "value": morsel.value, "url": cookie_url}
            for name, morsel in parsed.items()
            if name
        ]
    except Exception:
        return []


def _playwright_cookies_from_jar(cookie_jar) -> list[dict[str, Any]]:
    """Convert the full RBD cookie jar without letting one bad cookie poison the batch."""
    if cookie_jar is None:
        return []
    now = time.time()
    result: list[dict[str, Any]] = []
    try:
        cookies = list(cookie_jar)
    except Exception:
        return []

    for cookie in cookies:
        try:
            name = str(cookie.name or "")
            value = str(cookie.value or "")
            domain = str(cookie.domain or "").strip()
            path = str(cookie.path or "/")
            if not name or not domain:
                continue
            if not path.startswith("/"):
                path = "/" + path

            expires = getattr(cookie, "expires", None)
            if expires is not None:
                expires = float(expires)
                if expires <= now:
                    continue

            item: dict[str, Any] = {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path,
                "secure": bool(getattr(cookie, "secure", False)),
            }
            if expires is not None:
                item["expires"] = expires
            rest = getattr(cookie, "_rest", {}) or {}
            if any(str(key).lower() == "httponly" for key in rest):
                item["httpOnly"] = True
            result.append(item)
        except Exception:
            continue
    return result


def _merge_capture_cookies(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for group in groups:
        for cookie in group:
            key = (
                str(cookie.get("name") or ""),
                str(cookie.get("domain") or cookie.get("url") or ""),
                str(cookie.get("path") or "/"),
            )
            if key[0]:
                merged[key] = cookie
    return list(merged.values())


def _add_playwright_cookies(context, cookies: list[dict[str, Any]]) -> tuple[int, int]:
    if not cookies:
        return 0, 0
    try:
        context.add_cookies(cookies)
        return len(cookies), 0
    except Exception:
        imported = 0
        rejected = 0
        for cookie in cookies:
            try:
                context.add_cookies([cookie])
                imported += 1
            except Exception:
                rejected += 1
        return imported, rejected


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _activate_players(context) -> None:
    direct_play_js = """
        () => {
            for (const video of Array.from(document.querySelectorAll('video'))) {
                try {
                    video.muted = true;
                    video.autoplay = true;
                    video.setAttribute('playsinline', '');
                    const p = video.play();
                    if (p && p.catch) p.catch(() => {});
                } catch (_) {}
            }
        }
    """
    selectors = (
        ".vjs-big-play-button",
        ".jw-display-icon-container",
        ".jw-icon-playback",
        ".fp-playbtn",
        ".plyr__control--overlaid",
        "[data-plyr='play']",
        "[aria-label*='play' i]",
        "button[title*='play' i]",
        "button:has-text('Play')",
        "button:has-text('Watch')",
        "button:has-text('Start')",
    )
    for page in list(context.pages):
        for frame in list(page.frames):
            try:
                frame.evaluate(direct_play_js)
            except Exception:
                pass
            for selector in selectors:
                try:
                    locator = frame.locator(selector)
                    count = min(locator.count(), 4)
                except Exception:
                    continue
                for index in range(count):
                    try:
                        item = locator.nth(index)
                        if item.is_visible():
                            item.click(timeout=800)
                    except Exception:
                        pass


def _capture_diagnostics(logger, worker_id: int, capture: dict[str, Any] | None) -> None:
    if not capture:
        logger.info(f"Download ({worker_id}) Mockttp capture produced no diagnostics.")
        return
    reqs = int(capture.get("requests_seen") or 0)
    resps = int(capture.get("responses_seen") or 0)
    ws = int(capture.get("websocket_messages_seen") or 0)
    tls = int(capture.get("tls_errors") or 0)
    count = len(capture.get("candidates") or [])
    logger.info(
        f"Download ({worker_id}) Mockttp intercepted {reqs} requests / {resps} responses"
        f"; WebSocket messages {ws}; HLS candidates {count}; TLS errors {tls}."
    )


def capture_browser_hls_via_mockttp(worker, logger, page_url: str) -> tuple[list[dict[str, Any]], str]:
    try:
        node_exe, node_modules = ensure_runtime(
            lambda msg: logger.info(f"Download ({worker.id}) {msg}")
        )
    except Exception as exc:
        logger.error(
            f"Download ({worker.id}) HTTP Toolkit capture runtime unavailable: {exc!r}"
        )
        return [], ""

    helper = Path(__file__).resolve().parent / "http_toolkit_proxy_helper.js"
    if not helper.is_file():
        logger.error(f"Download ({worker.id}) Mockttp proxy helper is missing.")
        return [], ""

    title = ""
    with tempfile.TemporaryDirectory(prefix=f"rbd-http-capture-{worker.id}-") as temp_dir:
        temp = Path(temp_dir)
        ready_path = temp / "ready.json"
        capture_path = temp / "capture.json"
        stop_path = temp / "stop"
        debug_path = temp / "proxy-debug.log"

        env = os.environ.copy()
        env["NODE_PATH"] = str(node_modules)
        env["PATH"] = str(node_exe.parent) + os.pathsep + env.get("PATH", "")

        debug_file = debug_path.open("w", encoding="utf-8", errors="replace")
        process = subprocess.Popen(
            [
                str(node_exe), str(helper),
                "--ready", str(ready_path),
                "--capture", str(capture_path),
                "--stop", str(stop_path),
            ],
            cwd=str(helper.parent),
            env=env,
            stdout=debug_file,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

        try:
            ready = None
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not worker._stop:
                ready = _read_json(ready_path)
                if ready:
                    break
                if process.poll() is not None:
                    break
                time.sleep(0.15)

            if not ready:
                raise RuntimeError("Mockttp proxy did not become ready.")
            if ready.get("error"):
                raise RuntimeError(str(ready["error"]))
            port = int(ready["port"])
            fingerprint = str(ready.get("ca_spki_fingerprint") or "")

            logger.info(
                f"Download ({worker.id}) HTTP Toolkit/Mockttp interception proxy ready on localhost:{port}."
            )

            try:
                from playwright.sync_api import sync_playwright
            except Exception as exc:
                raise RuntimeError(f"Playwright unavailable: {exc}") from exc

            with sync_playwright() as playwright:
                browser = None
                launch_error = None
                args = [
                    "--disable-blink-features=AutomationControlled",
                    "--autoplay-policy=no-user-gesture-required",
                    "--disable-background-timer-throttling",
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                    "--disable-quic",
                ]
                if fingerprint:
                    args.append(f"--ignore-certificate-errors-spki-list={fingerprint}")

                for channel in ("chrome", "msedge", None):
                    try:
                        kwargs = {
                            "headless": True,
                            "args": args,
                            "proxy": {"server": f"http://127.0.0.1:{port}"},
                        }
                        if channel:
                            kwargs["channel"] = channel
                        browser = playwright.chromium.launch(**kwargs)
                        break
                    except Exception as exc:
                        launch_error = exc
                if browser is None:
                    raise RuntimeError(f"Could not launch Chromium through Mockttp: {launch_error}")

                context = None
                try:
                    headers = chrome_html_headers(page_url)
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 720},
                        user_agent=headers.get("User-Agent"),
                        ignore_https_errors=True,
                        extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
                    )

                    cookie_header, cookie_jar = browser_cookie_header(
                        worker.config,
                        page_url,
                        worker_id=worker.id,
                        purpose="HTTP Toolkit browser network capture",
                    )
                    capture_cookies = _merge_capture_cookies(
                        _playwright_cookies_from_jar(cookie_jar),
                        _playwright_cookies_from_header(cookie_header, page_url),
                    )
                    imported_count, rejected_count = _add_playwright_cookies(
                        context, capture_cookies
                    )
                    if imported_count:
                        logger.debug(
                            f"Download ({worker.id}) Imported {imported_count} applicable browser "
                            "cookies into temporary capture profile."
                        )
                    if rejected_count:
                        logger.debug(
                            f"Download ({worker.id}) Skipped {rejected_count} browser cookies that "
                            "Chromium rejected."
                        )

                    page = context.new_page()
                    try:
                        page.goto(page_url, wait_until="domcontentloaded", timeout=25000)
                    except Exception as exc:
                        logger.debug(
                            f"Download ({worker.id}) Mockttp browser navigation warning: {type(exc).__name__}: {exc}"
                        )

                    try:
                        title = page.title().strip()
                    except Exception:
                        title = ""

                    start = time.monotonic()
                    first_candidate_at = None
                    last_activation = 0.0
                    reloaded = False
                    heartbeat = False

                    while time.monotonic() - start < _CAPTURE_SECONDS and not worker._stop:
                        now = time.monotonic()
                        capture = _read_json(capture_path) or {}
                        if capture.get("candidates"):
                            if first_candidate_at is None:
                                first_candidate_at = now
                            if now - first_candidate_at >= _CAPTURE_GRACE_SECONDS:
                                break

                        if now - last_activation >= 1.2:
                            _activate_players(context)
                            try:
                                page.evaluate("() => window.scrollTo(0, Math.min(document.body.scrollHeight * 0.35, 900))")
                            except Exception:
                                pass
                            last_activation = now

                        if not capture.get("candidates") and not reloaded and now - start >= 8.0:
                            try:
                                page.reload(wait_until="domcontentloaded", timeout=18000)
                            except Exception:
                                pass
                            reloaded = True
                            _activate_players(context)

                        if not heartbeat and now - start >= 10.0:
                            heartbeat = True
                            logger.info(
                                f"Download ({worker.id}) Mockttp is still capturing complete browser HTTP(S) traffic."
                            )
                        try:
                            page.wait_for_timeout(300)
                        except Exception:
                            time.sleep(0.3)
                finally:
                    if context is not None:
                        try:
                            context.close()
                        except Exception:
                            pass
                    try:
                        browser.close()
                    except Exception:
                        pass

            try:
                stop_path.write_text("stop\n", encoding="utf-8")
            except Exception:
                pass
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)

            capture = _read_json(capture_path)
            _capture_diagnostics(logger, worker.id, capture)
            return list((capture or {}).get("candidates") or []), title

        except Exception as exc:
            logger.error(
                f"Download ({worker.id}) HTTP Toolkit/Mockttp browser capture failed: {exc!r}"
            )
            try:
                stop_path.write_text("stop\n", encoding="utf-8")
            except Exception:
                pass
            try:
                process.wait(timeout=3)
            except Exception:
                try:
                    process.terminate()
                except Exception:
                    pass
            return [], title
        finally:
            try:
                debug_file.close()
            except Exception:
                pass
