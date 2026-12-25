"""Replies from the developer, integration and music-free cogs: short lines, honest empty states."""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.devtools import DevTools
from cogs.integrations import Integrations
from cogs.owner import Owner
from core.bot import Veil


@pytest.fixture
def bot():
    b = Veil()
    store: dict = {}

    async def get_config(gid, module, default=None):
        return store.setdefault((gid, module), copy.deepcopy(default) if default is not None else {})

    async def set_config(gid, module, data):
        store[(gid, module)] = data

    b.db.get_config = AsyncMock(side_effect=get_config)
    b.db.set_config = AsyncMock(side_effect=set_config)
    b.db.execute = AsyncMock()
    return b


def make_ctx():
    ctx = MagicMock()
    ctx.guild = SimpleNamespace(id=1, owner_id=2)
    ctx.clean_prefix = "!"
    for name in ("approve", "warn", "neutral", "paginate", "send"):
        setattr(ctx, name, AsyncMock())
    return ctx


def said(ctx, method="approve"):
    return getattr(ctx, method).await_args.args[0]


def run(coro):
    asyncio.run(coro)


def test_empty_developer_lists_say_so(bot):
    async def go():
        owner, ctx = Owner(bot), make_ctx()
        bot.killswitch = set()
        await Owner.killswitch_list.callback(owner, ctx)
        assert said(ctx, "warn") == "nothing is kill-switched"
        bot.recent_errors.clear()
        await Owner.error.callback(owner, ctx)
        assert said(ctx, "neutral") == "no errors recorded since the last restart"

        tools = DevTools(bot)
        await DevTools.anp_list.callback(tools, ctx)
        assert said(ctx, "warn") == "there are no antinuke presets"
    run(go())


def test_blacklist_and_leave_lines(bot):
    async def go():
        owner, ctx = Owner(bot), make_ctx()
        bot.blacklist = set()
        bot.get_guild = MagicMock(return_value=None)
        bot.get_user = MagicMock(return_value=SimpleNamespace(mention="<@999>"))
        await Owner.blacklist.callback(owner, ctx, 999)
        assert said(ctx) == "blacklisted <@999> · User ID `999`"
        ctx.warn = AsyncMock()
        bot.db.fetchone = AsyncMock(return_value={"reason": "raids"})
        await Owner.blacklist.callback(owner, ctx, 999)  # again: says so, and never lifts it
        assert 999 in bot.blacklist
        assert said(ctx, "warn").startswith("<@999> · User ID `999` is already blacklisted (raids).")
        bot.get_user = MagicMock(return_value=None)
        bot.fetch_user = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404, reason="Not Found"), "Unknown User"))
        bot.db.fetchone = AsyncMock(return_value=None)
        await Owner.blacklist.callback(owner, ctx, 999)  # not a user we can resolve: plain ID
        assert said(ctx, "warn").startswith("`999` is already blacklisted.")
        await Owner.unblacklist.callback(owner, ctx, 999)
        assert said(ctx) == "lifted the blacklist on `999`" and 999 not in bot.blacklist
        await Owner.unblacklist.callback(owner, ctx, 999)
        assert said(ctx, "warn") == "`999` isn't blacklisted."

        guild = SimpleNamespace(name="My *Server*", leave=AsyncMock())
        bot.get_guild = MagicMock(return_value=guild)
        await Owner.leaveguild.callback(owner, ctx, 5)
        assert said(ctx) == "left **My \\*Server\\***"
    run(go())


def test_reload_line_and_core_note(bot, monkeypatch):
    async def go():
        owner, ctx = Owner(bot), make_ctx()
        bot.reload_extension = AsyncMock()
        bot.sync_slash_commands = AsyncMock(return_value=0)  # this bot isn't logged in, so the real sync would skip
        monkeypatch.setattr("cogs.owner.core_changed_on_disk", lambda b: True)
        await Owner.reload.callback(owner, ctx, "moderation")
        text = said(ctx)
        assert text.startswith("reloaded **1** module\n-# ")
        assert "`!restart`" in text
    run(go())


def test_devtools_preset_lines(bot):
    async def go():
        tools, ctx = DevTools(bot), make_ctx()
        await DevTools.anp_save.callback(tools, ctx, "Strict")
        assert said(ctx) == "saved antinuke preset **strict**"
        await DevTools.anp_list.callback(tools, ctx)
        assert said(ctx, "neutral") == "antinuke presets: `strict`"
        await DevTools.anp_delete.callback(tools, ctx, "strict")
        assert said(ctx) == "deleted preset **strict**"
    run(go())


def test_convert_same_currency_and_lastfm_unlink(bot):
    async def go():
        cog, ctx = Integrations(bot), make_ctx()
        await Integrations.convert.callback(cog, ctx, 5.0, "usd", "USD")
        assert said(ctx, "neutral") == "**5.00 USD** is **5.00 USD**"
        ctx.author = SimpleNamespace(id=3)
        await Integrations.lf_unlink.callback(cog, ctx)
        assert said(ctx) == "unlinked Last.fm"
    run(go())


def test_hardbans_matches_invoked_alias_and_brands_pages(bot):
    async def go():
        tools, ctx = DevTools(bot), make_ctx()
        ctx.invoked_with = "hardbans"
        bot.db.fetchall = AsyncMock(return_value=[])
        await DevTools.hardbans.callback(tools, ctx)
        assert said(ctx, "neutral") == "Nobody is currently hardbanned."

        bot.db.fetchall = AsyncMock(return_value=[{
            "user_id": 1489173317670670388,
            "mod_id": 1277709272041394187,
            "reason": "Genre ban across authorized servers",
            "at": 1700000000,
        }])
        await DevTools.hardbans.callback(tools, ctx)
        pages = ctx.paginate.await_args.args[0]
        assert pages[0].title == "Hardbans · 1"
        assert "1 active network ban" in pages[0].footer.text

        ctx.invoked_with = "genrebans"
        await DevTools.hardbans.callback(tools, ctx)
        pages = ctx.paginate.await_args.args[0]
        assert pages[0].title == "Genrebans · 1"
    run(go())

