"""Bounded, polite, SSRF-safe web crawler and HTML metadata extractor."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import urllib.parse
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Awaitable, Callable, Sequence

try:
    import aiohttp
except ImportError:  # pragma: no cover - installed via requirements.txt in deployment
    aiohttp = None  # type: ignore[assignment]

from services.web_finder.categories import ResourceCategory, infer_categories_from_metadata
from services.web_finder.discovery import (
    MAX_XML_BYTES,
    DiscoveredItem,
    DiscoveryParseError,
    extract_same_domain_links,
    normalize_date_string,
    parse_feed_xml,
    parse_sitemap_xml,
)
from services.web_finder.security import (
    CINEBOT_CRAWLER_USER_AGENT,
    DomainRateLimiter,
    RobotsPolicy,
    UnsafeURLError,
    ValidatedDestination,
    canonicalize_url,
    validate_public_url,
)
from services.web_finder.sources import SourceEntry

MAX_HTML_BYTES = 512_000
MAX_SNIPPET_CHARS = 2000
MAX_REDIRECTS = 3
DEFAULT_TIMEOUT_SECONDS = 10.0

ALLOWED_CONTENT_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "application/xml",
        "text/xml",
        "application/rss+xml",
        "application/atom+xml",
        "text/plain",
    }
)

_ANTIBOT_OR_LOGIN_MARKERS = (
    "cf-browser-verification",
    "challenge-platform",
    "g-recaptcha",
    "hcaptcha",
    "verify you are human",
    "please enable cookies",
    "access denied",
)

logger = logging.getLogger("cinebot.web_finder.crawler")


class CrawlError(Exception):
    """Base error for bounded crawler operations."""


class CrawlBlockedError(CrawlError):
    """Raised when robots.txt, login/paywall, anti-bot, or SSRF rules block access."""


class CrawlFetchError(CrawlError):
    """Raised on HTTP timeout, oversize body, or network failure."""


@dataclass(frozen=True)
class RawHttpResponse:
    """Normalized HTTP response returned by a transport or aiohttp."""

    status: int
    headers: dict[str, str]
    body: bytes


TransportFn = Callable[
    [ValidatedDestination, dict[str, str], float, int],
    Awaitable[RawHttpResponse],
]


@dataclass(frozen=True)
class ExtractedPageMetadata:
    """Extracted metadata from a public HTML page (no scripts executed, no full article copy)."""

    title: str
    description: str
    canonical_url: str | None
    published_at: str | None
    keywords: tuple[str, ...]
    snippet: str
    noindex: bool = False
    nofollow: bool = False
    is_login_or_paywall: bool = False


@dataclass(frozen=True)
class CrawledPage:
    """Normalized indexed page record ready for storage."""

    canonical_url: str
    original_url: str
    source_id: str
    source_name: str
    domain: str
    title: str
    description: str
    snippet: str
    categories: tuple[ResourceCategory, ...]
    published_at: str | None
    etag: str | None
    last_modified: str | None
    content_hash: str
    http_status: int


@dataclass(frozen=True)
class CrawlBatchReport:
    """Summary of a single bounded crawl run for a source."""

    source_id: str
    discovered_count: int
    crawled_count: int
    unchanged_count: int
    skipped_count: int
    error_reasons: tuple[str, ...]


class _MetadataHTMLParser(HTMLParser):
    """Extract safe metadata and clean text snippet without executing JavaScript."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.og_title: str = ""
        self.meta_description: str = ""
        self.og_description: str = ""
        self.canonical_href: str = ""
        self.published_at_raw: str = ""
        self.keywords: list[str] = []
        self.robots_directives: set[str] = set()
        self.has_password_input: bool = False
        self.snippet_parts: list[str] = []

        self._in_title = False
        self._skip_depth = 0
        self._snippet_len = 0

    def handle_starttag(self, tag: str, attrs: Sequence[tuple[str, str | None]]) -> None:
        lname = tag.lower()
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}

        if lname in ("script", "style", "noscript", "svg", "template"):
            self._skip_depth += 1
            return

        if lname == "title":
            self._in_title = True
            return

        if lname == "input" and attr_map.get("type", "").lower() == "password":
            self.has_password_input = True
            return

        if lname == "link":
            rel_tokens = set(attr_map.get("rel", "").lower().split())
            if "canonical" in rel_tokens and attr_map.get("href") and not self.canonical_href:
                self.canonical_href = attr_map["href"]
            return

        if lname == "time" and not self.published_at_raw:
            dt_val = attr_map.get("datetime", "")
            if dt_val:
                self.published_at_raw = dt_val
            return

        if lname == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            itemprop = attr_map.get("itemprop", "").lower()
            content = attr_map.get("content", "")
            if not content:
                return

            if name == "description" and not self.meta_description:
                self.meta_description = content
            elif prop == "og:description" and not self.og_description:
                self.og_description = content
            elif prop == "og:title" and not self.og_title:
                self.og_title = content
            elif name == "keywords":
                for kw in content.split(","):
                    cleaned = " ".join(kw.split())
                    if cleaned and cleaned not in self.keywords:
                        self.keywords.append(cleaned)
            elif name == "robots":
                for token in content.lower().replace(",", " ").split():
                    self.robots_directives.add(token)
            elif (
                prop in ("article:published_time", "og:published_time")
                or name in ("pubdate", "publishdate", "date", "dc.date.issued")
                or itemprop in ("datepublished",)
            ) and not self.published_at_raw:
                self.published_at_raw = content

    def handle_endtag(self, tag: str) -> None:
        lname = tag.lower()
        if lname in ("script", "style", "noscript", "svg", "template"):
            if self._skip_depth > 0:
                self._skip_depth -= 1
        elif lname == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._snippet_len < MAX_SNIPPET_CHARS:
            cleaned = " ".join(data.split())
            if cleaned:
                self.snippet_parts.append(cleaned)
                self._snippet_len += len(cleaned) + 1


