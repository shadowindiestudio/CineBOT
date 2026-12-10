"""TMDB API client, response parsing, and deterministic Python ranking for CINEBOT."""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, Literal, Sequence

try:
    import aiohttp
except ImportError:  # pragma: no cover - verified on target environment via requirements.txt
    aiohttp = None  # type: ignore[assignment]

TMDB_API_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE_URL = "https://image.tmdb.org/t/p/w500"
TMDB_WEB_BASE_URL = "https://www.themoviedb.org"
TMDB_ATTRIBUTION_TEXT = "Data & images from TMDB • Not endorsed or certified by TMDB."

logger = logging.getLogger("cinebot.tmdb")

# Standard TMDB genre ID fallback used only if a detail fetch fails for an item.
FALLBACK_GENRE_NAMES: dict[int, str] = {
    12: "Adventure",
    14: "Fantasy",
    16: "Animation",
    18: "Drama",
    27: "Horror",
    28: "Action",
    35: "Comedy",
    36: "History",
    37: "Western",
    53: "Thriller",
    80: "Crime",
    99: "Documentary",
    878: "Science Fiction",
    9648: "Mystery",
    10402: "Music",
    10749: "Romance",
    10751: "Family",
    10752: "War",
    10759: "Action & Adventure",
    10762: "Kids",
    10763: "News",
    10764: "Reality",
    10765: "Sci-Fi & Fantasy",
    10766: "Soap",
    10767: "Talk",
    10768: "War & Politics",
    10770: "TV Movie",
}


class TMDBError(Exception):
    """Base error for TMDB API operations."""


class TMDBConfigError(TMDBError):
    """Raised when TMDB_API_READ_ACCESS_TOKEN is missing or rejected."""


class TMDBRateLimitError(TMDBError):
    """Raised when TMDB returns HTTP 429 Too Many Requests."""


class TMDBTimeoutError(TMDBError):
    """Raised when TMDB does not respond before the timeout."""


class TMDBNotFoundError(TMDBError):
    """Raised when a specific TMDB resource does not exist (HTTP 404)."""


class TMDBServiceError(TMDBError):
    """Raised when TMDB fails or returns an unexpected response."""


@dataclass(frozen=True)
class MediaSearchResult:
    """Normalized movie or TV summary returned from TMDB search."""

    tmdb_id: int
    media_type: Literal["movie", "tv"]
    title: str
    original_title: str | None = None
    release_year: int | None = None
    poster_url: str | None = None
    overview: str | None = None
    genre_ids: tuple[int, ...] = ()
    vote_average: float | None = None
    vote_count: int = 0
    popularity: float = 0.0

    @property
    def content_type_label(self) -> str:
        return "Movie" if self.media_type == "movie" else "TV Series"


@dataclass(frozen=True)
class MediaDetails:
    """Detailed movie or TV metadata retrieved from TMDB detail endpoints."""

    tmdb_id: int
    media_type: Literal["movie", "tv"]
    title: str
    release_year: int | None = None
    genres: tuple[str, ...] = ()
    overview: str | None = None
    runtime_minutes: int | None = None
    director_or_creator: tuple[str, ...] = ()
    cast: tuple[str, ...] = ()
    vote_average: float | None = None
    vote_count: int = 0
    poster_url: str | None = None
    tmdb_url: str = ""
    season_count: int | None = None

    @property
    def content_type_label(self) -> str:
        return "Movie" if self.media_type == "movie" else "TV Series"

    @property
    def creator_role_label(self) -> str:
        return "Director" if self.media_type == "movie" else "Creator"

    @property
    def year_label(self) -> str:
        return "Release Year" if self.media_type == "movie" else "First-Air Year"

    @property
    def runtime_label(self) -> str:
        return "Runtime" if self.media_type == "movie" else "Episode Runtime"


@dataclass(frozen=True)
class QueryHints:
    """Parsed query components used for simple deterministic ranking."""

    raw_query: str
    clean_title: str
    detected_year: int | None = None


