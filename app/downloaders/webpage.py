from __future__ import annotations

import datetime
import base64
import html
import logging
import mimetypes
import re
import threading
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from downloaders.article_social import (
    SOCIAL_PLACEHOLDER_RE,
    SocialEmbed,
    canonical_social_embeds,
    embed_social_media,
    save_social_media_separately,
)
from downloaders.filename import get_unique_path, sanitize_filename_core
from http_client import add_browser_cookie_header, browser_cookie_header, chrome_html_headers, chrome_session, curl_requests
from utils import ItemRoles, TreeColumn


_TITLE_RE = re.compile(r"<title(?:\s[^>]*)?>(.*?)</title>", re.I | re.S)
_HEAD_RE = re.compile(r"<head(?:\s[^>]*)?>", re.I)
_SCRIPT_RE = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.I | re.S)
_FRAME_RE = re.compile(r"<(?:iframe|object|embed)\b[^>]*>.*?</(?:iframe|object|embed)\s*>", re.I | re.S)
_BASE_RE = re.compile(r"<base\b[^>]*>", re.I)
_META_REFRESH_RE = re.compile(r"<meta\b(?=[^>]*http-equiv\s*=\s*(['\"]?)refresh\1)[^>]*>", re.I)
_NETWORK_LINK_RE = re.compile(
    r"<link\b(?=[^>]*rel\s*=\s*(['\"]?)(?:preconnect|dns-prefetch|prefetch|preload)\1)[^>]*>",
    re.I,
)
_STYLESHEET_RE = re.compile(r"<link\b(?=[^>]*rel\s*=\s*(['\"]?)stylesheet\1)[^>]*>", re.I)
_STYLE_RE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.I | re.S)
_MEDIA_TAG_RE = re.compile(r"<(?:img|source|video|audio)\b[^>]*>", re.I)
_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.I | re.S)
_RBD_SOURCE_META_RE = re.compile(
    r"<meta\b(?=[^>]*\bname\s*=\s*(['\"]?)rbd-source-url\1)[^>]*>",
    re.I | re.S,
)
_ARTICLE_OVERSIZE_BYTES = 50_000_000
_WEBPAGE_WRITE_LOCK = threading.Lock()
_CSP = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline' data:; "
    "font-src data:; media-src data:; frame-src 'none'; connect-src 'none'; "
    "script-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
)
_RBD_OFFLINE_SCRIPT_NONCE = "rbd-offline-product"


_ARTICLE_PUBLISHER_HOSTS = (
    "9to5google.com",
    "9to5mac.com",
    "404media.co",
    "abcnews.go.com",
    "aljazeera.com",
    "anandtech.com",
    "androidauthority.com",
    "androidpolice.com",
    "apnews.com",
    "arstechnica.com",
    "axios.com",
    "bbc.com",
    "bbc.co.uk",
    "bleepingcomputer.com",
    "bloomberg.com",
    "bostonglobe.com",
    "businessinsider.com",
    "cbc.ca",
    "cbsnews.com",
    "cnet.com",
    "chicagotribune.com",
    "cnbc.com",
    "cnn.com",
    "ctvnews.ca",
    "dailymail.com",
    "dailymail.co.uk",
    "digitaltrends.com",
    "economist.com",
    "engadget.com",
    "esquire.com",
    "fastcompany.com",
    "financialpost.com",
    "ft.com",
    "forbes.com",
    "fortune.com",
    "foxnews.com",
    "gizmodo.com",
    "globalnews.ca",
    "globeandmail.com",
    "gsmarena.com",
    "howtogeek.com",
    "hindustantimes.com",
    "latimes.com",
    "macleans.ca",
    "marketwatch.com",
    "mashable.com",
    "macrumors.com",
    "makerworld.com",
    "msnbc.com",
    "nationalpost.com",
    "nbcnews.com",
    "nhk.or.jp",
    "nhk.jp",
    "newsweek.com",
    "newyorker.com",
    "notebookcheck.net",
    "npr.org",
    "nymag.com",
    "nytimes.com",
    "politico.com",
    "pcgamer.com",
    "pcmag.com",
    "pcworld.com",
    "phonearena.com",
    "reuters.com",
    "rollingstone.com",
    "salon.com",
    "slate.com",
    "stackexchange.com",
    "stackoverflow.com",
    "superuser.com",
    "serverfault.com",
    "askubuntu.com",
    "techcrunch.com",
    "techpowerup.com",
    "techradar.com",
    "techspot.com",
    "theatlantic.com",
    "thedailybeast.com",
    "theguardian.com",
    "thehill.com",
    "theintercept.com",
    "theverge.com",
    "time.com",
    "tomshardware.com",
    "torontosun.com",
    "thestar.com",
    "usatoday.com",
    "vanityfair.com",
    "variety.com",
    "vice.com",
    "washingtonpost.com",
    "wired.com",
    "windowscentral.com",
    "wsj.com",
    "xda-developers.com",
    "zdnet.com",
    "news.yahoo.com",
)

_DIRECT_FIRST_ARTICLE_HOSTS = (
    "dailymail.com",
    "dailymail.co.uk",
    "gsmarena.com",
    "phonearena.com",
    "tomshardware.com",
    "stackexchange.com",
    "stackoverflow.com",
    "superuser.com",
    "serverfault.com",
    "askubuntu.com",
)


class ArticleAuthenticationRequired(RuntimeError):
    """Raised when a publisher returns only its sign-in/subscription gate."""


class WebpageAccessBlocked(RuntimeError):
    """Raised when the source explicitly refuses the webpage request."""


def _webpage_access_failure(status: int, document: str = "") -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", document or ""))
    text = re.sub(r"\s+", " ", text).strip().lower()
    if status == 429 or "too many requests" in text:
        return "Source website is rate-limiting requests. Try again later."
    if status in {401, 403} and (
        len(text) < 500
        or any(marker in text for marker in ("access denied", "request blocked", "forbidden"))
    ):
        return "Source website denied access to the page."
    return ""


_ARTICLE_GATE_PATTERNS = (
    re.compile(r'class=["\'][^"\']*\bpost-access-paid\b', re.I),
    re.compile(r'class=["\'][^"\']*\bpost-access-cta\b[^"\']*\bpaid\b', re.I),
    re.compile(r'\b(?:this\s+)?(?:post|article|content)\s+is\s+for\s+(?:paid\s+)?(?:members|subscribers)\s+only\b', re.I),
    re.compile(r'\b(?:sign\s+in|subscribe)\s+to\s+(?:continue|unlock|read)\b', re.I),
)


def article_authentication_required(document: str) -> bool:
    """Identify a server-rendered access gate without treating normal calls-to-action as gates."""
    source = str(document or "")
    if not source or not any(pattern.search(source) for pattern in _ARTICLE_GATE_PATTERNS):
        return False
    article_match = re.search(r"<article\b[^>]*>(.*?)</article\s*>", source, re.I | re.S)
    article_source = article_match.group(1) if article_match else source
    paragraph_count = len(re.findall(r"<p(?:\s|>)", article_source, re.I))
    visible_text = re.sub(r"<[^>]+>", " ", article_source)
    visible_text = html.unescape(re.sub(r"\s+", " ", visible_text)).strip()
    return paragraph_count < 3 or len(visible_text) < 500


def _article_social_enabled(general: dict, action: str) -> bool:
    """Read provider-neutral article settings while honoring pre-1.4 configs."""
    return bool(
        general.get(
            f"article_{action}_social_media",
            general.get(f"article_{action}_twitter_media", False),
        )
    )


def is_known_article_publisher_url(url: str) -> bool:
    parsed = urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path = parsed.path.strip("/").lower()
    if not path or not any(host == domain or host.endswith("." + domain) for domain in _ARTICLE_PUBLISHER_HOSTS):
        return False
    if path.startswith(("audio/", "gallery/", "galleries/", "live/", "podcast/", "podcasts/", "video/", "videos/")):
        return False
    return not path.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp4", ".m3u8"))


def _prefer_direct_article_fetch(url: str) -> bool:
    host = (urlsplit(str(url or "")).hostname or "").lower().removeprefix("www.")
    return any(host == domain or host.endswith("." + domain) for domain in _DIRECT_FIRST_ARTICLE_HOSTS)


def _page_title(document: str, url: str) -> str:
    match = _TITLE_RE.search(document or "")
    if match:
        title = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
        if title:
            return sanitize_filename_core(title, fallback="webpage")
    host = (urlsplit(url).hostname or "webpage").removeprefix("www.")
    path_name = Path(urlsplit(url).path.rstrip("/")).name
    return sanitize_filename_core(path_name or host, fallback="webpage")


def _normalized_webpage_identity(value: str) -> str:
    try:
        parsed = urlsplit(str(value or "").strip())
    except Exception:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    host = (parsed.hostname or "").lower()
    if parsed.port:
        host = f"{host}:{parsed.port}"
    path = parsed.path.rstrip("/") or "/"
    return parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=host,
        path=path,
        fragment="",
    ).geturl()


def _canonical_webpage_identity(document: str, fallback_url: str = "") -> str:
    for tag in _LINK_TAG_RE.findall(document or ""):
        if "canonical" not in _attribute(tag, "rel").lower().split():
            continue
        canonical = _normalized_webpage_identity(
            urljoin(fallback_url, _attribute(tag, "href"))
        )
        if canonical:
            return canonical
    marker = _RBD_SOURCE_META_RE.search(document or "")
    if marker:
        return _normalized_webpage_identity(_attribute(marker.group(0), "content"))
    return _normalized_webpage_identity(fallback_url)


def _find_existing_webpage(
    output_directory: Path,
    canonical_url: str,
    title: str = "",
) -> Path | None:
    wanted = _normalized_webpage_identity(canonical_url)
    if not wanted or not output_directory.is_dir():
        return None
    candidates = list(output_directory.glob("*.html"))
    if title:
        prefix = f"{title} - ".casefold()
        candidates.sort(key=lambda path: (
            not path.name.casefold().startswith(prefix),
            len(path.name),
            path.name.casefold(),
        ))
    for candidate in candidates:
        try:
            with candidate.open("rb") as stream:
                head = stream.read(262_144).decode("utf-8", errors="ignore")
        except OSError:
            continue
        if _canonical_webpage_identity(head) == wanted:
            return candidate
    return None


def _embed_webpage_identity(document: str, canonical_url: str) -> str:
    if not canonical_url or _RBD_SOURCE_META_RE.search(document or ""):
        return document
    marker = (
        '<meta name="rbd-source-url" content="'
        + html.escape(canonical_url, quote=True)
        + '">'
    )
    return _HEAD_RE.sub(lambda match: match.group(0) + marker, document, count=1)


def _mark_existing_webpage(worker, output: Path, logger: logging.Logger) -> None:
    if output not in worker._created_files:
        worker._created_files.append(output)
    worker._last_saved_path = output
    worker.signals.progress.emit(worker.item, [
        (TreeColumn.PROGRESS, "100%"),
        (TreeColumn.STATUS, "\u2705"),
        (ItemRoles.SavedFilesRole, [str(output)]),
    ])
    logger.info(f"Download ({worker.id}) Webpage already archived @ {output}")


def _attribute(tag: str, name: str) -> str:
    match = re.search(rf"\b{re.escape(name)}\s*=\s*(['\"])(.*?)\1", tag, re.I | re.S)
    if match:
        return html.unescape(match.group(2).strip())
    match = re.search(rf"\b{re.escape(name)}\s*=\s*([^\s>]+)", tag, re.I)
    return html.unescape(match.group(1).strip()) if match else ""