def extract_page_metadata(html_text: str, *, page_url: str) -> ExtractedPageMetadata:
    """Extract metadata and a bounded relevance snippet from raw HTML."""
    lowered_html = html_text[:8000].lower()
    antibot_hit = any(marker in lowered_html for marker in _ANTIBOT_OR_LOGIN_MARKERS)

    parser = _MetadataHTMLParser()
    parser.feed(html_text)
    parser.close()

    title = " ".join("".join(parser.title_parts).split()) or parser.og_title
    description = parser.meta_description or parser.og_description
    snippet = " ".join(parser.snippet_parts)[:MAX_SNIPPET_CHARS].strip()

    canonical: str | None = None
    if parser.canonical_href:
        resolved = urllib.parse.urljoin(page_url, parser.canonical_href)
        parsed_page = urllib.parse.urlsplit(page_url)
        parsed_canon = urllib.parse.urlsplit(resolved)
        if (
            parsed_canon.scheme.lower() in ("http", "https")
            and (parsed_canon.hostname or "").lower() == (parsed_page.hostname or "").lower()
        ):
            canonical = resolved

    return ExtractedPageMetadata(
        title=title[:300],
        description=description[:600],
        canonical_url=canonical,
        published_at=normalize_date_string(parser.published_at_raw),
        keywords=tuple(parser.keywords[:15]),
        snippet=snippet,
        noindex="noindex" in parser.robots_directives,
        nofollow="nofollow" in parser.robots_directives,
        is_login_or_paywall=antibot_hit or parser.has_password_input,
    )


if aiohttp is not None:
    class _PinnedDNSResolver(aiohttp.abc.AbstractResolver):
        """Pins aiohttp host resolution to pre-validated public IP addresses."""

        def __init__(self, hostname: str, ips: tuple[str, ...]) -> None:
            self._hostname = hostname.lower()
            self._ips = ips

        async def resolve(
            self,
            host: str,
            port: int = 0,
            family: int = 0,
        ) -> list[dict[str, object]]:
            if host.lower() != self._hostname:
                raise UnsafeURLError(f"Unexpected host resolution attempt: {host}")
            results: list[dict[str, object]] = []
            for ip_str in self._ips:
                results.append(
                    {
                        "hostname": host,
                        "host": ip_str,
                        "port": port,
                        "family": 0,
                        "proto": 0,
                        "flags": 0,
                    }
                )
            return results

        async def close(self) -> None:
            return None


async def _default_aiohttp_transport(
    destination: ValidatedDestination,
    headers: dict[str, str],
    timeout_seconds: float,
    max_bytes: int,
) -> RawHttpResponse:
    if aiohttp is None:
        raise CrawlFetchError("aiohttp is not installed in this Python environment.")

    connector = aiohttp.TCPConnector(
        resolver=_PinnedDNSResolver(destination.hostname, destination.resolved_ips)
    )
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        async with session.get(
            destination.url,
            headers=headers,
            allow_redirects=False,
        ) as resp:
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.content.iter_chunked(16_384):
                total += len(chunk)
                if total > max_bytes:
                    raise CrawlFetchError(
                        f"Response exceeded maximum allowed size ({max_bytes} bytes)."
                    )
                chunks.append(chunk)

            normalized_headers = {k.lower(): v for k, v in resp.headers.items()}
            return RawHttpResponse(
                status=resp.status,
                headers=normalized_headers,
                body=b"".join(chunks),
            )


