""".serverbans: reading and paginating a server's Discord ban list."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.moderation import Moderation
from core.utils import UserError


def ban_entry(uid, name, reason=None, discriminator="0"):
    return SimpleNamespace(user=SimpleNamespace(id=uid, name=name, discriminator=discriminator), reason=reason)


def make_ctx(entries=(), *, error=None, guild_name="Test Guild"):
    async def bans(limit=1000):
        assert limit == 1000
        if error is not None:
            raise error
        for entry in entries:
            yield entry

    guild = SimpleNamespace(id=1, name=guild_name, bans=bans)
    ctx = MagicMock()
    ctx.guild = guild
    ctx.clean_prefix = "."
    ctx.neutral = AsyncMock()
    ctx.paginate = AsyncMock()
    ctx.send = AsyncMock()
    return ctx


def call(ctx):
    return Moderation.serverbans.callback(Moderation.__new__(Moderation), ctx)


def test_serverbans_lists_names_ids_and_reasons():
    ctx = make_ctx([ban_entry(10, "raider", "raid"), ban_entry(11, "spam_bot", None)])
    asyncio.run(call(ctx))
    pages = ctx.paginate.await_args.args[0]
    assert len(pages) == 1
    text = pages[0].description
    assert "Server bans · 2" in pages[0].title
    assert "**raider** (`10`) · raid" in text
    assert r"**spam\_bot** (`11`) · no reason" in text
    assert "2 bans" in pages[0].footer.text and ".unban <user>" in pages[0].footer.text


def test_serverbans_paginates_large_lists_and_escapes_markdown():
    entries = [ban_entry(i, f"user_{i}__", "bad **reason**") for i in range(22)]
    ctx = make_ctx(entries)
    asyncio.run(call(ctx))
    pages = ctx.paginate.await_args.args[0]
    assert len(pages) == 3
    assert "22 bans" in pages[0].footer.text
    assert r"**user\_0\_\_** (`0`)" in pages[0].description and r"\*\*reason\*\*" in pages[0].description
    assert r"**user\_21\_\_** (`21`)" in pages[2].description


def test_serverbans_empty_state():
    ctx = make_ctx()
    asyncio.run(call(ctx))
    ctx.neutral.assert_awaited_once_with("this server has no banned users")
    ctx.paginate.assert_not_awaited()


@pytest.mark.parametrize("error, expected", [
    (discord.Forbidden(MagicMock(status=403), "Forbidden"), "Ban Members"),
    (discord.HTTPException(MagicMock(status=503), "Unavailable"), "didn't return"),
])
def test_serverbans_reports_discord_failures(error, expected):
    ctx = make_ctx(error=error)
    with pytest.raises(UserError, match=expected):
        asyncio.run(call(ctx))
    ctx.paginate.assert_not_awaited()
