"""Search engine, relevance ranking, and future Discord integration service interface."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from services.web_finder.categories import ResourceCategory, normalize_category
from services.web_finder.indexer import IndexedPage, WebFinderIndex, check_storage_persistence
from services.web_finder.sources import SourceRegistry

WEB_FINDER_DISCLAIMER = (
    "Results come only from CINEBOT's indexed public sources, not the entire internet."
)


@dataclass(frozen=True)
class WebFinderSearchItem:
    """Single search result returned to Discord or other callers."""

    page_title: str
    original_url: str
    source_name: str
    short_description: str
    published_at: str | None
    relevance_score: float
    categories: tuple[str, ...]


@dataclass(frozen=True)
class WebFinderSearchResponse:
    """Paginated Web Finder search result payload."""

    results: tuple[WebFinderSearchItem, ...]
    total_matches: int
    next_offset: int | None
    category: str | None
    disclaimer: str
    status_message: str


def _normalize_text(text: str) -> str:
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    return " ".join(cleaned.split())


def _truncate_description(text: str, max_len: int = 220) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_len:
        return cleaned
    sliced = cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return f"{sliced or cleaned[: max_len - 1]}…"


def score_indexed_page(
    page: IndexedPage,
    *,
    movie_title: str,
    release_year: int | None = None,
    requested_category: ResourceCategory | None = None,
    source_priority: int = 50,
) -> float:
    """Compute deterministic Python relevance score for an indexed page (no AI)."""
    norm_query = _normalize_text(movie_title)
    if not norm_query:
        return 0.0

    norm_title = _normalize_text(page.title)
    norm_desc = _normalize_text(page.description)
    norm_snippet = _normalize_text(page.snippet)
    query_tokens = [tok for tok in norm_query.split() if len(tok) >= 2] or norm_query.split()

    score = 0.0
    title_match_found = False

    if norm_query in norm_title:
        score += 100.0 if norm_title == norm_query else 75.0
        title_match_found = True
    elif query_tokens:
        title_tokens = set(norm_title.split())
        matched_in_title = sum(1 for tok in query_tokens if tok in title_tokens)
        if matched_in_title == len(query_tokens):
            score += 55.0
            title_match_found = True
        elif matched_in_title > 0:
            score += 35.0 * (matched_in_title / len(query_tokens))
            title_match_found = True

    combined_body = f"{norm_desc} {norm_snippet}".strip()
    if norm_query in combined_body:
        score += 25.0
        title_match_found = True
    elif query_tokens:
        body_tokens = set(combined_body.split())
        matched_in_body = sum(1 for tok in query_tokens if tok in body_tokens)
        if matched_in_body > 0:
            score += 15.0 * (matched_in_body / len(query_tokens))
            title_match_found = True

    # Require at least one genuine title token match before applying bonuses.
    if not title_match_found:
        return 0.0

    if release_year is not None:
        year_str = str(release_year)
        if year_str in norm_title:
            score += 30.0
        elif year_str in combined_body:
            score += 20.0
        elif page.published_at and page.published_at[:4].isdigit():
            pub_year = int(page.published_at[:4])
            if pub_year >= release_year:
                score += 6.0

    if requested_category is not None and requested_category in page.categories:
        score += 25.0

    score += max(1, min(100, source_priority)) * 0.15
    return round(score, 2)


class WebFinderService:
    """Service interface that searches CINEBOT's indexed movie/TV web pages."""

    def __init__(
        self,
        *,
        index: WebFinderIndex | None = None,
        registry: SourceRegistry | None = None,
        enabled: bool = True,
        db_path: str | None = None,
    ) -> None:
        self._index = index
        self._registry = registry or SourceRegistry()
        self._enabled = enabled
        self._db_path = db_path

    def search(
        self,
        movie_title: str,
        *,
        release_year: int | None = None,
        tmdb_id: int | None = None,
        category: ResourceCategory | str | None = None,
        limit: int = 5,
        cursor_or_offset: int = 0,
        sort_by: Literal["relevance", "date"] = "relevance",
    ) -> WebFinderSearchResponse:
        """Search indexed web pages for a movie/TV title and optional category.

        Note: ``tmdb_id`` is accepted for future cross-referencing and caching.
        """
        _ = tmdb_id  # Reserved for future metadata enrichment / caching.
        canonical_category = normalize_category(category)
        category_label = canonical_category.label if canonical_category else None

        if not self._enabled:
            return WebFinderSearchResponse(
                results=(),
                total_matches=0,
                next_offset=None,
                category=category_label,
                disclaimer=WEB_FINDER_DISCLAIMER,
                status_message=(
                    "CINEBOT Web Finder is currently disabled until persistent storage "
                    "and approved sources are configured."
                ),
            )

        if self._index is None:
            persistence = check_storage_persistence(self._db_path)
            if not persistence.is_writable:
                return WebFinderSearchResponse(
                    results=(),
                    total_matches=0,
                    next_offset=None,
                    category=category_label,
                    disclaimer=WEB_FINDER_DISCLAIMER,
                    status_message=persistence.reason,
                )

        if self._index is None:
            return WebFinderSearchResponse(
                results=(),
                total_matches=0,
                next_offset=None,
                category=category_label,
                disclaimer=WEB_FINDER_DISCLAIMER,
                status_message="Web Finder index is not initialized.",
            )

        clean_title = " ".join(movie_title.strip().split())
        if not clean_title:
            return WebFinderSearchResponse(
                results=(),
                total_matches=0,
                next_offset=None,
                category=category_label,
                disclaimer=WEB_FINDER_DISCLAIMER,
                status_message="Please provide a movie or TV title to search.",
            )

        if category is not None and canonical_category is None:
            return WebFinderSearchResponse(
                results=(),
                total_matches=0,
                next_offset=None,
                category=str(category),
                disclaimer=WEB_FINDER_DISCLAIMER,
                status_message=f"Unknown resource category '{category}'.",
            )

        terms = _normalize_text(clean_title).split()
        if release_year is not None:
            terms.append(str(release_year))

        candidates = self._index.query_candidates(terms, limit=200)
        scored: list[tuple[float, str, IndexedPage]] = []

        for page in candidates:
            if canonical_category is not None and canonical_category not in page.categories:
                continue

            source = self._registry.get(page.source_id)
            priority = source.priority if source is not None else 50
            score = score_indexed_page(
                page,
                movie_title=clean_title,
                release_year=release_year,
                requested_category=canonical_category,
                source_priority=priority,
            )
            if score <= 0.0:
                continue
            scored.append((score, page.published_at or "", page))

        if sort_by == "date":
            scored.sort(key=lambda item: (item[1], item[0]), reverse=True)
        else:
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)

        total_matches = len(scored)
        safe_offset = max(0, int(cursor_or_offset))
        safe_limit = max(1, min(20, int(limit)))
        page_slice = scored[safe_offset : safe_offset + safe_limit]

        items = tuple(
            WebFinderSearchItem(
                page_title=page.title,
                original_url=page.original_url,
                source_name=page.source_name,
                short_description=_truncate_description(
                    page.description or page.snippet or "No description available."
                ),
                published_at=page.published_at,
                relevance_score=score,
                categories=tuple(cat.label for cat in page.categories),
            )
            for score, _, page in page_slice
        )

        next_offset = (
            safe_offset + safe_limit if (safe_offset + safe_limit) < total_matches else None
        )

        if total_matches == 0:
            status_message = (
                "No indexed pages matched this title and category yet. "
                "CINEBOT only searches approved pages already in its index."
            )
        else:
            status_message = f"Found {total_matches} indexed match{'es' if total_matches != 1 else ''}."

        return WebFinderSearchResponse(
            results=items,
            total_matches=total_matches,
            next_offset=next_offset,
            category=category_label,
            disclaimer=WEB_FINDER_DISCLAIMER,
            status_message=status_message,
        )