class SafeCrawler:
    """Bounded, SSRF-safe, robots-compliant crawler for approved Web Finder sources."""

    def __init__(
        self,
        *,
        transport: TransportFn | None = None,
        rate_limiter: DomainRateLimiter | None = None,
        robots_policy: RobotsPolicy | None = None,
        resolver: Callable[[str, int], list[str]] | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._transport = transport or _default_aiohttp_transport
        self._rate_limiter = rate_limiter or DomainRateLimiter(default_min_interval=2.0)
        self._robots = robots_policy or RobotsPolicy()
        self._resolver = resolver
        self._timeout_seconds = timeout_seconds

    async def _fetch_with_safe_redirects(
        self,
        url: str,
        *,
        allowed_domains: set[str],
        min_interval: float,
        max_bytes: int,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[str, RawHttpResponse]:
        current_url = url
        headers = {"User-Agent": CINEBOT_CRAWLER_USER_AGENT}
        if extra_headers:
            headers.update(extra_headers)

        for hop in range(MAX_REDIRECTS + 1):
            try:
                destination = await validate_public_url(
                    current_url,
                    allowed_domains=allowed_domains,
                    resolver=self._resolver,
                )
            except UnsafeURLError as exc:
                raise CrawlBlockedError(str(exc)) from exc

            await self._rate_limiter.wait_for_slot(
                destination.hostname,
                min_interval=min_interval,
            )

            try:
                response = await self._transport(
                    destination,
                    headers,
                    self._timeout_seconds,
                    max_bytes,
                )
            except CrawlError:
                raise
            except asyncio.TimeoutError as exc:
                raise CrawlFetchError(f"Request timed out for {current_url}") from exc
            except Exception as exc:
                raise CrawlFetchError(f"Network error fetching {current_url}: {exc}") from exc

            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("location", "").strip()
                if not location:
                    raise CrawlFetchError("Redirect response missing Location header.")
                if hop >= MAX_REDIRECTS:
                    raise CrawlBlockedError("Exceeded maximum redirect limit.")
                current_url = urllib.parse.urljoin(current_url, location)
                continue

            return current_url, response

        raise CrawlBlockedError("Exceeded maximum redirect limit.")

    async def ensure_robots_loaded(self, source: SourceEntry) -> None:
        """Load and cache robots.txt for the source's primary origin."""
        origin = f"https://{source.domain}"
        if self._robots.has_policy(origin):
            return
        robots_url = f"{origin}/robots.txt"
        try:
            _, response = await self._fetch_with_safe_redirects(
                robots_url,
                allowed_domains={source.domain},
                min_interval=1.0,
                max_bytes=128_000,
            )
            text = response.body.decode("utf-8", errors="replace")
            self._robots.set_robots_text(origin, response.status, text)
        except CrawlError as exc:
            logger.warning("Could not load robots.txt for %s: %s", source.domain, exc)
            self._robots.set_robots_text(origin, 503, "")

    async def discover_from_source(
        self,
        source: SourceEntry,
        *,
        max_items: int = 30,
    ) -> tuple[list[DiscoveredItem], list[str]]:
        """Discover candidate URLs from a source's RSS feed and/or XML sitemap."""
        if not source.enabled:
            return [], [f"Source '{source.source_id}' is disabled."]

        await self.ensure_robots_loaded(source)
        discovered: list[DiscoveredItem] = []
        seen_canons: set[str] = set()
        errors: list[str] = []

        def _add_items(items: Sequence[DiscoveredItem]) -> None:
            for item in items:
                canon = canonicalize_url(item.url)
                if canon not in seen_canons:
                    seen_canons.add(canon)
                    discovered.append(item)
                    if len(discovered) >= max_items:
                        break

        if source.rss_url:
            decision = self._robots.check_url(source.rss_url)
            if not decision.allowed:
                errors.append(f"RSS blocked: {decision.reason}")
            else:
                try:
                    final_url, resp = await self._fetch_with_safe_redirects(
                        source.rss_url,
                        allowed_domains={source.domain},
                        min_interval=decision.crawl_delay_seconds or source.crawl_interval_seconds,
                        max_bytes=MAX_XML_BYTES,
                    )
                    if 200 <= resp.status < 300:
                        _add_items(parse_feed_xml(resp.body, base_url=final_url, limit=max_items))
                    else:
                        errors.append(f"RSS fetch returned HTTP {resp.status}.")
                except (CrawlError, DiscoveryParseError) as exc:
                    errors.append(f"RSS error: {exc}")

        if source.sitemap_url and len(discovered) < max_items:
            decision = self._robots.check_url(source.sitemap_url)
            if not decision.allowed:
                errors.append(f"Sitemap blocked: {decision.reason}")
            else:
                try:
                    final_url, resp = await self._fetch_with_safe_redirects(
                        source.sitemap_url,
                        allowed_domains={source.domain},
                        min_interval=decision.crawl_delay_seconds or source.crawl_interval_seconds,
                        max_bytes=MAX_XML_BYTES,
                    )
                    if 200 <= resp.status < 300:
                        parsed = parse_sitemap_xml(
                            resp.body,
                            base_url=final_url,
                            limit=max_items - len(discovered),
                        )
                        _add_items(parsed.items)
                        # Bounded depth-1 child sitemap traversal (max 2 child sitemaps)
                        for child_sm in parsed.child_sitemaps[:2]:
                            if len(discovered) >= max_items:
                                break
                            sm_decision = self._robots.check_url(child_sm)
                            if not sm_decision.allowed:
                                continue
                            c_url, c_resp = await self._fetch_with_safe_redirects(
                                child_sm,
                                allowed_domains={source.domain},
                                min_interval=sm_decision.crawl_delay_seconds or source.crawl_interval_seconds,
                                max_bytes=MAX_XML_BYTES,
                            )
                            if 200 <= c_resp.status < 300:
                                c_parsed = parse_sitemap_xml(
                                    c_resp.body,
                                    base_url=c_url,
                                    limit=max_items - len(discovered),
                                )
                                _add_items(c_parsed.items)
                    else:
                        errors.append(f"Sitemap fetch returned HTTP {resp.status}.")
                except (CrawlError, DiscoveryParseError) as exc:
                    errors.append(f"Sitemap error: {exc}")

        return discovered[:max_items], errors

    async def fetch_and_extract_page(
        self,
        source: SourceEntry,
        item: DiscoveredItem,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        allow_link_discovery: bool = False,
    ) -> tuple[CrawledPage | None, list[DiscoveredItem], str | None]:
        """Fetch one public HTML page safely and extract metadata.

        Returns:
            (crawled_page_or_none, discovered_same_domain_links, skip_reason_or_none)
        """
        if not source.enabled:
            return None, [], f"Source '{source.source_id}' is disabled."

        await self.ensure_robots_loaded(source)
        decision = self._robots.check_url(item.url)
        if not decision.allowed:
            return None, [], decision.reason

        cond_headers: dict[str, str] = {}
        if etag:
            cond_headers["If-None-Match"] = etag
        if last_modified:
            cond_headers["If-Modified-Since"] = last_modified

        delay = decision.crawl_delay_seconds or source.crawl_interval_seconds
        final_url, resp = await self._fetch_with_safe_redirects(
            item.url,
            allowed_domains={source.domain},
            min_interval=delay,
            max_bytes=MAX_HTML_BYTES,
            extra_headers=cond_headers,
        )

        if resp.status == 304:
            return None, [], "unchanged_304"

        if resp.status in (401, 403):
            return None, [], f"Access restricted (HTTP {resp.status}); skipping."
        if resp.status == 429:
            return None, [], "Source rate-limited request (HTTP 429); skipping."
        if not (200 <= resp.status < 300):
            return None, [], f"Unexpected HTTP status {resp.status}."

        content_type = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type and content_type not in ALLOWED_CONTENT_TYPES:
            return None, [], f"Unsupported content-type '{content_type}'."

        html_text = resp.body.decode("utf-8", errors="replace")
        meta = extract_page_metadata(html_text, page_url=final_url)

        if meta.is_login_or_paywall:
            return None, [], "Login wall, paywall, or anti-bot challenge detected; skipping."
        if meta.noindex:
            return None, [], "Page specifies robots noindex; respecting directive."

        chosen_title = meta.title or item.title
        if not chosen_title:
            return None, [], "Page did not provide a usable title."

        chosen_desc = meta.description or item.description
        chosen_canon = canonicalize_url(meta.canonical_url or final_url)
        chosen_pub = meta.published_at or item.published_at

        categories = infer_categories_from_metadata(
            supported_categories=source.categories,
            title=chosen_title,
            url=chosen_canon,
            description=chosen_desc,
            tags=(*item.tags, *meta.keywords),
        )

        hash_input = f"{chosen_title}\n{chosen_desc}\n{meta.snippet}\n{chosen_pub or ''}".encode("utf-8")
        content_hash = hashlib.sha256(hash_input).hexdigest()

        extra_links: list[DiscoveredItem] = []
        if allow_link_discovery and not meta.nofollow:
            extra_links = extract_same_domain_links(
                html_text,
                base_url=final_url,
                allowed_domain=source.domain,
                limit=10,
            )

        page = CrawledPage(
            canonical_url=chosen_canon,
            original_url=final_url,
            source_id=source.source_id,
            source_name=source.name,
            domain=source.domain,
            title=chosen_title,
            description=chosen_desc,
            snippet=meta.snippet,
            categories=categories,
            published_at=chosen_pub,
            etag=resp.headers.get("etag"),
            last_modified=resp.headers.get("last-modified"),
            content_hash=content_hash,
            http_status=resp.status,
        )
        return page, extra_links, None
