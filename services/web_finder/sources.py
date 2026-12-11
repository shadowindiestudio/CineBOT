"""Approved website source registry for CINEBOT Web Finder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from services.web_finder.categories import ResourceCategory


@dataclass(frozen=True)
class SourceEntry:
    """Configuration for a single candidate or approved movie/TV web source."""

    source_id: str
    name: str
    domain: str
    categories: tuple[ResourceCategory, ...]
    sitemap_url: str | None = None
    rss_url: str | None = None
    enabled: bool = False
    crawl_interval_seconds: float = 86400.0
    priority: int = 50
    automated_access_status: str = "unverified"
    notes: str = ""


# Small initial review list. Unverified sources remain disabled until robots.txt,
# terms of service, and feed endpoints are reviewed and confirmed.
DEFAULT_INITIAL_SOURCES: tuple[SourceEntry, ...] = (
    SourceEntry(
        source_id="tmdb_web",
        name="The Movie Database (TMDB)",
        domain="www.themoviedb.org",
        categories=(
            ResourceCategory.CAST_AND_CREW,
            ResourceCategory.TRAILERS_AND_TEASERS,
            ResourceCategory.REVIEWS,
            ResourceCategory.RELATED_MOVIES,
        ),
        sitemap_url=None,
        rss_url=None,
        enabled=False,
        crawl_interval_seconds=86400.0,
        priority=80,
        automated_access_status="use_api_instead_of_html_crawl",
        notes="TMDB metadata is already fetched through the official TMDB API in services/tmdb.py.",
    ),
    SourceEntry(
        source_id="rogerebert",
        name="RogerEbert.com",
        domain="www.rogerebert.com",
        categories=(
            ResourceCategory.REVIEWS,
            ResourceCategory.EXPLANATIONS_AND_ANALYSIS,
            ResourceCategory.INTERVIEWS_AND_MAKING_OF,
        ),
        sitemap_url=None,
        rss_url=None,
        enabled=False,
        crawl_interval_seconds=86400.0,
        priority=75,
        automated_access_status="unverified_pending_robots_review",
        notes="Review robots.txt, terms, and official RSS feed URL before enabling.",
    ),
    SourceEntry(
        source_id="indiewire",
        name="IndieWire",
        domain="www.indiewire.com",
        categories=(
            ResourceCategory.NEWS,
            ResourceCategory.REVIEWS,
            ResourceCategory.INTERVIEWS_AND_MAKING_OF,
            ResourceCategory.BEHIND_THE_SCENES,
        ),
        sitemap_url=None,
        rss_url=None,
        enabled=False,
        crawl_interval_seconds=86400.0,
        priority=70,
        automated_access_status="unverified_pending_robots_review",
        notes="Review robots.txt, terms, and RSS feed availability before enabling.",
    ),
    SourceEntry(
        source_id="justwatch",
        name="JustWatch",
        domain="www.justwatch.com",
        categories=(ResourceCategory.STREAMING_AVAILABILITY,),
        sitemap_url=None,
        rss_url=None,
        enabled=False,
        crawl_interval_seconds=86400.0,
        priority=75,
        automated_access_status="unverified_pending_robots_review",
        notes="Streaming availability pages often use dynamic JS or strict bot protections; do not enable without permission.",
    ),
    SourceEntry(
        source_id="wikipedia_film",
        name="Wikipedia (Film & TV)",
        domain="en.wikipedia.org",
        categories=(
            ResourceCategory.CAST_AND_CREW,
            ResourceCategory.SOUNDTRACKS_AND_MUSIC,
            ResourceCategory.BEHIND_THE_SCENES,
            ResourceCategory.EXPLANATIONS_AND_ANALYSIS,
        ),
        sitemap_url=None,
        rss_url=None,
        enabled=False,
        crawl_interval_seconds=86400.0,
        priority=65,
        automated_access_status="unverified_pending_policy_review",
        notes="Prefer Wikimedia REST/API endpoints over HTML crawling if approved later.",
    ),
)


class SourceRegistry:
    """In-memory registry of approved and candidate web discovery sources."""

    def __init__(self, sources: Iterable[SourceEntry] | None = None) -> None:
        self._sources: dict[str, SourceEntry] = {}
        initial = DEFAULT_INITIAL_SOURCES if sources is None else sources
        for entry in initial:
            self.register(entry)

    def register(self, entry: SourceEntry) -> None:
        if not entry.source_id.strip():
            raise ValueError("source_id must not be empty.")
        if not entry.domain.strip():
            raise ValueError("domain must not be empty.")
        normalized_domain = entry.domain.strip().lower()
        normalized_entry = SourceEntry(
            source_id=entry.source_id.strip(),
            name=entry.name.strip() or normalized_domain,
            domain=normalized_domain,
            categories=tuple(entry.categories),
            sitemap_url=entry.sitemap_url.strip() if entry.sitemap_url else None,
            rss_url=entry.rss_url.strip() if entry.rss_url else None,
            enabled=bool(entry.enabled),
            crawl_interval_seconds=max(1.0, float(entry.crawl_interval_seconds)),
            priority=max(1, min(100, int(entry.priority))),
            automated_access_status=entry.automated_access_status.strip() or "unverified",
            notes=entry.notes.strip(),
        )
        self._sources[normalized_entry.source_id] = normalized_entry

    def get(self, source_id: str) -> SourceEntry | None:
        return self._sources.get(source_id)

    def find_by_domain(self, domain: str) -> SourceEntry | None:
        target = domain.strip().lower()
        for entry in self._sources.values():
            if entry.domain == target:
                return entry
        return None

    def list_all(self) -> list[SourceEntry]:
        return sorted(self._sources.values(), key=lambda s: (-s.priority, s.source_id))

    def list_enabled(self) -> list[SourceEntry]:
        return [s for s in self.list_all() if s.enabled]

    def list_by_category(
        self,
        category: ResourceCategory,
        *,
        enabled_only: bool = True,
    ) -> list[SourceEntry]:
        candidates = self.list_enabled() if enabled_only else self.list_all()
        return [s for s in candidates if category in s.categories]
