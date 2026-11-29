from __future__ import annotations

import hashlib
import html
import mimetypes
import re
from http.cookies import SimpleCookie
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from downloaders.article_social import (
    SocialEmbed,
    save_social_media_separately,
    social_card_markup,
    social_media_files,
)
from downloaders.twitter_mirror import parse_twitter_status_url
from http_client import (
    add_browser_cookie_header,
    browser_cookie_header,
    chrome_html_headers,
    chrome_session,
)


_POSTS_SCRIPT = r"""
requestedId => Array.from(document.querySelectorAll('article[data-testid="tweet"]'))
    .filter(article => !article.parentElement?.closest('article[data-testid="tweet"]')).map(article => {
    const anchors = Array.from(article.querySelectorAll('a[href*="/status/"]'));
    const statusAnchor = anchors.find(anchor => new RegExp('/status/' + requestedId + '(?:/|$)').test(anchor.pathname))
        || anchors.find(anchor => /\/status\/\d+(?:\/|$)/.test(anchor.pathname));
    if (!statusAnchor) return null;
    const match = statusAnchor.pathname.match(/^\/([^/]+)\/status\/(\d+)/);
    if (!match) return null;
    const userBlock = article.querySelector('[data-testid="User-Name"]');
    const labels = Array.from(userBlock?.querySelectorAll('span') || [])
        .map(node => (node.innerText || node.textContent || '').trim()).filter(Boolean);
    const handle = labels.find(value => /^@[A-Za-z0-9_]+$/.test(value))?.slice(1) || match[1];
    const display = labels.find(value => value !== '@' + handle && !/^\d/.test(value)) || handle;
    const text = (article.querySelector('[data-testid="tweetText"]')?.innerText || '').trim();
    const time = article.querySelector('time');
    const mediaUrls = Array.from(article.querySelectorAll('img[src*="pbs.twimg.com/media/"]'))
        .map(node => node.currentSrc || node.src).filter(Boolean);
    return {
        id: match[2], handle, display, text,
        url: new URL(statusAnchor.getAttribute('href'), location.origin).href,
        datetime: time?.getAttribute('datetime') || '',
        mediaUrls: Array.from(new Set(mediaUrls)),
        hasMedia: Boolean(article.querySelector('[data-testid="tweetPhoto"], [data-testid="videoPlayer"], video')),
        hasVideo: Boolean(article.querySelector('[data-testid="videoPlayer"], video'))
    };
}).filter(Boolean)
"""


