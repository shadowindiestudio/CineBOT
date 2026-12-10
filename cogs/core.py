"""Core slash commands for CINEBOT (/help and /about)."""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands


def build_help_embed() -> discord.Embed:
    """Build the embed returned by the /help slash command."""
    embed = discord.Embed(
        title="CINEBOT Help",
        description=(
            "CINEBOT is a Discord-based movie and TV discovery bot. Search by title, "
            "browse ranked matches, and open full details directly inside Discord."
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Currently Available Commands",
        value=(
            "- `/search query:` — Search TMDB for movies and TV series (optional `content_type` and `year` filters).\n"
            "- `/help` — Show available commands, how search works, and what is planned next.\n"
            "- `/about` — View project information and the independent-project disclaimer."
        ),
        inline=False,
    )
    embed.add_field(
        name="How `/search` Works",
        value=(
            "1. Run `/search query: Interstellar` (you can include a year or pick a type filter).\n"
            "2. CINEBOT ranks movies and TV series and shows **3 results per page**.\n"
            "3. Use **◀ Previous** and **Next ▶** to browse more pages.\n"
            "4. Tap a **Select** button to view the full overview, cast, director/creator, runtime, and rating."
        ),
        inline=False,
    )
    embed.add_field(
        name="Planned Features (Not Yet Implemented)",
        value=(
            "- **Categorized web resources via DM** — Trailers, reviews, analysis, streaming, soundtracks, and related titles.\n"
            "- **History & caching** — User search history and faster cached lookups.\n"
            "- **Server administration** — Per-server settings and permission controls."
        ),
        inline=False,
    )
    embed.set_footer(text="CINEBOT Phase 3A • Movie & TV discovery powered by TMDB.")
    return embed


def build_about_embed() -> discord.Embed:
    """Build the embed returned by the /about slash command."""
    embed = discord.Embed(
        title="About CINEBOT",
        description=(
            "CINEBOT is a personal, independent Discord bot focused on simple, "
            "reliable movie and TV series discovery directly inside Discord."
        ),
        color=discord.Color.dark_teal(),
    )
    embed.add_field(
        name="Technology & Metadata",
        value=(
            "Built in Python using `discord.py`. Movie and TV metadata and poster "
            "images are provided by the TMDB API."
        ),
        inline=False,
    )
    embed.add_field(
        name="Independent Project Disclaimer",
        value=(
            "CINEBOT is an independent personal side project, not a commercial product "
            "or official service. It uses the TMDB API but is not endorsed or certified "
            "by TMDB, and is not affiliated with Discord or any studio or streaming service. "
            "CINEBOT does not host third-party media."
        ),
        inline=False,
    )
    embed.set_footer(text="Thank you for using CINEBOT.")
    return embed


class CoreCog(commands.Cog):
    """Provides foundational informational slash commands for CINEBOT."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="help",
        description="Learn what CINEBOT does, available commands, and planned features.",
    )
    async def help_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=build_help_embed(), ephemeral=True)

    @app_commands.command(
        name="about",
        description="Read about CINEBOT and its independent-project disclaimer.",
    )
    async def about_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=build_about_embed(), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    """Register CoreCog with the Discord bot instance."""
    await bot.add_cog(CoreCog(bot))
