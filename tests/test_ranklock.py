"""Rank-lock enforcement and the 1-second blacklisted-role sweep."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from cogs.ranklock import RankLock
from core import dashboard_roblox_roles as cloud_api
from core.db import Database
from core.utils import UserError

GUILD = 1
OWNER = 999
BOT_TOP = 100


def role(rid, name, position=10):
    return SimpleNamespace(id=rid, name=name, position=position)


def member(mid, roles=()):
    return SimpleNamespace(id=mid, mention=f"<@{mid}>", roles=list(roles), remove_roles=AsyncMock())


def make_guild(members=(), *, manage_roles=True, owner_id=OWNER):
    me = SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=manage_roles),
                         top_role=role(9000, "Veil", BOT_TOP))
    ms = list(members)
    return SimpleNamespace(id=GUILD, name="Guild", owner_id=owner_id, me=me, members=ms,
                           get_member=lambda mid: next((m for m in ms if m.id == mid), None))


def make_ctx(guild):
    ctx = SimpleNamespace(guild=guild, author=SimpleNamespace(id=OWNER), clean_prefix=".",
                          approve=AsyncMock(), warn=AsyncMock(), neutral=AsyncMock(),
                          send=AsyncMock(), send_help=AsyncMock(), paginate=AsyncMock())
    return ctx


_DBS: list[Database] = []


async def make_db(config=None, locks=(), links=()):
    db = Database(":memory:")
    await db.connect()
    _DBS.append(db)
    for (gid, module), data in (config or {}).items():
        await db.set_config(gid, module, data)
    for row in locks:
        await db.execute("INSERT INTO roblox_rank_locks VALUES(?,?,?,?,?,?,?)", *row)
    for row in links:
        await db.execute("INSERT OR REPLACE INTO roblox_links VALUES(?,?,?,?,?,?)", *row)
    return db


def make_cog(db, *, cogs=None):
    bot = SimpleNamespace(db=db, guilds=[], is_authorized=lambda gid: True,
                          get_cog=lambda name: (cogs or {}).get(name))
    return RankLock(bot)


def ranklock_config(**overrides):
    cfg = {"enabled": True, "group_id": 100, "role_id": 200, "rank": 5,
           "discord_roles": [55], "auto_demote": True}
    cfg.update(overrides)
    return cfg


def run(coro):
    async def _runner():
        try:
            return await coro
        finally:
            while _DBS:
                await _DBS.pop().close()
    return asyncio.run(_runner())


# ------------------------------------------------------------------ blacklist sweep
def test_blacklist_sweep_strips_only_unauthorized_roles_and_logs():
    async def go():
        db = await make_db({
            (GUILD, "roleblacklist"): {"roles": [10], "hard_roles": [], "authorized": []},
            (GUILD, "rbl_role_exceptions"): {"43": [10]},
        })
        bad, good, excepted = member(41, [role(10, "BLED")]), member(42, [role(11, "OK")]), member(43, [role(10, "BLED")])
        logging_cog = SimpleNamespace(send=AsyncMock())
        cog = make_cog(db, cogs={"Logging": logging_cog})
        stripped = await cog._sweep_blacklisted_roles(make_guild([bad, good, excepted]))
        assert stripped == 1
        bad.remove_roles.assert_awaited_once()
        assert bad.remove_roles.await_args.args[0].id == 10
        assert "blacklisted role" in bad.remove_roles.await_args.kwargs["reason"]
        good.remove_roles.assert_not_awaited()
        excepted.remove_roles.assert_not_awaited()
        kind, embed = logging_cog.send.await_args.args[1], logging_cog.send.await_args.args[2]
        assert kind == "roles" and "Blacklisted role removed" in embed.title
    run(go())


def test_blacklist_sweep_respects_off_switch_hierarchy_and_permissions():
    async def go():
        bl = {"roles": [10], "hard_roles": [], "authorized": []}
        db = await make_db({(GUILD, "roleblacklist"): bl, (GUILD, "blacklistsweep"): {"enabled": False}})
        m = member(41, [role(10, "BLED")])
        cog = make_cog(db)
        assert await cog._sweep_blacklisted_roles(make_guild([m])) == 0
        m.remove_roles.assert_not_awaited()

        await db.set_config(GUILD, "blacklistsweep", {"enabled": True})
        assert await cog._sweep_blacklisted_roles(make_guild([m], manage_roles=False)) == 0
        assert await cog._sweep_blacklisted_roles(make_guild([member(42, [role(10, "BLED", BOT_TOP + 5)])])) == 0
    run(go())


def test_blacklistsweep_toggle():
    async def go():
        db = await make_db()
        cog = make_cog(db)
        ctx = make_ctx(make_guild())
        await RankLock.blacklistsweep.callback(cog, ctx, "off")
        assert (await db.get_config(GUILD, "blacklistsweep"))["enabled"] is False
        await RankLock.blacklistsweep.callback(cog, ctx)
        assert "off" in ctx.neutral.await_args.args[0]
        await RankLock.blacklistsweep.callback(cog, ctx, "on")
        assert (await db.get_config(GUILD, "blacklistsweep"))["enabled"] is True
        with pytest.raises(UserError):
            await RankLock.blacklistsweep.callback(cog, ctx, "maybe")
    run(go())


# ------------------------------------------------------------------ rank locks
def test_rank_lock_demotes_and_strips_when_ranked_back():
    async def go():
        db = await make_db(
            config={(GUILD, "ranklock"): ranklock_config(),
                    (GUILD, "roleblacklist"): {"roles": [10], "hard_roles": [], "authorized": []},
                    (GUILD, "rbl_role_exceptions"): {}},
            locks=[(GUILD, 7000, 42, 100, 200, 5, 1.0)])
        m = member(42, [role(55, "Rank"), role(10, "BLED")])
        logging_cog = SimpleNamespace(send=AsyncMock())
        cog = make_cog(db, cogs={"Logging": logging_cog})
        cog.api.rank_in_group = AsyncMock(return_value={"role": {"name": "High", "rank": 9}})
        with patch.object(cloud_api, "configured", return_value=True), \
             patch.object(cloud_api, "enforce_assigned_role", AsyncMock(return_value="confirmed")) as demote:
            assert await cog._sweep_rank_locks(make_guild([m])) == 1
            demote.assert_awaited_once_with(db, 100, 7000, 200, lock=demote.await_args.kwargs["lock"])
            assert {r.id for r in m.remove_roles.await_args.args} == {55, 10}
            assert "rank lock" in m.remove_roles.await_args.kwargs["reason"].lower()
            assert logging_cog.send.await_args.args[1] == "moderation"
            assert "Rank lock enforced" in logging_cog.send.await_args.args[2].title
            # The cooldown prevents hammering Roblox every tick while its cache is fresh.
            m.remove_roles.reset_mock()
            assert await cog._sweep_rank_locks(make_guild([m])) == 0
            m.remove_roles.assert_not_awaited()
    run(go())


def test_rank_lock_handles_at_ceiling_rate_limits_and_missing_open_cloud():
    async def go():
        db = await make_db(config={(GUILD, "ranklock"): ranklock_config()},
                           locks=[(GUILD, 7000, 42, 100, 200, 5, 1.0)])
        m = member(42, [role(55, "Rank")])
        cog = make_cog(db)
        cog.api.rank_in_group = AsyncMock(return_value={"role": {"name": "Locked", "rank": 5}})
        with patch.object(cloud_api, "configured", return_value=True), \
             patch.object(cloud_api, "enforce_assigned_role", AsyncMock()) as demote:
            assert await cog._sweep_rank_locks(make_guild([m])) == 0
            demote.assert_not_awaited()
            m.remove_roles.assert_not_awaited()

        cog.api.rank_in_group = AsyncMock(side_effect=UserError("Roblox is rate-limiting me"))
        assert await cog._sweep_rank_locks(make_guild([m])) == 0
        m.remove_roles.assert_not_awaited()

        cog._cooldowns.clear()
        cog.api.rank_in_group = AsyncMock(return_value={"role": {"name": "High", "rank": 9}})
        with patch.object(cloud_api, "configured", return_value=False), \
             patch.object(cloud_api, "enforce_assigned_role", AsyncMock()) as demote:
            assert await cog._sweep_rank_locks(make_guild([m])) == 1
            demote.assert_not_awaited()
            m.remove_roles.assert_awaited_once()
    run(go())


def test_setup_validates_roblox_role_and_saves_config():
    async def go():
        db = await make_db()
        cog = make_cog(db)
        cog.api.group_roles = AsyncMock(return_value=[{"id": 200, "name": "Locked", "rank": 5}])
        ctx = make_ctx(make_guild())
        await RankLock.ranklock_setup.callback(cog, ctx, "100", "200", role(55, "Rank"))
        cfg = await db.get_config(GUILD, "ranklock")
        assert cfg["enabled"] is True and cfg["group_id"] == 100 and cfg["role_id"] == 200
        assert cfg["rank"] == 5 and cfg["discord_roles"] == [55]
        assert "rank lock set" in ctx.approve.await_args.args[0]
        with pytest.raises(UserError):
            await RankLock.ranklock_setup.callback(cog, ctx, "100", "999")
    run(go())


def test_add_requires_verified_link_and_enforces_immediately_if_ranked_back():
    async def go():
        db = await make_db(config={(GUILD, "ranklock"): ranklock_config()})
        cog = make_cog(db)
        cog.api.rank_in_group = AsyncMock(return_value={"role": {"name": "High", "rank": 9}})
        m = member(42, [role(55, "Rank")])
        ctx = make_ctx(make_guild([m]))
        with pytest.raises(UserError, match="verify"):
            await RankLock.ranklock_add.callback(cog, ctx, m)

        await db.execute("INSERT INTO roblox_links VALUES(?,?,?,?,?,?)", 42, 7000, "raider", 1, None, time.time())
        with patch.object(cloud_api, "configured", return_value=False):
            await RankLock.ranklock_add.callback(cog, ctx, m)
        rows = await db.fetchall("SELECT * FROM roblox_rank_locks WHERE guild_id=?", GUILD)
        assert len(rows) == 1 and rows[0]["roblox_id"] == 7000 and rows[0]["rank"] == 5
        m.remove_roles.assert_awaited_once()
        assert "rank-locked" in ctx.approve.await_args.args[0]

        await RankLock.ranklock_remove.callback(cog, ctx, m)
        assert not await db.fetchall("SELECT * FROM roblox_rank_locks WHERE guild_id=?", GUILD)
    run(go())


def test_guild_remove_clears_locks_and_cooldowns():
    async def go():
        db = await make_db(config={(GUILD, "ranklock"): ranklock_config()},
                           locks=[(GUILD, 7000, 42, 100, 200, 5, 1.0)])
        cog = make_cog(db)
        cog._cooldowns[(GUILD, 7000)] = time.monotonic() + 60
        await RankLock.on_guild_remove(cog, make_guild())
        assert not await db.fetchall("SELECT * FROM roblox_rank_locks WHERE guild_id=?", GUILD)
        assert not cog._cooldowns
    run(go())


# ------------------------------------------------------------------ Open Cloud helper
def test_enforce_assigned_role_journals_before_calling_open_cloud():
    async def go():
        db = await make_db()
        path = "groups/100/memberships/abc123"
        with patch.object(cloud_api, "configured", return_value=True), \
             patch.object(cloud_api, "inspect", AsyncMock(return_value=(
                 {"path": path, "roles": ["groups/100/roles/300"], "updated": "now"}, "High", "digest"))), \
             patch.object(cloud_api, "cloud", AsyncMock(return_value={
                 "path": path, "user": "users/7000", "roles": ["groups/100/roles/200"], "updateTime": "later"})):
            assert await cloud_api.enforce_assigned_role(db, 100, 7000, 200) == "confirmed"
        rows = await db.fetchall("SELECT * FROM roblox_role_actions WHERE group_id='100'")
        assert len(rows) == 1 and rows[0]["outcome"] == "confirmed" and rows[0]["actor_id"] == "0"

        with patch.object(cloud_api, "configured", return_value=True), \
             patch.object(cloud_api, "inspect", AsyncMock(return_value=(
                 {"path": path, "roles": ["groups/100/roles/300"], "updated": "now"}, "Locked", "digest"))), \
             patch.object(cloud_api, "cloud", AsyncMock(side_effect=cloud_api.RobloxError(403))):
            assert await cloud_api.enforce_assigned_role(db, 100, 7000, 200) == "rejected"
        rows = await db.fetchall("SELECT * FROM roblox_role_actions WHERE group_id='100' ORDER BY created_at")
        assert len(rows) == 2 and rows[1]["outcome"] == "rejected"
    run(go())
