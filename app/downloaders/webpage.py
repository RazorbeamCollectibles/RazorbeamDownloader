from __future__ import annotations

import datetime
import base64
import html
import logging
import mimetypes
import re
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
from http_client import add_browser_cookie_header, browser_cookie_header, chrome_html_headers, chrome_session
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
_ARTICLE_OVERSIZE_BYTES = 50_000_000
_CSP = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline' data:; "
    "font-src data:; media-src data:; frame-src 'none'; connect-src 'none'; "
    "script-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
)


_ARTICLE_PUBLISHER_HOSTS = (
    "404media.co",
    "abcnews.go.com",
    "aljazeera.com",
    "apnews.com",
    "arstechnica.com",
    "axios.com",
    "bbc.com",
    "bbc.co.uk",
    "bloomberg.com",
    "bostonglobe.com",
    "businessinsider.com",
    "cbc.ca",
    "cbsnews.com",
    "chicagotribune.com",
    "cnbc.com",
    "cnn.com",
    "ctvnews.ca",
    "dailymail.co.uk",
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
    "hindustantimes.com",
    "latimes.com",
    "macleans.ca",
    "marketwatch.com",
    "mashable.com",
    "msnbc.com",
    "nationalpost.com",
    "nbcnews.com",
    "newsweek.com",
    "newyorker.com",
    "npr.org",
    "nymag.com",
    "nytimes.com",
    "politico.com",
    "reuters.com",
    "rollingstone.com",
    "salon.com",
    "slate.com",
    "techcrunch.com",
    "theatlantic.com",
    "thedailybeast.com",
    "theguardian.com",
    "thehill.com",
    "theintercept.com",
    "theverge.com",
    "time.com",
    "torontosun.com",
    "thestar.com",
    "usatoday.com",
    "vanityfair.com",
    "variety.com",
    "vice.com",
    "washingtonpost.com",
    "wired.com",
    "wsj.com",
    "news.yahoo.com",
)


class ArticleAuthenticationRequired(RuntimeError):
    """Raised when a publisher returns only its sign-in/subscription gate."""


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


def _page_title(document: str, url: str) -> str:
    match = _TITLE_RE.search(document or "")
    if match:
        title = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
        if title:
            return sanitize_filename_core(title, fallback="webpage")
    host = (urlsplit(url).hostname or "webpage").removeprefix("www.")
    path_name = Path(urlsplit(url).path.rstrip("/")).name
    return sanitize_filename_core(path_name or host, fallback="webpage")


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

    def data_uri(reference: str, base_url: str) -> str | None:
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

    document = _SCRIPT_RE.sub("", document)
    document = _FRAME_RE.sub("", document)
    document = _BASE_RE.sub("", document)
    document = _META_REFRESH_RE.sub("", document)
    document = _NETWORK_LINK_RE.sub("", document)
    document = _STYLESHEET_RE.sub(replace_stylesheet, document)
    document = _STYLE_RE.sub(lambda match: f"<style>{inline_css(match.group(1), worker.link)}</style>", document)

    def replace_media(match: re.Match) -> str:
        tag = match.group(0)
        source = _attribute(tag, "src") or _attribute(tag, "data-src") or _best_srcset(_attribute(tag, "srcset"))
        embedded = data_uri(source, worker.link)
        if embedded:
            tag = _set_attribute(tag, "src", embedded)
        else:
            tag = _remove_attribute(tag, "src")
        for name in ("srcset", "data-src", "data-lazy-src", "data-original"):
            tag = _remove_attribute(tag, name)
        poster = _attribute(tag, "poster")
        if poster:
            embedded_poster = data_uri(poster, worker.link)
            tag = _set_attribute(tag, "poster", embedded_poster) if embedded_poster else _remove_attribute(tag, "poster")
        return tag

    document = _MEDIA_TAG_RE.sub(replace_media, document)
    csp = f'<meta http-equiv="Content-Security-Policy" content="{html.escape(_CSP, quote=True)}">'
    if _HEAD_RE.search(document):
        document = _HEAD_RE.sub(lambda match: match.group(0) + csp, document, count=1)
    else:
        document = csp + document
    return document, fetched, failed


def _fetch_direct(worker) -> str:
    headers = chrome_html_headers()
    add_browser_cookie_header(
        headers,
        worker.config,
        worker.link,
        worker_id=worker.id,
        purpose="webpage archive",
    )
    response = chrome_session().get(worker.link, headers=headers, timeout=45, allow_redirects=True)
    response.raise_for_status()
    content_type = str(response.headers.get("content-type") or "").lower()
    if "html" not in content_type and not str(response.text or "").lstrip().lower().startswith(("<!doctype html", "<html")):
        raise ValueError(f"server returned {content_type or 'non-HTML content'}")
    return response.text