def build_poster_url(poster_path: Any) -> str | None:
    """Convert a TMDB poster_path into a full image URL, or None if unavailable."""
    if not isinstance(poster_path, str):
        return None
    cleaned = poster_path.strip()
    if not cleaned:
        return None
    if not cleaned.startswith("/"):
        cleaned = f"/{cleaned}"
    return f"{TMDB_IMAGE_BASE_URL}{cleaned}"


def extract_year(date_str: Any) -> int | None:
    """Extract a 4-digit year from a TMDB YYYY-MM-DD date string."""
    if not isinstance(date_str, str):
        return None
    cleaned = date_str.strip()
    if len(cleaned) >= 4 and cleaned[:4].isdigit():
        year = int(cleaned[:4])
        if 1850 <= year <= 2100:
            return year
    return None


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _parse_rating(vote_average: Any, vote_count: Any) -> tuple[float | None, int]:
    count = int(vote_count) if isinstance(vote_count, (int, float)) and vote_count >= 0 else 0
    if count == 0:
        return None, 0
    if isinstance(vote_average, (int, float)) and vote_average > 0:
        return round(float(vote_average), 1), count
    return None, count


def parse_query_hints(raw_query: str) -> QueryHints:
    """Extract a trailing release year (e.g. 'Dune 2021' or 'Dune (2021)') if present."""
    normalized = " ".join(raw_query.strip().split())
    match = re.match(r"^(?P<title>.+?)\s*\(?(?P<year>(?:19|20)\d{2})\)?$", normalized)
    if match:
        candidate_title = match.group("title").strip(" -:")
        if candidate_title:
            return QueryHints(
                raw_query=normalized,
                clean_title=candidate_title,
                detected_year=int(match.group("year")),
            )
    return QueryHints(raw_query=normalized, clean_title=normalized, detected_year=None)


def _normalize_for_match(text: str) -> str:
    lowered = text.lower().strip()
    cleaned = re.sub(r"[^\w\s]", " ", lowered)
    return " ".join(cleaned.split())


def parse_search_results(
    payload: Any,
    *,
    default_media_type: Literal["movie", "tv"] | None = None,
) -> list[MediaSearchResult]:
    """Parse TMDB /search/multi, /search/movie, or /search/tv JSON payloads."""
    if not isinstance(payload, dict):
        raise TMDBServiceError("Unexpected response format from TMDB search.")

    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise TMDBServiceError("TMDB search response did not contain a results list.")

    parsed: list[MediaSearchResult] = []
    seen_keys: set[tuple[str, int]] = set()

    for item in raw_results:
        if not isinstance(item, dict):
            continue

        media_type = item.get("media_type") or default_media_type
        if media_type not in ("movie", "tv"):
            continue

        tmdb_id = item.get("id")
        if not isinstance(tmdb_id, int) or tmdb_id <= 0:
            continue

        key = (media_type, tmdb_id)
        if key in seen_keys:
            continue

        if media_type == "movie":
            title = _clean_text(item.get("title")) or _clean_text(item.get("original_title"))
            original_title = _clean_text(item.get("original_title"))
            release_year = extract_year(item.get("release_date"))
        else:
            title = _clean_text(item.get("name")) or _clean_text(item.get("original_name"))
            original_title = _clean_text(item.get("original_name"))
            release_year = extract_year(item.get("first_air_date"))

        if not title:
            continue

        raw_genre_ids = item.get("genre_ids")
        genre_ids = tuple(
            gid for gid in raw_genre_ids if isinstance(gid, int)
        ) if isinstance(raw_genre_ids, list) else ()

        vote_avg, vote_count = _parse_rating(item.get("vote_average"), item.get("vote_count"))
        raw_popularity = item.get("popularity")
        popularity = float(raw_popularity) if isinstance(raw_popularity, (int, float)) else 0.0

        seen_keys.add(key)
        parsed.append(
            MediaSearchResult(
                tmdb_id=tmdb_id,
                media_type=media_type,
                title=title,
                original_title=original_title,
                release_year=release_year,
                poster_url=build_poster_url(item.get("poster_path")),
                overview=_clean_text(item.get("overview")),
                genre_ids=genre_ids,
                vote_average=vote_avg,
                vote_count=vote_count,
                popularity=popularity,
            )
        )

    return parsed


