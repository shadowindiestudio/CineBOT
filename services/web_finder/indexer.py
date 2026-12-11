"""SQLite (+ FTS5 when available) storage and persistence checks for CINEBOT Web Finder."""

from __future__ import annotations

import json
import pathlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

from services.web_finder.categories import ResourceCategory, normalize_category
from services.web_finder.crawler import CrawledPage


@dataclass(frozen=True)
class PersistenceStatus:
    """Result of inspecting SQLite FTS5 and filesystem persistence capability."""

    is_writable: bool
    is_likely_durable: bool
    fts5_available: bool
    db_path: str
    reason: str


@dataclass(frozen=True)
class IndexedPage:
    """Stored web page metadata retrieved from the search index."""

    page_id: int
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
    indexed_at: str
    updated_at: str


def check_fts5_support() -> bool:
    """Return True if the runtime SQLite build supports FTS5."""
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(content)")
        return True
    except sqlite3.Error:
        return False
    finally:
        if conn is not None:
            conn.close()


def check_storage_persistence(db_path: str | pathlib.Path | None) -> PersistenceStatus:
    """Evaluate whether the configured SQLite database path is writable and likely durable."""
    fts5_ok = check_fts5_support()
    if db_path is None or not str(db_path).strip():
        return PersistenceStatus(
            is_writable=False,
            is_likely_durable=False,
            fts5_available=fts5_ok,
            db_path="",
            reason=(
                "WEB_FINDER_DB_PATH is not configured. Web Finder storage stays disabled "
                "until a persistent database path is provided."
            ),
        )

    raw_path = str(db_path).strip()
    if raw_path == ":memory:":
        return PersistenceStatus(
            is_writable=True,
            is_likely_durable=False,
            fts5_available=fts5_ok,
            db_path=":memory:",
            reason="In-memory SQLite is non-persistent and will be lost on restart.",
        )

    target = pathlib.Path(raw_path).expanduser().resolve()
    is_tmp = str(target).startswith(("/tmp/", "/var/tmp/")) or str(target) in ("/tmp", "/var/tmp")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        probe = target.parent / ".cinebot_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return PersistenceStatus(
            is_writable=False,
            is_likely_durable=False,
            fts5_available=fts5_ok,
            db_path=str(target),
            reason=f"Database directory '{target.parent}' is not writable: {exc}",
        )

    if is_tmp:
        return PersistenceStatus(
            is_writable=True,
            is_likely_durable=False,
            fts5_available=fts5_ok,
            db_path=str(target),
            reason="Database path is under temporary storage (/tmp) and will not survive restarts.",
        )

    return PersistenceStatus(
        is_writable=True,
        is_likely_durable=True,
        fts5_available=fts5_ok,
        db_path=str(target),
        reason=(
            "Writable local SQLite path detected. On container hosts like Bot-Hosting.net, "
            "files survive normal restarts if kept out of Git, though container rebuilds may reset disk."
        ),
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_fts_terms(terms: Sequence[str]) -> list[str]:
    safe: list[str] = []
    for term in terms:
        cleaned = "".join(ch for ch in term if ch.isalnum())
        if len(cleaned) >= 2 and cleaned.lower() not in safe:
            safe.append(cleaned.lower())
    return safe


class WebFinderIndex:
    """SQLite (+ optional FTS5) search index for discovered movie/TV web pages."""

    def __init__(self, db_path: str | pathlib.Path) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            pathlib.Path(self._db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row
        self.fts5_enabled = check_fts5_support()
        self.init_schema()

    def close(self) -> None:
        self._conn.close()

    def init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_url TEXT NOT NULL UNIQUE,
                    original_url TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    snippet TEXT NOT NULL,
                    categories_json TEXT NOT NULL,
                    categories_text TEXT NOT NULL,
                    published_at TEXT,
                    etag TEXT,
                    last_modified TEXT,
                    content_hash TEXT NOT NULL,
                    http_status INTEGER NOT NULL,
                    indexed_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sources_state (
                    source_id TEXT PRIMARY KEY,
                    last_crawled_at TEXT NOT NULL,
                    last_status TEXT NOT NULL,
                    last_message TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pages_source_id ON pages(source_id)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pages_published_at ON pages(published_at)"
            )

            if self.fts5_enabled:
                self._conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
                        title,
                        description,
                        snippet,
                        categories_text,
                        content='pages',
                        content_rowid='id',
                        tokenize='unicode61'
                    )
                    """
                )
                self._conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN
                        INSERT INTO pages_fts(rowid, title, description, snippet, categories_text)
                        VALUES (new.id, new.title, new.description, new.snippet, new.categories_text);
                    END
                    """
                )
                self._conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN
                        INSERT INTO pages_fts(pages_fts, rowid, title, description, snippet, categories_text)
                        VALUES ('delete', old.id, old.title, old.description, old.snippet, old.categories_text);
                    END
                    """
                )
                self._conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN
                        INSERT INTO pages_fts(pages_fts, rowid, title, description, snippet, categories_text)
                        VALUES ('delete', old.id, old.title, old.description, old.snippet, old.categories_text);
                        INSERT INTO pages_fts(rowid, title, description, snippet, categories_text)
                        VALUES (new.id, new.title, new.description, new.snippet, new.categories_text);
                    END
                    """
                )

    def get_url_cache_headers(self, canonical_url: str) -> tuple[str | None, str | None]:
        row = self._conn.execute(
            "SELECT etag, last_modified FROM pages WHERE canonical_url = ?",
            (canonical_url,),
        ).fetchone()
        if row is None:
            return None, None
        return row["etag"], row["last_modified"]

    def upsert_page(self, page: CrawledPage) -> str:
        """Insert or update a crawled page; skip FTS update if content_hash is unchanged."""
        now = _utc_now_iso()
        categories_json = json.dumps([cat.value for cat in page.categories])
        categories_text = " ".join(
            f"{cat.value} {cat.label}" for cat in page.categories
        )

        existing = self._conn.execute(
            "SELECT id, content_hash FROM pages WHERE canonical_url = ?",
            (page.canonical_url,),
        ).fetchone()

        if existing is not None:
            if existing["content_hash"] == page.content_hash:
                with self._conn:
                    self._conn.execute(
                        "UPDATE pages SET updated_at = ? WHERE id = ?",
                        (now, existing["id"]),
                    )
                return "unchanged"

            with self._conn:
                self._conn.execute(
                    """
                    UPDATE pages
                    SET original_url = ?, source_id = ?, source_name = ?, domain = ?,
                        title = ?, description = ?, snippet = ?,
                        categories_json = ?, categories_text = ?,
                        published_at = ?, etag = ?, last_modified = ?,
                        content_hash = ?, http_status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        page.original_url,
                        page.source_id,
                        page.source_name,
                        page.domain,
                        page.title,
                        page.description,
                        page.snippet,
                        categories_json,
                        categories_text,
                        page.published_at,
                        page.etag,
                        page.last_modified,
                        page.content_hash,
                        page.http_status,
                        now,
                        existing["id"],
                    ),
                )
            return "updated"

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO pages (
                    canonical_url, original_url, source_id, source_name, domain,
                    title, description, snippet, categories_json, categories_text,
                    published_at, etag, last_modified, content_hash, http_status,
                    indexed_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    page.canonical_url,
                    page.original_url,
                    page.source_id,
                    page.source_name,
                    page.domain,
                    page.title,
                    page.description,
                    page.snippet,
                    categories_json,
                    categories_text,
                    page.published_at,
                    page.etag,
                    page.last_modified,
                    page.content_hash,
                    page.http_status,
                    now,
                    now,
                ),
            )
        return "inserted"

    def record_source_run(self, source_id: str, status: str, message: str) -> None:
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO sources_state (source_id, last_crawled_at, last_status, last_message)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    last_crawled_at = excluded.last_crawled_at,
                    last_status = excluded.last_status,
                    last_message = excluded.last_message
                """,
                (source_id, now, status, message[:500]),
            )

    def count_pages(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM pages").fetchone()
        return int(row["cnt"]) if row is not None else 0

    def _row_to_indexed_page(self, row: sqlite3.Row) -> IndexedPage:
        raw_cats = json.loads(row["categories_json"])
        cats = tuple(
            cat
            for raw in raw_cats
            if (cat := normalize_category(raw)) is not None
        )
        return IndexedPage(
            page_id=int(row["id"]),
            canonical_url=row["canonical_url"],
            original_url=row["original_url"],
            source_id=row["source_id"],
            source_name=row["source_name"],
            domain=row["domain"],
            title=row["title"],
            description=row["description"],
            snippet=row["snippet"],
            categories=cats,
            published_at=row["published_at"],
            etag=row["etag"],
            last_modified=row["last_modified"],
            content_hash=row["content_hash"],
            http_status=int(row["http_status"]),
            indexed_at=row["indexed_at"],
            updated_at=row["updated_at"],
        )

    def query_candidates(
        self,
        terms: Sequence[str],
        *,
        limit: int = 100,
    ) -> list[IndexedPage]:
        """Retrieve candidate indexed pages matching any of the sanitized terms."""
        safe_terms = _sanitize_fts_terms(terms)
        if not safe_terms:
            return []

        if self.fts5_enabled:
            match_expr = " OR ".join(f'"{term}"*' for term in safe_terms)
            rows = self._conn.execute(
                """
                SELECT p.*
                FROM pages_fts f
                JOIN pages p ON p.id = f.rowid
                WHERE pages_fts MATCH ?
                ORDER BY bm25(pages_fts)
                LIMIT ?
                """,
                (match_expr, limit),
            ).fetchall()
            return [self._row_to_indexed_page(r) for r in rows]

        clauses = []
        params: list[object] = []
        for term in safe_terms:
            like = f"%{term}%"
            clauses.append("(LOWER(title) LIKE ? OR LOWER(description) LIKE ? OR LOWER(snippet) LIKE ?)")
            params.extend([like, like, like])
        params.append(limit)
        sql = f"SELECT * FROM pages WHERE {' OR '.join(clauses)} LIMIT ?"
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_indexed_page(r) for r in rows]
