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
            "CINEBOT is a Discord-based movie discovery bot designed to help you "
            "search for movies and series, pick the right title, and open organized "
            "information and external web links right inside Discord."
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Currently Available Commands",
        value=(
            "- `/help` — Show what CINEBOT does, what works today, and what is planned.\n"
            "- `/about` — View project information and the independent-project disclaimer."
        ),
        inline=False,
    )
    embed.add_field(
        name="Planned Movie Discovery Features (Coming Next)",
        value=(
            "- **Title search & matching** — Search by movie or series title, view the top 3 matches, and browse more pages.\n"
            "- **Movie cards & details** — Poster, release year, genre, director, runtime, summary, cast, and ratings.\n"
            "- **Web resource buttons** — Fresh DMs with links for trailers, reviews, explanations, streaming, soundtracks, and more.\n"
            "- **Server settings & history** — Per-server preferences, caching, and user search history."
        ),
        inline=False,
    )
    embed.set_footer(text="CINEBOT Foundation Milestone • Movie search is not active yet.")
    return embed


def build_about_embed() -> discord.Embed:
    """Build the embed returned by the /about slash command."""
    embed = discord.Embed(
        title="About CINEBOT",
        description=(
            "CINEBOT is a personal, independent Discord bot focused on simple, "
            "reliable movie and screen-content discovery directly inside Discord."
        ),
        color=discord.Color.dark_teal(),
    )
    embed.add_field(
        name="Technology",
        value="Built in Python using `discord.py` with Discord slash commands and embeds.",
        inline=False,
    )
    embed.add_field(
        name="Independent Project Disclaimer",
        value=(
            "CINEBOT is an independent personal side project, not a commercial product "
            "or official service. It is not affiliated with Discord, TMDB, or any film "
            "studio or streaming platform. CINEBOT does not host third-party media and "
            "only points to external sources when web resources are added."
        ),
        inline=False,
    )
    embed.set_footer(text="Thank you for testing CINEBOT.")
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