def _score_title_against_query(candidate_title: str, norm_query: str) -> float:
    norm_title = _normalize_for_match(candidate_title)
    if not norm_title or not norm_query:
        return 0.0

    score = 0.0
    if norm_title == norm_query:
        score += 1000.0
    elif norm_title.startswith(norm_query):
        score += 450.0
    elif norm_query in norm_title:
        score += 250.0

    query_tokens = set(norm_query.split())
    title_tokens = set(norm_title.split())
    if query_tokens:
        overlap = len(query_tokens & title_tokens) / len(query_tokens)
        score += overlap * 220.0

    similarity = difflib.SequenceMatcher(None, norm_query, norm_title).ratio()
    score += similarity * 160.0
    return score


def score_search_result(
    item: MediaSearchResult,
    hints: QueryHints,
    *,
    explicit_year: int | None = None,
    preferred_type: Literal["all", "movie", "tv"] = "all",
) -> float:
    """Compute a deterministic relevance score without any AI or LLM calls."""
    norm_raw = _normalize_for_match(hints.raw_query)
    norm_clean = _normalize_for_match(hints.clean_title)

    title_candidates = [item.title]
    if item.original_title and item.original_title != item.title:
        title_candidates.append(item.original_title)

    query_variants = [norm_raw]
    if norm_clean and norm_clean != norm_raw:
        query_variants.append(norm_clean)

    best_title_score = max(
        _score_title_against_query(candidate, q_var)
        for candidate in title_candidates
        for q_var in query_variants
    )

    score = best_title_score

    # Improve ranking when release year was provided or typed into the query,
    # unless the raw query exactly matched the full title (e.g., "Blade Runner 2049").
    exact_raw_match = any(_normalize_for_match(t) == norm_raw for t in title_candidates)
    target_year = explicit_year if explicit_year is not None else (
        None if exact_raw_match else hints.detected_year
    )
    if target_year is not None and item.release_year is not None:
        year_diff = abs(item.release_year - target_year)
        if year_diff == 0:
            score += 320.0
        elif year_diff == 1:
            score += 90.0
        else:
            score -= 80.0

    if preferred_type in ("movie", "tv") and item.media_type == preferred_type:
        score += 120.0

    # Mild tie-breaker using popularity and vote count so well-known works beat
    # obscure zero-vote entries with the same title.
    score += min(max(item.popularity, 0.0), 100.0) * 0.4
    score += min(max(item.vote_count, 0), 5000) * 0.008
    return score


def rank_search_results(
    results: Iterable[MediaSearchResult],
    raw_query: str,
    *,
    explicit_year: int | None = None,
    content_type: Literal["all", "movie", "tv"] = "all",
) -> list[MediaSearchResult]:
    """Filter duplicates, apply optional type filter, and rank results by relevance."""
    hints = parse_query_hints(raw_query)
    deduped: list[MediaSearchResult] = []
    seen: set[tuple[str, int]] = set()

    for item in results:
        key = (item.media_type, item.tmdb_id)
        if key in seen:
            continue
        if content_type in ("movie", "tv") and item.media_type != content_type:
            continue
        seen.add(key)
        deduped.append(item)

    return sorted(
        deduped,
        key=lambda item: (
            score_search_result(
                item,
                hints,
                explicit_year=explicit_year,
                preferred_type=content_type,
            ),
            item.popularity,
            item.vote_count,
        ),
        reverse=True,
    )


def _extract_genres(payload: dict[str, Any]) -> tuple[str, ...]:
    raw_genres = payload.get("genres")
    if not isinstance(raw_genres, list):
        return ()
    names: list[str] = []
    for entry in raw_genres:
        if isinstance(entry, dict):
            name = _clean_text(entry.get("name"))
            if name and name not in names:
                names.append(name)
    return tuple(names)


