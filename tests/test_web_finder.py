"""Comprehensive mocked tests for CINEBOT Web Finder (Phase 3B)."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from services.web_finder.categories import ResourceCategory, normalize_category
from services.web_finder.crawler import (
    CrawlBlockedError,
    CrawledPage,
    CrawlFetchError,
    RawHttpResponse,
    SafeCrawler,
    extract_page_metadata,
)
from services.web_finder.discovery import (
    DiscoveredItem,
    DiscoveryParseError,
    extract_same_domain_links,
    parse_feed_xml,
    parse_sitemap_xml,
)
from services.web_finder.indexer import WebFinderIndex, check_storage_persistence
from services.web_finder.runner import crawl_source_once, run_bounded_crawl
from services.web_finder.search import WEB_FINDER_DISCLAIMER, WebFinderService
from services.web_finder.security import (
    DomainRateLimiter,
    RobotsPolicy,
    UnsafeURLError,
    ValidatedDestination,
    canonicalize_url,
    validate_public_url,
)
from services.web_finder.sources import SourceEntry, SourceRegistry


def _public_resolver(hostname: str, port: int) -> list[str]:
    if hostname in ("evil-rebind.example.com", "internal.example.com"):
        return ["127.0.0.1"]
    if hostname == "lan.example.com":
        return ["192.168.1.50"]
    return ["93.184.216.34"]


class DiscoveryParsingTests(unittest.TestCase):
    def test_rss_and_atom_parsing(self) -> None:
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0">
          <channel>
            <title>Film Reviews</title>
            <item>
              <title>Interstellar Review</title>
              <link>https://reviews.example.org/interstellar-2014/?utm_source=rss</link>
              <description>&lt;p&gt;A soaring sci-fi epic.&lt;/p&gt;</description>
              <pubDate>Wed, 05 Nov 2014 10:00:00 GMT</pubDate>
              <category>Reviews</category>
            </item>
            <item>
              <title>Interstellar Duplicate</title>
              <link>https://reviews.example.org/interstellar-2014/</link>
            </item>
          </channel>
        </rss>
        """
        items = parse_feed_xml(rss_xml)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Interstellar Review")
        self.assertEqual(items[0].published_at, "2014-11-05T10:00:00Z")
        self.assertEqual(items[0].tags, ("Reviews",))

        atom_xml = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Dune Ending Explained</title>
            <link rel="alternate" href="/dune-explained" />
            <summary>Analysis of Paul Atreides' visions.</summary>
            <published>2024-03-01T08:30:00Z</published>
            <category term="Explanations and analysis" />
          </entry>
        </feed>
        """
        atom_items = parse_feed_xml(atom_xml, base_url="https://film.example.org/feed.atom")
        self.assertEqual(len(atom_items), 1)
        self.assertEqual(atom_items[0].url, "https://film.example.org/dune-explained")
        self.assertEqual(atom_items[0].published_at, "2024-03-01T08:30:00Z")

    def test_xml_rejects_doctype_entity_and_malformed_xml(self) -> None:
        xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bad">]><rss></rss>'
        with self.assertRaises(DiscoveryParseError):
            parse_feed_xml(xxe)
        with self.assertRaises(DiscoveryParseError):
            parse_sitemap_xml("<urlset><broken>")

    def test_sitemap_urlset_and_sitemapindex_parsing(self) -> None:
        urlset = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://film.example.org/movies/interstellar</loc><lastmod>2024-01-15</lastmod></url>
          <url><loc>https://film.example.org/movies/interstellar/#comments</loc></url>
        </urlset>
        """
        parsed = parse_sitemap_xml(urlset)
        self.assertEqual(len(parsed.items), 1)
        self.assertEqual(parsed.items[0].published_at, "2024-01-15T00:00:00Z")

        index_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap><loc>https://film.example.org/sitemap-reviews.xml</loc></sitemap>
        </sitemapindex>
        """
        idx = parse_sitemap_xml(index_xml)
        self.assertEqual(idx.child_sitemaps, ("https://film.example.org/sitemap-reviews.xml",))

    def test_extract_same_domain_links_skips_external_and_nofollow(self) -> None:
        html = """
        <a href="/interstellar-review">Review</a>
        <a href="https://other.example.net/ads">External</a>
        <a href="/private" rel="nofollow">Nofollow</a>
        <a href="javascript:alert(1)">JS</a>
        """
        links = extract_same_domain_links(
            html,
            base_url="https://film.example.org/index.html",
            allowed_domain="film.example.org",
        )
        self.assertEqual([i.url for i in links], ["https://film.example.org/interstellar-review"])


class SecurityAndRobotsTests(unittest.IsolatedAsyncioTestCase):
    async def test_url_validation_blocks_schemes_creds_private_ips_and_rebinding(self) -> None:
        bad_urls = [
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://user:pass@film.example.org/",
            "http://localhost/admin",
            "http://127.0.0.1:8080/secret",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::ffff:127.0.0.1]/",
            "https://evil-rebind.example.com/movie",
            "https://lan.example.com/movie",
        ]
        for url in bad_urls:
            with self.assertRaises(UnsafeURLError, msg=f"Should block {url}"):
                await validate_public_url(url, resolver=_public_resolver)

        ok = await validate_public_url(
            "https://film.example.org/interstellar",
            allowed_domains={"film.example.org"},
            resolver=_public_resolver,
        )
        self.assertEqual(ok.resolved_ips, ("93.184.216.34",))

    def test_url_canonicalization_deduplicates_tracking_and_fragments(self) -> None:
        a = canonicalize_url("HTTPS://Film.Example.Org:443/movie/interstellar/?utm_source=x&ref=abc#top")
        b = canonicalize_url("https://film.example.org/movie/interstellar")
        self.assertEqual(a, b)

    def test_robots_policy_respects_disallow_crawl_delay_and_fail_closed(self) -> None:
        policy = RobotsPolicy()
        policy.set_robots_text(
            "https://film.example.org",
            200,
            "User-agent: *\nDisallow: /account/\nCrawl-delay: 5\n",
        )
        allowed = policy.check_url("https://film.example.org/reviews/interstellar")
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.crawl_delay_seconds, 5.0)

        blocked = policy.check_url("https://film.example.org/account/login")
        self.assertFalse(blocked.allowed)

        policy.set_robots_text("https://closed.example.org", 403, "")
        self.assertFalse(policy.check_url("https://closed.example.org/anything").allowed)


class MetadataAndCrawlerTests(unittest.IsolatedAsyncioTestCase):
    def test_extract_page_metadata_strips_scripts_and_detects_login_or_noindex(self) -> None:
        html = """
        <html>
          <head>
            <title>Interstellar (2014) Review | FilmSite</title>
            <meta name="description" content="Detailed review of Christopher Nolan's Interstellar.">
            <meta name="keywords" content="Reviews, Sci-Fi">
            <meta property="article:published_time" content="2014-11-06T00:00:00Z">
            <link rel="canonical" href="https://film.example.org/reviews/interstellar">
            <script>window.location='http://evil.invalid';</script>
          </head>
          <body><p>A visually breathtaking space odyssey.</p></body>
        </html>
        """
        meta = extract_page_metadata(html, page_url="https://film.example.org/reviews/interstellar?p=1")
        self.assertEqual(meta.title, "Interstellar (2014) Review | FilmSite")
        self.assertEqual(meta.canonical_url, "https://film.example.org/reviews/interstellar")
        self.assertEqual(meta.published_at, "2014-11-06T00:00:00Z")
        self.assertNotIn("evil.invalid", meta.snippet)
        self.assertFalse(meta.is_login_or_paywall)
        self.assertFalse(meta.noindex)

        login_html = "<html><body><form><input type='password' name='pw'></form></body></html>"
        self.assertTrue(extract_page_metadata(login_html, page_url="https://film.example.org/login").is_login_or_paywall)

    async def test_redirect_to_private_ip_is_blocked(self) -> None:
        async def transport(dest: ValidatedDestination, headers: dict[str, str], timeout: float, max_bytes: int) -> RawHttpResponse:
            if dest.url.endswith("/robots.txt"):
                return RawHttpResponse(200, {}, b"User-agent: *\nAllow: /\n")
            return RawHttpResponse(302, {"location": "http://127.0.0.1/secret"}, b"")

        crawler = SafeCrawler(
            transport=transport,
            rate_limiter=DomainRateLimiter(0.0),
            resolver=_public_resolver,
        )
        source = SourceEntry(
            source_id="test",
            name="Test",
            domain="film.example.org",
            categories=(ResourceCategory.REVIEWS,),
            enabled=True,
            crawl_interval_seconds=0.0,
        )
        with self.assertRaises(CrawlBlockedError):
            await crawler.fetch_and_extract_page(
                source,
                DiscoveredItem(url="https://film.example.org/redirect"),
            )

    async def test_timeout_and_invalid_responses_handled_gracefully(self) -> None:
        async def flaky_transport(dest: ValidatedDestination, headers: dict[str, str], timeout: float, max_bytes: int) -> RawHttpResponse:
            if dest.url.endswith("/robots.txt"):
                return RawHttpResponse(200, {}, b"User-agent: *\nAllow: /\n")
            if dest.url.endswith("/slow"):
                raise asyncio.TimeoutError()
            if dest.url.endswith("/forbidden"):
                return RawHttpResponse(403, {"content-type": "text/html"}, b"Forbidden")
            if dest.url.endswith("/pdf"):
                return RawHttpResponse(200, {"content-type": "application/pdf"}, b"%PDF-1.4")
            return RawHttpResponse(500, {"content-type": "text/html"}, b"Error")

        crawler = SafeCrawler(
            transport=flaky_transport,
            rate_limiter=DomainRateLimiter(0.0),
            resolver=_public_resolver,
        )
        source = SourceEntry(
            source_id="test",
            name="Test",
            domain="film.example.org",
            categories=(ResourceCategory.REVIEWS,),
            enabled=True,
            crawl_interval_seconds=0.0,
        )
        with self.assertRaises(CrawlFetchError):
            await crawler.fetch_and_extract_page(source, DiscoveredItem(url="https://film.example.org/slow"))

        page, _, reason_403 = await crawler.fetch_and_extract_page(source, DiscoveredItem(url="https://film.example.org/forbidden"))
        self.assertIsNone(page)
        self.assertIn("403", reason_403 or "")

        page2, _, reason_pdf = await crawler.fetch_and_extract_page(source, DiscoveredItem(url="https://film.example.org/pdf"))
        self.assertIsNone(page2)
        self.assertIn("Unsupported content-type", reason_pdf or "")


class IndexerSearchAndRunnerTests(unittest.IsolatedAsyncioTestCase):
    def test_initial_source_registry_marks_unverified_sources_disabled(self) -> None:
        registry = SourceRegistry()
        self.assertGreaterEqual(len(registry.list_all()), 4)
        self.assertEqual(registry.list_enabled(), [])
        self.assertEqual(len(list(ResourceCategory)), 11)
        self.assertEqual(normalize_category("ending explained"), ResourceCategory.EXPLANATIONS_AND_ANALYSIS)

    def test_storage_persistence_checks(self) -> None:
        self.assertFalse(check_storage_persistence(None).is_writable)
        mem = check_storage_persistence(":memory:")
        self.assertTrue(mem.is_writable)
        self.assertFalse(mem.is_likely_durable)

        tmp_status = check_storage_persistence("/tmp/cinebot_test.db")
        self.assertTrue(tmp_status.is_writable)
        self.assertFalse(tmp_status.is_likely_durable)

        with tempfile.TemporaryDirectory() as tmpdir:
            # Verify writable non-tmp directory check works cleanly
            db_file = Path(tmpdir) / "cinebot.db"
            status = check_storage_persistence(db_file)
            self.assertTrue(status.is_writable)

    def test_index_deduplication_ranking_and_category_filtering(self) -> None:
        index = WebFinderIndex(":memory:")
        try:
            page_review = CrawledPage(
                canonical_url="https://film.example.org/interstellar-review",
                original_url="https://film.example.org/interstellar-review",
                source_id="src1",
                source_name="FilmSite",
                domain="film.example.org",
                title="Interstellar (2014) Review",
                description="A comprehensive review of Interstellar.",
                snippet="Christopher Nolan directs Matthew McConaughey.",
                categories=(ResourceCategory.REVIEWS,),
                published_at="2014-11-07T00:00:00Z",
                etag='"v1"',
                last_modified=None,
                content_hash="hash1",
                http_status=200,
            )
            page_soundtrack = CrawledPage(
                canonical_url="https://music.example.org/interstellar-ost",
                original_url="https://music.example.org/interstellar-ost",
                source_id="src2",
                source_name="ScoreDB",
                domain="music.example.org",
                title="Interstellar Original Motion Picture Soundtrack",
                description="Hans Zimmer score tracklist and notes.",
                snippet="Organ score for Interstellar 2014.",
                categories=(ResourceCategory.SOUNDTRACKS_AND_MUSIC,),
                published_at="2014-11-18T00:00:00Z",
                etag=None,
                last_modified=None,
                content_hash="hash2",
                http_status=200,
            )
            self.assertEqual(index.upsert_page(page_review), "inserted")
            self.assertEqual(index.upsert_page(page_review), "unchanged")
            self.assertEqual(index.upsert_page(page_soundtrack), "inserted")
            self.assertEqual(index.count_pages(), 2)

            service = WebFinderService(index=index, enabled=True)

            all_resp = service.search("Interstellar", release_year=2014, limit=1, cursor_or_offset=0)
            self.assertEqual(all_resp.total_matches, 2)
            self.assertEqual(all_resp.next_offset, 1)
            self.assertEqual(all_resp.disclaimer, WEB_FINDER_DISCLAIMER)

            ost_resp = service.search(
                "Interstellar",
                release_year=2014,
                category=ResourceCategory.SOUNDTRACKS_AND_MUSIC,
            )
            self.assertEqual(ost_resp.total_matches, 1)
            self.assertEqual(ost_resp.results[0].source_name, "ScoreDB")

            empty_resp = service.search("Nonexistent Movie 99999")
            self.assertEqual(empty_resp.total_matches, 0)
            self.assertEqual(empty_resp.results, ())
            self.assertIn("No indexed pages matched", empty_resp.status_message)

            disabled_service = WebFinderService(index=index, enabled=False)
            disabled_resp = disabled_service.search("Interstellar")
            self.assertEqual(disabled_resp.total_matches, 0)
            self.assertIn("disabled", disabled_resp.status_message.lower())
        finally:
            index.close()

    async def test_bounded_crawl_end_to_end_with_mocked_rss_and_pages(self) -> None:
        rss_bytes = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>Arrival Ending Explained</title>
            <link>https://film.example.org/arrival-explained</link>
            <pubDate>Fri, 11 Nov 2016 12:00:00 GMT</pubDate>
          </item>
          <item>
            <title>Timeout Page</title>
            <link>https://film.example.org/timeout-page</link>
          </item>
        </channel></rss>
        """
        html_bytes = b"""
        <html>
          <head>
            <title>Arrival (2016) Ending Explained</title>
            <meta name="description" content="Deep analysis of Denis Villeneuve's Arrival.">
          </head>
          <body><p>Explaining the heptapod language and nonlinear time in Arrival.</p></body>
        </html>
        """

        async def mock_transport(dest: ValidatedDestination, headers: dict[str, str], timeout: float, max_bytes: int) -> RawHttpResponse:
            if dest.url.endswith("/robots.txt"):
                return RawHttpResponse(200, {}, b"User-agent: *\nAllow: /\n")
            if dest.url.endswith("/feed.xml"):
                return RawHttpResponse(200, {"content-type": "application/rss+xml"}, rss_bytes)
            if dest.url.endswith("/arrival-explained"):
                if headers.get("If-None-Match") == '"arrival-v1"':
                    return RawHttpResponse(304, {}, b"")
                return RawHttpResponse(
                    200,
                    {"content-type": "text/html", "etag": '"arrival-v1"'},
                    html_bytes,
                )
            if dest.url.endswith("/timeout-page"):
                raise asyncio.TimeoutError()
            return RawHttpResponse(404, {}, b"")

        source = SourceEntry(
            source_id="test_film",
            name="TestFilmSite",
            domain="film.example.org",
            categories=(ResourceCategory.EXPLANATIONS_AND_ANALYSIS, ResourceCategory.REVIEWS),
            rss_url="https://film.example.org/feed.xml",
            enabled=True,
            crawl_interval_seconds=0.0,
            priority=90,
        )
        registry = SourceRegistry([source])
        crawler = SafeCrawler(
            transport=mock_transport,
            rate_limiter=DomainRateLimiter(0.0),
            resolver=_public_resolver,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "wf.db")
            reports = await run_bounded_crawl(
                db_path=db_path,
                registry=registry,
                crawler=crawler,
                max_pages_per_source=5,
            )
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0].discovered_count, 2)
            self.assertEqual(reports[0].crawled_count, 1)
            self.assertEqual(reports[0].skipped_count, 1)

            # Second crawl should see HTTP 304 Not Modified via stored ETag
            index = WebFinderIndex(db_path)
            try:
                second_report = await crawl_source_once(source, crawler=crawler, index=index, max_pages=5)
                self.assertEqual(second_report.unchanged_count, 1)

                service = WebFinderService(index=index, registry=registry, enabled=True)
                resp = service.search(
                    "Arrival",
                    release_year=2016,
                    category=ResourceCategory.EXPLANATIONS_AND_ANALYSIS,
                )
                self.assertEqual(resp.total_matches, 1)
                self.assertEqual(resp.results[0].original_url, "https://film.example.org/arrival-explained")
            finally:
                index.close()


if __name__ == "__main__":
    unittest.main()
