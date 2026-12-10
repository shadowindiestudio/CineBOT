"""Main entry point for CINEBOT."""

from __future__ import annotations

import asyncio
import logging
import sys

import discord
from discord import app_commands
from discord.ext import commands

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional if env vars are provided directly
    load_dotenv = None

from config import BotConfig, ConfigurationError, SecretRedactingFilter, load_config

INITIAL_EXTENSIONS: tuple[str, ...] = ("cogs.core", "cogs.search")

logger = logging.getLogger("cinebot")


def configure_logging(log_level: int, secrets: list[str]) -> None:
    """Configure root logging with secret redaction."""
    root_logger = logging.getLogger()
    root_logger.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)
    handler.addFilter(SecretRedactingFilter(secrets))

    root_logger.setLevel(log_level)
    root_logger.addHandler(handler)


class CinebotClient(commands.Bot):
    """Discord client for CINEBOT with clean extension loading and command syncing."""

    def __init__(self, config: BotConfig) -> None:
        intents = discord.Intents.default()
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
        )
        self.config = config

    async def setup_hook(self) -> None:
        """Load command extensions and synchronize slash commands once at startup."""
        self.tree.on_error = self.on_app_command_error

        for extension in INITIAL_EXTENSIONS:
            if extension not in self.extensions:
                await self.load_extension(extension)
                logger.info("Loaded extension: %s", extension)

        if self.config.discord_guild_id is not None:
            guild = discord.Object(id=self.config.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            command_names = ", ".join(f"/{cmd.name}" for cmd in synced) or "none"
            logger.info(
                "Synced %d slash command(s) to test server %s: %s",
                len(synced),
                self.config.discord_guild_id,
                command_names,
            )
        else:
            synced = await self.tree.sync()
            command_names = ", ".join(f"/{cmd.name}" for cmd in synced) or "none"
            logger.info(
                "Synced %d global slash command(s): %s "
                "(Global commands can take up to 1 hour to appear in Discord.)",
                len(synced),
                command_names,
            )

    async def on_ready(self) -> None:
        """Log connection status when Discord marks the bot ready."""
        if self.user is None:
            logger.info("Connected to Discord.")
            return
        logger.info(
            "CINEBOT is online as %s (ID: %s) in %d server(s).",
            self.user,
            self.user.id,
            len(self.guilds),
        )

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        """Handle slash command errors gracefully without exposing internals."""
        command_name = interaction.command.name if interaction.command else "unknown"

        if isinstance(error, app_commands.CommandOnCooldown):
            user_message = (
                f"Please wait {error.retry_after:.1f} seconds before using `/{command_name}` again."
            )
        elif isinstance(error, app_commands.MissingPermissions):
            user_message = "You do not have permission to use this command here."
        elif isinstance(error, app_commands.BotMissingPermissions):
            user_message = "CINEBOT is missing a Discord permission needed to complete this command."
        elif isinstance(error, app_commands.CheckFailure):
            user_message = "You cannot use this command in this context."
        else:
            original = getattr(error, "original", error)
            logger.error(
                "Unexpected error while running /%s",
                command_name,
                exc_info=original,
            )
            user_message = (
                "Something went wrong while running that command. Please try again in a moment."
            )

        try:
            if interaction.response.is_done():
                await interaction.followup.send(user_message, ephemeral=True)
            else:
                await interaction.response.send_message(user_message, ephemeral=True)
        except (discord.HTTPException, discord.NotFound):
            logger.warning(
                "Could not send error response for /%s because the Discord interaction expired.",
                command_name,
            )

    async def close(self) -> None:
        """Log graceful shutdown before closing the Discord connection."""
        logger.info("Shutting down CINEBOT...")
        await super().close()
        logger.info("CINEBOT shutdown complete.")


async def run_bot(config: BotConfig) -> int:
    """Start the bot and return a process exit code."""
    bot = CinebotClient(config)
    try:
        async with bot:
            await bot.start(config.discord_bot_token)
        return 0
    except discord.LoginFailure:
        logger.error(
            "Discord rejected DISCORD_BOT_TOKEN. Verify that you copied the Bot Token "
            "(not the Client Secret) and reset it in the Discord Developer Portal if needed."
        )
        return 1
    except discord.PrivilegedIntentsRequired:
        logger.error(
            "Discord requires a privileged intent that is not enabled in the Developer Portal."
        )
        return 1
    except (discord.HTTPException, OSError) as exc:
        logger.error("Network or Discord API error prevented startup: %s", exc)
        return 1
    except asyncio.CancelledError:
        logger.info("Bot run cancelled; closing cleanly.")
        return 0


def main() -> int:
    """Load configuration, configure logging, and run CINEBOT."""
    if load_dotenv is not None:
        load_dotenv()

    try:
        config = load_config()
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    secrets = [
        secret
        for secret in (config.discord_bot_token, config.tmdb_read_access_token)
        if secret
    ]
    configure_logging(config.log_level, secrets=secrets)
    logger.info("Starting CINEBOT (log level: %s)...", config.log_level_name)
    if config.tmdb_read_access_token:
        logger.info("TMDB integration: configured.")
    else:
        logger.warning(
            "TMDB integration: TMDB_API_READ_ACCESS_TOKEN is not set. "
            "Bot will start normally, and /search will prompt for configuration."
        )

    try:
        return asyncio.run(run_bot(config))
    except KeyboardInterrupt:
        logger.info("Interrupted by user; CINEBOT stopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