def _set_attribute(tag: str, name: str, value: str) -> str:
    escaped = html.escape(value, quote=True)
    pattern = rf"\s+{re.escape(name)}\s*=\s*(?:(['\"]).*?\1|[^\s>]+)"
    if re.search(pattern, tag, re.I | re.S):
        return re.sub(pattern, f' {name}="{escaped}"', tag, count=1, flags=re.I | re.S)
    return tag[:-1] + f' {name}="{escaped}">' if tag.endswith(">") else tag


def _remove_attribute(tag: str, name: str) -> str:
    pattern = rf"\s+{re.escape(name)}\s*=\s*(?:(['\"]).*?\1|[^\s>]+)"
    return re.sub(pattern, "", tag, flags=re.I | re.S)


def _best_srcset(value: str) -> str:
    candidates = [part.strip().split()[0] for part in value.split(",") if part.strip()]
    return candidates[-1] if candidates else ""


def _offline_document(worker, document: str, logger: logging.Logger) -> tuple[str, int, int]:
    session = chrome_session()
    headers = chrome_html_headers()
    headers["Referer"] = worker.link
    add_browser_cookie_header(headers, worker.config, worker.link, worker_id=worker.id, purpose="webpage assets")
    cache: dict[str, str | None] = {}
    fetched = 0
    failed = 0

    def data_uri(reference: str, base_url: str, *, media: bool = False) -> str | None:
        nonlocal fetched, failed
        reference = html.unescape((reference or "").strip())
        if not reference or reference.startswith(("data:", "#", "javascript:", "mailto:", "tel:", "blob:")):
            return reference if reference.startswith("data:") else None
        absolute = urljoin(base_url, reference)
        if absolute in cache:
            return cache[absolute]
        try:
            response = session.get(absolute, headers=headers, timeout=30, allow_redirects=True)
            response.raise_for_status()
            mime = str(response.headers.get("content-type") or "").split(";", 1)[0].strip()
            if media and not mime.startswith(("image/", "video/", "audio/")):
                parsed = urlsplit(absolute)
                host = (parsed.hostname or "").casefold()
                if host == "preview.redd.it":
                    full_size = f"https://i.redd.it{parsed.path}"
                    response.close()
                    response = session.get(full_size, headers=headers, timeout=30, allow_redirects=True)
                    response.raise_for_status()
                    mime = str(response.headers.get("content-type") or "").split(";", 1)[0].strip()
                if not mime.startswith(("image/", "video/", "audio/")):
                    raise ValueError(f"media URL returned {mime or 'unknown content'}")
            if not mime:
                mime = mimetypes.guess_type(urlsplit(absolute).path)[0] or "application/octet-stream"
            encoded = base64.b64encode(response.content).decode("ascii")
            cache[absolute] = f"data:{mime};base64,{encoded}"
            fetched += 1
        except Exception as exc:
            cache[absolute] = None
            failed += 1
            logger.debug(f"Download ({worker.id}) Offline webpage asset failed: {absolute}: {exc!r}")
        return cache[absolute]

    def inline_css(css: str, base_url: str) -> str:
        def replace_url(match: re.Match) -> str:
            quote = match.group(1) or ""
            value = match.group(2).strip()
            path = urlsplit(urljoin(base_url, html.unescape(value))).path.casefold()
            if value.casefold().startswith(("data:font/", "data:application/vnd.ms-fontobject")) or path.endswith(
                (".eot", ".otf", ".ttf", ".woff", ".woff2")
            ):
                return "url('')"
            embedded = data_uri(value, base_url)
            return f"url({quote}{embedded}{quote})" if embedded else "url('')"
        return re.sub(r"url\(\s*(['\"]?)(.*?)\1\s*\)", replace_url, css, flags=re.I | re.S)

    def replace_stylesheet(match: re.Match) -> str:
        tag = match.group(0)
        href = _attribute(tag, "href")
        absolute = urljoin(worker.link, href)
        try:
            response = session.get(absolute, headers=headers, timeout=30, allow_redirects=True)
            response.raise_for_status()
            return "<style>" + inline_css(response.text, absolute) + "</style>"
        except Exception as exc:
            nonlocal failed
            failed += 1
            logger.debug(f"Download ({worker.id}) Offline stylesheet failed: {absolute}: {exc!r}")
            return ""

    preserved_scripts: list[str] = []

    def strip_or_preserve_script(match: re.Match) -> str:
        tag = match.group(0)
        if "data-rbd-offline-script" not in tag.lower():
            return ""
        token = f"RBD_PRESERVED_SCRIPT_{len(preserved_scripts)}"
        preserved_scripts.append(tag)
        return token

    document = _SCRIPT_RE.sub(strip_or_preserve_script, document)
    document = _FRAME_RE.sub("", document)
    document = _BASE_RE.sub("", document)
    document = _META_REFRESH_RE.sub("", document)
    document = _NETWORK_LINK_RE.sub("", document)
    document = _STYLESHEET_RE.sub(replace_stylesheet, document)
    document = _STYLE_RE.sub(lambda match: f"<style>{inline_css(match.group(1), worker.link)}</style>", document)

    def replace_media(match: re.Match) -> str:
        tag = match.group(0)
        source = _attribute(tag, "src") or _attribute(tag, "data-src") or _best_srcset(_attribute(tag, "srcset"))
        embedded = data_uri(source, worker.link, media=True)
        if embedded:
            tag = _set_attribute(tag, "src", embedded)
        else:
            tag = _remove_attribute(tag, "src")
        for name in ("srcset", "data-src", "data-lazy-src", "data-original"):
            tag = _remove_attribute(tag, name)
        poster = _attribute(tag, "poster")
        if poster:
            embedded_poster = data_uri(poster, worker.link, media=True)
            tag = _set_attribute(tag, "poster", embedded_poster) if embedded_poster else _remove_attribute(tag, "poster")
        return tag

    document = _MEDIA_TAG_RE.sub(replace_media, document)
    for index, script in enumerate(preserved_scripts):
        document = document.replace(f"RBD_PRESERVED_SCRIPT_{index}", script)
    csp_policy = _CSP
    if preserved_scripts:
        csp_policy = _CSP.replace("script-src 'none'", f"script-src 'nonce-{_RBD_OFFLINE_SCRIPT_NONCE}'")
    csp = f'<meta http-equiv="Content-Security-Policy" content="{html.escape(csp_policy, quote=True)}">'
    if _HEAD_RE.search(document):
        document = _HEAD_RE.sub(lambda match: match.group(0) + csp, document, count=1)
    else:
        document = csp + document
    return document, fetched, failed


def _fetch_direct(worker) -> str:
    from downloaders.product_page import is_bambu_store_url

    headers = chrome_html_headers()
    bambu_store = is_bambu_store_url(worker.link)
    host = (urlsplit(worker.link).hostname or "").lower().removeprefix("www.")
    daily_mail = host in {"dailymail.com", "dailymail.co.uk"} or host.endswith(
        (".dailymail.com", ".dailymail.co.uk")
    )
    session = chrome_session()
    if bambu_store or daily_mail:
        headers.pop("User-Agent", None)
        cookie_source = str(worker.config.get("general", {}).get("cookies", "None")).lower()
        impersonation = "firefox" if "firefox" in cookie_source else "chrome"
        session = curl_requests().Session(impersonate=impersonation)
    if daily_mail or host == "phonearena.com" or host.endswith(".phonearena.com"):
        headers.pop("User-Agent", None)
        headers["Referer"] = "https://www.google.com/"
    if not bambu_store:
        add_browser_cookie_header(
            headers,
            worker.config,
            worker.link,
            worker_id=worker.id,
            purpose="webpage archive",
        )
    response = session.get(worker.link, headers=headers, timeout=45, allow_redirects=True)
    access_failure = _webpage_access_failure(response.status_code, response.text)
    if access_failure:
        raise WebpageAccessBlocked(access_failure)
    response.raise_for_status()
    content_type = str(response.headers.get("content-type") or "").lower()
    if "html" not in content_type and not str(response.text or "").lstrip().lower().startswith(("<!doctype html", "<html")):
        raise ValueError(f"server returned {content_type or 'non-HTML content'}")
    return response.text


