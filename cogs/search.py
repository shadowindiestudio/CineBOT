"""Movie and TV series discovery command (/search) and Discord UI interactions."""

from __future__ import annotations

import logging
import math
from typing import Literal, Optional, Sequence

import discord
from discord import app_commands
from discord.ext import commands

from services.tmdb import (
    TMDB_ATTRIBUTION_TEXT,
    MediaDetails,
    MediaSearchResult,
    TMDBClient,
    TMDBConfigError,
    TMDBError,
    TMDBRateLimitError,
    TMDBTimeoutError,
)

RESULTS_PER_PAGE = 3
VIEW_TIMEOUT_SECONDS = 300.0

logger = logging.getLogger("cinebot.search")


def paginate_items(
    items: Sequence[MediaSearchResult],
    page: int,
    per_page: int = RESULTS_PER_PAGE,
) -> tuple[list[MediaSearchResult], int, int]:
    """Return (page_items, clamped_page_index, total_pages) for 0-indexed pagination."""
    if per_page <= 0:
        raise ValueError("per_page must be positive.")
    total_items = len(items)
    if total_items == 0:
        return [], 0, 1

    total_pages = math.ceil(total_items / per_page)
    clamped_page = max(0, min(page, total_pages - 1))
    start = clamped_page * per_page
    end = start + per_page
    return list(items[start:end]), clamped_page, total_pages


def format_runtime(minutes: int | None) -> str | None:
    """Format a positive runtime in minutes cleanly (e.g. '2h 49m (169 min)')."""
    if minutes is None or minutes <= 0:
        return None
    hours, mins = divmod(minutes, 60)
    if hours > 0 and mins > 0:
        return f"{hours}h {mins}m ({minutes} min)"
    if hours > 0:
        return f"{hours}h ({minutes} min)"
    return f"{minutes} min"


def format_rating(vote_average: float | None, vote_count: int) -> str | None:
    """Format a TMDB rating when vote data is available."""
    if vote_average is None or vote_count <= 0:
        return None
    return f"{vote_average:.1f} / 10 ({vote_count:,} votes)"


def truncate_text(text: str, max_length: int) -> str:
    """Shorten text cleanly at a word boundary when needed."""
    cleaned = text.strip()
    if len(cleaned) <= max_length:
        return cleaned
    cutoff = max(1, max_length - 1)
    sliced = cleaned[:cutoff].rsplit(" ", 1)[0].rstrip(" ,;:-")
    if not sliced:
        sliced = cleaned[:cutoff].rstrip()
    return f"{sliced}…"


def build_page_header(query: str, page: int, total_pages: int, total_results: int) -> str:
    """Build the concise status line shown above search result embeds."""
    safe_query = truncate_text(query.replace("`", ""), 80)
    return (
        f"Results for **{safe_query}** • "
        f"Page {page + 1} of {total_pages} ({total_results} match{'es' if total_results != 1 else ''})"
    )


def build_result_card_embed(
    details: MediaDetails,
    *,
    slot_number: int,
    include_attribution: bool = False,
) -> discord.Embed:
    """Build a compact embed card for a single movie or TV series search result."""
    year_suffix = f" ({details.release_year})" if details.release_year else ""
    title = truncate_text(f"{slot_number}. {details.title}{year_suffix}", 256)
    color = discord.Color.blurple() if details.media_type == "movie" else discord.Color.teal()

    embed = discord.Embed(
        title=title,
        url=details.tmdb_url or None,
        color=color,
    )
    if details.poster_url:
        embed.set_thumbnail(url=details.poster_url)

    embed.add_field(name="Type", value=details.content_type_label, inline=True)
    if details.release_year is not None:
        embed.add_field(name=details.year_label, value=str(details.release_year), inline=True)
    if details.genres:
        embed.add_field(name="Genres", value=", ".join(details.genres[:3]), inline=True)
    if details.director_or_creator:
        embed.add_field(
            name=details.creator_role_label,
            value=", ".join(details.director_or_creator[:3]),
            inline=True,
        )
    runtime_text = format_runtime(details.runtime_minutes)
    if runtime_text:
        embed.add_field(name=details.runtime_label, value=runtime_text, inline=True)
    rating_text = format_rating(details.vote_average, details.vote_count)
    if rating_text:
        embed.add_field(name="Rating", value=rating_text, inline=True)

    if include_attribution:
        embed.set_footer(text=TMDB_ATTRIBUTION_TEXT)

    return embed


