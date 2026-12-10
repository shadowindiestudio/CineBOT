"""Automated tests for TMDB service, ranking, /search, pagination, and /help & /about."""

from __future__ import annotations

import asyncio
import unittest
from typing import Any

from tests._discord_stub import install_discord_stub_if_missing

install_discord_stub_if_missing()

import discord  # noqa: E402
from cogs import core as core_cog  # noqa: E402
from cogs import search as search_cog  # noqa: E402
from services.tmdb import (  # noqa: E402
    MediaDetails,
    MediaSearchResult,
    TMDBClient,
    TMDBConfigError,
    TMDBRateLimitError,
    TMDBServiceError,
    TMDBTimeoutError,
    parse_movie_details,
    parse_search_results,
    parse_tv_details,
    rank_search_results,
)


class _FakeResponse:
    def __init__(self, status: int, json_data: Any = None, json_exc: Exception | None = None) -> None:
        self.status = status
        self._json_data = json_data
        self._json_exc = json_exc

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    async def json(self) -> Any:
        if self._json_exc is not None:
            raise self._json_exc
        return self._json_data


class _FakeSession:
    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, str] | None]] = []

    def get(self, url: str, *, headers: dict[str, str], params: dict[str, str] | None = None) -> Any:
        self.calls.append((url, params))
        for suffix, outcome in self.routes.items():
            if url.endswith(suffix):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        return _FakeResponse(404, {"status_message": "Not found"})


class _FakeInteractionResponse:
    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []
        self.deferred = False

    def is_done(self) -> bool:
        return self.deferred or bool(self.sent_messages)

    async def send_message(self, content: str | None = None, **kwargs: Any) -> None:
        self.sent_messages.append({"content": content, **kwargs})

    async def defer(self, **kwargs: Any) -> None:
        self.deferred = True


class _FakeFollowup:
    def __init__(self) -> None:
        self.sent_messages: list[dict[str, Any]] = []

    async def send(self, content: str | None = None, **kwargs: Any) -> "_FakeMessage":
        payload = {"content": content, **kwargs}
        self.sent_messages.append(payload)
        return _FakeMessage(payload)


class _FakeMessage:
    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self.edits: list[dict[str, Any]] = []
        self.initial = initial or {}

    async def edit(self, **kwargs: Any) -> None:
        self.edits.append(kwargs)


class _FakeUser:
    def __init__(self, user_id: int) -> None:
        self.id = user_id


class _FakeInteraction:
    def __init__(self, user_id: int, message: _FakeMessage | None = None) -> None:
        self.user = _FakeUser(user_id)
        self.response = _FakeInteractionResponse()
        self.followup = _FakeFollowup()
        self.message = message