_ARTICLE_CLEANUP_SCRIPT = r"""
options => {
    const sourceUrl = options.sourceUrl || location.href;
    let sourceLocation;
    try { sourceLocation = new URL(sourceUrl); }
    catch (_error) { sourceLocation = location; }
    const host = sourceLocation.hostname.replace(/^www\./i, '').toLowerCase();
    const brandNames = {
        'thestar.com': 'TORONTO STAR',
        'torontosun.com': 'TORONTO SUN'
    };
    const siteName = brandNames[host] || (
        document.querySelector('meta[property="og:site_name"]')?.content ||
        document.querySelector('meta[name="application-name"]')?.content ||
        host
    ).trim();
    const mastheadColor = '#303030';
    const articleCandidates = Array.from(document.querySelectorAll(
        'article, [itemtype*="Article" i], [itemprop="articleBody" i], [class*="article-body" i], '
        + '[class*="articleBody" i], [class*="detail-body" i], [class*="detailBody" i]'
    ));
    const contentBlocks = node => node.querySelectorAll('p, tr, dt, dd, li').length;
    const viableArticles = articleCandidates.filter(node => (
        node.querySelectorAll('p').length >= 3 ||
        ((node.innerText || '').replace(/\s+/g, ' ').trim().length >= 500 && contentBlocks(node) >= 8)
    ));
    const candidates = viableArticles.length
        ? viableArticles
        : Array.from(document.querySelectorAll('main, [role="main"]'));
    const score = node => {
        const textLength = (node.innerText || '').replace(/\s+/g, ' ').trim().length;
        const paragraphs = node.querySelectorAll('p').length;
        return textLength + (paragraphs * 1000);
    };
    const specificity = node => node.matches('article, [itemtype*="Article" i]') ? 2 : 1;
    const currentPath = sourceLocation.pathname.replace(/\/+$/, '');
    const currentStoryCandidates = Array.from(document.querySelectorAll('[data-url]')).filter(node => {
        try {
            return new URL(node.getAttribute('data-url'), sourceUrl).pathname.replace(/\/+$/, '') === currentPath;
        } catch (_error) {
            return false;
        }
    });
    const currentStory = currentStoryCandidates.sort((left, right) => {
        const leftPriority = left.matches('#dataHolder, .mainStory, .detailPage') ? 1 : 0;
        const rightPriority = right.matches('#dataHolder, .mainStory, .detailPage') ? 1 : 0;
        return rightPriority - leftPriority || score(right) - score(left);
    })[0];
    const nestedCandidates = currentStory
        ? candidates.filter(node => node === currentStory || currentStory.contains(node))
        : [];
    const enclosingCandidates = currentStory
        ? candidates.filter(node => node !== currentStory && node.contains(currentStory))
        : [];
    const article = (
        nestedCandidates.sort((left, right) => (
            specificity(right) - specificity(left) || score(right) - score(left)
        ))[0] ||
        (currentStory && contentBlocks(currentStory) >= 8 ? currentStory : null) ||
        enclosingCandidates.sort((left, right) => score(left) - score(right))[0] ||
        candidates.sort((left, right) => score(right) - score(left))[0]
    );
    if (!article) return false;

    const socialEmbeds = [];
    const socialIndexByKey = new Map();
    const placedSocialKeys = new Set();
    const canonicalSocialEmbed = node => {
        const raw = (
            node.getAttribute('data-twitter-src') ||
            node.getAttribute('data-instgrm-permalink') ||
            node.getAttribute('data-instagram-permalink') ||
            node.getAttribute('cite') ||
            node.getAttribute('src') ||
            node.getAttribute('href') ||
            node.querySelector(
                 'a[href*="/status/"], a[href*="instagram.com/p/"], a[href*="instagram.com/reel/"], '
                 + 'a[href*="instagram.com/reels/"], a[href*="instagram.com/tv/"], '
                 + 'a[href*="kkinstagram.com/p/"], a[href*="kkinstagram.com/reel/"], '
                 + 'a[href*="kkinstagram.com/reels/"], a[href*="kkinstagram.com/tv/"], '
                 + 'a[href*="youtube.com/watch"], a[href*="youtu.be/"], a[href*="youtube.com/shorts/"]'
             )?.href ||
            ''
        );
        const statusMatch = raw.match(/(?:x|twitter)\.com\/([A-Za-z0-9_]+)\/status\/(\d+)/i);
        if (statusMatch) {
            return {provider: 'twitter', url: `https://x.com/${statusMatch[1]}/status/${statusMatch[2]}`};
        }
        const idMatch = raw.match(/[?&]id=(\d+)/i) || String(node.getAttribute('data-tweet-id') || '').match(/(\d+)/);
        if (idMatch) return {provider: 'twitter', url: `https://x.com/i/status/${idMatch[1]}`};
        const instagramMatch = raw.match(/(?:instagram|kkinstagram)\.com\/(p|reel|reels|tv)\/([A-Za-z0-9_-]+)/i);
        if (instagramMatch) {
            const kind = instagramMatch[1].toLowerCase() === 'reels' ? 'reel' : instagramMatch[1].toLowerCase();
            return {provider: 'instagram', url: `https://www.instagram.com/${kind}/${instagramMatch[2]}/`};
        }
        const youtubeMatch = raw.match(/(?:youtube(?:-nocookie)?\.com\/(?:watch\?[^\s"'<>]*?v=|embed\/|shorts\/)|youtu\.be\/)([A-Za-z0-9_-]{6,})/i);
        if (youtubeMatch) {
            return {provider: 'youtube', url: `https://www.youtube.com/watch?v=${youtubeMatch[1]}`};
        }
        return null;
    };
    Array.from(article.querySelectorAll(
        '[data-twitter-src], [data-tweet-id], blockquote.twitter-tweet, iframe[src*="platform.twitter.com"], '
        + 'a[href*="x.com/"][href*="/status/"], a[href*="twitter.com/"][href*="/status/"], '
        + '[data-instgrm-permalink], [data-instagram-permalink], blockquote.instagram-media, '
        + 'iframe[src*="instagram.com/p/"], iframe[src*="instagram.com/reel/"], iframe[src*="instagram.com/tv/"], '
        + 'a[href*="instagram.com/p/"], a[href*="instagram.com/reel/"], a[href*="instagram.com/reels/"], a[href*="instagram.com/tv/"], '
        + 'a[href*="kkinstagram.com/p/"], a[href*="kkinstagram.com/reel/"], a[href*="kkinstagram.com/reels/"], a[href*="kkinstagram.com/tv/"], '
        + 'iframe[src*="youtube.com/embed/"], iframe[src*="youtube-nocookie.com/embed/"], '
        + 'a[href*="youtube.com/watch"], a[href*="youtu.be/"], a[href*="youtube.com/shorts/"]'
    )).forEach(node => {
        if (!node.isConnected) return;
        const embed = canonicalSocialEmbed(node);
        if (!embed) return;
        const key = `${embed.provider}:${embed.url}`;
        if (!socialIndexByKey.has(key)) {
            socialIndexByKey.set(key, socialEmbeds.length);
            socialEmbeds.push(embed);
        }
        const embedSelector = embed.provider === 'twitter'
            ? '.htTwitterEmbed, .twitter-tweet, [class*="twitterEmbed" i], [class*="twitter-embed" i]'
            : embed.provider === 'instagram'
            ? '.instagram-media, [data-instgrm-permalink], [data-instagram-permalink], [class*="instagramEmbed" i], [class*="instagram-embed" i]'
            : 'iframe[src*="youtube.com/"], iframe[src*="youtube-nocookie.com/"], [class*="youtube" i]';
        let target = node.closest(embedSelector) || node;
        while (
            target.parentElement && target.parentElement !== article &&
            target.parentElement.children.length === 1 &&
            !(target.parentElement.innerText || '').trim()
        ) {
            target = target.parentElement;
        }
        const dedicatedEmbed = target !== node || !node.matches('a');
        if (options.embedSocial && !placedSocialKeys.has(key)) {
            placedSocialKeys.add(key);
            const placeholder = document.createElement('div');
            const index = socialIndexByKey.get(key);
            placeholder.className = 'rbd-social-placeholder';
            placeholder.dataset.rbdSocialIndex = String(index);
            placeholder.textContent = `RBD_SOCIAL_PLACEHOLDER_${index}`;
            if (!dedicatedEmbed) {
                const proseBlock = target.closest('p, li, blockquote');
                if (proseBlock && proseBlock !== article) proseBlock.insertAdjacentElement('afterend', placeholder);
                else target.insertAdjacentElement('afterend', placeholder);
            } else {
                target.replaceWith(placeholder);
            }
        } else if (!options.embedSocial && dedicatedEmbed) {
            target.remove();
        } else if (options.embedSocial && dedicatedEmbed) {
            target.remove();
        }
    });

    article.querySelectorAll('.rbd-social-placeholder').forEach(marker => {
        let parent = marker.parentElement;
        while (parent && parent !== article) {
            parent.classList.add('rbd-social-path');
            parent = parent.parentElement;
        }
    });

    const articleImages = Array.from(article.querySelectorAll('img'));
    const imageMetrics = articleImages.map((image, index) => {
        const bounds = image.getBoundingClientRect();
        const width = Math.round(
            image.naturalWidth || Number(image.getAttribute('width')) || bounds.width || 0
        );
        const height = Math.round(
            image.naturalHeight || Number(image.getAttribute('height')) || bounds.height || 0
        );
        const identity = Array.from(image.attributes || [])
            .map(attribute => `${attribute.name} ${attribute.value}`)
            .join(' ')
            .toLowerCase();
        const ratio = height > 0 ? width / height : 0;
        const avatarSized = (
            width > 0 && height > 0 && width <= 256 && height <= 256 && ratio >= 0.7 && ratio <= 1.43
        );
        const avatar = /avatar|author[-_ ]?image|profile[-_ ]?(?:image|photo)|headshot/.test(identity) || avatarSized;
        const semanticLead = /leadmedia|lead[-_ ]?media|article[-_ ]?hero|hero[-_ ]?image|main[-_ ]?image|featured[-_ ]?image|story[-_ ]?img/.test(identity);
        return { image, index, width, height, avatar, semanticLead, area: width * height };
    });
    imageMetrics.filter(candidate => candidate.avatar).forEach(candidate => {
        candidate.image.dataset.rbdSmallImage = 'true';
        if (candidate.width > 0) {
            candidate.image.style.setProperty('width', 'auto', 'important');
            candidate.image.style.setProperty('max-width', `${candidate.width}px`, 'important');
        }
        candidate.image.style.setProperty('height', 'auto', 'important');
    });
    const leadImage = imageMetrics
        .filter(candidate => (
            !candidate.avatar && candidate.width >= 480 && candidate.height >= 240
        ))
        .sort((left, right) => {
            const leftScore = (left.semanticLead ? 1e12 : 0) + left.area - (left.index * 1000);
            const rightScore = (right.semanticLead ? 1e12 : 0) + right.area - (right.index * 1000);
            return rightScore - leftScore;
        })[0];
    if (leadImage) leadImage.image.dataset.rbdLeadImage = 'true';

    const commentSelector = [
        '#comments', '#comment', '#disqus_thread',
        '[id*="comment-section" i]', '[class*="comment-section" i]',
        '[data-id*="reviews-ratings" i]', '[class*="comment-and-rating" i]',
        '[data-trackid$="_design_comments" i]',
        '[class*="comments-link" i]', '[class~="comments"]', '[class~="comment-count"]',
        '[data-testid*="comment" i]', '[aria-label*="comment" i]'
    ].join(',');
    const commentHeadingText = /^(?:comments?|comments?\s*(?:&|and)\s*ratings?|reviews?(?:\s*(?:&|and)\s*ratings?)?|discussion)(?:\s*\(\s*[\d,.]+\s*\))?$/i;
    const commentNodesFor = root => {
        const candidates = Array.from(root.querySelectorAll(commentSelector));
        root.querySelectorAll('h1, h2, h3, h4, h5, h6, [role="heading"]').forEach(heading => {
            const headingText = (heading.innerText || heading.textContent || '')
                .replace(/\s+/g, ' ')
                .trim();
            if (!commentHeadingText.test(headingText)) return;
            let node = heading.parentElement;
            for (let depth = 0; node && node !== root && depth < 7; depth += 1, node = node.parentElement) {
                const identity = Array.from(node.attributes || [])
                    .map(attribute => `${attribute.name} ${attribute.value}`)
                    .join(' ')
                    .toLowerCase();
                const images = Array.from(node.querySelectorAll('img'));
                const smallAvatarImages = images.filter(image => {
                    const bounds = image.getBoundingClientRect();
                    const width = Math.round(
                        Number(image.getAttribute('width')) || bounds.width || image.naturalWidth || 0
                    );
                    const height = Math.round(
                        Number(image.getAttribute('height')) || bounds.height || image.naturalHeight || 0
                    );
                    const imageIdentity = Array.from(image.attributes || [])
                        .map(attribute => `${attribute.name} ${attribute.value}`)
                        .join(' ')
                        .toLowerCase();
                    const iconSized = width > 0 && height > 0 && width <= 96 && height <= 96;
                    return iconSized || /avatar|profile[-_ ]?(?:image|photo)|headshot|user[-_ ]?image/.test(imageIdentity);
                });
                const semanticContainer = /comment|discussion|reviews?[-_ ]?ratings?/.test(identity);
                const avatarCluster = images.length >= 3 && smallAvatarImages.length >= 3;
                if (semanticContainer || avatarCluster) {
                    candidates.push(node);
                    break;
                }
            }
        });
        const unique = Array.from(new Set(candidates));
        return unique.filter(node => !unique.some(other => other !== node && other.contains(node)));
    };
    const allCommentNodes = commentNodesFor(document);
    const sourceCommentNodes = allCommentNodes.filter(node => (
        !allCommentNodes.some(other => other !== node && other.contains(node))
    ));
    const commentEntrySelector = [
        '[data-comment-id]', '[data-testid*="comment" i]', '[data-testid*="reply" i]',
        '[id^="comment-" i]', '[id^="reply-" i]', '[class~="comment"]',
        '[class*="comment-item" i]', '[class*="comment-card" i]',
        '[class~="reply"]', '[class*="reply-item" i]', '[class*="reply-card" i]'
    ].join(',');
    const compactCommentText = node => (node.innerText || node.textContent || '')
        .replace(/\s+/g, ' ')
        .trim();
    const commentIdentity = node => Array.from(node.attributes || [])
        .map(attribute => `${attribute.name} ${attribute.value}`)
        .join(' ')
        .toLowerCase();
    const explicitReply = node => {
        const identity = commentIdentity(node);
        const text = compactCommentText(node).slice(0, 240);
        const level = Number(node.getAttribute('aria-level') || 0);
        return level > 1 || /(?:^|[-_\s])(reply|response|child|nested)(?:[-_\s]|$)/i.test(identity)
            || /^replying\s+to\b/i.test(text);
    };
    const meaningfulDirectChildren = container => Array.from(container.children).filter(node => {
        const text = compactCommentText(node);
        if (text.length < 10) return false;
        return !/^(?:load|show|view)\s+more(?:\s+comments?)?$/i.test(text);
    });
    const commentEntriesFor = section => {
        const semantic = Array.from(section.querySelectorAll(commentEntrySelector)).filter(node => (
            compactCommentText(node).length >= 10
        ));
        const outermost = semantic.filter(node => (
            !semantic.some(other => other !== node && other.contains(node))
        ));
        if (outermost.length >= 2) return outermost;

        let bestEntries = [];
        let bestScore = 0;
        [section, ...section.querySelectorAll('div, ol, ul, section')].forEach(container => {
            const entries = meaningfulDirectChildren(container);
            if (entries.length < 2) return;
            const signaled = entries.filter(node => (
                node.querySelector('img, time, [class*="avatar" i], [aria-label*="reply" i]')
                || /\b(?:reply|replied|replying)\b|\b\d{4}-\d{2}-\d{2}\b/i.test(compactCommentText(node))
            )).length;
            const signatures = new Map();
            entries.forEach(node => {
                const signature = `${node.tagName}.${String(node.className || '').trim()}`;
                signatures.set(signature, (signatures.get(signature) || 0) + 1);
            });
            const repeated = Math.max(0, ...signatures.values());
            const score = (entries.length * 10) + (signaled * 4) + (repeated * 3);
            if (score > bestScore) {
                bestScore = score;
                bestEntries = entries;
            }
        });
        return bestEntries;
    };
    let nextCommentGroup = 0;
    sourceCommentNodes.forEach(section => {
        const entries = commentEntriesFor(section);
        const geometry = entries.map(node => {
            const bounds = node.getBoundingClientRect();
            const style = getComputedStyle(node);
            return {
                left: Number(bounds.left || 0),
                margin: Number.parseFloat(style.marginLeft || '0') || 0
            };
        });
        const visibleLefts = geometry.map(value => value.left).filter(value => value > 0);
        const baseLeft = visibleLefts.length ? Math.min(...visibleLefts) : 0;
        const baseMargin = geometry.length ? Math.min(...geometry.map(value => value.margin)) : 0;
        let currentGroup = -1;
        entries.forEach((node, index) => {
            const indented = currentGroup >= 0 && (
                (baseLeft > 0 && geometry[index].left > baseLeft + 10)
                || geometry[index].margin > baseMargin + 10
            );
            const isReply = currentGroup >= 0 && (explicitReply(node) || indented);
            if (!isReply) {
                currentGroup = nextCommentGroup;
                nextCommentGroup += 1;
            }
            node.dataset.rbdCommentRole = isReply ? 'reply' : 'parent';
            node.dataset.rbdCommentGroup = String(currentGroup);

            if (!isReply) {
                const nestedReplies = Array.from(node.querySelectorAll(commentEntrySelector)).filter(candidate => (
                    candidate !== node && explicitReply(candidate)
                ));
                nestedReplies.filter(candidate => (
                    !nestedReplies.some(other => other !== candidate && other.contains(candidate))
                )).forEach(reply => {
                    reply.dataset.rbdCommentRole = 'reply';
                    reply.dataset.rbdCommentGroup = String(currentGroup);
                });
            }
        });
    });
    const disqusPresent = Boolean(document.querySelector(
        '#disqus_thread, iframe[src*="disqus.com" i], script[src*="disqus.com" i]'
    ));
    const commentLoginRequired = sourceCommentNodes.some(node => (
        /(?:log|sign)\s*in|register|account required|members? only/i.test(node.innerText || '')
    ));
    const clone = article.cloneNode(true);
    clone.querySelectorAll('picture source').forEach(node => node.remove());
    const carouselSlides = Array.from(clone.querySelectorAll(
        '[data-testid*="carousel-slide" i], [data-rbd-carousel-slide], [class*="carousel-slide" i]'
    ));
    const carouselTracks = new Set();
    carouselSlides.forEach(slide => {
        slide.classList.add('rbd-offline-carousel-slide');
        slide.removeAttribute('aria-hidden');
        slide.removeAttribute('inert');
        slide.style.removeProperty('transform');
        slide.style.removeProperty('left');
        slide.style.removeProperty('right');
        if (slide.parentElement) carouselTracks.add(slide.parentElement);
    });
    carouselTracks.forEach(track => {
        if (track.querySelectorAll('.rbd-offline-carousel-slide').length < 2) return;
        track.classList.add('rbd-offline-carousel-track');
        track.removeAttribute('aria-hidden');
        track.style.removeProperty('transform');
        track.style.removeProperty('width');
    });
    if (options.includeComments) {
        sourceCommentNodes.forEach(node => {
            if (!article.contains(node) && (node.innerText || '').replace(/\s+/g, ' ').trim().length >= 40) {
                const copied = node.cloneNode(true);
                copied.classList.add('rbd-comment-section');
                clone.appendChild(copied);
            }
        });
        const commentLimit = Math.max(1, Math.min(99, Number(options.commentLimit || 5)));
        const annotatedComments = Array.from(clone.querySelectorAll('[data-rbd-comment-group]'));
        annotatedComments.forEach(node => {
            const group = Number(node.dataset.rbdCommentGroup || -1);
            if (group >= commentLimit) node.remove();
        });
        Array.from(clone.querySelectorAll('[data-rbd-comment-role]')).forEach(node => {
            const role = node.dataset.rbdCommentRole === 'reply' ? 'reply' : 'parent';
            node.classList.add(role === 'reply' ? 'rbd-comment-reply' : 'rbd-comment-parent');
            const label = document.createElement('div');
            label.className = 'rbd-comment-role-label';
            label.textContent = role === 'reply' ? 'Reply' : 'Comment';
            node.prepend(label);
        });
    }
    if (host === 'makerworld.com' || host.endsWith('.makerworld.com')) {
        clone.querySelectorAll('header').forEach(node => node.remove());
    }
    Array.from(clone.querySelectorAll('[data-url]')).forEach(node => {
        let nodePath = '';
        try {
            nodePath = new URL(node.getAttribute('data-url'), sourceUrl).pathname.replace(/\/+$/, '');
        } catch (_error) {
            return;
        }
        if (!nodePath || nodePath === currentPath) return;
        const identity = `${node.id || ''} ${node.className || ''}`.toLowerCase();
        const looksLikeStory = (
            /article|story|detail|perpetual|pertual|scroll/.test(identity) ||
            (node.querySelector('h1, h2') && node.querySelectorAll('p').length >= 2)
        );
        if (looksLikeStory) node.remove();
    });
    const junkSelectors = [
        'script', 'iframe', 'object', 'embed', 'video', 'audio', 'form', 'button',
        'input', 'textarea', 'select', 'option', '[contenteditable]',
        '[role="search"]', '[role="searchbox"]',
        'nav', 'aside', 'footer',
        '.nextStory', '[class*="tbl-read-more" i]',
        '[role="navigation"]', '[role="dialog"]', '[aria-modal="true"]',
        '[class~="advertisement"]', '[class~="advert"]', '[class~="ad"]',
        '[class~="paywall"]', '[class~="modal"]', '[class~="overlay"]',
        '[class*="meter-paywall" i]', '[id*="meter-paywall" i]',
        '.subscribe_continue', '#continue_button',
        '[data-testid*="advert" i]', '[data-testid*="paywall" i]',
        '[id="newsletter" i]', '[class~="newsletter"]', '[data-testid*="newsletter" i]',
        '[id*="newsletter" i]', '[class*="newsletter" i]',
        '[id*="mailing-list" i]', '[class*="mailing-list" i]',
        '[id="subscribe" i]', '[class~="subscribe"]', '[data-testid*="subscribe" i]',
        '[aria-label^="subscribe" i]',
        '[id*="recommend" i]', '[class*="recommend" i]',
        '[id*="related" i]', '[class*="related" i]',
        '[id*="recirculation" i]', '[class*="recirculation" i]',
        '[id*="ranking" i]', '[class*="ranking" i]',
        '[id*="most-read" i]', '[class*="most-read" i]',
        '[id*="latest-news" i]', '[class*="latest-news" i]',
        '[id*="more-stories" i]', '[class*="more-stories" i]',
        '[id*="pickup" i]', '[class*="pickup" i]',
        '[id*="social-share" i]', '[class*="social-share" i]',
        '[id*="share-tools" i]', '[class*="share-tools" i]',
        '[data-testid*="share" i]', '[aria-label*="share" i]',
        '[id*="account" i]', '[class~="account"]', '[data-testid*="account" i]',
        '[id*="login" i]', '[class~="login"]', '[data-testid*="login" i]',
        '[id="article-block" i]', '[data-aqa*="identity-sign-in" i]',
        '[class*="article-content__sign-in" i]', '[class*="identity-screen" i]',
        '[id*="toolbar" i]', '[class~="toolbar"]', '[role="toolbar"]',
        '[id*="promotion" i]', '[class*="promotion" i]',
        '[id*="recommended-video" i]', '[class*="recommended-video" i]',
        '[class*="more-topic" i]', '[data-evt-val*="read-more" i]',
        '[data-aqa="embed-more-topic" i]',
        '[class*="about-authors" i]', '[class*="author-list" i]',
        '[class*="author-bio" i]', '[class*="authorBio" i]',
        '[class*="author-profile" i]', '[class*="authorProfile" i]',
        '[class*="author-card" i]', '[class*="authorCard" i]',
        '[class*="staff-credits" i]', '[class*="staffCredits" i]'
    ];
    clone.querySelectorAll(junkSelectors.join(',')).forEach(node => node.remove());
    let removedCommentSections = 0;
    if (!options.includeComments) {
        const clonedCommentNodes = commentNodesFor(clone);
        removedCommentSections = clonedCommentNodes.length;
        clonedCommentNodes.forEach(node => node.remove());
        clone.querySelectorAll('a[href*="#comment" i], a[href*="/comments" i]').forEach(node => node.remove());
    }
    if (host === 'variety.com') {
        clone.querySelectorAll('.story-grid').forEach(node => node.remove());
    }

    const adToken = /(?:^|[-_\s])(ad|ads|advert|advertisement|sponsor|sponsored|dfp|gpt|outbrain|taboola|primis)(?:[-_\s]|$)/i;
    clone.querySelectorAll('*').forEach(node => {
        const identity = [
            node.id || '',
            node.className && typeof node.className === 'string' ? node.className : '',
            node.getAttribute('data-testid') || '',
            node.getAttribute('data-ad-unit') || '',
            node.getAttribute('data-ad-slot') || ''
        ].join(' ');
        if (adToken.test(identity) && node.querySelectorAll('p').length === 0) node.remove();
    });

    const nonArticleMediaToken = /(?:^|[-_\s])(video|player|playlist|trending|popular|most-read|most-viewed|recirculation)(?:[-_\s]|$)/i;
    clone.querySelectorAll('*').forEach(node => {
        const identity = Array.from(node.attributes || [])
            .map(attribute => `${attribute.name} ${attribute.value}`)
            .join(' ');
        if (nonArticleMediaToken.test(identity) && node.querySelectorAll('p').length === 0) node.remove();
    });

    const controlText = /^(?:you are the owner of this article|you have permission to edit this article|edit article|add new article|edit|log in|sign in|subscribe|subscription|show comments?|view comments?|jump to comments?|join the conversation|share(?: this article)?)$/i;
    const continuationText = /^(?:article|story|content) continues below$/i;
    const promotionalText = /^(?:recommended videos?|read more|more from .+|you may also like|trending|most read|most viewed|popular)$/i;
    const preferredSourceText = /^see more .+ on google\b/i;
    const accessPromptText = /^(?:this content is reserved for subscribers only|subscribe to unlock more articles|register\s*\/\s*sign in to unlock more articles|this article is free to read register to unlock\.?|to continue reading,? please (?:log|sign)\s*in or subscribe[^.]*|get \d+ months? of unlimited access[^.]*)$/i;
    clone.querySelectorAll('*').forEach(node => {
        const ownText = Array.from(node.childNodes)
            .filter(child => child.nodeType === Node.TEXT_NODE)
            .map(child => child.textContent || '')
            .join(' ')
            .replace(/\s+/g, ' ')
            .trim();
        if (preferredSourceText.test(ownText)) {
            (node.closest('p, section, [class*="group" i]') || node).remove();
        } else if (accessPromptText.test(ownText)) {
            const accessBlock = node.closest(
                '#article-block, [data-aqa*="identity-sign-in" i], [class*="article-content__sign-in" i], [class*="identity-screen" i]'
            );
            if (accessBlock) accessBlock.remove();
            else if (node.children.length) {
                Array.from(node.childNodes)
                    .filter(child => child.nodeType === Node.TEXT_NODE && accessPromptText.test(
                        (child.textContent || '').replace(/\s+/g, ' ').trim()
                    ))
                    .forEach(child => child.remove());
            } else node.remove();
        } else if (continuationText.test(ownText) || promotionalText.test(ownText)) {
            const container = node.closest(
                '[class*="wrapper" i], [class*="container" i], [class*="module" i], [class*="widget" i], [class*="advert" i], [class~="ad"], aside, section'
            );
            (container || node).remove();
        } else if (controlText.test(ownText)) {
            node.remove();
        }
    });

    const recirculationToken = /(?:^|[-_\s])(related|recommend(?:ed|ation)?|recirculation|ranking|popular|most[-_ ](?:read|viewed)|latest[-_ ]news|more[-_ ]stories|pickup)(?:[-_\s]|$)/i;
    clone.querySelectorAll('div, section, ul, ol').forEach(node => {
        const identity = Array.from(node.attributes || [])
            .map(attribute => `${attribute.name} ${attribute.value}`)
            .join(' ');
        const proseLength = Array.from(node.querySelectorAll('p'))
            .reduce((total, paragraph) => total + (paragraph.innerText || '').trim().length, 0);
        if (recirculationToken.test(identity) && proseLength < 240) node.remove();
    });

    clone.querySelectorAll('a').forEach(anchor => {
        anchor.replaceWith(...Array.from(anchor.childNodes));
    });

    for (let pass = 0; pass < 4; pass += 1) {
        Array.from(clone.querySelectorAll('div, section')).reverse().forEach(node => {
            if (
                !(node.textContent || '').trim() &&
                !node.querySelector('img, picture, video, audio, figure, table, .rbd-social-placeholder')
            ) node.remove();
        });
    }

    const seenTimes = new Set();
    clone.querySelectorAll('time, [datetime], [data-testid*="date" i], [data-testid*="timestamp" i]').forEach(node => {
        const value = (node.getAttribute('datetime') || node.textContent || '')
            .replace(/\s+/g, ' ')
            .trim();
        if (value && seenTimes.has(value)) node.remove();
        else if (value) seenTimes.add(value);
    });

    const sourceHost = host;
    document.querySelectorAll('header, nav, aside, footer, [role="banner"], [role="navigation"], [role="dialog"]')
        .forEach(node => node.remove());
    document.body.replaceChildren(clone);
    document.body.removeAttribute('class');
    document.body.removeAttribute('style');
    document.body.dataset.rbdSourceHost = sourceHost;
    clone.id = 'rbd-offline-article';

    clone.querySelectorAll('*').forEach(node => {
        const computed = getComputedStyle(node);
        const background = computed.backgroundImage || '';
        const opacity = Number.parseFloat(computed.opacity || '1');
        const visualLayer = (
            background !== 'none' ||
            opacity < 0.98 ||
            (computed.backdropFilter && computed.backdropFilter !== 'none') ||
            (computed.webkitBackdropFilter && computed.webkitBackdropFilter !== 'none') ||
            computed.mixBlendMode !== 'normal'
        );
        if (visualLayer && ['fixed', 'sticky'].includes(computed.position)) {
            node.classList.add('rbd-ambient-layer');
        }
    });

    const proseParagraphs = Array.from(clone.querySelectorAll('p'))
        .filter(node => (
            !node.closest('[hidden], .hidden, [aria-hidden="true"]') &&
            (node.innerText || '').replace(/\s+/g, ' ').trim().length >= 40
        ));
    proseParagraphs.forEach(paragraph => {
        paragraph.classList.add('rbd-prose-path');
        let parent = paragraph.parentElement;
        while (parent && parent !== clone) {
            parent.classList.add('rbd-prose-path');
            parent = parent.parentElement;
        }
    });
    [clone, ...clone.querySelectorAll('.rbd-prose-path')].forEach(node => {
        node.style.setProperty('height', 'auto', 'important');
        node.style.setProperty('min-height', '0', 'important');
        node.style.setProperty('max-height', 'none', 'important');
        node.style.setProperty('overflow', 'visible', 'important');
        node.style.setProperty('overflow-x', 'visible', 'important');
        node.style.setProperty('overflow-y', 'visible', 'important');
        node.style.setProperty('clip', 'auto', 'important');
        node.style.setProperty('clip-path', 'none', 'important');
        node.style.setProperty('contain', 'none', 'important');
        node.style.setProperty('content-visibility', 'visible', 'important');
    });

    const masthead = document.createElement('header');
    masthead.id = 'rbd-offline-masthead';
    masthead.textContent = siteName;
    masthead.style.backgroundColor = mastheadColor;
    document.body.prepend(masthead);
    if (options.darkMode) document.body.classList.add('rbd-dark-article');

    const style = document.createElement('style');
    style.textContent = `
        html { min-height: 100%; }
        body { margin: 0 auto !important; min-height: 100%; }
        html::before, html::after, body::before, body::after {
            position: absolute !important;
            z-index: -1 !important;
            pointer-events: none !important;
            backdrop-filter: none !important;
            -webkit-backdrop-filter: none !important;
            mix-blend-mode: normal !important;
        }
        #rbd-offline-masthead {
            box-sizing: border-box;
            width: 100%;
            padding: 18px max(24px, calc((100% - 1060px) / 2));
            color: #fff !important;
            font: 700 26px/1.1 Arial, Helvetica, sans-serif;
            letter-spacing: 0;
        }
        #rbd-offline-article,
        #rbd-offline-article .rbd-prose-path,
        #rbd-offline-article .rbd-social-path {
            height: auto !important;
            min-height: 0 !important;
            max-height: none !important;
            overflow: visible !important;
            overflow-x: visible !important;
            overflow-y: visible !important;
            clip: auto !important;
            clip-path: none !important;
            contain: none !important;
            content-visibility: visible !important;
        }
        #rbd-offline-article {
            box-sizing: border-box;
            display: block !important;
            isolation: isolate !important;
            position: relative !important;
            width: min(100%, 1060px);
            margin: 0 auto !important;
            padding: 32px 24px 64px;
        }
        #rbd-offline-article .rbd-prose-path {
            box-sizing: border-box;
            width: 100% !important;
            max-width: 860px !important;
            margin-left: auto !important;
            margin-right: auto !important;
            float: none !important;
            grid-column: 1 / -1 !important;
            opacity: 1 !important;
            filter: none !important;
            backdrop-filter: none !important;
            -webkit-backdrop-filter: none !important;
            mix-blend-mode: normal !important;
        }
        #rbd-offline-article .rbd-social-path {
            box-sizing: border-box !important;
            display: block !important;
            width: 100% !important;
            max-width: 860px !important;
            margin-left: auto !important;
            margin-right: auto !important;
            float: none !important;
            clear: both !important;
            grid-column: 1 / -1 !important;
            align-self: auto !important;
            justify-self: stretch !important;
            position: relative !important;
            inset: auto !important;
            transform: none !important;
        }
        #rbd-offline-article::before,
        #rbd-offline-article::after,
        #rbd-offline-article .rbd-ambient-layer {
            position: absolute !important;
            z-index: 0 !important;
            pointer-events: none !important;
            backdrop-filter: none !important;
            -webkit-backdrop-filter: none !important;
            mix-blend-mode: normal !important;
        }
        #rbd-offline-article .rbd-prose-path {
            position: relative !important;
            z-index: 1 !important;
        }
        #rbd-offline-article :is(div, section).rbd-prose-path:not([hidden]):not(.hidden) {
            display: block !important;
            position: relative !important;
            z-index: 1 !important;
        }
        #rbd-offline-article img,
        #rbd-offline-article video,
        #rbd-offline-article figure { max-width: 100% !important; height: auto !important; }
        #rbd-offline-article .rbd-offline-carousel-track {
            display: grid !important;
            grid-template-columns: minmax(0, 1fr) !important;
            gap: 24px !important;
            width: 100% !important;
            max-width: 100% !important;
            height: auto !important;
            overflow: visible !important;
            transform: none !important;
        }
        #rbd-offline-article .rbd-offline-carousel-slide {
            display: block !important;
            position: static !important;
            inset: auto !important;
            width: 100% !important;
            max-width: 100% !important;
            height: auto !important;
            margin: 0 !important;
            opacity: 1 !important;
            visibility: visible !important;
            overflow: visible !important;
            transform: none !important;
        }
        #rbd-offline-article img[data-rbd-small-image="true"] {
            width: auto !important;
            height: auto !important;
            object-fit: contain !important;
        }
        #rbd-offline-article img[data-rbd-lead-image="true"] {
            display: block !important;
            width: 100% !important;
            height: auto !important;
            margin-left: auto !important;
            margin-right: auto !important;
            object-fit: contain !important;
        }
        #rbd-offline-article .rbd-social-card,
        #rbd-offline-article .rbd-social-media-group {
            box-sizing: border-box;
            width: min(100%, 550px) !important;
            max-width: 550px !important;
            min-height: 0 !important;
            margin: 28px auto !important;
            float: none !important;
            position: relative !important;
            inset: auto !important;
            clear: both !important;
            grid-column: 1 / -1 !important;
            align-self: auto !important;
            justify-self: center !important;
            transform: none !important;
        }
        #rbd-offline-article .rbd-social-card {
            display: block !important;
            padding: 16px !important;
            border: 1px solid #536471 !important;
            border-radius: 16px !important;
            font: 16px/1.35 Arial, Helvetica, sans-serif !important;
            letter-spacing: 0 !important;
            word-spacing: normal !important;
            text-transform: none !important;
            overflow-wrap: anywhere !important;
        }
        #rbd-offline-article .rbd-social-card :where(*) {
            letter-spacing: 0 !important;
            word-spacing: normal !important;
            text-transform: none !important;
        }
        #rbd-offline-article .rbd-social-card-header {
            display: flex !important;
            align-items: center !important;
            gap: 10px !important;
        }
        #rbd-offline-article .rbd-social-avatar {
            display: inline-flex !important;
            flex: 0 0 42px !important;
            width: 42px !important;
            height: 42px !important;
            align-items: center !important;
            justify-content: center !important;
            border-radius: 50% !important;
            background: #536471 !important;
            color: #fff !important;
            font-weight: 700 !important;
        }
        #rbd-offline-article .rbd-social-identity {
            display: flex !important;
            flex: 1 1 auto !important;
            min-width: 0 !important;
            max-width: 100% !important;
            flex-direction: column !important;
            overflow-wrap: anywhere !important;
            word-break: break-word !important;
        }
        #rbd-offline-article .rbd-social-mark {
            flex: 0 0 auto !important;
            margin-left: auto !important;
            font-size: 20px !important;
        }
        #rbd-offline-article .rbd-social-copy {
            margin: 14px 0 !important;
            white-space: normal !important;
            overflow-wrap: anywhere !important;
            word-break: normal !important;
        }
        #rbd-offline-article .rbd-social-card-media {
            display: flex !important;
            flex-direction: column !important;
            align-items: center !important;
            justify-content: center !important;
            overflow: hidden !important;
            border-radius: 12px !important;
            background: #000 !important;
        }
        #rbd-offline-article .rbd-social-card-media :is(video, img) {
            display: block !important;
            width: auto !important;
            height: auto !important;
            max-width: 100% !important;
            max-height: min(75vh, 760px) !important;
            margin: 0 auto !important;
            object-fit: contain !important;
        }
        #rbd-offline-article .rbd-social-card-footer {
            display: flex !important;
            justify-content: space-between !important;
            gap: 12px !important;
            margin-top: 12px !important;
            font-size: 13px !important;
        }
        #rbd-offline-article .rbd-comment-parent,
        #rbd-offline-article .rbd-comment-reply {
            box-sizing: border-box !important;
            border-left: 3px solid ${options.accent} !important;
            padding-left: 12px !important;
        }
        #rbd-offline-article .rbd-comment-parent {
            margin-top: 18px !important;
        }
        #rbd-offline-article .rbd-comment-reply {
            margin-left: clamp(18px, 4vw, 44px) !important;
            border-left-width: 2px !important;
            opacity: 0.96 !important;
        }
        #rbd-offline-article .rbd-comment-role-label {
            display: block !important;
            margin: 0 0 6px !important;
            padding: 0 !important;
            color: ${options.accent} !important;
            font-size: 12px !important;
            font-weight: 700 !important;
            line-height: 1.2 !important;
            text-transform: uppercase !important;
        }
        #rbd-offline-article [hidden],
        #rbd-offline-article .hidden,
        #rbd-offline-article [aria-hidden="true"] { display: none !important; }
        body.rbd-dark-article { background: ${options.windowBackground} !important; color: ${options.text} !important; }
        html:has(body.rbd-dark-article) { background: ${options.windowBackground} !important; }
        body.rbd-dark-article #rbd-offline-article {
            background: ${options.panelBackground} !important;
            color: ${options.text} !important;
        }
        body.rbd-dark-article #rbd-offline-article :where(*):not(img):not(picture):not(video) {
            background-color: transparent !important;
            border-color: ${options.border} !important;
        }
        body.rbd-dark-article #rbd-offline-article :where(h1, h2, h3, h4, h5, h6, p, li, span, div, figcaption, time, address, blockquote, table, tr, th, td, dt, dd) {
            color: ${options.text} !important;
        }
        #rbd-offline-article table { max-width: 100% !important; border-collapse: collapse !important; }
        #rbd-offline-article :is(th, td) { padding: 8px !important; vertical-align: top !important; }
        body.rbd-dark-article #rbd-offline-article a { color: ${options.accent} !important; }
        body.rbd-dark-article #rbd-offline-article hr { border-color: ${options.border} !important; }
        body.rbd-dark-article[data-rbd-source-host$="nbcnews.com"] #rbd-offline-article {
            --article-hero-header-bg-color: transparent !important;
            --article-hero-top-border-bg-color: transparent !important;
            --article-body-grid-container-background: transparent !important;
        }
        body.rbd-dark-article[data-rbd-source-host$="nbcnews.com"] #rbd-offline-article :is(
            .article-hero__container,
            .article-hero__bg-container,
            .article-hero__header,
            .article-hero-headline,
            .article-body__grid--container,
            .article-body__section,
            .article-body--custom-column
        ) {
            background: transparent !important;
            border: 0 !important;
            box-shadow: none !important;
        }
        body.rbd-dark-article[data-rbd-source-host$="nbcnews.com"] #rbd-offline-article :is(
            .article-hero__container,
            .article-hero__bg-container
        )::before {
            display: none !important;
            background: transparent !important;
            border: 0 !important;
        }
        body.rbd-dark-article[data-rbd-source-host$="nbcnews.com"] #rbd-offline-article .article-hero__header {
            box-sizing: border-box !important;
            display: block !important;
            width: 100% !important;
            max-width: 860px !important;
            margin: 0 auto !important;
            padding: 12px 0 32px !important;
        }
        body.rbd-dark-article[data-rbd-source-host$="nbcnews.com"] #rbd-offline-article .article-hero-headline {
            box-sizing: border-box !important;
            width: 100% !important;
            max-width: none !important;
            margin: 0 !important;
            padding: 0 !important;
            grid-column: auto !important;
        }
    `;
    document.head.appendChild(style);
    const clippedProseCount = [clone, ...clone.querySelectorAll('.rbd-prose-path')]
        .filter(node => {
            const computed = getComputedStyle(node);
            return ['hidden', 'clip'].includes(computed.overflowY) &&
                node.scrollHeight > node.clientHeight + 2;
        }).length;
    const preservedCommentText = Array.from(clone.querySelectorAll(`${commentSelector}, .rbd-comment-section`))
        .map(node => (node.innerText || '').replace(/\s+/g, ' ').trim())
        .join(' ');
    const commentsIncluded = options.includeComments && preservedCommentText.length >= 40;
    const parentCommentsIncluded = clone.querySelectorAll('[data-rbd-comment-role="parent"]').length;
    const repliesIncluded = clone.querySelectorAll('[data-rbd-comment-role="reply"]').length;
    return {
        cleaned: true,
        socialEmbeds,
        commentsIncluded,
        parentCommentsIncluded,
        repliesIncluded,
        commentsRequireLogin: options.includeComments && !commentsIncluded && (
            commentLoginRequired || disqusPresent
        ),
        removedCommentSections,
        textLength: (clone.innerText || '').replace(/\s+/g, ' ').trim().length,
        paragraphCount: clone.querySelectorAll('p').length,
        contentBlockCount: contentBlocks(clone),
        clippedProseCount
    };
}
"""


