from __future__ import annotations

import time
from html.parser import HTMLParser
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import parse_qs, urljoin, urlparse

from http_client import add_browser_cookie_header, chrome_html_headers, chrome_session
from url_rules import profile_collection_rule


class _CollectionLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[str] = []
        self.next_links: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        values = {str(key).casefold(): str(value or "") for key, value in attrs}
        href = values.get("href", "").strip()
        if not href:
            return
        if tag.casefold() == "a":
            self.links.append(href)
        rel = {part.casefold() for part in values.get("rel", "").split()}
        if "next" in rel:
            self.next_links.append(href)


def _matches_item(url: str, rule_host: str, item_parts: tuple[str, ...]) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        first = next((part.casefold() for part in parsed.path.split("/") if part), "")
        return (
            (host == rule_host or host.endswith(f".{rule_host}"))
            and any(
                first == marker or (marker.endswith("-") and first.startswith(marker))
                for marker in item_parts
            )
        )
    except Exception:
        return False


def _matches_pagination(candidate: str, profile_url: str, rule_host: str) -> bool:
    try:
        parsed = urlparse(candidate)
        profile = urlparse(profile_url)
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        query = parse_qs(parsed.query.casefold())
        base_path = profile.path.rstrip("/").casefold()
        candidate_path = parsed.path.rstrip("/").casefold()
        numbered_child = (
            candidate_path.startswith(f"{base_path}/")
            and candidate_path[len(base_path) + 1:].isdigit()
        )
        return (
            (host == rule_host or host.endswith(f".{rule_host}"))
            and (
                numbered_child
                or (
                    candidate_path == base_path
                    and any(key in query for key in ("page", "p"))
                )
            )
        )
    except Exception:
        return False


def _matches_collection_identity(candidate: str, profile_url: str, rule_host: str) -> bool:
    if rule_host != "ebonybaddies.com":
        return True
    profile_parts = [part.casefold() for part in urlparse(profile_url).path.split("/") if part]
    if len(profile_parts) < 2:
        return False
    model_slug = profile_parts[1]
    candidate_path = urlparse(candidate).path.casefold()
    return model_slug in candidate_path


def _retry_delay(response, attempt: int) -> float:
    retry_after = str(getattr(response, "headers", {}).get("Retry-After") or "").strip()
    if retry_after:
        try:
            return min(60.0, max(1.0, float(retry_after)))
        except ValueError:
            try:
                target = parsedate_to_datetime(retry_after)
                if target.tzinfo is None:
                    target = target.replace(tzinfo=timezone.utc)
                return min(60.0, max(1.0, (target - datetime.now(timezone.utc)).total_seconds()))
            except (TypeError, ValueError):
                pass
    return min(30.0, 2.0 ** (attempt + 1))


def _cancelable_sleep(delay: float, cancelled) -> bool:
    deadline = time.monotonic() + max(0.0, delay)
    while time.monotonic() < deadline:
        if cancelled and cancelled():
            return False
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    return not (cancelled and cancelled())


def _get_collection_page(
    session, page_url: str, headers: dict, logger, worker_id: int, cancelled=None
):
    for attempt in range(4):
        if cancelled and cancelled():
            raise RuntimeError("Collection scan cancelled.")
        response = session.get(page_url, headers=headers, timeout=25, allow_redirects=True)
        if response.status_code not in {429, 503}:
            return response
        delay = _retry_delay(response, attempt)
        response.close()
        logger.info(
            f"Download ({worker_id}) Collection page rate-limited; "
            f"waiting {delay:g} seconds before retry {attempt + 1}/3."
        )
        if attempt >= 3:
            break
        if not _cancelable_sleep(delay, cancelled):
            raise RuntimeError("Collection scan cancelled.")
    raise RuntimeError("Collection page remained rate-limited after 3 retries.")


def discover_profile_collection_urls(
    profile_url: str,
    config: dict,
    logger,
    worker_id: int,
    *,
    max_pages: int = 80,
    cancelled=None,
) -> list[str]:
    rule = profile_collection_rule(profile_url)
    if not rule:
        return []
    rule_host, _profile_parts, item_parts = rule
    headers = chrome_html_headers(profile_url)
    add_browser_cookie_header(
        headers,
        config,
        profile_url,
        worker_id=worker_id,
        purpose="profile collection lookup",
    )
    headers["Cache-Control"] = "no-cache"
    pending = [profile_url]
    visited: set[str] = set()
    media: dict[str, None] = {}
    page_number = 0

    with chrome_session() as session:
        while pending and page_number < max_pages:
            if cancelled and cancelled():
                logger.info(f"Download ({worker_id}) Collection scan cancelled.")
                break
            page_url = pending.pop(0)
            canonical = page_url.split("#", 1)[0]
            if canonical in visited:
                continue
            visited.add(canonical)
            page_number += 1
            response = _get_collection_page(
                session, page_url, headers, logger, worker_id, cancelled
            )
            try:
                response.raise_for_status()
                document = response.text
                final_url = str(response.url or page_url)
            finally:
                response.close()

            parser = _CollectionLinkParser()
            parser.feed(document)
            for href in parser.links:
                candidate = urljoin(final_url, href).split("#", 1)[0]
                if _matches_item(candidate, rule_host, item_parts) and _matches_collection_identity(
                    candidate, profile_url, rule_host
                ):
                    media[candidate] = None
                elif (
                    _matches_pagination(candidate, profile_url, rule_host)
                    and candidate not in visited
                    and candidate not in pending
                ):
                    pending.append(candidate)
            for href in parser.next_links:
                candidate = urljoin(final_url, href).split("#", 1)[0]
                if (
                    _matches_pagination(candidate, profile_url, rule_host)
                    and candidate not in visited
                    and candidate not in pending
                ):
                    pending.append(candidate)
            logger.info(
                f"Download ({worker_id}) Profile scan page {page_number}: "
                f"{len(media)} media link(s) found."
            )
            if pending:
                configured_delay = float(
                    config.get("general", {}).get("default_sleep_seconds", 1.25)
                )
                if not _cancelable_sleep(
                    min(5.0, max(0.25, configured_delay)), cancelled
                ):
                    logger.info(f"Download ({worker_id}) Collection scan cancelled.")
                    break

    if len(media) > 25:
        logger.info(
            f"Download ({worker_id}) Collection contains {len(media)} entries; "
            "this exceeds 25 downloads and may take a while."
        )
    return list(media)


def download_kvs_collection(worker, urls: list[str], logger) -> tuple[int, list[str]]:
    original_link = worker.link
    failed = []
    completed = 0
    try:
        for index, url in enumerate(urls, start=1):
            if worker._stop:
                failed.extend(urls[index - 1:])
                break
            logger.info(
                f"Download ({worker.id}) Collection item {index}/{len(urls)}: {url}"
            )
            worker.link = url
            if worker._download_kvs_obfuscated(silent_if_unavailable=True):
                completed += 1
                try:
                    from catalog import capture_worker_info

                    parts = [part for part in urlparse(url).path.split("/") if part]
                    item_id = parts[1] if len(parts) > 1 else url
                    title = parts[-1].replace("-", " ") if parts else item_id
                    capture_worker_info(
                        worker,
                        {
                            "id": item_id,
                            "title": title,
                            "webpage_url": url,
                            "original_url": url,
                        },
                    )
                except Exception:
                    pass
            else:
                failed.append(url)
            if index < len(urls) and worker.sleep_seconds > 0 and not worker._stop:
                if not _cancelable_sleep(worker.sleep_seconds, lambda: worker._stop):
                    failed.extend(urls[index:])
                    break
    finally:
        worker.link = original_link
    return completed, failed