class TMDBParsingTests(unittest.TestCase):
    def test_parse_search_results_filters_people_and_deduplicates(self) -> None:
        payload = {
            "results": [
                {"id": 99, "media_type": "person", "name": "Christopher Nolan"},
                {
                    "id": 157336,
                    "media_type": "movie",
                    "title": "Interstellar",
                    "release_date": "2014-11-05",
                    "poster_path": "/gEU2QniE6E77NI6lCU6MxlNBvIx.jpg",
                    "genre_ids": [12, 18, 878],
                    "vote_average": 8.43,
                    "vote_count": 34000,
                    "popularity": 120.5,
                },
                {
                    "id": 157336,
                    "media_type": "movie",
                    "title": "Interstellar",
                    "release_date": "2014-11-05",
                },
                {
                    "id": 70523,
                    "media_type": "tv",
                    "name": "Dark",
                    "first_air_date": "2017-12-01",
                    "poster_path": None,
                    "vote_average": 0,
                    "vote_count": 0,
                    "popularity": 45.0,
                },
            ]
        }

        results = parse_search_results(payload)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].media_type, "movie")
        self.assertEqual(results[0].release_year, 2014)
        self.assertEqual(results[0].vote_average, 8.4)
        self.assertIn("https://image.tmdb.org/t/p/w500/", results[0].poster_url or "")

        self.assertEqual(results[1].media_type, "tv")
        self.assertEqual(results[1].title, "Dark")
        self.assertIsNone(results[1].poster_url)
        self.assertIsNone(results[1].vote_average)

    def test_parse_movie_and_tv_details_distinguish_director_and_creator(self) -> None:
        movie_payload = {
            "id": 157336,
            "title": "Interstellar",
            "release_date": "2014-11-05",
            "runtime": 169,
            "genres": [{"id": 12, "name": "Adventure"}, {"id": 878, "name": "Science Fiction"}],
            "overview": "Explorers travel through a wormhole.",
            "vote_average": 8.4,
            "vote_count": 35000,
            "poster_path": "/interstellar.jpg",
            "credits": {
                "crew": [{"name": "Christopher Nolan", "job": "Director"}],
                "cast": [
                    {"name": "Matthew McConaughey", "order": 0},
                    {"name": "Anne Hathaway", "order": 1},
                ],
            },
        }
        tv_payload = {
            "id": 70523,
            "name": "Dark",
            "first_air_date": "2017-12-01",
            "episode_run_time": [53],
            "number_of_seasons": 3,
            "genres": [{"id": 18, "name": "Drama"}],
            "overview": "A missing child sets four families on a frantic hunt.",
            "created_by": [{"name": "Baran bo Odar"}, {"name": "Jantje Friese"}],
            "credits": {"cast": [{"name": "Louis Hofmann", "order": 0}]},
        }

        movie = parse_movie_details(movie_payload)
        tv = parse_tv_details(tv_payload)

        self.assertEqual(movie.creator_role_label, "Director")
        self.assertEqual(movie.year_label, "Release Year")
        self.assertEqual(movie.runtime_label, "Runtime")
        self.assertEqual(movie.director_or_creator, ("Christopher Nolan",))
        self.assertEqual(movie.runtime_minutes, 169)

        self.assertEqual(tv.creator_role_label, "Creator")
        self.assertEqual(tv.year_label, "First-Air Year")
        self.assertEqual(tv.runtime_label, "Episode Runtime")
        self.assertEqual(tv.director_or_creator, ("Baran bo Odar", "Jantje Friese"))
        self.assertEqual(tv.season_count, 3)

    def test_unexpected_payload_raises_service_error(self) -> None:
        with self.assertRaises(TMDBServiceError):
            parse_search_results(["not", "a", "dict"])


class RankingTests(unittest.TestCase):
    def test_ranking_prioritizes_exact_title_and_year_hint(self) -> None:
        dune_1984 = MediaSearchResult(
            tmdb_id=841,
            media_type="movie",
            title="Dune",
            release_year=1984,
            popularity=50.0,
            vote_count=3000,
        )
        dune_2021 = MediaSearchResult(
            tmdb_id=438631,
            media_type="movie",
            title="Dune",
            release_year=2021,
            popularity=60.0,
            vote_count=12000,
        )
        dune_doc = MediaSearchResult(
            tmdb_id=999,
            media_type="movie",
            title="Jodorowsky's Dune",
            release_year=2013,
            popularity=15.0,
            vote_count=800,
        )

        ranked_1984 = rank_search_results([dune_2021, dune_doc, dune_1984], "Dune 1984")
        self.assertEqual(ranked_1984[0].tmdb_id, 841)

        ranked_2021 = rank_search_results([dune_1984, dune_doc, dune_2021], "Dune", explicit_year=2021)
        self.assertEqual(ranked_2021[0].tmdb_id, 438631)

    def test_ranking_preserves_titles_ending_with_year(self) -> None:
        br_1982 = MediaSearchResult(
            tmdb_id=78,
            media_type="movie",
            title="Blade Runner",
            release_year=1982,
            popularity=90.0,
            vote_count=13000,
        )
        br_2049 = MediaSearchResult(
            tmdb_id=335984,
            media_type="movie",
            title="Blade Runner 2049",
            release_year=2017,
            popularity=75.0,
            vote_count=13000,
        )

        ranked = rank_search_results([br_1982, br_2049], "Blade Runner 2049")
        self.assertEqual(ranked[0].tmdb_id, 335984)

    def test_content_type_filter_separates_movies_and_tv(self) -> None:
        movie = MediaSearchResult(tmdb_id=1, media_type="movie", title="Fargo", release_year=1996)
        tv = MediaSearchResult(tmdb_id=2, media_type="tv", title="Fargo", release_year=2014)

        self.assertEqual([r.media_type for r in rank_search_results([movie, tv], "Fargo", content_type="tv")], ["tv"])
        self.assertEqual([r.media_type for r in rank_search_results([movie, tv], "Fargo", content_type="movie")], ["movie"])


class TMDBClientAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_credentials_raises_tmdb_config_error(self) -> None:
        client = TMDBClient(None)
        self.assertFalse(client.is_configured)
        with self.assertRaises(TMDBConfigError):
            await client.search_titles("Interstellar")

    async def test_invalid_credentials_and_rate_limit_and_timeout(self) -> None:
        unauth_session = _FakeSession({"/search/multi": _FakeResponse(401, {})})
        with self.assertRaises(TMDBConfigError):
            await TMDBClient("bad-token", session=unauth_session).search_titles("Interstellar")  # type: ignore[arg-type]

        rate_session = _FakeSession({"/search/multi": _FakeResponse(429, {})})
        with self.assertRaises(TMDBRateLimitError):
            await TMDBClient("token", session=rate_session).search_titles("Interstellar")  # type: ignore[arg-type]

        timeout_session = _FakeSession({"/search/multi": asyncio.TimeoutError()})
        with self.assertRaises(TMDBTimeoutError):
            await TMDBClient("token", session=timeout_session).search_titles("Interstellar")  # type: ignore[arg-type]

    async def test_enrich_results_gracefully_handles_missing_detail_record(self) -> None:
        session = _FakeSession({"/movie/123": _FakeResponse(404, {})})
        client = TMDBClient("token", session=session)  # type: ignore[arg-type]
        summary = MediaSearchResult(
            tmdb_id=123,
            media_type="movie",
            title="Obscure Film",
            release_year=2020,
            genre_ids=(18,),
        )
        cache: dict[tuple[str, int], MediaDetails] = {}
        details_list = await client.enrich_results([summary], cache)

        self.assertEqual(len(details_list), 1)
        self.assertEqual(details_list[0].title, "Obscure Film")
        self.assertEqual(details_list[0].genres, ("Drama",))
        self.assertIsNone(details_list[0].poster_url)
        self.assertIsNone(details_list[0].runtime_minutes)