def _fetch_rendered(
    worker,
    logger: logging.Logger,
    *,
    article_mode: bool = False,
    javascript_enabled: bool = True,
    refresh_once: bool = False,
    initial_document: str | None = None,
    product_mode: bool = False,
) -> tuple[str, list[SocialEmbed]]:
    def ensure_not_cancelled() -> None:
        if getattr(worker, "_stop", False):
            raise RuntimeError("User cancelled download.")

    ensure_not_cancelled()
    if article_mode:
        from downloaders.twitter_mirror import parse_twitter_status_url

        if parse_twitter_status_url(worker.link):
            from downloaders.twitter_article import capture_twitter_thread_article

            return capture_twitter_thread_article(worker, logger), []

    from playwright.sync_api import sync_playwright
    from downloaders.product_page import is_bambu_store_url

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            context = browser.new_context(
                user_agent=chrome_html_headers()["User-Agent"],
                java_script_enabled=javascript_enabled,
            )
            conservative_bambu_render = bool(
                product_mode and initial_document is not None and is_bambu_store_url(worker.link)
            )
            cookie_header = ""
            if not conservative_bambu_render:
                cookie_header, _cookie_jar = browser_cookie_header(
                    worker.config,
                    worker.link,
                    worker_id=worker.id,
                    purpose="rendered webpage archive",
                )
            if cookie_header:
                parsed_cookies = SimpleCookie()
                parsed_cookies.load(cookie_header)
                context.add_cookies([
                    {"name": name, "value": morsel.value, "url": worker.link}
                    for name, morsel in parsed_cookies.items()
                ])
            page = context.new_page()
            if conservative_bambu_render:
                page.route("**/*", lambda route: route.abort())
            if initial_document is not None:
                page.set_content(initial_document, wait_until="domcontentloaded", timeout=60000)
                navigation = None
            else:
                navigation = page.goto(worker.link, wait_until="domcontentloaded", timeout=60000)
            ensure_not_cancelled()
            page.wait_for_timeout(1500)
            ensure_not_cancelled()
            cookieless_article_refresh = (
                article_mode
                and not cookie_header
                and initial_document is None
                and not refresh_once
            )
            if (refresh_once or cookieless_article_refresh) and initial_document is None:
                if cookieless_article_refresh:
                    logger.info(
                        f"Download ({worker.id}) Cookieless article session detected; "
                        "refreshing once to request the full article."
                    )
                else:
                    logger.info(f"Download ({worker.id}) Refreshing article page before capture...")
                navigation = page.reload(wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)
                ensure_not_cancelled()
            access_failure = _webpage_access_failure(
                navigation.status if navigation is not None else 0,
                page.content(),
            )
            if access_failure:
                raise WebpageAccessBlocked(access_failure)
            if article_mode and article_authentication_required(page.content()):
                raise ArticleAuthenticationRequired(
                    "publisher returned an authentication/subscription gate instead of article content"
                )
            if product_mode:
                from downloaders.product_page import PRODUCT_CAPTURE_SCRIPT, shopping_platform

                logger.info(f"Download ({worker.id}) Loading complete product page...")
                try:
                    page.wait_for_function(
                        """() => Boolean(document.querySelector(
                            'h1, [itemprop="name"], [data-testid*="product" i], #productTitle'
                        ))""",
                        timeout=20000,
                    )
                except Exception:
                    pass
                stable_rounds = 0
                previous_height = 0
                for _ in range(24):
                    ensure_not_cancelled()
                    height = int(page.evaluate("document.documentElement.scrollHeight") or 0)
                    page.evaluate("window.scrollBy(0, Math.max(480, window.innerHeight * 0.85))")
                    page.wait_for_timeout(250)
                    at_bottom = bool(page.evaluate(
                        "window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 8"
                    ))
                    stable_rounds = stable_rounds + 1 if height == previous_height else 0
                    previous_height = height
                    if at_bottom and stable_rounds >= 2:
                        break
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(500)
                ui_colors = worker.config.get("colors", {}).get("ui", {})
                logger.info(f"Download ({worker.id}) Recording product option prices...")
                result = page.evaluate(PRODUCT_CAPTURE_SCRIPT, {
                    "sourceUrl": worker.link,
                    "platform": shopping_platform(worker.link) or "Store",
                    "maxCombinations": 1000,
                    "windowBackground": ui_colors.get("window_background", "#202020"),
                    "panelBackground": ui_colors.get("panel_background", "#1e1e1e"),
                    "text": ui_colors.get("text", "#ffffff"),
                    "accent": ui_colors.get("button_hover", "#911bff"),
                    "border": ui_colors.get("border", "#303030"),
                    "includeReviews": bool(
                        worker.config.get("general", {}).get("article_include_reviews", False)
                    ),
                    "reviewLimit": max(
                        1,
                        min(
                            99,
                            int(worker.config.get("general", {}).get("article_review_limit", 5)),
                        ),
                    ),
                })
                if not isinstance(result, dict) or not result.get("cleaned"):
                    raise ValueError("rendered product page could not be captured")
                if int(result.get("textLength") or 0) < 150:
                    raise ValueError("rendered product page was incomplete")
                combinations = int(result.get("combinations") or 0)
                groups = int(result.get("optionGroups") or 0)
                theoretical = int(result.get("theoreticalCount") or combinations)
                logger.info(
                    f"Download ({worker.id}) Product page captured with {groups} option group(s) "
                    f"and {combinations}/{theoretical} purchase combination(s)."
                )
                confirmed_currency = str(result.get("confirmedCurrency") or "").strip()
                if confirmed_currency:
                    logger.info(
                        f"Download ({worker.id}) Product currency confirmed as {confirmed_currency}."
                    )
                if not bool(
                    worker.config.get("general", {}).get("article_include_reviews", False)
                ):
                    logger.info("Product download: reviews ignored as per options.")
                return page.content(), []
            if article_mode:
                try:
                    page.wait_for_function(
                        """() => Math.max(0, ...Array.from(document.querySelectorAll(
                            'article, [itemtype*="Article" i], main, [role="main"]'
                        )).map(node => (node.innerText || '').length)) >= 1000""",
                        timeout=10000,
                    )
                except Exception:
                    pass
                logger.info(f"Download ({worker.id}) Expanding and loading full article...")
                try:
                    clicked_label = page.evaluate(r"""() => {
                        const labels = new Set([
                            'show full article', 'read full article', 'continue reading', 'continue to article'
                        ]);
                        const path = location.pathname.replace(/\/+$/, '');
                        const currentStory = Array.from(document.querySelectorAll('[data-url]')).find(node => {
                            try {
                                return new URL(node.getAttribute('data-url'), location.href)
                                    .pathname.replace(/\/+$/, '') === path;
                            } catch (_error) {
                                return false;
                            }
                        });
                        const visible = node => {
                            const style = getComputedStyle(node);
                            const bounds = node.getBoundingClientRect();
                            return style.display !== 'none' && style.visibility !== 'hidden' &&
                                bounds.width > 0 && bounds.height > 0;
                        };
                        const controls = Array.from(document.querySelectorAll('button, a, [role="button"]'))
                            .filter(node => labels.has((node.innerText || node.textContent || '')
                                .replace(/\s+/g, ' ').trim().toLowerCase()) && visible(node));
                        const control = controls.find(node => currentStory?.contains(node)) || controls[0];
                        if (!control) return '';
                        const label = (control.innerText || control.textContent || '').replace(/\s+/g, ' ').trim();
                        control.click();
                        return label;
                    }""")
                    if clicked_label:
                        logger.debug(f"Download ({worker.id}) Article expansion control selected: {clicked_label}")
                        page.wait_for_timeout(1000)
                except Exception as expansion_error:
                    logger.debug(
                        f"Download ({worker.id}) Article expansion control detail: {expansion_error!r}"
                    )

            schema_body_length = 0
            if article_mode:
                try:
                    schema_body_length = int(page.evaluate(r"""() => {
                        const bodies = [];
                        const visit = value => {
                            if (Array.isArray(value)) {
                                value.forEach(visit);
                            } else if (value && typeof value === 'object') {
                                if (typeof value.articleBody === 'string') bodies.push(value.articleBody.length);
                                Object.values(value).forEach(visit);
                            }
                        };
                        document.querySelectorAll('script[type="application/ld+json"]').forEach(script => {
                            try { visit(JSON.parse(script.textContent || 'null')); } catch (_error) {}
                        });
                        return Math.max(0, ...bodies);
                    }"""))
                except Exception:
                    schema_body_length = 0

            stable_rounds = 0
            growth_text_length = 0
            best_paragraph_count = 0
            best_social_count = 0
            best_media_count = 0
            metrics = {}
            for _ in range(1 if initial_document is not None else (80 if article_mode else 30)):
                ensure_not_cancelled()
                metrics = page.evaluate(r"""() => {
                    const path = location.pathname.replace(/\/+$/, '');
                    const score = node => {
                        const textLength = (node.innerText || '').replace(/\s+/g, ' ').trim().length;
                        return textLength + (node.querySelectorAll('p').length * 1000);
                    };
                    const specificity = node => node.matches('article, [itemtype*="Article" i]') ? 2 : 1;
                    const currentMatches = Array.from(document.querySelectorAll('[data-url]')).filter(node => {
                        try {
                            return new URL(node.getAttribute('data-url'), location.href).pathname.replace(/\/+$/, '') === path;
                        } catch (_error) {
                            return false;
                        }
                    });
                    const current = currentMatches.sort((a, b) => score(b) - score(a))[0];
                    const articleCandidates = Array.from(document.querySelectorAll(
                        'article, [itemtype*="Article" i], main, [role="main"]'
                    )).filter(node => node.querySelectorAll('p').length >= 3);
                    const nested = current
                        ? articleCandidates.filter(node => node === current || current.contains(node))
                        : [];
                    const enclosing = current
                        ? articleCandidates.filter(node => node !== current && node.contains(current))
                        : [];
                    const root = (
                        nested.sort((a, b) => specificity(b) - specificity(a) || score(b) - score(a))[0] ||
                        (current && current.querySelectorAll('p').length >= 3 ? current : null) ||
                        enclosing.sort((a, b) => score(a) - score(b))[0] ||
                        articleCandidates.sort((a, b) => score(b) - score(a))[0]
                    );
                    const distinctStories = Array.from(document.querySelectorAll('[data-url]')).filter(node => {
                        try {
                            const otherPath = new URL(node.getAttribute('data-url'), location.href).pathname.replace(/\/+$/, '');
                            if (!otherPath || otherPath === path) return false;
                            const identity = `${node.id || ''} ${node.className || ''}`.toLowerCase();
                            const bounds = node.getBoundingClientRect();
                            return /article|story|detail|perpetual|pertual|scroll/.test(identity) &&
                                bounds.bottom > 0 && bounds.top <= window.innerHeight * 0.85;
                        } catch (_error) {
                            return false;
                        }
                    });
                    const rootBounds = root?.getBoundingClientRect();
                    const prose = Array.from(root?.querySelectorAll('p') || [])
                        .filter(node => (node.innerText || '').replace(/\s+/g, ' ').trim().length >= 40);
                    const lastProseBounds = prose.at(-1)?.getBoundingClientRect();
                    return {
                        textLength: (root?.innerText || '').replace(/\s+/g, ' ').trim().length,
                        paragraphCount: root?.querySelectorAll('p').length || 0,
                        socialCount: root?.querySelectorAll(
                            'a[href*="/status/"], [data-tweet-id], [data-instgrm-permalink], '
                            + 'a[href*="instagram.com/p/"], a[href*="instagram.com/reel/"], '
                            + 'a[href*="instagram.com/reels/"], a[href*="instagram.com/tv/"]'
                        ).length || 0,
                        mediaCount: root?.querySelectorAll('img, picture, video, blockquote, iframe').length || 0,
                        scrollY: Math.round(window.scrollY),
                        scrollHeight: document.documentElement.scrollHeight,
                        viewport: window.innerHeight,
                        rootTag: root?.tagName || '',
                        rootId: root?.id || '',
                        rootClass: typeof root?.className === 'string' ? root.className.slice(0, 160) : '',
                        rootEndReached: Boolean(rootBounds && rootBounds.bottom <= window.innerHeight * 0.92),
                        proseEndReached: Boolean(lastProseBounds && lastProseBounds.bottom <= window.innerHeight * 0.92),
                        reachedNextStory: distinctStories.length > 0
                    };
                }""")
                text_length = int(metrics.get("textLength") or 0)
                paragraph_count = int(metrics.get("paragraphCount") or 0)
                social_count = int(metrics.get("socialCount") or 0)
                media_count = int(metrics.get("mediaCount") or 0)
                meaningful_growth = (
                    text_length >= growth_text_length + 80
                    or paragraph_count > best_paragraph_count
                    or social_count > best_social_count
                    or media_count > best_media_count
                )
                if meaningful_growth:
                    stable_rounds = 0
                    growth_text_length = max(growth_text_length, text_length)
                    best_paragraph_count = max(best_paragraph_count, paragraph_count)
                    best_social_count = max(best_social_count, social_count)
                    best_media_count = max(best_media_count, media_count)
                else:
                    stable_rounds += 1
                schema_covered = (
                    schema_body_length <= 0
                    or text_length >= int(schema_body_length * 0.78)
                )
                viewport = max(1, int(metrics.get("viewport") or 1))
                scrolled_enough = int(metrics.get("scrollY") or 0) >= viewport * 3
                at_bottom = (
                    int(metrics.get("scrollY") or 0) + viewport
                    >= int(metrics.get("scrollHeight") or 0) - 8
                )
                reached_content_end = (
                    metrics.get("reachedNextStory")
                    or metrics.get("rootEndReached")
                    or metrics.get("proseEndReached")
                )
                if article_mode and reached_content_end and schema_covered and stable_rounds >= 4:
                    break
                if article_mode and schema_covered and scrolled_enough and stable_rounds >= 8:
                    break
                if at_bottom and stable_rounds >= (6 if article_mode else 2):
                    break
                if article_mode and reached_content_end:
                    page.wait_for_timeout(450)
                    continue
                page.evaluate("window.scrollBy(0, Math.max(320, window.innerHeight * 0.72))")
                page.wait_for_timeout(450 if article_mode else 250)
            if article_mode:
                logger.debug(
                    f"Download ({worker.id}) Article loading settled: "
                    f"text={int(metrics.get('textLength') or 0)}, "
                    f"paragraphs={int(metrics.get('paragraphCount') or 0)}, "
                    f"social={int(metrics.get('socialCount') or 0)}, "
                    f"schema={schema_body_length}, stable={stable_rounds}, "
                    f"root={metrics.get('rootTag') or '?'}#{metrics.get('rootId') or ''}."
                )
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(750)
            ensure_not_cancelled()
            if article_mode:
                ui_colors = worker.config.get("colors", {}).get("ui", {})
                general = worker.config.get("general", {})
                cleanup_options = {
                    "darkMode": bool(worker.config.get("general", {}).get("article_dark_mode", False)),
                    "embedSocial": True,
                    "includeComments": bool(general.get("article_include_comments", False)),
                    "commentLimit": max(1, min(99, int(general.get("article_comment_limit", 5)))),
                    "sourceUrl": worker.link,
                    "windowBackground": ui_colors.get("window_background", "#202020"),
                    "panelBackground": ui_colors.get("panel_background", "#1e1e1e"),
                    "text": ui_colors.get("text", "#ffffff"),
                    "accent": ui_colors.get("button_hover", "#911bff"),
                    "border": ui_colors.get("border", "#303030"),
                }
                cleanup_result = page.evaluate(_ARTICLE_CLEANUP_SCRIPT, cleanup_options)
                if not isinstance(cleanup_result, dict) or not cleanup_result.get("cleaned"):
                    raise ValueError("rendered page did not expose an article container")
                if int(cleanup_result.get("textLength") or 0) < 500 or (
                    int(cleanup_result.get("paragraphCount") or 0) < 3
                    and int(cleanup_result.get("contentBlockCount") or 0) < 8
                ):
                    raise ValueError("rendered article cleanup produced incomplete content")
                if int(cleanup_result.get("clippedProseCount") or 0) > 0:
                    raise ValueError("rendered article cleanup retained clipped prose")
                if (
                    schema_body_length > 0
                    and int(cleanup_result.get("textLength") or 0) < int(schema_body_length * 0.72)
                ):
                    raise ValueError("rendered article cleanup truncated structured article content")
                if not cleanup_options["includeComments"]:
                    logger.info("Article download: comment section ignored as per options.")
                elif cleanup_result.get("commentsIncluded"):
                    if cookie_header:
                        logger.info("Article download: launch cookies were used to retrieve the comment section.")
                    parent_count = int(cleanup_result.get("parentCommentsIncluded") or 0)
                    reply_count = int(cleanup_result.get("repliesIncluded") or 0)
                    if parent_count:
                        logger.info(
                            "Article download: comment section included: "
                            f"{parent_count} parent comment(s), {reply_count} reply/replies."
                        )
                    else:
                        logger.info("Article download: comment section included.")
                elif cleanup_result.get("commentsRequireLogin"):
                    if cookie_header:
                        logger.info(
                            "Article download: launch cookies were used, but the comment section still "
                            "requires login; ignoring."
                        )
                    else:
                        logger.info("Article download: comment section requires login; ignoring.")
                else:
                    logger.info("Article download: no accessible comment section found; ignoring.")
                social_embeds = []
                for value in cleanup_result.get("socialEmbeds", []):
                    if not isinstance(value, dict):
                        continue
                    embed = SocialEmbed(
                        provider=str(value.get("provider") or "").strip().lower(),
                        url=str(value.get("url") or "").strip(),
                    )
                    if embed.provider and embed.url and embed not in social_embeds:
                        social_embeds.append(embed)
            else:
                social_embeds = []
            return page.content(), social_embeds
        finally:
            browser.close()


