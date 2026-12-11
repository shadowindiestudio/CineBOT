"""Configuration loading and secret-safe logging helpers for CINEBOT."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Iterable, Mapping

PLACEHOLDER_TOKENS = {
    "your_discord_bot_token_here",
    "your_bot_token_here",
    "my_discord_bot_token",
    "your_tmdb_read_access_token_here",
    "your_tmdb_api_read_access_token_here",
    "my_tmdb_read_access_token",
    "replace_me",
    "changeme",
    "token",
}

VALID_LOG_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


class ConfigurationError(ValueError):
    """Raised when required environment configuration is missing or invalid."""


@dataclass(frozen=True)
class BotConfig:
    """Validated runtime configuration for CINEBOT."""

    discord_bot_token: str
    discord_guild_id: int | None = None
    tmdb_read_access_token: str | None = None
    web_finder_enabled: bool = False
    web_finder_db_path: str | None = None
    log_level_name: str = "INFO"
    log_level: int = logging.INFO


def _strip_matching_quotes(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        return cleaned[1:-1].strip()
    return cleaned


def load_config(environ: Mapping[str, str] | None = None) -> BotConfig:
    """Load and validate CINEBOT configuration from environment variables.

    Args:
        environ: Optional mapping used in place of ``os.environ`` (helpful for testing).

    Raises:
        ConfigurationError: If required variables are missing or invalid.
    """
    env = os.environ if environ is None else environ

    raw_token = env.get("DISCORD_BOT_TOKEN", "")
    token = _strip_matching_quotes(raw_token)
    if not token or token.lower() in PLACEHOLDER_TOKENS:
        raise ConfigurationError(
            "DISCORD_BOT_TOKEN is missing or still set to a placeholder value. "
            "Add your real Discord bot token to your environment variables or secret manager."
        )

    raw_guild_id = _strip_matching_quotes(env.get("DISCORD_GUILD_ID", ""))
    guild_id: int | None = None
    if raw_guild_id:
        if not raw_guild_id.isdigit() or int(raw_guild_id) <= 0:
            raise ConfigurationError(
                "DISCORD_GUILD_ID must be a positive numeric Discord Server ID "
                "(or leave it blank to register commands globally)."
            )
        guild_id = int(raw_guild_id)

    raw_tmdb_token = _strip_matching_quotes(env.get("TMDB_API_READ_ACCESS_TOKEN", ""))
    tmdb_token: str | None = None
    if raw_tmdb_token and raw_tmdb_token.lower() not in PLACEHOLDER_TOKENS:
        tmdb_token = raw_tmdb_token

    raw_wf_enabled = _strip_matching_quotes(env.get("WEB_FINDER_ENABLED", "false")).lower()
    web_finder_enabled = raw_wf_enabled in {"1", "true", "yes", "on"}
    raw_wf_db = _strip_matching_quotes(env.get("WEB_FINDER_DB_PATH", ""))
    web_finder_db_path = raw_wf_db or None

    raw_log_level = _strip_matching_quotes(env.get("LOG_LEVEL", "INFO")).upper() or "INFO"
    if raw_log_level not in VALID_LOG_LEVELS:
        valid_names = ", ".join(VALID_LOG_LEVELS)
        raise ConfigurationError(
            f"LOG_LEVEL '{raw_log_level}' is invalid. Choose one of: {valid_names}."
        )

    return BotConfig(
        discord_bot_token=token,
        discord_guild_id=guild_id,
        tmdb_read_access_token=tmdb_token,
        web_finder_enabled=web_finder_enabled,
        web_finder_db_path=web_finder_db_path,
        log_level_name=raw_log_level,
        log_level=VALID_LOG_LEVELS[raw_log_level],
    )


class SecretRedactingFilter(logging.Filter):
    """Logging filter that masks sensitive secrets if they appear in log output."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in secrets if secret)

    def _redact(self, text: str) -> str:
        redacted = text
        for secret in self._secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "[REDACTED]")
        return redacted

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True

        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)

        sanitized = self._redact(rendered)
        if sanitized != rendered:
            record.msg = sanitized
            record.args = None

        if record.exc_text:
            record.exc_text = self._redact(record.exc_text)

        return True
