"""`.reinvite`: a developer-only link that puts Veil back into a server it has left."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from cogs.owner import Owner
from core.utils import UserError

DEV, OTHER, GUILD = 111, 222, 333


def make_bot(**overrides):
    fields = dict(application_id=999, user=SimpleNamespace(id=999), get_guild=lambda gid: None,
                  is_owner=AsyncMock(return_value=False), auth_required=False, authorized=set())
    fields.update(overrides)
    return SimpleNamespace(**fields)


def make_ctx(author_id):
    ctx = MagicMock()
    ctx.author = SimpleNamespace(id=author_id, send=AsyncMock())
    ctx.clean_prefix = "."
    ctx.approve = AsyncMock()
    return ctx


def test_only_bot_developers_pass_the_owner_cog_check(monkeypatch):
    import core.perms as perms
    monkeypatch.setattr(perms, "BOT_DEVELOPERS", [DEV])
    monkeypatch.setattr(perms, "DISCOVERED_DEVELOPERS", set())
    bot = make_bot()
    owner = Owner(bot)
    assert asyncio.run(owner.cog_check(make_ctx(DEV))) is True
    with pytest.raises(commands.NotOwner):
        asyncio.run(owner.cog_check(make_ctx(OTHER)))


def test_reinvite_dms_a_link_pinned_to_that_server():
    bot = make_bot()
    ctx = make_ctx(DEV)
    asyncio.run(Owner.reinvite.callback(Owner(bot), ctx, GUILD))
    ctx.author.send.assert_awaited_once()
    view = ctx.author.send.await_args.kwargs["view"]
    url = view.children[0].url
    assert f"guild_id={GUILD}" in url and "disable_guild_select=true" in url
    assert "client_id=999" in url and "scope=bot" in url and "applications.commands" in url
    assert "permissions=" in url and "administrator" not in url.lower()
    ctx.approve.assert_awaited_once()
    assert str(GUILD) in ctx.approve.await_args.args[0]


def test_reinvite_refuses_a_server_the_bot_is_already_in():
    bot = make_bot(get_guild=lambda gid: SimpleNamespace(id=gid))
    ctx = make_ctx(DEV)
    with pytest.raises(UserError, match="already in server"):
        asyncio.run(Owner.reinvite.callback(Owner(bot), ctx, GUILD))
    ctx.author.send.assert_not_awaited()


def test_reinvite_mentions_approval_when_server_approval_is_on():
    bot = make_bot(auth_required=True, authorized=set())
    ctx = make_ctx(DEV)
    asyncio.run(Owner.reinvite.callback(Owner(bot), ctx, GUILD))
    embed = ctx.author.send.await_args.kwargs["embed"]
    assert f".authorize {GUILD}" in embed.description


def test_reinvite_tells_the_developer_when_dms_are_closed():
    bot = make_bot()
    ctx = make_ctx(DEV)
    ctx.author.send.side_effect = discord.HTTPException(SimpleNamespace(status=403, reason="Forbidden"), "closed")
    with pytest.raises(UserError, match="couldn't DM"):
        asyncio.run(Owner.reinvite.callback(Owner(bot), ctx, GUILD))
