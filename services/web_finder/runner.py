"""Bounded, separately invokable crawl & index runner for CINEBOT Web Finder."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from services.web_finder.crawler import CrawlBatchReport, CrawlError, SafeCrawler
from services.web_finder.discovery import DiscoveredItem
from services.web_finder.indexer import WebFinderIndex, check_storage_persistence
from services.web_finder.security import canonicalize_url
from services.web_finder.sources import SourceEntry, SourceRegistry

logger = logging.getLogger("cinebot.web_finder.runner")


async def crawl_source_once(
    source: SourceEntry,
    *,
    crawler: SafeCrawler,
    index: WebFinderIndex,
    max_pages: int = 10,
    allow_link_discovery: bool = False,
) -> CrawlBatchReport:
    """Run one bounded discovery + crawl + index pass for a single approved source."""
    if not source.enabled:
        index.record_source_run(source.source_id, "disabled", "Source is disabled.")
        return CrawlBatchReport(
            source_id=source.source_id,
            discovered_count=0,
            crawled_count=0,
            unchanged_count=0,
            skipped_count=0,
            error_reasons=("Source is disabled.",),
        )

    discovered, discovery_errors = await crawler.discover_from_source(
        source,
        max_items=max_pages,
    )
    queue: list[DiscoveredItem] = list(discovered)
    seen_canons: set[str] = {canonicalize_url(item.url) for item in queue}

    crawled_count = 0
    unchanged_count = 0
    skipped_count = 0
    errors: list[str] = list(discovery_errors)
    processed = 0

    while queue and processed < max_pages:
        item = queue.pop(0)
        processed += 1
        canon = canonicalize_url(item.url)
        etag, last_mod = index.get_url_cache_headers(canon)

        try:
            page, extra_links, skip_reason = await crawler.fetch_and_extract_page(
                source,
                item,
                etag=etag,
                last_modified=last_mod,
                allow_link_discovery=allow_link_discovery,
            )
        except CrawlError as exc:
            skipped_count += 1
            errors.append(f"{item.url}: {exc}")
            continue

        if skip_reason == "unchanged_304":
            unchanged_count += 1
            continue

        if page is None:
            skipped_count += 1
            if skip_reason:
                errors.append(f"{item.url}: {skip_reason}")
            continue

        outcome = index.upsert_page(page)
        if outcome == "unchanged":
            unchanged_count += 1
        else:
            crawled_count += 1

        if allow_link_discovery and extra_links and len(queue) + processed < max_pages:
            for link in extra_links:
                link_canon = canonicalize_url(link.url)
                if link_canon not in seen_canons:
                    seen_canons.add(link_canon)
                    queue.append(link)

    status = "ok" if not errors else "partial"
    summary_msg = (
        f"discovered={len(discovered)} indexed={crawled_count} "
        f"unchanged={unchanged_count} skipped={skipped_count}"
    )
    index.record_source_run(source.source_id, status, summary_msg)

    return CrawlBatchReport(
        source_id=source.source_id,
        discovered_count=len(discovered),
        crawled_count=crawled_count,
        unchanged_count=unchanged_count,
        skipped_count=skipped_count,
        error_reasons=tuple(errors[:10]),
    )


async def run_bounded_crawl(
    *,
    db_path: str,
    registry: SourceRegistry | None = None,
    crawler: SafeCrawler | None = None,
    max_pages_per_source: int = 10,
    allow_link_discovery: bool = False,
) -> list[CrawlBatchReport]:
    """Run one bounded pass over all enabled sources in the registry."""
    persistence = check_storage_persistence(db_path)
    if not persistence.is_writable:
        raise RuntimeError(persistence.reason)

    active_registry = registry or SourceRegistry()
    active_crawler = crawler or SafeCrawler()
    index = WebFinderIndex(persistence.db_path)
    reports: list[CrawlBatchReport] = []

    try:
        for source in active_registry.list_enabled():
            report = await crawl_source_once(
                source,
                crawler=active_crawler,
                index=index,
                max_pages=max_pages_per_source,
                allow_link_discovery=allow_link_discovery,
            )
            reports.append(report)
        return reports
    finally:
        index.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run a single bounded crawl & index pass for CINEBOT Web Finder."
    )
    parser.add_argument(
        "--db",
        default="data/cinebot_web_finder.db",
        help="Path to the SQLite index database file.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=10,
        help="Maximum pages to inspect per enabled source.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )

    persistence = check_storage_persistence(args.db)
    logger.info("Persistence check: %s", persistence.reason)
    if not persistence.is_writable:
        return 1

    registry = SourceRegistry()
    enabled_sources = registry.list_enabled()
    if not enabled_sources:
        logger.info(
            "No sources are currently enabled in SourceRegistry. "
            "Review and enable verified sources before running a crawl."
        )
        return 0

    reports = asyncio.run(
        run_bounded_crawl(
            db_path=args.db,
            registry=registry,
            max_pages_per_source=max(1, args.max_pages),
        )
    )
    for report in reports:
        logger.info("Crawl report: %s", report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
