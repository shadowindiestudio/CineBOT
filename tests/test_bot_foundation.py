"""Unit and static-structure tests for CINEBOT foundation and configuration."""

from __future__ import annotations

import ast
import logging
import pathlib
import unittest

from config import BotConfig, ConfigurationError, SecretRedactingFilter, load_config

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ConfigTests(unittest.TestCase):
    def test_missing_discord_token_raises_configuration_error(self) -> None:
        with self.assertRaises(ConfigurationError) as ctx:
            load_config({})
        self.assertIn("DISCORD_BOT_TOKEN", str(ctx.exception))

    def test_placeholder_discord_token_raises_configuration_error(self) -> None:
        with self.assertRaises(ConfigurationError):
            load_config({"DISCORD_BOT_TOKEN": "your_discord_bot_token_here"})

    def test_valid_discord_token_and_missing_tmdb_token_still_loads(self) -> None:
        cfg = load_config({"DISCORD_BOT_TOKEN": ' "example.secret.token" '})
        self.assertEqual(
            cfg,
            BotConfig(
                discord_bot_token="example.secret.token",
                discord_guild_id=None,
                tmdb_read_access_token=None,
                log_level_name="INFO",
                log_level=logging.INFO,
            ),
        )

    def test_placeholder_tmdb_token_treated_as_unset(self) -> None:
        cfg = load_config(
            {
                "DISCORD_BOT_TOKEN": "example.secret.token",
                "TMDB_API_READ_ACCESS_TOKEN": "your_tmdb_read_access_token_here",
            }
        )
        self.assertIsNone(cfg.tmdb_read_access_token)

    def test_valid_tmdb_token_guild_id_and_log_level(self) -> None:
        cfg = load_config(
            {
                "DISCORD_BOT_TOKEN": "example.secret.token",
                "TMDB_API_READ_ACCESS_TOKEN": "tmdb.read.access.token",
                "DISCORD_GUILD_ID": "123456789012345678",
                "LOG_LEVEL": "debug",
            }
        )
        self.assertEqual(cfg.discord_guild_id, 123456789012345678)
        self.assertEqual(cfg.tmdb_read_access_token, "tmdb.read.access.token")
        self.assertEqual(cfg.log_level, logging.DEBUG)
        self.assertEqual(cfg.log_level_name, "DEBUG")

    def test_invalid_guild_id_rejected(self) -> None:
        with self.assertRaises(ConfigurationError) as ctx:
            load_config(
                {
                    "DISCORD_BOT_TOKEN": "example.secret.token",
                    "DISCORD_GUILD_ID": "not-a-number",
                }
            )
        self.assertIn("DISCORD_GUILD_ID", str(ctx.exception))

    def test_invalid_log_level_rejected(self) -> None:
        with self.assertRaises(ConfigurationError):
            load_config(
                {
                    "DISCORD_BOT_TOKEN": "example.secret.token",
                    "LOG_LEVEL": "VERBOSE",
                }
            )


class SecretRedactionTests(unittest.TestCase):
    def test_redacts_discord_and_tmdb_secrets(self) -> None:
        discord_secret = "super-secret-bot-token-value"
        tmdb_secret = "super-secret-tmdb-token-value"
        flt = SecretRedactingFilter([discord_secret, tmdb_secret])
        record = logging.LogRecord(
            name="cinebot",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Failure with discord=%s tmdb=%s",
            args=(discord_secret, tmdb_secret),
            exc_info=None,
        )
        self.assertTrue(flt.filter(record))
        rendered = record.getMessage()
        self.assertNotIn(discord_secret, rendered)
        self.assertNotIn(tmdb_secret, rendered)
        self.assertEqual(rendered.count("[REDACTED]"), 2)


class FoundationStructureTests(unittest.TestCase):
    def test_required_files_exist(self) -> None:
        for rel_path in (
            "bot.py",
            "config.py",
            "cogs/__init__.py",
            "cogs/core.py",
            "cogs/search.py",
            "services/__init__.py",
            "services/tmdb.py",
            "requirements.txt",
            ".env.example",
            ".gitignore",
            "README.md",
        ):
            self.assertTrue((ROOT / rel_path).is_file(), f"Missing {rel_path}")

    def test_requirements_contain_minimal_expected_deps(self) -> None:
        content = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        self.assertIn("discord.py", content)
        self.assertIn("aiohttp", content)
        for forbidden in ("flask", "django", "fastapi", "openai", "google-genai"):
            self.assertNotIn(forbidden, content)

    def test_core_and_search_cogs_define_expected_commands(self) -> None:
        found_commands: set[str] = set()
        for rel in ("cogs/core.py", "cogs/search.py"):
            source = (ROOT / rel).read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.AsyncFunctionDef):
                    for dec in node.decorator_list:
                        if isinstance(dec, ast.Call):
                            for kw in dec.keywords:
                                if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                                    found_commands.add(str(kw.value.value))
        self.assertEqual(found_commands, {"help", "about", "search"})

    def test_bot_registers_search_extension_and_syncs_in_setup_hook(self) -> None:
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        self.assertIn('"cogs.core"', source)
        self.assertIn('"cogs.search"', source)

        tree = ast.parse(source)
        methods: dict[str, ast.AsyncFunctionDef] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                methods[node.name] = node

        self.assertIn("setup_hook", methods)
        self.assertIn("on_ready", methods)
        self.assertIn("on_app_command_error", methods)

        setup_hook_src = ast.get_source_segment(source, methods["setup_hook"]) or ""
        on_ready_src = ast.get_source_segment(source, methods["on_ready"]) or ""
        self.assertIn("tree.sync", setup_hook_src)
        self.assertNotIn("tree.sync", on_ready_src)


if __name__ == "__main__":
    unittest.main()