def looks_like_document_page(worker) -> bool:
    try:
        document = _fetch_direct(worker)
    except Exception:
        return False
    lowered = document.lower()
    article_markers = (
        '"@type":"article"',
        '"@type": "article"',
        '"@type":"newsarticle"',
        '"@type": "newsarticle"',
        "articlebody",
        "<article",
    )
    paragraph_count = len(re.findall(r"<p(?:\s|>)", lowered))
    return (
        paragraph_count >= 5
        and any(marker in lowered for marker in article_markers)
    )


def save_webpage(
    worker,
    logger: logging.Logger,
    *,
    prefer_rendered: bool = False,
    article_mode: bool = False,
    javascript_disabled_only: bool = False,
    product_mode: bool = False,
) -> bool:
    from downloaders.product_page import is_bambu_store_url

    logger.info(f"Download ({worker.id}) Retrying as webpage. Retrieving HTML...")
    worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u23f3"), (TreeColumn.PROGRESS, "5%")])
    try:
        social_embeds: list[SocialEmbed] = []
        initial_render_document = None
        if product_mode and is_bambu_store_url(worker.link):
            logger.info(
                f"Download ({worker.id}) Bambu Lab Store detected; retrieving once with "
                "Cloudflare-compatible browser impersonation before isolated rendering."
            )
            initial_render_document = _fetch_direct(worker)
        elif article_mode and not product_mode and _prefer_direct_article_fetch(worker.link):
            try:
                logger.info(
                    f"Download ({worker.id}) Structured technical page detected; "
                    "retrieving its document before browser rendering."
                )
                initial_render_document = _fetch_direct(worker)
            except Exception as direct_error:
                logger.debug(
                    f"Download ({worker.id}) Direct technical-page retrieval detail: "
                    f"{direct_error!r}"
                )
        if prefer_rendered or article_mode:
            try:
                if javascript_disabled_only:
                    logger.info(
                        f"Download ({worker.id}) Final webpage fallback: loading in headless Chromium "
                        "with JavaScript disabled..."
                    )
                else:
                    page_kind = "product/storefront" if product_mode else "authenticated article"
                    logger.info(f"Download ({worker.id}) Rendering {page_kind} page...")
                document, social_embeds = _fetch_rendered(
                    worker,
                    logger,
                    article_mode=article_mode,
                    javascript_enabled=not javascript_disabled_only,
                    initial_document=initial_render_document,
                    product_mode=product_mode,
                )
            except (ArticleAuthenticationRequired, WebpageAccessBlocked):
                raise
            except Exception as rendered_error:
                if getattr(worker, "_stop", False):
                    raise
                logger.debug(f"Download ({worker.id}) Browser rendering detail: {rendered_error!r}")
                if product_mode:
                    logger.info(
                        f"Download ({worker.id}) Initial product page was incomplete; refreshing once."
                    )
                    document, social_embeds = _fetch_rendered(
                        worker,
                        logger,
                        javascript_enabled=True,
                        refresh_once=True,
                        product_mode=True,
                    )
                elif article_mode:
                    if javascript_disabled_only:
                        logger.error(
                            f"Download ({worker.id}) JavaScript-disabled article rendering failed; "
                            "raw webpage response rejected to avoid an incomplete archive."
                        )
                        raise
                    try:
                        logger.info(
                            f"Download ({worker.id}) Initial article response was incomplete; "
                            "refreshing once before fallback."
                        )
                        document, social_embeds = _fetch_rendered(
                            worker,
                            logger,
                            article_mode=True,
                            javascript_enabled=True,
                            refresh_once=True,
                        )
                    except WebpageAccessBlocked:
                        raise
                    except Exception as refreshed_error:
                        if getattr(worker, "_stop", False):
                            raise
                        logger.debug(
                            f"Download ({worker.id}) Refreshed browser rendering detail: "
                            f"{refreshed_error!r}"
                        )
                        logger.info(
                            f"Download ({worker.id}) Refreshed article was unusable; retrying in "
                            "headless Chromium with JavaScript disabled."
                        )
                        document, social_embeds = _fetch_rendered(
                            worker,
                            logger,
                            article_mode=True,
                            javascript_enabled=False,
                        )
                else:
                    logger.info(f"Download ({worker.id}) Browser rendering failed; using direct webpage response.")
                    document = _fetch_direct(worker)
                    social_embeds = canonical_social_embeds(document)
        else:
            try:
                document = _fetch_direct(worker)
            except Exception as direct_error:
                logger.info(f"Download ({worker.id}) Direct webpage retrieval failed; rendering with browser engine.")
                logger.debug(f"Download ({worker.id}) Direct webpage retrieval detail: {direct_error!r}")
                document, social_embeds = _fetch_rendered(worker, logger, article_mode=article_mode)

        if not document or len(document.strip()) < 100:
            raise ValueError("retrieved webpage was empty")
        if getattr(worker, "_stop", False):
            raise RuntimeError("User cancelled download.")
        canonical_url = _canonical_webpage_identity(document, worker.link)
        title = _page_title(document, worker.link)
        output_directory = Path(worker.path).expanduser()
        output_directory.mkdir(parents=True, exist_ok=True)
        existing_output = _find_existing_webpage(
            output_directory,
            canonical_url,
            title,
        )
        if existing_output:
            _mark_existing_webpage(worker, existing_output, logger)
            return True
        social_capture_complete = 'name="rbd-social-capture-complete"' in document
        if not social_embeds and not social_capture_complete:
            social_embeds = canonical_social_embeds(document)
        general = worker.config.get("general", {})
        embed_social = _article_social_enabled(general, "embed")
        download_social = _article_social_enabled(general, "download")
        successful_social_posts: list[dict] = []
        embed_providers = None if embed_social else {"youtube"}
        if social_embeds and (embed_social or any(embed.provider == "youtube" for embed in social_embeds)):
            document, successful_social_posts = embed_social_media(
                worker,
                document,
                social_embeds,
                logger,
                providers=embed_providers,
            )
        else:
            document = SOCIAL_PLACEHOLDER_RE.sub("", document)
        if social_embeds and download_social:
            if successful_social_posts:
                save_social_media_separately(worker, successful_social_posts, logger)
            successful_embeds = {
                post.get("embed")
                for post in successful_social_posts
                if isinstance(post.get("embed"), SocialEmbed)
            }
            unresolved_urls = [
                embed.url
                for embed in social_embeds
                if embed not in successful_embeds and embed.provider != "youtube"
            ]
            if unresolved_urls:
                worker.signals.article_media_requested.emit(unresolved_urls, worker.path, worker.id)
                logger.info(
                    f"Download ({worker.id}) Queued {len(unresolved_urls)} unresolved embedded social media link(s) separately."
                )
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "40%")])
        logger.info(f"Download ({worker.id}) Creating self-contained offline webpage...")
        document, fetched, failed = _offline_document(worker, document, logger)
        document = _embed_webpage_identity(document, canonical_url)
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "90%")])
        limit = max(25, min(180, int(worker.config.get("general", {}).get("filename_character_limit", 100))))
        if len(title) > limit:
            title = title[: max(1, limit - 3)].rstrip() + "..."
        date_text = datetime.date.today().strftime("%Y-%m-%d")
        document_bytes = document.encode("utf-8")
        with _WEBPAGE_WRITE_LOCK:
            existing_output = _find_existing_webpage(
                output_directory,
                canonical_url,
                title,
            )
            if existing_output:
                _mark_existing_webpage(worker, existing_output, logger)
                return True
            output = get_unique_path(output_directory, f"{title} - {date_text}.html")
            if (
                len(document_bytes) > _ARTICLE_OVERSIZE_BYTES
                and not general.get("suppress_article_oversize_warning", False)
            ):
                worker.signals.article_oversize.emit(str(output), len(document_bytes))
            try:
                output.write_bytes(document_bytes)
            except FileNotFoundError:
                fallback_name = sanitize_filename_core(
                    Path(urlsplit(worker.link).path.rstrip("/")).name,
                    fallback="webpage",
                )
                output = get_unique_path(output_directory, f"{fallback_name} - {date_text}.html")
                logger.warning(
                    f"Download ({worker.id}) Preferred webpage filename could not be created; "
                    f"retrying as {output.name}."
                )
                output.write_bytes(document_bytes)
        worker._created_files.append(output)
        worker._last_saved_path = output
        worker.signals.progress.emit(worker.item, [
            (TreeColumn.PROGRESS, "100%"),
            (TreeColumn.STATUS, "\u2705"),
            (ItemRoles.SavedFilesRole, [str(output)]),
        ])
        logger.info(f"Download ({worker.id}) Offline webpage saved with {fetched} embedded asset(s): {output.name}")
        if failed:
            logger.warning(f"Download ({worker.id}) {failed} webpage asset(s) unavailable; external access remains blocked.")
        return True
    except WebpageAccessBlocked as exc:
        worker._record_terminal_source_failure(str(exc), repr(exc))
        return False
    except ArticleAuthenticationRequired as exc:
        logger.warning(
            f"Download ({worker.id}) Full article requires an authenticated browser session. "
            "Requesting browser cookies."
        )
        if worker._request_cookie_import("Article publisher"):
            return False
        worker._had_error = True
        worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u274c")])
        logger.error(
            f"Download ({worker.id}) Article authentication failed after cookie import: {exc}"
        )
        return False
    except Exception as exc:
        worker._had_error = True
        worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u274c")])
        logger.debug(f"Download ({worker.id}) Webpage save traceback.", exc_info=True)
        logger.error(f"Download ({worker.id}) Webpage save failed: {exc!r}")
        return False