class SearchWorkflowAndCoreTests(unittest.IsolatedAsyncioTestCase):
    def test_pagination_splits_three_per_page(self) -> None:
        items = [
            MediaSearchResult(tmdb_id=i, media_type="movie", title=f"Movie {i}")
            for i in range(1, 8)
        ]
        page0, idx0, total = search_cog.paginate_items(items, page=0)
        page2, idx2, _ = search_cog.paginate_items(items, page=99)

        self.assertEqual(total, 3)
        self.assertEqual(idx0, 0)
        self.assertEqual([m.tmdb_id for m in page0], [1, 2, 3])
        self.assertEqual(idx2, 2)
        self.assertEqual([m.tmdb_id for m in page2], [7])

    async def test_search_command_missing_token_returns_friendly_error(self) -> None:
        bot = discord.ext.commands.Bot()
        cog = search_cog.SearchCog(bot, TMDBClient(None))
        interaction = _FakeInteraction(user_id=111)

        await cog.search_command(interaction, query="Interstellar")  # type: ignore[arg-type]

        self.assertEqual(len(interaction.response.sent_messages), 1)
        msg = interaction.response.sent_messages[0]
        self.assertTrue(msg["ephemeral"])
        self.assertIn("TMDB_API_READ_ACCESS_TOKEN", msg["content"])

    async def test_search_command_empty_results_returns_helpful_message(self) -> None:
        session = _FakeSession({"/search/multi": _FakeResponse(200, {"results": []})})
        bot = discord.ext.commands.Bot()
        cog = search_cog.SearchCog(bot, TMDBClient("token", session=session))  # type: ignore[arg-type]
        interaction = _FakeInteraction(user_id=111)

        await cog.search_command(interaction, query="zzzznotamovie12345")  # type: ignore[arg-type]

        self.assertTrue(interaction.response.deferred)
        self.assertEqual(len(interaction.followup.sent_messages), 1)
        self.assertIn("No movies or TV series matched", interaction.followup.sent_messages[0]["content"])

    async def test_search_pagination_selection_and_initiator_guard(self) -> None:
        search_payload = {
            "results": [
                {
                    "id": i,
                    "media_type": "movie" if i != 2 else "tv",
                    "title" if i != 2 else "name": f"Title {i}",
                    "release_date" if i != 2 else "first_air_date": f"202{i % 5}-01-01",
                    "popularity": float(50 - i),
                }
                for i in range(1, 5)
            ]
        }
        routes = {
            "/search/multi": _FakeResponse(200, search_payload),
            "/movie/1": _FakeResponse(200, {"id": 1, "title": "Title 1", "release_date": "2021-01-01", "runtime": 120, "genres": [{"name": "Sci-Fi"}], "credits": {"crew": [{"name": "Dir 1", "job": "Director"}], "cast": [{"name": "Actor A", "order": 0}]}}),
            "/tv/2": _FakeResponse(200, {"id": 2, "name": "Title 2", "first_air_date": "2022-01-01", "episode_run_time": [45], "created_by": [{"name": "Creator 2"}], "credits": {"cast": []}}),
            "/movie/3": _FakeResponse(200, {"id": 3, "title": "Title 3", "release_date": "2023-01-01"}),
            "/movie/4": _FakeResponse(200, {"id": 4, "title": "Title 4", "release_date": "2024-01-01"}),
        }
        session = _FakeSession(routes)
        bot = discord.ext.commands.Bot()
        cog = search_cog.SearchCog(bot, TMDBClient("token", session=session))  # type: ignore[arg-type]
        search_interaction = _FakeInteraction(user_id=111)

        await cog.search_command(search_interaction, query="Title")  # type: ignore[arg-type]

        sent = search_interaction.followup.sent_messages[0]
        self.assertEqual(len(sent["embeds"]), 3)
        view: search_cog.SearchResultsView = sent["view"]
        self.assertTrue(view._prev_button.disabled)
        self.assertFalse(view._next_button.disabled)

        # Non-initiator is blocked politely
        other_user_interaction = _FakeInteraction(user_id=999)
        allowed = await view.interaction_check(other_user_interaction)  # type: ignore[arg-type]
        self.assertFalse(allowed)
        self.assertTrue(other_user_interaction.response.sent_messages[0]["ephemeral"])

        # Initiator selects result #2 (TV Series -> Creator label, no Director)
        select_interaction = _FakeInteraction(user_id=111)
        await view.handle_select(select_interaction, slot_index=1)  # type: ignore[arg-type]
        detail_embed = select_interaction.response.sent_messages[0]["embed"]
        field_names = [f["name"] for f in detail_embed.fields]
        self.assertIn("Creator", field_names)
        self.assertNotIn("Director", field_names)

        # Initiator clicks Next -> shows 4th item on Page 2
        msg = _FakeMessage()
        next_interaction = _FakeInteraction(user_id=111, message=msg)
        await view.handle_page_change(next_interaction, delta=1)  # type: ignore[arg-type]
        self.assertEqual(view.page, 1)
        self.assertEqual(len(msg.edits), 1)
        self.assertEqual(len(msg.edits[0]["embeds"]), 1)
        self.assertFalse(view._prev_button.disabled)
        self.assertTrue(view._next_button.disabled)

    async def test_help_and_about_commands_still_work_and_mention_search(self) -> None:
        bot = discord.ext.commands.Bot()
        cog = core_cog.CoreCog(bot)

        help_interaction = _FakeInteraction(user_id=111)
        await cog.help_command(help_interaction)  # type: ignore[arg-type]
        help_embed = help_interaction.response.sent_messages[0]["embed"]
        help_text = " ".join(f["value"] for f in help_embed.fields)
        self.assertIn("/search", help_text)
        self.assertIn("/help", help_text)
        self.assertIn("/about", help_text)

        about_interaction = _FakeInteraction(user_id=111)
        await cog.about_command(about_interaction)  # type: ignore[arg-type]
        about_embed = about_interaction.response.sent_messages[0]["embed"]
        about_text = " ".join(f["value"] for f in about_embed.fields)
        self.assertIn("independent", about_text.lower())
        self.assertIn("TMDB", about_text)


if __name__ == "__main__":
    unittest.main()