def _extract_cast(payload: dict[str, Any], limit: int = 5) -> tuple[str, ...]:
    credits = payload.get("credits")
    if not isinstance(credits, dict):
        return ()
    raw_cast = credits.get("cast")
    if not isinstance(raw_cast, list):
        return ()

    valid_cast = [entry for entry in raw_cast if isinstance(entry, dict) and _clean_text(entry.get("name"))]
    valid_cast.sort(key=lambda entry: entry.get("order", 9999) if isinstance(entry.get("order"), int) else 9999)

    names: list[str] = []
    for entry in valid_cast:
        name = _clean_text(entry.get("name"))
        if name and name not in names:
            names.append(name)
        if len(names) >= limit:
            break
    return tuple(names)


def parse_movie_details(payload: Any) -> MediaDetails:
    """Parse a TMDB /movie/{id}?append_to_response=credits response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), int):
        raise TMDBServiceError("Unexpected movie details response from TMDB.")

    tmdb_id = int(payload["id"])
    title = _clean_text(payload.get("title")) or _clean_text(payload.get("original_title")) or "Untitled Movie"

    directors: list[str] = []
    credits = payload.get("credits")
    if isinstance(credits, dict) and isinstance(credits.get("crew"), list):
        for member in credits["crew"]:
            if isinstance(member, dict) and member.get("job") == "Director":
                name = _clean_text(member.get("name"))
                if name and name not in directors:
                    directors.append(name)

    raw_runtime = payload.get("runtime")
    runtime = int(raw_runtime) if isinstance(raw_runtime, int) and raw_runtime > 0 else None
    vote_avg, vote_count = _parse_rating(payload.get("vote_average"), payload.get("vote_count"))

    return MediaDetails(
        tmdb_id=tmdb_id,
        media_type="movie",
        title=title,
        release_year=extract_year(payload.get("release_date")),
        genres=_extract_genres(payload),
        overview=_clean_text(payload.get("overview")),
        runtime_minutes=runtime,
        director_or_creator=tuple(directors),
        cast=_extract_cast(payload),
        vote_average=vote_avg,
        vote_count=vote_count,
        poster_url=build_poster_url(payload.get("poster_path")),
        tmdb_url=f"{TMDB_WEB_BASE_URL}/movie/{tmdb_id}",
    )


def parse_tv_details(payload: Any) -> MediaDetails:
    """Parse a TMDB /tv/{id}?append_to_response=credits response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("id"), int):
        raise TMDBServiceError("Unexpected TV series details response from TMDB.")

    tmdb_id = int(payload["id"])
    title = _clean_text(payload.get("name")) or _clean_text(payload.get("original_name")) or "Untitled Series"

    creators: list[str] = []
    raw_created_by = payload.get("created_by")
    if isinstance(raw_created_by, list):
        for person in raw_created_by:
            if isinstance(person, dict):
                name = _clean_text(person.get("name"))
                if name and name not in creators:
                    creators.append(name)

    runtime: int | None = None
    raw_ep_runtimes = payload.get("episode_run_time")
    if isinstance(raw_ep_runtimes, list):
        for val in raw_ep_runtimes:
            if isinstance(val, int) and val > 0:
                runtime = val
                break
    if runtime is None and isinstance(payload.get("last_episode_to_air"), dict):
        ep_rt = payload["last_episode_to_air"].get("runtime")
        if isinstance(ep_rt, int) and ep_rt > 0:
            runtime = ep_rt

    raw_seasons = payload.get("number_of_seasons")
    season_count = int(raw_seasons) if isinstance(raw_seasons, int) and raw_seasons > 0 else None
    vote_avg, vote_count = _parse_rating(payload.get("vote_average"), payload.get("vote_count"))

    return MediaDetails(
        tmdb_id=tmdb_id,
        media_type="tv",
        title=title,
        release_year=extract_year(payload.get("first_air_date")),
        genres=_extract_genres(payload),
        overview=_clean_text(payload.get("overview")),
        runtime_minutes=runtime,
        director_or_creator=tuple(creators),
        cast=_extract_cast(payload),
        vote_average=vote_avg,
        vote_count=vote_count,
        poster_url=build_poster_url(payload.get("poster_path")),
        tmdb_url=f"{TMDB_WEB_BASE_URL}/tv/{tmdb_id}",
        season_count=season_count,
    )