def _original_image_url(value: str) -> str:
    parts = urlsplit(str(value or ""))
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["name"] = "orig"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _image_assets(worker, urls: list[str], logger, progress_callback=None) -> list[tuple[str, bytes, str]]:
    assets: list[tuple[str, bytes, str]] = []
    headers = chrome_html_headers("https://x.com/")
    add_browser_cookie_header(
        headers,
        worker.config,
        worker.link,
        worker_id=worker.id,
        purpose="Twitter/X article media",
    )
    with chrome_session() as session:
        asset_count = max(1, len(urls))
        for asset_index, value in enumerate(urls):
            url = _original_image_url(value)
            try:
                response = session.get(
                    url,
                    headers=headers,
                    timeout=30,
                    allow_redirects=True,
                    stream=True,
                )
                try:
                    response.raise_for_status()
                    total = int(response.headers.get("content-length") or 0)
                    chunks = []
                    downloaded = 0
                    for chunk in response.iter_content(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        chunk = bytes(chunk)
                        chunks.append(chunk)
                        downloaded += len(chunk)
                        if progress_callback is not None and total > 0:
                            progress_callback(min(99, round((asset_index + downloaded / total) / asset_count * 100)))
                    payload = b"".join(chunks)
                    mime = str(response.headers.get("content-type") or "").split(";", 1)[0]
                finally:
                    response.close()
            except Exception as exc:
                logger.debug(f"Download ({worker.id}) Twitter/X article image detail: {exc!r}")
                continue
            if not payload:
                continue
            mime = mime or mimetypes.guess_type(urlsplit(url).path)[0] or "image/jpeg"
            extension = mimetypes.guess_extension(mime) or ".jpg"
            if extension == ".jpe":
                extension = ".jpg"
            assets.append((mime, payload, extension))
            if progress_callback is not None:
                progress_callback(min(99, round((asset_index + 1) / asset_count * 100)))
    return assets


def _dedupe_assets(assets: list[tuple[str, bytes, str]]) -> list[tuple[str, bytes, str]]:
    seen: set[bytes] = set()
    unique: list[tuple[str, bytes, str]] = []
    for asset in assets:
        digest = hashlib.sha256(asset[1]).digest()
        if digest in seen:
            continue
        seen.add(digest)
        unique.append(asset)
    return unique


def _post_info(post: dict) -> dict:
    timestamp = post.get("timestamp")
    if post.get("datetime"):
        try:
            import datetime

            timestamp = datetime.datetime.fromisoformat(
                str(post["datetime"]).replace("Z", "+00:00")
            ).timestamp()
        except Exception:
            timestamp = None
    return {
        "id": post.get("id"),
        "uploader": post.get("display") or post.get("handle") or "Twitter",
        "uploader_id": post.get("handle") or "Twitter",
        "description": post.get("text") or "",
        "title": post.get("text") or post.get("id") or "Twitter post",
        "timestamp": timestamp,
    }


def _mirror_post(value: dict) -> dict | None:
    if not isinstance(value, dict) or str(value.get("type") or "status").lower() == "tombstone":
        return None
    post_id = str(value.get("id") or "")
    if not post_id:
        return None
    author = value.get("author") if isinstance(value.get("author"), dict) else {}
    media = value.get("media") if isinstance(value.get("media"), dict) else {}
    media_entries = media.get("all") if isinstance(media.get("all"), list) else []
    image_urls = [
        str(entry.get("url") or "")
        for entry in media_entries
        if isinstance(entry, dict)
        and str(entry.get("type") or "").lower() in {"photo", "image"}
        and entry.get("url")
    ]
    media_types = {
        str(entry.get("type") or "").lower()
        for entry in media_entries
        if isinstance(entry, dict)
    }
    handle = str(author.get("screen_name") or author.get("username") or "Twitter")
    raw_text = value.get("raw_text") if isinstance(value.get("raw_text"), dict) else {}
    return {
        "id": post_id,
        "handle": handle,
        "display": str(author.get("name") or handle),
        "text": str(value.get("text") or raw_text.get("text") or ""),
        "url": str(value.get("url") or f"https://x.com/{handle}/status/{post_id}"),
        "datetime": "",
        "timestamp": value.get("created_timestamp"),
        "mediaUrls": image_urls,
        "hasMedia": bool(media_entries),
        "hasVideo": bool(media_types & {"video", "gif", "animated_gif"}),
    }


def _mirror_conversation(worker, requested_id: str, reply_limit: int, logger) -> list[dict]:
    headers = chrome_html_headers("https://fxtwitter.com/")
    headers["Accept"] = "application/json,text/plain,*/*"
    urls = [
        f"https://api.fxtwitter.com/2/conversation/{requested_id}",
        f"https://api.fxtwitter.com/2/status/{requested_id}",
    ]
    with chrome_session() as session:
        for url in urls:
            try:
                response = session.get(url, headers=headers, timeout=20)
                try:
                    if response.status_code >= 400:
                        continue
                    payload = response.json()
                finally:
                    response.close()
            except Exception as exc:
                logger.debug(f"Download ({worker.id}) Twitter/X article mirror detail: {exc!r}")
                continue
            main = _mirror_post(payload.get("status") or payload.get("tweet") or payload)
            if not main:
                continue
            replies = [
                post
                for post in (_mirror_post(value) for value in (payload.get("replies") or []))
                if post and post["id"] != requested_id
            ][:reply_limit]
            return [main, *replies]
    return []


def _document(worker, posts: list[dict], cards: list[str]) -> str:
    main = posts[0]
    title = re.sub(r"\s+", " ", str(main.get("text") or "Twitter post")).strip()
    title = title[:180] or "Twitter post"
    dark = bool(worker.config.get("general", {}).get("article_dark_mode", False))
    background = "#121212" if dark else "#f5f5f5"
    panel = "#1e1e1e" if dark else "#ffffff"
    text = "#f4f4f4" if dark else "#171717"
    muted = "#a9a9a9" if dark else "#606060"
    replies = "" if len(cards) == 1 else "<h2>Replies</h2>" + "".join(cards[1:])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="rbd-social-capture-complete" content="twitter-thread"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>
:root {{ color-scheme: {'dark' if dark else 'light'}; }}
body {{ margin:0; background:{background}; color:{text}; font:16px/1.5 Arial,sans-serif; }}
main {{ width:min(760px,calc(100% - 32px)); margin:32px auto 64px; }}
h1 {{ font-size:1.45rem; margin:0 0 18px; }} h2 {{ font-size:1.15rem; margin:32px 0 12px; }}
.rbd-social-card {{ box-sizing:border-box; margin:0 0 16px; padding:18px; background:{panel}; border:1px solid #555; border-radius:6px; }}
.rbd-social-card-header {{ display:flex; align-items:center; gap:10px; }}
.rbd-social-avatar {{ display:grid; place-items:center; width:38px; height:38px; border-radius:50%; background:#333; color:white; font-weight:bold; }}
.rbd-social-identity {{ display:flex; flex-direction:column; flex:1; }} .rbd-social-identity span,.rbd-social-card-footer {{ color:{muted}; }}
.rbd-social-mark {{ font-weight:bold; }} .rbd-social-copy {{ margin:14px 0; white-space:normal; overflow-wrap:anywhere; }}
.rbd-social-card-media {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:4px; }}
.rbd-social-card-media img,.rbd-social-card-media video {{ display:block; width:100%; max-height:720px; object-fit:contain; background:#000; }}
.rbd-social-card-media > :only-child {{ grid-column:1/-1; }}
.rbd-social-card-footer {{ display:flex; justify-content:space-between; gap:12px; margin-top:12px; font-size:.9rem; }}
.rbd-social-card-footer a {{ color:inherit; }}
@media(max-width:560px) {{ .rbd-social-card-media {{ grid-template-columns:1fr; }} }}
</style></head><body><main><h1>Twitter/X post</h1>{cards[0]}{replies}</main></body></html>"""


def capture_twitter_thread_article(worker, logger) -> str:
    parsed = parse_twitter_status_url(worker.link)
    if not parsed:
        raise ValueError("not a Twitter/X status URL")
    _handle, requested_id = parsed
    reply_limit = max(
        1,
        min(99, int(worker.config.get("general", {}).get("article_social_reply_limit", 5))),
    )
    logger.info(
        f"Download ({worker.id}) Capturing Twitter/X post and up to {reply_limit} repl"
        f"{'y' if reply_limit == 1 else 'ies'}..."
    )

    from playwright.sync_api import sync_playwright

    collected: dict[str, dict] = {}
    order: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            context = browser.new_context(user_agent=chrome_html_headers()["User-Agent"])
            cookie_header, _cookie_jar = browser_cookie_header(
                worker.config,
                worker.link,
                worker_id=worker.id,
                purpose="Twitter/X article thread",
            )
            if cookie_header:
                parsed_cookies = SimpleCookie()
                parsed_cookies.load(cookie_header)
                context.add_cookies([
                    {"name": name, "value": morsel.value, "url": worker.link}
                    for name, morsel in parsed_cookies.items()
                ])
            page = context.new_page()
            page.goto(worker.link, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector('article[data-testid="tweet"]', timeout=20000)
            except Exception:
                pass
            stable = 0
            for _ in range(max(12, min(80, reply_limit * 3))):
                rows = page.evaluate(_POSTS_SCRIPT, requested_id)
                before = len(order)
                for post in rows if isinstance(rows, list) else []:
                    post_id = str(post.get("id") or "")
                    if not post_id:
                        continue
                    if post_id not in collected:
                        order.append(post_id)
                    collected[post_id] = post
                if requested_id in collected and len(order) >= reply_limit + 1:
                    break
                stable = stable + 1 if len(order) == before else 0
                if stable >= 5:
                    break
                page.evaluate("window.scrollBy(0, Math.max(500, window.innerHeight * 0.8))")
                page.wait_for_timeout(600)
        finally:
            browser.close()

    mirror_posts = []
    if requested_id not in collected or len(order) < reply_limit + 1:
        mirror_posts = _mirror_conversation(worker, requested_id, reply_limit, logger)
        for post in mirror_posts:
            post_id = str(post.get("id") or "")
            if post_id and post_id not in collected:
                collected[post_id] = post
                order.append(post_id)
    if requested_id not in collected:
        raise ValueError("Twitter/X page and mirror did not expose the requested post")
    ordered_ids = [requested_id] + [value for value in order if value != requested_id][:reply_limit]
    posts = [collected[value] for value in ordered_ids]
    if len(posts) - 1 < reply_limit:
        logger.info(
            f"Download ({worker.id}) Twitter/X exposed {max(0, len(posts) - 1)} of the requested "
            f"{reply_limit} replies; preserving every accessible reply."
        )
    cards: list[str] = []
    download_social = bool(
        worker.config.get("general", {}).get(
            "article_download_social_media",
            worker.config.get("general", {}).get("article_download_twitter_media", False),
        )
    )
    for index, post in enumerate(posts):
        if worker._stop:
            break
        embed = SocialEmbed("twitter", str(post.get("url") or worker.link))
        declared_media = bool(post.get("mediaUrls") or post.get("hasMedia") or post.get("hasVideo"))
        if download_social and declared_media:
            worker.signals.article_media_started.emit({
                "url": embed.url,
                "parent_id": worker.id,
                "output_path": worker.path,
            })

        last_media_percent = -1

        def report_media_progress(percent, *, media_url=embed.url):
            nonlocal last_media_percent
            if download_social:
                value = min(99, int(percent))
                if value <= last_media_percent:
                    return
                last_media_percent = value
                worker.signals.article_media_progress.emit({
                    "url": media_url,
                    "parent_id": worker.id,
                    "percent": value,
                })

        assets = _image_assets(
            worker,
            list(post.get("mediaUrls") or []),
            logger,
            progress_callback=report_media_progress if download_social else None,
        )
        info = _post_info(post)
        if post.get("hasVideo") or (post.get("hasMedia") and not assets):
            downloaded_assets, downloaded_info = social_media_files(
                worker,
                embed,
                logger,
                progress_callback=report_media_progress if download_social else None,
            )
            assets.extend(downloaded_assets)
            info.update({key: value for key, value in downloaded_info.items() if value})
        assets = _dedupe_assets(assets)
        if download_social and assets:
            save_social_media_separately(
                worker,
                [{"embed": embed, "info": info, "assets": assets}],
                logger,
            )
        elif download_social and declared_media:
            worker.signals.article_media_progress.emit({
                "url": embed.url,
                "parent_id": worker.id,
                "failed": True,
            })
        cards.append(social_card_markup(embed, info, assets))
        logger.info(
            f"Download ({worker.id}) Twitter/X article post {index + 1}/{len(posts)} prepared "
            f"with {len(assets)} media item(s)."
        )
    if not cards:
        raise ValueError("Twitter/X article capture was cancelled before output")
    logger.info(
        f"Download ({worker.id}) Twitter/X article captured with {max(0, len(cards) - 1)} repl"
        f"{'y' if len(cards) == 2 else 'ies'}."
    )
    return _document(worker, posts[:len(cards)], cards)
