"""Branch-scoped staff management slash commands: setup, ranks, suspension and audit trail."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands
import pytest

from cogs.staff import BranchGroup, Staff, _owner_or_dev, manageable_branch_autocomplete, rank_autocomplete
from core import staff as store
from core.db import Database
from core.utils import UserError

GUILD = 1
OWNER = 999
DELEGATE = 42
TARGET = 77
LOG_CHANNEL = 500
BOT_USER = 888


class FakeRole:
    def __init__(self, rid, name, position=10, *, managed=False, perms=None):
        self.id, self.name, self.position, self.managed = rid, name, position, managed
        self.mention = f"<@&{rid}>"
        self.permissions = perms or discord.Permissions.none()

    def is_default(self):
        return self.id == 1

    def __lt__(self, other):
        return self.position < other.position

    def __ge__(self, other):
        return self.position >= other.position


def role(rid, name, position=10, *, managed=False, perms=None):
    return FakeRole(rid, name, position, managed=managed, perms=perms)


def member(mid, roles=(), *, display_name=None, top_pos=50):
    rs = list(roles)
    return SimpleNamespace(id=mid, mention=f"<@{mid}>", name=f"user{mid}",
                           display_name=display_name or f"user{mid}", roles=rs,
                           top_role=max(rs, key=lambda r: r.position, default=role(1, "@everyone", 0)),
                           add_roles=AsyncMock(), remove_roles=AsyncMock())


def wire_roles(m):
    async def add(*to_add, **kwargs):
        ids = {r.id for r in to_add}
        m.roles = [r for r in m.roles if r.id not in ids] + list(to_add)

    async def remove(*to_remove, **kwargs):
        ids = {r.id for r in to_remove}
        m.roles = [r for r in m.roles if r.id not in ids]

    m.add_roles = AsyncMock(side_effect=add)
    m.remove_roles = AsyncMock(side_effect=remove)
    return m


def make_guild(roles=(), members=()):
    rs = {r.id: r for r in roles}
    ms = {m.id: m for m in members}

    def get_role(rid):
        return rs.get(rid)

    def get_member(mid):
        return ms.get(mid)

    me = SimpleNamespace(top_role=role(9000, "Veil", 1000))
    channels = {LOG_CHANNEL: SimpleNamespace(id=LOG_CHANNEL, name="staff", mention=f"<#{LOG_CHANNEL}>",
                                             send=AsyncMock())}
    return SimpleNamespace(id=GUILD, name="Test Server", owner_id=OWNER, me=me, roles=rs,
                           get_role=get_role, get_member=get_member,
                           get_channel=lambda cid: channels.get(cid))


def make_interaction(cog, guild, actor):
    resp = SimpleNamespace(is_done=lambda: False, send_message=AsyncMock(), defer=AsyncMock())
    bot = SimpleNamespace(db=cog.bot.db, user=SimpleNamespace(id=BOT_USER, mention="<@888>"),
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          get_user=lambda uid: guild.get_member(uid),
                          get_cog=lambda name: None, killswitch=set())
    it = SimpleNamespace(client=bot, guild=guild, user=actor, channel_id=LOG_CHANNEL,
                         response=resp, followup=AsyncMock(), command=None, namespace=SimpleNamespace())
    return it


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


def setup_world():
    """Three-step Police ladder + two-step Fire ladder, manager rank = Sergeant, owner + manager actors."""
    roles = {
        1: role(1, "@everyone", 0),
        10: role(10, "Cadet", 10),
        11: role(11, "Officer", 20),
        12: role(12, "Sergeant", 30),
        20: role(20, "Firefighter", 15),
        21: role(21, "Fire Captain", 40),
        30: role(30, "Suspended", 5),
        40: role(40, "Other", 25),
    }
    actor = wire_roles(member(DELEGATE, [roles[12], roles[40]]))
    owner = wire_roles(member(OWNER, [roles[40]]))
    recruit = wire_roles(member(TARGET, [roles[40]]))
    guild = make_guild(roles.values(), [actor, owner, recruit])
    return guild, roles, actor, owner, recruit


async def configure(db, guild, roles):
    bot = SimpleNamespace(db=db,
                          user=SimpleNamespace(id=BOT_USER, mention="<@888>"),
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          get_user=lambda uid: guild.get_member(uid),
                          get_cog=lambda name: None, killswitch=set())
    cog = Staff(bot)
    it = make_interaction(cog, guild, member(OWNER, [roles[40]]))
    await BranchGroup.branch_create.callback(None, it, "Police", suspended_role=roles[30],
                                             log_channel=guild.get_channel(LOG_CHANNEL))
    for name, rid in (("Cadet", 10), ("Officer", 11), ("Sergeant", 12)):
        await BranchGroup.branch_rankadd.callback(None, it, "police", name, roles[rid])
    await BranchGroup.branch_settings.callback(None, it, "police", manager_rank=3)
    await BranchGroup.branch_create.callback(None, it, "Fire", suspended_role=roles[30])
    for name, rid in (("Firefighter", 20), ("Fire Captain", 21)):
        await BranchGroup.branch_rankadd.callback(None, it, "fire", name, roles[rid])
    await BranchGroup.branch_settings.callback(None, it, "fire", manager_rank=2)
    return cog, it


def choice(value):
    return app_commands.Choice(name=value.title(), value=value)


def audit_rows(db, guild_id=GUILD):
    return db.fetchall("SELECT * FROM staff_audit WHERE guild_id=? ORDER BY id", guild_id)


# ------------------------------------------------------------------ setup & autocomplete
def test_setup_creates_branches_ranks_and_autocompletes_choices():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, it = await configure(db, guild, roles)
        cfg = await store.get_config(cog.bot, GUILD)
        assert list(cfg["branches"]) == ["police", "fire"]
        assert [r["name"] for r in cfg["branches"]["police"]["ranks"]] == ["Cadet", "Officer", "Sergeant"]
        assert cfg["branches"]["police"]["manager_rank"] == 2
        assert cfg["log_channel_id"] == LOG_CHANNEL
        assert cfg["suspended_role_id"] == 30

        it.user = actor
        pol = await manageable_branch_autocomplete(it, "")
        assert [c.value for c in pol] == ["police"]
        it.namespace = SimpleNamespace(branch="police")
        assert [(c.value, c.name) for c in await rank_autocomplete(it, "off")] == [("Officer", "2. Officer")]
        assert await manageable_branch_autocomplete(it, "zzz") == []
        it.namespace = SimpleNamespace(branch="fire")
        assert [c.value for c in await rank_autocomplete(it, "")] == ["Firefighter", "Fire Captain"]
    run(go())


def test_owner_setup_rejects_non_owner_and_duplicate_roles():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog = Staff(SimpleNamespace(db=db, user=SimpleNamespace(id=BOT_USER, mention="<@888>"),
                                    get_guild=lambda gid: guild if gid == GUILD else None,
                                    get_user=lambda uid: guild.get_member(uid),
                                    get_cog=lambda name: None, killswitch=set()))
        it = make_interaction(cog, guild, actor)
        with pytest.raises(app_commands.CheckFailure, match="server owner"):
            await _owner_or_dev(it)
        it.user = owner
        assert await _owner_or_dev(it)
        await BranchGroup.branch_create.callback(None, it, "Police")
        await BranchGroup.branch_rankadd.callback(None, it, "police", "Cadet", roles[10])
        with pytest.raises(UserError, match="already mapped"):
            await BranchGroup.branch_rankadd.callback(None, it, "police", "Copy", roles[10])
        with pytest.raises(UserError, match="confirm"):
            await BranchGroup.branch_delete.callback(None, it, "police")
        await BranchGroup.branch_delete.callback(None, it, "police", confirm=True)
        assert (await store.get_config(cog.bot, GUILD))["branches"] == {}
    run(go())


# ------------------------------------------------------------------ appoint / promote / demote
def test_appoint_promote_demote_and_audit_log():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, actor)

        await Staff.appoint.callback(cog, it, "police", recruit, reason="Hired")
        assert [r.id for r in recruit.add_roles.await_args.args] == [10]  # entry rank role
        with pytest.raises(UserError, match="already in"):
            await Staff.appoint.callback(cog, it, "police", recruit)

        await Staff.manage.callback(cog, it, "police", recruit, choice("promote"), reason="Good work")
        assert [r.id for r in recruit.add_roles.await_args.args] == [11]  # cumulative: adds Officer
        assert recruit.remove_roles.await_count == 0

        await Staff.manage.callback(cog, it, "police", recruit, choice("demote"))
        assert [r.id for r in recruit.remove_roles.await_args.args] == [11]
        with pytest.raises(UserError, match="lowest rank"):
            await Staff.manage.callback(cog, it, "police", recruit, choice("demote"))

        rows = await audit_rows(db)
        assert [r["action"] for r in rows] == ["Appointment", "Promote", "Demote"]
        assert all(r["actor_id"] == DELEGATE and r["user_id"] == TARGET and r["created_at"] > 0 for r in rows)
        assert rows[0]["branch"] == "police"
        card = guild.get_channel(LOG_CHANNEL).send.await_args.kwargs["embed"]
        assert "Moderator" in [f.name for f in card.fields]
        cases = await db.fetchall("SELECT action, mod_id FROM cases WHERE guild_id=?", GUILD)
        assert [c["action"] for c in cases] == ["staff appointment", "staff promote", "staff demote"]
        assert all(c["mod_id"] == DELEGATE for c in cases)
    run(go())


def test_appoint_specific_rank_and_non_cumulative_ladder():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        cfg = await store.get_config(cog.bot, GUILD)
        cfg["branches"]["police"]["cumulative"] = False
        await store.save_config(cog.bot, GUILD, cfg)
        it = make_interaction(cog, guild, owner)
        await Staff.appoint.callback(cog, it, "police", recruit, rank="Officer")
        assert [r.id for r in recruit.add_roles.await_args.args] == [11]
        await Staff.manage.callback(cog, it, "police", recruit, choice("promote"))
        assert [r.id for r in recruit.add_roles.await_args.args] == [12]
        assert [r.id for r in recruit.remove_roles.await_args.args] == [11]
    run(go())


# ------------------------------------------------------------------ suspend / unsuspend / terminate
def test_suspend_unsuspend_restores_roles_and_logs_both():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, actor)
        recruit.roles = [roles[40], roles[10], roles[11]]

        await Staff.manage.callback(cog, it, "police", recruit, choice("suspend"),
                                    duration="2h", reason="Rule break")
        assert [r.id for r in recruit.remove_roles.await_args.args] == [10, 11]
        assert [r.id for r in recruit.add_roles.await_args.args] == [30]
        row = await store.get_suspension(db, GUILD, TARGET, "police")
        assert row is not None and row["actor_id"] == DELEGATE and row["expires_at"] > time.time()
        assert "[10, 11, 40]" in row["role_ids"]

        await Staff.unsuspend.callback(cog, it, recruit, reason="Appeal accepted")
        assert await store.get_suspension(db, GUILD, TARGET, "police") is None
        assert [r.id for r in recruit.remove_roles.await_args.args] == [30]
        assert [r.id for r in recruit.add_roles.await_args.args] == [10, 11, 40]
        assert [r["action"] for r in await audit_rows(db)] == ["Suspend", "Unsuspend"]
    run(go())


def test_automatic_expiry_restores_roles_and_audits():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, actor)
        recruit.roles = [roles[40], roles[10]]
        await Staff.manage.callback(cog, it, "police", recruit, choice("suspend"), duration="1m")
        await db.execute("UPDATE staff_suspensions SET expires_at=? WHERE guild_id=?", time.time() - 1, GUILD)
        recruit.add_roles.reset_mock()

        with patch.object(cog.bot, "get_guild", lambda gid: guild if gid == GUILD else None):
            await Staff.expire_suspensions.coro(cog)
        assert await store.get_suspension(db, GUILD, TARGET, "police") is None
        assert [r.id for r in recruit.remove_roles.await_args.args] == [30]
        assert [r.id for r in recruit.add_roles.await_args.args] == [10, 40]
        rows = await audit_rows(db)
        assert [r["action"] for r in rows] == ["Suspend", "Suspension expired"]
        assert rows[1]["actor_id"] == BOT_USER
        assert "expired" in rows[1]["details"]
    run(go())


def test_terminate_removes_only_target_branch_roles():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, actor)
        recruit.roles = [roles[40], roles[10], roles[20]]

        await Staff.terminate.callback(cog, it, "police", recruit, reason="Left police")
        assert [r.id for r in recruit.remove_roles.await_args.args] == [10]
        assert roles[20] not in recruit.remove_roles.await_args.args
        cfg = await store.get_config(cog.bot, GUILD)
        assert store.rank_of(cfg["branches"]["fire"], recruit) == 0
        assert [r["action"] for r in await audit_rows(db)] == ["Terminate"]
    run(go())


# ------------------------------------------------------------------ permission boundaries
def test_manager_cannot_cross_branches_self_promote_or_target_equal_rank():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, actor)

        with pytest.raises(UserError, match="managers of the"):
            await Staff.appoint.callback(cog, it, "fire", recruit)
        with pytest.raises(UserError, match="yourself"):
            await Staff.manage.callback(cog, it, "police", actor, choice("promote"))
        peer = wire_roles(member(100, [roles[12]]))
        with pytest.raises(UserError, match="top role"):
            await Staff.manage.callback(cog, it, "police", peer, choice("promote"))
        # Actor (Sergeant, rank 2) cannot promote an Officer (rank 1) to Sergeant (rank 2 = own level)
        officer = wire_roles(member(101, [roles[10], roles[11]]))
        with pytest.raises(UserError, match="at or above your own level"):
            await Staff.manage.callback(cog, it, "police", officer, choice("promote"))
        assert await audit_rows(db) == []
    run(go())


def test_interaction_check_applies_global_bot_guards():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        bot = SimpleNamespace(db=db, maintenance="Restarting", private_mode=False, killswitch=set(),
                              is_authorized=lambda gid: True, is_staff_member=AsyncMock(return_value=True))
        cog = Staff(bot)
        it = make_interaction(cog, guild, actor)
        assert not await cog.interaction_check(it)
        assert "under maintenance" in it.response.send_message.await_args.kwargs["embed"].description
        bot.maintenance = None
        assert await cog.interaction_check(it)
        bot.killswitch = {"appoint"}
        it.command = SimpleNamespace(name="appoint")
        assert not await cog.interaction_check(it)
    run(go())


def test_explicit_manager_allowlist_and_branch_scoped_unsuspend():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, owner)
        await BranchGroup.branch_manager.callback(None, it, "fire", choice("add"), role=roles[40])
        cfg = await store.get_config(cog.bot, GUILD)
        assert cfg["branches"]["fire"]["manager_roles"] == [40]
        await BranchGroup.branch_manager.callback(None, it, "fire", choice("remove"), role=roles[40])
        cfg = await store.get_config(cog.bot, GUILD)
        assert cfg["branches"]["fire"]["manager_roles"] == []

        # Suspend in both branches, then clear one at a time.
        await Staff.appoint.callback(cog, it, "police", recruit, rank="Cadet")
        await Staff.appoint.callback(cog, it, "fire", recruit, rank="Firefighter")
        await Staff.manage.callback(cog, it, "police", recruit, choice("suspend"), duration="1h")
        await Staff.manage.callback(cog, it, "fire", recruit, choice("suspend"), duration="1h")
        assert len(await store.active_suspensions(db, GUILD, TARGET)) == 2
        await Staff.unsuspend.callback(cog, it, recruit, branch="police")
        assert [r["branch"] for r in await store.active_suspensions(db, GUILD, TARGET)] == ["fire"]
        await Staff.unsuspend.callback(cog, it, recruit)
        assert await store.active_suspensions(db, GUILD, TARGET) == []
        assert [r["action"] for r in await audit_rows(db)].count("Unsuspend") == 2
    run(go())


def test_unconfigured_member_cannot_use_staff_commands_but_owner_can():
    async def go():
        db = await make_db()
        guild, roles, actor, owner, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        outsider = make_interaction(cog, guild, member(TARGET, [roles[40]]))
        with pytest.raises(UserError, match="managers of the"):
            await Staff.terminate.callback(cog, outsider, "police", actor)
        it = make_interaction(cog, guild, owner)
        await Staff.terminate.callback(cog, it, "police", actor)
        assert [r["action"] for r in await audit_rows(db)] == ["Terminate"]
    run(go())
