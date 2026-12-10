"""Minimal in-memory discord.py stub for unit testing when discord.py is not installed."""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any


def install_discord_stub_if_missing() -> None:
    """Install a lightweight discord stub into sys.modules only if discord is unavailable."""
    if "discord" in sys.modules:
        return
    try:
        import discord  # noqa: F401
        return
    except ImportError:
        pass

    discord_mod = types.ModuleType("discord")

    class Color:
        def __init__(self, value: int = 0) -> None:
            self.value = value

        @classmethod
        def blurple(cls) -> "Color":
            return cls(0x5865F2)

        @classmethod
        def teal(cls) -> "Color":
            return cls(0x1ABC9C)

        @classmethod
        def dark_teal(cls) -> "Color":
            return cls(0x11806A)

    class Embed:
        def __init__(
            self,
            *,
            title: str | None = None,
            url: str | None = None,
            description: str | None = None,
            color: Color | None = None,
        ) -> None:
            self.title = title
            self.url = url
            self.description = description
            self.color = color
            self.fields: list[dict[str, Any]] = []
            self.thumbnail: dict[str, Any] | None = None
            self.image: dict[str, Any] | None = None
            self.footer: dict[str, Any] | None = None

        def add_field(self, *, name: str, value: str, inline: bool = True) -> "Embed":
            self.fields.append({"name": name, "value": value, "inline": inline})
            return self

        def set_thumbnail(self, *, url: str) -> "Embed":
            self.thumbnail = {"url": url}
            return self

        def set_image(self, *, url: str) -> "Embed":
            self.image = {"url": url}
            return self

        def set_footer(self, *, text: str) -> "Embed":
            self.footer = {"text": text}
            return self

    class ButtonStyle:
        primary = 1
        secondary = 2

    class HTTPException(Exception):
        pass

    class NotFound(HTTPException):
        pass

    class Interaction:
        pass

    class Message:
        pass

    class Object:
        def __init__(self, id: int) -> None:
            self.id = id

    class Intents:
        @classmethod
        def default(cls) -> "Intents":
            return cls()

    class LoginFailure(Exception):
        pass

    class PrivilegedIntentsRequired(Exception):
        pass

    # app_commands stub
    app_commands_mod = types.ModuleType("discord.app_commands")

    @dataclass
    class Choice:
        name: str
        value: Any

        def __class_getitem__(cls, item: Any) -> type["Choice"]:
            return cls

    class Range:
        def __class_getitem__(cls, item: Any) -> Any:
            return int

    class AppCommandError(Exception):
        pass

    class CommandOnCooldown(AppCommandError):
        retry_after: float = 1.0

    class MissingPermissions(AppCommandError):
        pass

    class BotMissingPermissions(AppCommandError):
        pass

    class CheckFailure(AppCommandError):
        pass

    def command(*, name: str, description: str = "") -> Any:
        def decorator(func: Any) -> Any:
            func.__app_command_name__ = name
            func.__app_command_description__ = description
            return func
        return decorator

    def describe(**kwargs: str) -> Any:
        return lambda func: func

    def choices(**kwargs: Any) -> Any:
        return lambda func: func

    app_commands_mod.Choice = Choice
    app_commands_mod.Range = Range
    app_commands_mod.AppCommandError = AppCommandError
    app_commands_mod.CommandOnCooldown = CommandOnCooldown
    app_commands_mod.MissingPermissions = MissingPermissions
    app_commands_mod.BotMissingPermissions = BotMissingPermissions
    app_commands_mod.CheckFailure = CheckFailure
    app_commands_mod.command = command
    app_commands_mod.describe = describe
    app_commands_mod.choices = choices

    # ui stub
    ui_mod = types.ModuleType("discord.ui")

    class Button:
        def __init__(
            self,
            *,
            label: str | None = None,
            style: Any = ButtonStyle.secondary,
            row: int | None = None,
            disabled: bool = False,
        ) -> None:
            self.label = label
            self.style = style
            self.row = row
            self.disabled = disabled
            self.view: Any = None

        def __class_getitem__(cls, item: Any) -> type["Button"]:
            return cls

    class View:
        def __init__(self, *, timeout: float | None = 180.0) -> None:
            self.timeout = timeout
            self.children: list[Any] = []

        def add_item(self, item: Any) -> None:
            item.view = self
            self.children.append(item)

    ui_mod.Button = Button
    ui_mod.View = View

    # ext.commands stub
    ext_mod = types.ModuleType("discord.ext")
    commands_mod = types.ModuleType("discord.ext.commands")

    class Cog:
        pass

    class Bot:
        def __init__(self, **kwargs: Any) -> None:
            self.cogs: dict[str, Any] = {}
            self.extensions: dict[str, Any] = {}
            self.guilds: list[Any] = []
            self.user = None

        async def add_cog(self, cog: Any) -> None:
            self.cogs[type(cog).__name__] = cog

    def when_mentioned(bot: Any, msg: Any) -> list[str]:
        return []

    commands_mod.Cog = Cog
    commands_mod.Bot = Bot
    commands_mod.when_mentioned = when_mentioned
    ext_mod.commands = commands_mod

    discord_mod.Color = Color
    discord_mod.Embed = Embed
    discord_mod.ButtonStyle = ButtonStyle
    discord_mod.HTTPException = HTTPException
    discord_mod.NotFound = NotFound
    discord_mod.Interaction = Interaction
    discord_mod.Message = Message
    discord_mod.Object = Object
    discord_mod.Intents = Intents
    discord_mod.LoginFailure = LoginFailure
    discord_mod.PrivilegedIntentsRequired = PrivilegedIntentsRequired
    discord_mod.app_commands = app_commands_mod
    discord_mod.ui = ui_mod
    discord_mod.ext = ext_mod

    sys.modules["discord"] = discord_mod
    sys.modules["discord.app_commands"] = app_commands_mod
    sys.modules["discord.ui"] = ui_mod
    sys.modules["discord.ext"] = ext_mod
    sys.modules["discord.ext.commands"] = commands_mod
