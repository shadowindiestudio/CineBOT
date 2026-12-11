"""Safe RSS/Atom feed parsing, XML sitemap parsing, and bounded link discovery."""

from __future__ import annotations

import email.utils
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Sequence

from services.web_finder.security import canonicalize_url

MAX_XML_BYTES = 1_000_000
MAX_DISCOVERED_URLS = 200

_UNSAFE_XML_DECL_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class DiscoveryParseError(ValueError):
    """Raised when an RSS, Atom, or XML sitemap document cannot be safely parsed."""


@dataclass(frozen=True)
class DiscoveredItem:
    """A candidate web page discovered from an RSS/Atom feed, sitemap, or page link."""

    url: str
    title: str = ""
    description: str = ""
    published_at: str | None = None
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class SitemapParseResult:
    """Parsed URLs and nested sitemap URLs from an XML sitemap."""

    items: tuple[DiscoveredItem, ...]
    child_sitemaps: tuple[str, ...]


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _clean_text(value: str | None, max_len: int = 1000) -> str:
    if not value:
        return ""
    collapsed = " ".join(value.split())
    if len(collapsed) > max_len:
        return collapsed[:max_len].rstrip()
    return collapsed


def normalize_date_string(raw_date: str | None) -> str | None:
    """Convert RFC 2822 or ISO 8601 date strings into ISO-8601 UTC strings."""
    if not raw_date:
        return None
    cleaned = raw_date.strip()
    if not cleaned:
        return None

    # ISO-8601 (e.g. 2024-11-05 or 2024-11-05T12:30:00Z)
    iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass

    # RFC 2822 (common in RSS 2.0 pubDate)
    try:
        dt = email.utils.parsedate_to_datetime(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None


def _safe_parse_xml(raw_xml: bytes | str) -> ET.Element:
    payload = raw_xml.encode("utf-8", errors="replace") if isinstance(raw_xml, str) else raw_xml
    if len(payload) > MAX_XML_BYTES:
        raise DiscoveryParseError("XML document exceeds maximum allowed size.")
    if _UNSAFE_XML_DECL_RE.search(payload):
        raise DiscoveryParseError("XML document contains disallowed DOCTYPE or ENTITY declarations.")
    try:
        return ET.fromstring(payload)
    except ET.ParseError as exc:
        raise DiscoveryParseError(f"Invalid XML document: {exc}") from exc


def _resolve_if_valid_http(href: str, base_url: str | None) -> str | None:
    cleaned = href.strip()
    if not cleaned:
        return None
    resolved = urllib.parse.urljoin(base_url, cleaned) if base_url else cleaned
    parsed = urllib.parse.urlsplit(resolved)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    return resolved


def parse_feed_xml(
    raw_xml: bytes | str,
    *,
    base_url: str | None = None,
    limit: int = MAX_DISCOVERED_URLS,
) -> list[DiscoveredItem]:
    """Parse an RSS 2.0 or Atom XML feed into normalized DiscoveredItem entries."""
    root = _safe_parse_xml(raw_xml)
    root_name = _local_name(root.tag)
    items: list[DiscoveredItem] = []
    seen_urls: set[str] = set()

    if root_name == "rss" or root_name == "rdf":
        entries = [el for el in root.iter() if _local_name(el.tag) == "item"]
        for entry in entries:
            link_text = ""
            title_text = ""
            desc_text = ""
            pub_text = ""
            tags: list[str] = []

            for child in entry:
                cname = _local_name(child.tag)
                text = _clean_text(child.text)
                if cname == "link" and not link_text:
                    link_text = text
                elif cname == "title" and not title_text:
                    title_text = text
                elif cname in ("description", "summary", "encoded") and not desc_text:
                    desc_text = _clean_text(re.sub(r"<[^>]+>", " ", child.text or ""), max_len=500)
                elif cname in ("pubdate", "date", "published", "updated") and not pub_text:
                    pub_text = text
                elif cname == "category" and text:
                    tags.append(text)

            resolved = _resolve_if_valid_http(link_text, base_url)
            if not resolved:
                continue
            canon = canonicalize_url(resolved)
            if canon in seen_urls:
                continue
            seen_urls.add(canon)
            items.append(
                DiscoveredItem(
                    url=resolved,
                    title=title_text,
                    description=desc_text,
                    published_at=normalize_date_string(pub_text),
                    tags=tuple(dict.fromkeys(tags)),
                )
            )
            if len(items) >= limit:
                break
        return items

    if root_name == "feed":
        entries = [child for child in root if _local_name(child.tag) == "entry"]
        for entry in entries:
            link_text = ""
            title_text = ""
            desc_text = ""
            pub_text = ""
            tags = []

            for child in entry:
                cname = _local_name(child.tag)
                if cname == "link":
                    rel = (child.attrib.get("rel") or "alternate").lower()
                    href = (child.attrib.get("href") or "").strip()
                    if href and (rel == "alternate" or not link_text):
                        link_text = href
                elif cname == "title" and not title_text:
                    title_text = _clean_text(child.text)
                elif cname in ("summary", "content") and not desc_text:
                    desc_text = _clean_text(re.sub(r"<[^>]+>", " ", child.text or ""), max_len=500)
                elif cname in ("published", "updated") and not pub_text:
                    pub_text = _clean_text(child.text)
                elif cname == "category":
                    term = _clean_text(child.attrib.get("term") or child.text)
                    if term:
                        tags.append(term)

            resolved = _resolve_if_valid_http(link_text, base_url)
            if not resolved:
                continue
            canon = canonicalize_url(resolved)
            if canon in seen_urls:
                continue
            seen_urls.add(canon)
            items.append(
                DiscoveredItem(
                    url=resolved,
                    title=title_text,
                    description=desc_text,
                    published_at=normalize_date_string(pub_text),
                    tags=tuple(dict.fromkeys(tags)),
                )
            )
            if len(items) >= limit:
                break
        return items

    raise DiscoveryParseError(f"Unsupported feed root element: <{root_name}>")


def parse_sitemap_xml(
    raw_xml: bytes | str,
    *,
    base_url: str | None = None,
    limit: int = MAX_DISCOVERED_URLS,
) -> SitemapParseResult:
    """Parse a standard XML sitemap (<urlset>) or sitemap index (<sitemapindex>)."""
    root = _safe_parse_xml(raw_xml)
    root_name = _local_name(root.tag)

    if root_name == "urlset":
        items: list[DiscoveredItem] = []
        seen_urls: set[str] = set()
        for url_el in root:
            if _local_name(url_el.tag) != "url":
                continue
            loc = ""
            lastmod = ""
            for child in url_el:
                cname = _local_name(child.tag)
                if cname == "loc":
                    loc = _clean_text(child.text, max_len=2000)
                elif cname == "lastmod":
                    lastmod = _clean_text(child.text)
            resolved = _resolve_if_valid_http(loc, base_url)
            if not resolved:
                continue
            canon = canonicalize_url(resolved)
            if canon in seen_urls:
                continue
            seen_urls.add(canon)
            items.append(
                DiscoveredItem(
                    url=resolved,
                    published_at=normalize_date_string(lastmod),
                )
            )
            if len(items) >= limit:
                break
        return SitemapParseResult(items=tuple(items), child_sitemaps=())

    if root_name == "sitemapindex":
        child_sitemaps: list[str] = []
        seen_sitemaps: set[str] = set()
        for sm_el in root:
            if _local_name(sm_el.tag) != "sitemap":
                continue
            loc = ""
            for child in sm_el:
                if _local_name(child.tag) == "loc":
                    loc = _clean_text(child.text, max_len=2000)
                    break
            resolved = _resolve_if_valid_http(loc, base_url)
            if not resolved:
                continue
            canon = canonicalize_url(resolved)
            if canon in seen_sitemaps:
                continue
            seen_sitemaps.add(canon)
            child_sitemaps.append(resolved)
            if len(child_sitemaps) >= 20:
                break
        return SitemapParseResult(items=(), child_sitemaps=tuple(child_sitemaps))

    raise DiscoveryParseError(f"Unsupported sitemap root element: <{root_name}>")


class _LinkExtractorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._current_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: Sequence[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attr_map = {k.lower(): v for k, v in attrs if v is not None}
            href = attr_map.get("href")
            rel = (attr_map.get("rel") or "").lower()
            if href and "nofollow" not in rel:
                self._current_href = href.strip()
                self._current_text = []

    def handle_data(self, data: str) -> None:
        if self._current_href is not None:
            self._current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._current_href is not None:
            anchor_text = _clean_text("".join(self._current_text), max_len=200)
            self.links.append((self._current_href, anchor_text))
            self._current_href = None
            self._current_text = []


def extract_same_domain_links(
    html_text: str,
    *,
    base_url: str,
    allowed_domain: str,
    limit: int = 25,
) -> list[DiscoveredItem]:
    """Extract safe, same-domain <a href> links from an approved HTML page."""
    parser = _LinkExtractorParser()
    parser.feed(html_text)
    parser.close()

    target_domain = allowed_domain.strip().lower().rstrip(".")
    base_canon = canonicalize_url(base_url)
    seen: set[str] = {base_canon}
    discovered: list[DiscoveredItem] = []

    for href, anchor_text in parser.links:
        if href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            continue
        resolved = _resolve_if_valid_http(href, base_url)
        if not resolved:
            continue
        parsed = urllib.parse.urlsplit(resolved)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if hostname != target_domain:
            continue
        canon = canonicalize_url(resolved)
        if canon in seen:
            continue
        seen.add(canon)
        discovered.append(DiscoveredItem(url=resolved, title=anchor_text))
        if len(discovered) >= limit:
            break

    return discovered
