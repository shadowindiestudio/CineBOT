"""Unit and static-structure tests for CINEBOT Phase 2 foundation."""

from __future__ import annotations

import ast
import logging
import pathlib
import unittest

from config import BotConfig, ConfigurationError, SecretRedactingFilter, load_config

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ConfigTests(unittest.TestCase):
    def test_missing_token_raises_configuration_error(self) -> None:
        with self.assertRaises(ConfigurationError) as ctx:
            load_config({})
        self.assertIn("DISCORD_BOT_TOKEN", str(ctx.exception))

    def test_placeholder_token_raises_configuration_error(self) -> None:
        with self.assertRaises(ConfigurationError):
            load_config({"DISCORD_BOT_TOKEN": "your_discord_bot_token_here"})

    def test_valid_token_and_defaults(self) -> None:
        cfg = load_config({"DISCORD_BOT_TOKEN": ' "example.secret.token" '})
        self.assertEqual(
            cfg,
            BotConfig(
                discord_bot_token="example.secret.token",
                discord_guild_id=None,
                log_level_name="INFO",
                log_level=logging.INFO,
            ),
        )

    def test_valid_guild_id_and_log_level(self) -> None:
        cfg = load_config(
            {
                "DISCORD_BOT_TOKEN": "example.secret.token",
                "DISCORD_GUILD_ID": "123456789012345678",
                "LOG_LEVEL": "debug",
            }
        )
        self.assertEqual(cfg.discord_guild_id, 123456789012345678)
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
    def test_redacts_secret_in_message_and_args(self) -> None:
        secret = "super-secret-bot-token-value"
        flt = SecretRedactingFilter([secret])
        record = logging.LogRecord(
            name="cinebot",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="Connection failed using token %s",
            args=(secret,),
            exc_info=None,
        )
        self.assertTrue(flt.filter(record))
        rendered = record.getMessage()
        self.assertNotIn(secret, rendered)
        self.assertIn("[REDACTED]", rendered)


class FoundationStructureTests(unittest.TestCase):
    def test_required_files_exist(self) -> None:
        for rel_path in (
            "bot.py",
            "config.py",
            "cogs/__init__.py",
            "cogs/core.py",
            "requirements.txt",
            ".env.example",
            ".gitignore",
            "README.md",
        ):
            self.assertTrue((ROOT / rel_path).is_file(), f"Missing {rel_path}")

    def test_requirements_contain_discord_py_only_minimal_deps(self) -> None:
        content = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        self.assertIn("discord.py", content)
        for forbidden in ("flask", "django", "fastapi", "openai", "google-genai"):
            self.assertNotIn(forbidden, content)

    def test_core_cog_defines_help_and_about_commands(self) -> None:
        source = (ROOT / "cogs/core.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        found_commands: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call):
                        for kw in dec.keywords:
                            if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                                found_commands.add(str(kw.value.value))
        self.assertEqual(found_commands, {"help", "about"})

    def test_bot_syncs_in_setup_hook_not_on_ready(self) -> None:
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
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