def details_from_summary(summary: MediaSearchResult) -> MediaDetails:
    """Create fallback MediaDetails from a search summary if the detail endpoint fails."""
    genres = tuple(
        FALLBACK_GENRE_NAMES[gid]
        for gid in summary.genre_ids
        if gid in FALLBACK_GENRE_NAMES
    )
    return MediaDetails(
        tmdb_id=summary.tmdb_id,
        media_type=summary.media_type,
        title=summary.title,
        release_year=summary.release_year,
        genres=genres,
        overview=summary.overview,
        vote_average=summary.vote_average,
        vote_count=summary.vote_count,
        poster_url=summary.poster_url,
        tmdb_url=f"{TMDB_WEB_BASE_URL}/{summary.media_type}/{summary.tmdb_id}",
    )


class TMDBClient:
    """Asynchronous TMDB v3 API client."""

    def __init__(
        self,
        read_access_token: str | None,
        *,
        session: aiohttp.ClientSession | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._token = read_access_token.strip() if read_access_token else None
        self._external_session = session
        self._owned_session: aiohttp.ClientSession | None = None
        self._timeout_seconds = timeout_seconds

    @property
    def is_configured(self) -> bool:
        return bool(self._token)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._external_session is not None:
            return self._external_session
        if aiohttp is None:
            raise TMDBServiceError("aiohttp is not installed in this Python environment.")
        if self._owned_session is None or self._owned_session.closed:
            timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
            self._owned_session = aiohttp.ClientSession(timeout=timeout)
        return self._owned_session

    async def close(self) -> None:
        if self._owned_session is not None and not self._owned_session.closed:
            await self._owned_session.close()
            self._owned_session = None

    async def _get_json(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        if not self._token:
            raise TMDBConfigError(
                "TMDB search is not configured yet because `TMDB_API_READ_ACCESS_TOKEN` is missing."
            )

        session = await self._get_session()
        url = f"{TMDB_API_BASE_URL}{path}"
        headers = {
            "Authorization": f"Bearer {self._token}",
            "accept": "application/json",
        }

        try:
            async with session.get(url, headers=headers, params=params) as response:
                status = response.status
                if status in (401, 403):
                    raise TMDBConfigError(
                        "TMDB rejected the configured `TMDB_API_READ_ACCESS_TOKEN`. "
                        "Check that your TMDB Read Access Token is valid in Bot-Hosting.net."
                    )
                if status == 404:
                    raise TMDBNotFoundError("The requested title was not found on TMDB.")
                if status == 429:
                    raise TMDBRateLimitError(
                        "TMDB rate limit reached. Please wait a moment and try again."
                    )
                if status >= 500:
                    raise TMDBServiceError(
                        f"TMDB returned a temporary server error (HTTP {status}). Please try again soon."
                    )
                if status >= 400:
                    raise TMDBServiceError(
                        f"TMDB rejected the request (HTTP {status})."
                    )

                try:
                    data = await response.json()
                except Exception as exc:
                    raise TMDBServiceError("TMDB returned invalid JSON data.") from exc

                if not isinstance(data, dict):
                    raise TMDBServiceError("TMDB returned an unexpected data structure.")
                return data

        except (TMDBError, asyncio.CancelledError):
            raise
        except asyncio.TimeoutError as exc:
            raise TMDBTimeoutError(
                "TMDB took too long to respond. Please try your search again."
            ) from exc
        except Exception as exc:
            if aiohttp is not None and isinstance(exc, aiohttp.ClientError):
                raise TMDBServiceError(
                    "Could not connect to TMDB right now. Please try again in a moment."
                ) from exc
            raise TMDBServiceError("Unexpected error communicating with TMDB.") from exc

    async def search_titles(
        self,
        query: str,
        *,
        explicit_year: int | None = None,
        content_type: Literal["all", "movie", "tv"] = "all",
    ) -> list[MediaSearchResult]:
        """Search TMDB for movies and/or TV series and rank the results."""
        hints = parse_query_hints(query)
        search_text = hints.clean_title if hints.detected_year is not None else hints.raw_query
        if not search_text:
            return []

        if content_type == "movie":
            endpoint = "/search/movie"
            default_media_type: Literal["movie", "tv"] | None = "movie"
        elif content_type == "tv":
            endpoint = "/search/tv"
            default_media_type = "tv"
        else:
            endpoint = "/search/multi"
            default_media_type = None

        params: dict[str, str] = {
            "query": search_text,
            "include_adult": "false",
            "language": "en-US",
            "page": "1",
        }
        year_filter = explicit_year if explicit_year is not None else hints.detected_year
        if year_filter is not None and content_type == "movie":
            params["year"] = str(year_filter)
        elif year_filter is not None and content_type == "tv":
            params["first_air_date_year"] = str(year_filter)

        payload = await self._get_json(endpoint, params=params)
        parsed = parse_search_results(payload, default_media_type=default_media_type)

        # If a trailing year was stripped (e.g. "Blade Runner 2049" -> "Blade Runner")
        # and the user didn't pass an explicit year, also run raw_query on multi/type search
        # if parsed results didn't already include an exact match.
        if (
            hints.detected_year is not None
            and explicit_year is None
            and hints.raw_query != search_text
        ):
            raw_norm = _normalize_for_match(hints.raw_query)
            if not any(_normalize_for_match(item.title) == raw_norm for item in parsed):
                alt_params = {
                    "query": hints.raw_query,
                    "include_adult": "false",
                    "language": "en-US",
                    "page": "1",
                }
                try:
                    alt_payload = await self._get_json(endpoint, params=alt_params)
                    parsed.extend(
                        parse_search_results(alt_payload, default_media_type=default_media_type)
                    )
                except TMDBError:
                    pass

        return rank_search_results(
            parsed,
            hints.raw_query,
            explicit_year=explicit_year,
            content_type=content_type,
        )

    async def get_details(self, media_type: Literal["movie", "tv"], tmdb_id: int) -> MediaDetails:
        """Retrieve detailed metadata and credits for a single movie or TV series."""
        endpoint = f"/movie/{tmdb_id}" if media_type == "movie" else f"/tv/{tmdb_id}"
        payload = await self._get_json(
            endpoint,
            params={"append_to_response": "credits", "language": "en-US"},
        )
        if media_type == "movie":
            return parse_movie_details(payload)
        return parse_tv_details(payload)

    async def enrich_results(
        self,
        summaries: Sequence[MediaSearchResult],
        cache: dict[tuple[str, int], MediaDetails],
    ) -> list[MediaDetails]:
        """Fetch and cache details for a page of search results (typically up to 3 items)."""
        missing = [item for item in summaries if (item.media_type, item.tmdb_id) not in cache]

        if missing:
            fetched = await asyncio.gather(
                *(self.get_details(item.media_type, item.tmdb_id) for item in missing),
                return_exceptions=True,
            )
            for item, outcome in zip(missing, fetched):
                key = (item.media_type, item.tmdb_id)
                if isinstance(outcome, (TMDBConfigError, TMDBRateLimitError)):
                    raise outcome
                if isinstance(outcome, Exception):
                    logger.warning(
                        "Falling back to summary metadata for %s %s: %s",
                        item.media_type,
                        item.tmdb_id,
                        outcome,
                    )
                    cache[key] = details_from_summary(item)
                else:
                    cache[key] = outcome

        return [
            cache.get((item.media_type, item.tmdb_id), details_from_summary(item))
            for item in summaries
        ]