def build_detail_embed(details: MediaDetails) -> discord.Embed:
    """Build the full detail embed shown when a user selects a movie or TV series."""
    year_suffix = f" ({details.release_year})" if details.release_year else ""
    title = truncate_text(f"{details.title}{year_suffix}", 256)
    overview = (
        truncate_text(details.overview, 1000)
        if details.overview
        else "No overview is available on TMDB for this title."
    )
    color = discord.Color.blurple() if details.media_type == "movie" else discord.Color.teal()

    embed = discord.Embed(
        title=title,
        url=details.tmdb_url or None,
        description=overview,
        color=color,
    )
    if details.poster_url:
        embed.set_image(url=details.poster_url)

    type_value = details.content_type_label
    if details.media_type == "tv" and details.season_count:
        type_value = f"{type_value} ({details.season_count} season{'s' if details.season_count != 1 else ''})"
    embed.add_field(name="Type", value=type_value, inline=True)

    if details.release_year is not None:
        embed.add_field(name=details.year_label, value=str(details.release_year), inline=True)
    if details.genres:
        embed.add_field(name="Genres", value=", ".join(details.genres), inline=True)

    runtime_text = format_runtime(details.runtime_minutes)
    if runtime_text:
        embed.add_field(name=details.runtime_label, value=runtime_text, inline=True)

    if details.director_or_creator:
        embed.add_field(
            name=details.creator_role_label,
            value=", ".join(details.director_or_creator),
            inline=True,
        )

    rating_text = format_rating(details.vote_average, details.vote_count)
    if rating_text:
        embed.add_field(name="Rating", value=rating_text, inline=True)

    if details.cast:
        embed.add_field(name="Main Cast", value=", ".join(details.cast), inline=False)

    embed.set_footer(text=TMDB_ATTRIBUTION_TEXT)
    return embed


def build_page_embeds(page_details: Sequence[MediaDetails]) -> list[discord.Embed]:
    """Build all result card embeds for the current search page."""
    last_index = len(page_details) - 1
    return [
        build_result_card_embed(
            details,
            slot_number=index + 1,
            include_attribution=(index == last_index),
        )
        for index, details in enumerate(page_details)
    ]


class _SelectResultButton(discord.ui.Button["SearchResultsView"]):
    """Button that opens detailed information for one of the 3 visible results."""

    def __init__(self, slot_index: int) -> None:
        super().__init__(
            label=f"Select {slot_index + 1}",
            style=discord.ButtonStyle.primary,
            row=0,
        )
        self.slot_index = slot_index

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.view is None:
            return
        await self.view.handle_select(interaction, self.slot_index)


