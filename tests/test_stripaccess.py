"""Explicit strip-command delegation: per-server allowlist, global operator list and safety checks."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from cogs.devtools import DevTools
from cogs.moderation import Moderation, StripAccessTarget, strip_access
from core import perms, stripaccess as store
from core.db import Database
from core.utils import UserError

GUILD = 1
OWNER = 999
DELEGATE = 42
TARGET = 77


class FakeRole:
    def __init__(self, rid, name, position, **perms):
        self.id, self.name, self.position = rid, name, position
        self.mention = f"<@&{rid}>"
        self.managed = False
        self.permissions = discord.Permissions(**perms)

    def is_default(self):
        return self.id == 1

    def __lt__(self, other):
        return self.position < other.position

    def __ge__(self, other):
        return self.position >= other.position


def role(rid, name, position, **perms):
    return FakeRole(rid, name, position, **perms)


def make_ctx(author_id=OWNER, *, guild_id=GUILD, bot=None, command=None):
    ctx = MagicMock()
    ctx.guild = SimpleNamespace(id=guild_id, owner_id=OWNER,
                                me=SimpleNamespace(top_role=role(900, "Veil", 100)))
    ctx.author = SimpleNamespace(id=author_id, mention=f"<@{author_id}>", top_role=role(9000, "Staff", 50))
    ctx.bot = bot
    ctx.command = command
    ctx.clean_prefix = ","
    for name in ("approve", "warn", "neutral", "send", "confirm"):
        setattr(ctx, name, AsyncMock())
    ctx.confirm.return_value = True
    return ctx


_DBS: list[Database] = []


async def make_db():
    db = Database(":memory:")
    await db.connect()
    _DBS.append(db)
    return db


def run(coro):
    async def _runner():
        try:
            return await coro
        finally:
            while _DBS:
                await _DBS.pop().close()
    return asyncio.run(_runner())


def test_per_server_stripaccess_add_remove_list_and_clear():
    async def go():
        db = await make_db()
        bot = SimpleNamespace(db=db, owner_ids=set(), is_owner=AsyncMock(return_value=False))
        cog = Moderation(bot)
        ctx = make_ctx(bot=bot)
        target = SimpleNamespace(id=DELEGATE, mention="<@42>", bot=False)
        await Moderation.stripaccess.callback(cog, ctx)
        assert "Nobody delegated" in ctx.send.await_args.kwargs["embed"].description
        assert "stripaccess @member" in ctx.send.await_args.kwargs["embed"].description
        await Moderation.stripaccess_add.callback(cog, ctx, target)
        assert await store.user_ids(bot, GUILD) == [DELEGATE]
        assert await store.allowed(bot, GUILD, DELEGATE)
        assert not await store.allowed(bot, 2, DELEGATE)
        await Moderation.stripaccess_add.callback(cog, ctx, target)
        assert "already has strip access" in ctx.neutral.await_args.args[0]
        await Moderation.stripaccess.callback(cog, ctx)
        assert "<@42>" in ctx.send.await_args.kwargs["embed"].description
        await Moderation.stripaccess_remove.callback(cog, ctx, target)
        assert await store.user_ids(bot, GUILD) == []
        await Moderation.stripaccess_add.callback(cog, ctx, target)
        await Moderation.stripaccess_clear.callback(cog, ctx)
        assert await store.user_ids(bot, GUILD) == []
    run(go())


def test_stripaccess_bare_invocation_grants_raw_user_id():
    async def go():
        db = await make_db()
        bot = SimpleNamespace(db=db, owner_ids=set(), is_owner=AsyncMock(return_value=False),
                              get_user=lambda uid: None)
        cog = Moderation(bot)
        ctx = make_ctx(bot=bot)
        ctx.guild.get_member = lambda uid: None
        converter = StripAccessTarget()
        raw_id = 1457119518517366784

        resolved = await converter.convert(ctx, str(raw_id))
        assert resolved.id == raw_id
        await Moderation.stripaccess.callback(cog, ctx, resolved)
        assert await store.user_ids(bot, GUILD) == [raw_id]
        assert f"<@{raw_id}>" in ctx.approve.await_args.args[0]

        mentioned = await converter.convert(ctx, f"<@{raw_id}>")
        await Moderation.stripaccess.callback(cog, ctx, mentioned)
        assert "already has strip access" in ctx.neutral.await_args.args[0]

        await Moderation.stripaccess_remove.callback(cog, ctx, resolved)
        assert await store.user_ids(bot, GUILD) == []
        assert f"<@{raw_id}>" in ctx.approve.await_args.args[0]
    run(go())


def test_global_stripops_delegates_everywhere():
    async def go():
        db = await make_db()
        bot = SimpleNamespace(db=db, owner_ids=set(), is_owner=AsyncMock(return_value=False))
        cog = DevTools(bot)
        ctx = make_ctx(bot=bot)
        target = SimpleNamespace(id=DELEGATE, mention="<@42>", bot=False)
        with patch.object(perms, "is_app_operator", return_value=False):
            await DevTools.stripops_add.callback(cog, ctx, target)
        assert await store.user_ids(bot, 0) == [DELEGATE]
        assert await store.allowed(bot, GUILD, DELEGATE)
        assert await store.allowed(bot, 555, DELEGATE)
        with patch.object(perms, "is_app_operator", return_value=False):
            await DevTools.stripops_remove.callback(cog, ctx, target)
        assert not await store.allowed(bot, GUILD, DELEGATE)
    run(go())


def test_cog_check_allows_delegated_user_only_for_strip():
    async def go():
        db = await make_db()
        bot = SimpleNamespace(db=db, owner_ids=set(), is_owner=AsyncMock(return_value=False))
        cog = DevTools(bot)
        await store.modify(bot, GUILD, DELEGATE, add=True)
        strip_cmd = SimpleNamespace(name="strip")
        other_cmd = SimpleNamespace(name="massunrole")
        with patch.object(perms, "is_app_operator", return_value=False):
            assert await cog.cog_check(make_ctx(DELEGATE, bot=bot, command=strip_cmd))
            with pytest.raises(discord.ext.commands.NotOwner):
                await cog.cog_check(make_ctx(DELEGATE, bot=bot, command=other_cmd))
            with pytest.raises(discord.ext.commands.NotOwner):
                await cog.cog_check(make_ctx(500, bot=bot, command=strip_cmd))
    run(go())


def test_strip_access_check_gates_stripstaff_and_stripbled():
    async def go():
        db = await make_db()
        bot = SimpleNamespace(db=db, owner_ids=set(), is_owner=AsyncMock(return_value=False))
        check = strip_access().predicate
        with patch("cogs.moderation.owner_or_developer", return_value=False):
            with pytest.raises(UserError, match="stripaccess"):
                await check(make_ctx(DELEGATE, bot=bot))
            await store.modify(bot, GUILD, DELEGATE, add=True)
            assert await check(make_ctx(DELEGATE, bot=bot))
            assert not await store.allowed(bot, 2, DELEGATE)
    run(go())


def test_delegated_strip_respects_hierarchy_and_protected_targets():
    async def go():
        db = await make_db()
        bot = SimpleNamespace(db=db, owner_ids=set(), is_owner=AsyncMock(return_value=False),
                              user=SimpleNamespace(id=900))
        cog = DevTools(bot)
        await store.modify(bot, GUILD, DELEGATE, add=True)
        ctx = make_ctx(DELEGATE, bot=bot)
        ctx.author.top_role = role(9000, "Delegate", 40)

        lower_roles = [role(1, "@everyone", 0), role(10, "Member", 5, manage_roles=True),
                       role(12, "Cosmetic", 5)]
        lower = SimpleNamespace(id=TARGET, mention="<@77>", name="lower", bot=False,
                                roles=lower_roles, top_role=lower_roles[-1], remove_roles=AsyncMock())
        ctx.guild.me = SimpleNamespace(top_role=role(900, "Veil", 100))
        with patch.object(perms, "is_app_operator", return_value=False):
            await DevTools.strip.callback(cog, ctx, lower)
            assert await store_key(db, "strips", str(TARGET)) == [10]

        higher_roles = [role(1, "@everyone", 0), role(11, "Admin", 60, administrator=True)]
        higher = SimpleNamespace(id=78, mention="<@78>", name="higher", bot=False,
                                 roles=higher_roles, top_role=higher_roles[-1], remove_roles=AsyncMock())
        with patch.object(perms, "is_app_operator", return_value=False):
            with pytest.raises(UserError, match="top role"):
                await DevTools.strip.callback(cog, ctx, higher)
        higher.remove_roles.assert_not_awaited()
    run(go())


async def store_key(db, module, key):
    cfg = await db.get_config(GUILD, module)
    return cfg.get(key)