_ARTICLE_CLEANUP_SCRIPT = r"""
options => {
    const host = location.hostname.replace(/^www\./i, '').toLowerCase();
    const brandNames = {
        'thestar.com': 'TORONTO STAR',
        'torontosun.com': 'TORONTO SUN'
    };
    const siteName = brandNames[host] || (
        document.querySelector('meta[property="og:site_name"]')?.content ||
        document.querySelector('meta[name="application-name"]')?.content ||
        host
    ).trim();
    const brandColors = {
        'thestar.com': '#0065a8',
        'torontosun.com': '#d71920'
    };
    const themeColor = document.querySelector('meta[name="theme-color"]')?.content;
    const brandColor = brandColors[host] || themeColor || options.accent;
    const articleCandidates = Array.from(document.querySelectorAll(
        'article, [itemtype*="Article" i]'
    ));
    const viableArticles = articleCandidates.filter(node => node.querySelectorAll('p').length >= 3);
    const candidates = viableArticles.length
        ? viableArticles
        : Array.from(document.querySelectorAll('main, [role="main"]'));
    const score = node => {
        const textLength = (node.innerText || '').replace(/\s+/g, ' ').trim().length;
        const paragraphs = node.querySelectorAll('p').length;
        return textLength + (paragraphs * 1000);
    };
    const specificity = node => node.matches('article, [itemtype*="Article" i]') ? 2 : 1;
    const currentPath = location.pathname.replace(/\/+$/, '');
    const currentStoryCandidates = Array.from(document.querySelectorAll('[data-url]')).filter(node => {
        try {
            return new URL(node.getAttribute('data-url'), location.href).pathname.replace(/\/+$/, '') === currentPath;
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
        (currentStory && currentStory.querySelectorAll('p').length >= 3 ? currentStory : null) ||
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
                + 'a[href*="kkinstagram.com/reels/"], a[href*="kkinstagram.com/tv/"]'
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
        return null;
    };
    Array.from(article.querySelectorAll(
        '[data-twitter-src], [data-tweet-id], blockquote.twitter-tweet, iframe[src*="platform.twitter.com"], '
        + 'a[href*="x.com/"][href*="/status/"], a[href*="twitter.com/"][href*="/status/"], '
        + '[data-instgrm-permalink], [data-instagram-permalink], blockquote.instagram-media, '
        + 'iframe[src*="instagram.com/p/"], iframe[src*="instagram.com/reel/"], iframe[src*="instagram.com/tv/"], '
        + 'a[href*="instagram.com/p/"], a[href*="instagram.com/reel/"], a[href*="instagram.com/reels/"], a[href*="instagram.com/tv/"], '
        + 'a[href*="kkinstagram.com/p/"], a[href*="kkinstagram.com/reel/"], a[href*="kkinstagram.com/reels/"], a[href*="kkinstagram.com/tv/"]'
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
            : '.instagram-media, [data-instgrm-permalink], [data-instagram-permalink], [class*="instagramEmbed" i], [class*="instagram-embed" i]';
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

    const clone = article.cloneNode(true);
    Array.from(clone.querySelectorAll('[data-url]')).forEach(node => {
        let nodePath = '';
        try {
            nodePath = new URL(node.getAttribute('data-url'), location.href).pathname.replace(/\/+$/, '');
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
        'nav', 'aside', 'footer',
        '.nextStory', '[class*="tbl-read-more" i]',
        '[role="navigation"]', '[role="dialog"]', '[aria-modal="true"]',
        '[class~="advertisement"]', '[class~="advert"]', '[class~="ad"]',
        '[class~="paywall"]', '[class~="modal"]', '[class~="overlay"]',
        '[data-testid*="advert" i]', '[data-testid*="paywall" i]',
        '[id="newsletter" i]', '[class~="newsletter"]', '[data-testid*="newsletter" i]',
        '[id*="newsletter" i]', '[class*="newsletter" i]',
        '[id*="mailing-list" i]', '[class*="mailing-list" i]',
        '[id="subscribe" i]', '[class~="subscribe"]', '[data-testid*="subscribe" i]',
        '[aria-label^="subscribe" i]',
        '[id*="recommend" i]', '[class*="recommend" i]',
        '[id*="related" i]', '[class*="related" i]',
        '[id*="social-share" i]', '[class*="social-share" i]',
        '[id*="share-tools" i]', '[class*="share-tools" i]',
        '[data-testid*="share" i]', '[aria-label*="share" i]',
        '[id*="comment" i]', '[class~="comments"]', '[class~="comment-count"]',
        '[data-testid*="comment" i]', '[aria-label*="comment" i]',
        'a[href*="#comment" i]', 'a[href*="/comments" i]',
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

    const controlText = /^(?:you are the owner of this article|you have permission to edit this article|edit article|add new article|edit|log in|sign in|subscribe|subscription|show comments?|view comments?|join the conversation|share(?: this article)?)$/i;
    const continuationText = /^(?:article|story|content) continues below$/i;
    const promotionalText = /^(?:recommended videos?|read more|more from .+|you may also like|trending|most read|most viewed|popular)$/i;
    const preferredSourceText = /^see more .+ on google\b/i;
    const accessPromptText = /^(?:this content is reserved for subscribers only|subscribe to unlock more articles|register\s*\/\s*sign in to unlock more articles|this article is free to read register to unlock\.?)$/i;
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
            (accessBlock || node).remove();
        } else if (continuationText.test(ownText) || promotionalText.test(ownText)) {
            const container = node.closest(
                '[class*="wrapper" i], [class*="container" i], [class*="module" i], [class*="widget" i], [class*="advert" i], [class~="ad"], aside, section'
            );
            (container || node).remove();
        } else if (controlText.test(ownText)) {
            node.remove();
        }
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

    document.querySelectorAll('header, nav, aside, footer, [role="banner"], [role="navigation"], [role="dialog"]')
        .forEach(node => node.remove());
    document.body.replaceChildren(clone);
    document.body.removeAttribute('class');
    document.body.removeAttribute('style');
    clone.id = 'rbd-offline-article';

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
    masthead.style.backgroundColor = brandColor;
    document.body.prepend(masthead);
    if (options.darkMode) document.body.classList.add('rbd-dark-article');

    const style = document.createElement('style');
    style.textContent = `
        html { min-height: 100%; }
        body { margin: 0 auto !important; min-height: 100%; }
        #rbd-offline-masthead {
            box-sizing: border-box;
            width: 100%;
            padding: 18px max(24px, calc((100% - 1060px) / 2));
            color: #fff !important;
            font: 700 26px/1.1 Arial, Helvetica, sans-serif;
            letter-spacing: 0;
        }
        #rbd-offline-article,
        #rbd-offline-article .rbd-prose-path {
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
        }
        #rbd-offline-article :is(div, section).rbd-prose-path:not([hidden]):not(.hidden) {
            display: block !important;
            position: static !important;
        }
        #rbd-offline-article img,
        #rbd-offline-article video,
        #rbd-offline-article figure { max-width: 100% !important; height: auto !important; }
        #rbd-offline-article .rbd-social-card,
        #rbd-offline-article .rbd-social-media-group {
            box-sizing: border-box;
            width: min(100%, 550px) !important;
            max-width: 550px !important;
            min-height: 0 !important;
            margin: 28px auto !important;
            float: none !important;
            position: relative !important;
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
        body.rbd-dark-article #rbd-offline-article :where(h1, h2, h3, h4, h5, h6, p, li, span, div, figcaption, time, address, blockquote) {
            color: ${options.text} !important;
        }
        body.rbd-dark-article #rbd-offline-article a { color: ${options.accent} !important; }
        body.rbd-dark-article #rbd-offline-article hr { border-color: ${options.border} !important; }
    `;
    document.head.appendChild(style);
    const clippedProseCount = [clone, ...clone.querySelectorAll('.rbd-prose-path')]
        .filter(node => {
            const computed = getComputedStyle(node);
            return ['hidden', 'clip'].includes(computed.overflowY) &&
                node.scrollHeight > node.clientHeight + 2;
        }).length;
    return {
        cleaned: true,
        socialEmbeds,
        textLength: (clone.innerText || '').replace(/\s+/g, ' ').trim().length,
        paragraphCount: clone.querySelectorAll('p').length,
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
) -> tuple[str, list[SocialEmbed]]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            context = browser.new_context(
                user_agent=chrome_html_headers()["User-Agent"],
                java_script_enabled=javascript_enabled,
            )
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
            page.goto(worker.link, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            if article_mode and article_authentication_required(page.content()):
                raise ArticleAuthenticationRequired(
                    "publisher returned an authentication/subscription gate instead of article content"
                )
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
            for _ in range(80 if article_mode else 30):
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
            if article_mode:
                ui_colors = worker.config.get("colors", {}).get("ui", {})
                general = worker.config.get("general", {})
                cleanup_options = {
                    "darkMode": bool(worker.config.get("general", {}).get("article_dark_mode", False)),
                    "embedSocial": _article_social_enabled(general, "embed"),
                    "windowBackground": ui_colors.get("window_background", "#202020"),
                    "panelBackground": ui_colors.get("panel_background", "#1e1e1e"),
                    "text": ui_colors.get("text", "#ffffff"),
                    "accent": ui_colors.get("button_hover", "#911bff"),
                    "border": ui_colors.get("border", "#303030"),
                }
                cleanup_result = page.evaluate(_ARTICLE_CLEANUP_SCRIPT, cleanup_options)
                if not isinstance(cleanup_result, dict) or not cleanup_result.get("cleaned"):
                    raise ValueError("rendered page did not expose an article container")
                if (
                    int(cleanup_result.get("textLength") or 0) < 500
                    or int(cleanup_result.get("paragraphCount") or 0) < 3
                ):
                    raise ValueError("rendered article cleanup produced incomplete content")
                if int(cleanup_result.get("clippedProseCount") or 0) > 0:
                    raise ValueError("rendered article cleanup retained clipped prose")
                if (
                    schema_body_length > 0
                    and int(cleanup_result.get("textLength") or 0) < int(schema_body_length * 0.72)
                ):
                    raise ValueError("rendered article cleanup truncated structured article content")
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
    media_markers = ("<video", ".m3u8", "og:video", "jwplayer", "dplayer", "artplayer")
    paragraph_count = len(re.findall(r"<p(?:\s|>)", lowered))
    return (
        paragraph_count >= 5
        and any(marker in lowered for marker in article_markers)
        and not any(marker in lowered for marker in media_markers)
    )


def save_webpage(
    worker,
    logger: logging.Logger,
    *,
    prefer_rendered: bool = False,
    article_mode: bool = False,
    javascript_disabled_only: bool = False,
) -> bool:
    logger.info(f"Download ({worker.id}) Retrying as webpage. Retrieving HTML...")
    worker.signals.progress.emit(worker.item, [(TreeColumn.STATUS, "\u23f3"), (TreeColumn.PROGRESS, "5%")])
    try:
        social_embeds: list[SocialEmbed] = []
        if prefer_rendered or article_mode:
            try:
                if javascript_disabled_only:
                    logger.info(
                        f"Download ({worker.id}) Final webpage fallback: loading in headless Chromium "
                        "with JavaScript disabled..."
                    )
                else:
                    logger.info(f"Download ({worker.id}) Rendering authenticated article page...")
                document, social_embeds = _fetch_rendered(
                    worker,
                    logger,
                    article_mode=article_mode,
                    javascript_enabled=not javascript_disabled_only,
                )
            except ArticleAuthenticationRequired:
                raise
            except Exception as rendered_error:
                logger.debug(f"Download ({worker.id}) Browser rendering detail: {rendered_error!r}")
                if article_mode:
                    if javascript_disabled_only:
                        logger.error(
                            f"Download ({worker.id}) JavaScript-disabled article rendering failed; "
                            "raw webpage response rejected to avoid an incomplete archive."
                        )
                        raise
                    logger.info(
                        f"Download ({worker.id}) Rendered article was unusable; retrying in headless "
                        "Chromium with JavaScript disabled."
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
        if not social_embeds:
            social_embeds = canonical_social_embeds(document)
        general = worker.config.get("general", {})
        embed_social = _article_social_enabled(general, "embed")
        download_social = _article_social_enabled(general, "download")
        successful_social_posts: list[dict] = []
        if social_embeds and embed_social:
            document, successful_social_posts = embed_social_media(
                worker,
                document,
                social_embeds,
                logger,
            )
        else:
            document = SOCIAL_PLACEHOLDER_RE.sub("", document)
        if social_embeds and download_social:
            if successful_social_posts:
                saved_media = save_social_media_separately(worker, successful_social_posts, logger)
                logger.info(
                    f"Download ({worker.id}) Saved {len(saved_media)} embedded social media file(s) separately."
                )
            successful_embeds = {
                post.get("embed")
                for post in successful_social_posts
                if isinstance(post.get("embed"), SocialEmbed)
            }
            unresolved_urls = [embed.url for embed in social_embeds if embed not in successful_embeds]
            if unresolved_urls:
                worker.signals.article_media_requested.emit(unresolved_urls, worker.path)
                logger.info(
                    f"Download ({worker.id}) Queued {len(unresolved_urls)} unresolved embedded social media link(s) separately."
                )
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "40%")])
        logger.info(f"Download ({worker.id}) Creating self-contained offline webpage...")
        document, fetched, failed = _offline_document(worker, document, logger)
        worker.signals.progress.emit(worker.item, [(TreeColumn.PROGRESS, "90%")])
        title = _page_title(document, worker.link)
        limit = max(25, min(180, int(worker.config.get("general", {}).get("filename_character_limit", 100))))
        if len(title) > limit:
            title = title[: max(1, limit - 3)].rstrip() + "..."
        date_text = datetime.date.today().strftime("%Y-%m-%d")
        output = get_unique_path(Path(worker.path), f"{title} - {date_text}.html")
        document_bytes = document.encode("utf-8")
        if (
            len(document_bytes) > _ARTICLE_OVERSIZE_BYTES
            and not general.get("suppress_article_oversize_warning", False)
        ):
            worker.signals.article_oversize.emit(str(output), len(document_bytes))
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
        logger.error(f"Download ({worker.id}) Webpage save failed: {exc!r}")
        return False