class _PageButton(discord.ui.Button["SearchResultsView"]):
    """Previous / Next pagination button."""

    def __init__(self, *, label: str, delta: int) -> None:
        super().__init__(
            label=label,
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        self.delta = delta

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.view is None:
            return
        await self.view.handle_page_change(interaction, self.delta)


class SearchResultsView(discord.ui.View):
    """Interactive pagination and result selection view for /search."""

    def __init__(
        self,
        *,
        tmdb: TMDBClient,
        query: str,
        results: list[MediaSearchResult],
        detail_cache: dict[tuple[str, int], MediaDetails],
        initiator_id: int,
        page: int = 0,
    ) -> None:
        super().__init__(timeout=VIEW_TIMEOUT_SECONDS)
        self.tmdb = tmdb
        self.query = query
        self.results = results
        self.detail_cache = detail_cache
        self.initiator_id = initiator_id
        self.page = page
        self.message: discord.Message | None = None

        self._select_buttons = [_SelectResultButton(i) for i in range(RESULTS_PER_PAGE)]
        self._prev_button = _PageButton(label="◀ Previous", delta=-1)
        self._next_button = _PageButton(label="Next ▶", delta=1)

        for button in self._select_buttons:
            self.add_item(button)
        self.add_item(self._prev_button)
        self.add_item(self._next_button)

        self._sync_button_states()

    def _current_page_items(self) -> tuple[list[MediaSearchResult], int]:
        page_items, clamped_page, total_pages = paginate_items(
            self.results,
            self.page,
            RESULTS_PER_PAGE,
        )
        self.page = clamped_page
        return page_items, total_pages

    def _sync_button_states(self) -> None:
        page_items, total_pages = self._current_page_items()
        for slot_index, button in enumerate(self._select_buttons):
            if slot_index < len(page_items):
                item = page_items[slot_index]
                button.disabled = False
                button.label = truncate_text(f"{slot_index + 1}: {item.title}", 36)
            else:
                button.disabled = True
                button.label = f"Select {slot_index + 1}"

        self._prev_button.disabled = self.page <= 0
        self._next_button.disabled = self.page >= total_pages - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Restrict search controls to the user who initiated the /search command."""
        if interaction.user.id != self.initiator_id:
            try:
                await interaction.response.send_message(
                    "Only the person who started this search can use these buttons. "
                    "Use `/search` to start your own search!",
                    ephemeral=True,
                )
            except (discord.HTTPException, discord.NotFound):
                pass
            return False
        return True

    async def handle_page_change(self, interaction: discord.Interaction, delta: int) -> None:
        """Switch to the previous or next page while preserving cached details."""
        try:
            await interaction.response.defer()
        except (discord.HTTPException, discord.NotFound):
            return

        total_pages = max(1, math.ceil(len(self.results) / RESULTS_PER_PAGE))
        target_page = max(0, min(self.page + delta, total_pages - 1))
        if target_page == self.page:
            return

        self.page = target_page
        page_items, total_pages = self._current_page_items()

        try:
            page_details = await self.tmdb.enrich_results(page_items, self.detail_cache)
        except TMDBError as exc:
            await self._send_ephemeral_followup(interaction, str(exc))
            return

        self._sync_button_states()
        content = build_page_header(
            self.query,
            page=self.page,
            total_pages=total_pages,
            total_results=len(self.results),
        )
        embeds = build_page_embeds(page_details)

        try:
            if interaction.message is not None:
                await interaction.message.edit(content=content, embeds=embeds, view=self)
        except (discord.HTTPException, discord.NotFound):
            logger.warning("Could not update search message on page change (message unavailable).")

    async def handle_select(self, interaction: discord.Interaction, slot_index: int) -> None:
        """Display the detailed card for a selected result while keeping the list usable."""
        page_items, _ = self._current_page_items()
        if slot_index >= len(page_items):
            await self._send_ephemeral_response(interaction, "That result slot is empty.")
            return

        selected_item = page_items[slot_index]
        cache_key = (selected_item.media_type, selected_item.tmdb_id)
        cached_details = self.detail_cache.get(cache_key)

        if cached_details is not None:
            try:
                await interaction.response.send_message(embed=build_detail_embed(cached_details))
            except (discord.HTTPException, discord.NotFound):
                logger.warning("Could not respond to select interaction (expired or unavailable).")
            return

        try:
            await interaction.response.defer()
        except (discord.HTTPException, discord.NotFound):
            return

        try:
            enriched = await self.tmdb.enrich_results([selected_item], self.detail_cache)
            details = enriched[0]
        except TMDBError as exc:
            await self._send_ephemeral_followup(interaction, str(exc))
            return

        try:
            await interaction.followup.send(embed=build_detail_embed(details))
        except (discord.HTTPException, discord.NotFound):
            logger.warning("Could not send selected details followup (interaction expired).")

    async def _send_ephemeral_response(
        self,
        interaction: discord.Interaction,
        message: str,
    ) -> None:
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except (discord.HTTPException, discord.NotFound):
            pass

    async def _send_ephemeral_followup(
        self,
        interaction: discord.Interaction,
        message: str,
    ) -> None:
        try:
            await interaction.followup.send(message, ephemeral=True)
        except (discord.HTTPException, discord.NotFound):
            pass

    async def on_timeout(self) -> None:
        """Disable buttons cleanly when the search view expires."""
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.HTTPException, discord.NotFound):
                pass


class SearchCog(commands.Cog):
    """Provides the /search movie and TV series discovery workflow."""

    def __init__(self, bot: commands.Bot, tmdb_client: TMDBClient) -> None:
        self.bot = bot
        self.tmdb = tmdb_client

    async def cog_unload(self) -> None:
        await self.tmdb.close()

    @app_commands.command(
        name="search",
        description="Search for movies and TV series on TMDB.",
    )
    @app_commands.describe(
        query="Title to search for (you can include a release year, e.g. Dune 2021)",
        content_type="Optional filter: Movies only or TV Series only",
        year="Optional release or first-air year to improve matching",
    )
    @app_commands.choices(
        content_type=[
            app_commands.Choice(name="All (Movies & TV)", value="all"),
            app_commands.Choice(name="Movies only", value="movie"),
            app_commands.Choice(name="TV Series only", value="tv"),
        ]
    )
    async def search_command(
        self,
        interaction: discord.Interaction,
        query: str,
        content_type: Optional[app_commands.Choice[str]] = None,
        year: Optional[app_commands.Range[int, 1888, 2100]] = None,
    ) -> None:
        clean_query = " ".join(query.strip().split())
        if not clean_query:
            await interaction.response.send_message(
                "Please provide a movie or TV series title to search for.",
                ephemeral=True,
            )
            return

        if not self.tmdb.is_configured:
            await interaction.response.send_message(
                "Movie search is not configured yet because `TMDB_API_READ_ACCESS_TOKEN` "
                "is missing. Add your TMDB API Read Access Token in your hosting environment "
                "and restart the bot. `/help` and `/about` continue working in the meantime.",
                ephemeral=True,
            )
            return

        selected_type: Literal["all", "movie", "tv"] = (
            content_type.value if content_type is not None else "all"  # type: ignore[assignment]
        )

        await interaction.response.defer()

        try:
            results = await self.tmdb.search_titles(
                clean_query,
                explicit_year=year,
                content_type=selected_type,
            )
        except (TMDBConfigError, TMDBRateLimitError, TMDBTimeoutError, TMDBError) as exc:
            logger.warning("TMDB search error for query %r: %s", clean_query, exc)
            await interaction.followup.send(str(exc), ephemeral=True)
            return

        if not results:
            type_hint = (
                "movies" if selected_type == "movie"
                else "TV series" if selected_type == "tv"
                else "movies or TV series"
            )
            await interaction.followup.send(
                f"No {type_hint} matched **{truncate_text(clean_query, 80)}**. "
                "Try checking the spelling or searching without extra words."
            )
            return

        detail_cache: dict[tuple[str, int], MediaDetails] = {}
        page_items, _, total_pages = paginate_items(results, page=0, per_page=RESULTS_PER_PAGE)

        try:
            page_details = await self.tmdb.enrich_results(page_items, detail_cache)
        except TMDBError as exc:
            logger.warning("TMDB detail enrichment error for query %r: %s", clean_query, exc)
            await interaction.followup.send(str(exc), ephemeral=True)
            return

        view = SearchResultsView(
            tmdb=self.tmdb,
            query=clean_query,
            results=results,
            detail_cache=detail_cache,
            initiator_id=interaction.user.id,
            page=0,
        )
        content = build_page_header(
            clean_query,
            page=0,
            total_pages=total_pages,
            total_results=len(results),
        )
        embeds = build_page_embeds(page_details)

        message = await interaction.followup.send(
            content=content,
            embeds=embeds,
            view=view,
            wait=True,
        )
        view.message = message


async def setup(bot: commands.Bot) -> None:
    """Register SearchCog using the TMDB token from bot.config."""
    config = getattr(bot, "config", None)
    tmdb_token = getattr(config, "tmdb_read_access_token", None)
    tmdb_client = TMDBClient(tmdb_token)
    await bot.add_cog(SearchCog(bot, tmdb_client))
