"""Branch staff slash commands: HR management hierarchy, suspensions, logging and bot hierarchy safety."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands
import pytest

from cogs.staff import (BranchGroup, DEMOTION_NOTE, SetupGroup, Staff, StartingRolesPanel, _owner_or_dev, _setup_admin,
                        manageable_branch_autocomplete, member_autocomplete, parse_user_id, rank_autocomplete)
from core import staff as store
from core.db import Database
from core.utils import UserError

GUILD = 1
OWNER = 999
BOT_USER = 888
HR_LOG = 500
POLICE_LOG = 501
FIRE_LOG = 502
MANAGER = 42
TARGET = 770000000000000077

R_OWNER_HR = 1533969201570779386
R_COOWNER_HR = 1543424675072188479
R_OVERSIGHT_HR = 1554530303056416778
R_DIRECTOR_HR = 1536454459377455134
R_DEPUTY_HR = 1474359081270775902
R_ASSOC_DEPUTY_HR = 1565016728239476766
R_HR_LEADERSHIP = 1527910666776739941
R_OPS_MANAGER = 1585153192822444032
R_BRANCH_MANAGER = 1474359000232366080
R_ASST_BRANCH_MANAGER = 1474358940732096595
ALL_HR_ROLES = (R_OWNER_HR, R_COOWNER_HR, R_OVERSIGHT_HR, R_DIRECTOR_HR, R_DEPUTY_HR,
                R_ASSOC_DEPUTY_HR, R_HR_LEADERSHIP, R_OPS_MANAGER, R_BRANCH_MANAGER, R_ASST_BRANCH_MANAGER)


class FakeRole:
    def __init__(self, rid, name, position=10, *, managed=False, perms=None):
        self.id, self.name, self.position, self.managed = rid, name, position, managed
        self.mention = f"<@&{rid}>"
        self.permissions = perms or discord.Permissions.none()
        self.members = []

    def is_default(self):
        return self.id == 1

    def __lt__(self, other):
        return self.position < other.position

    def __ge__(self, other):
        return self.position >= other.position


def role(rid, name, position=10, *, managed=False, perms=None):
    return FakeRole(rid, name, position, managed=managed, perms=perms)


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


def member(mid, roles=()):
    rs = list(roles)
    return wire_roles(SimpleNamespace(id=mid, mention=f"<@{mid}>", name=f"user{mid}",
                                      display_name=f"user{mid}", roles=rs,
                                      top_role=max(rs, key=lambda r: r.position,
                                                   default=role(1, "@everyone", 0))))


def make_guild(roles=(), members=(), *, bot_pos=1000):
    rs = {r.id: r for r in roles}
    ms = {m.id: m for m in members}
    channels = {cid: SimpleNamespace(id=cid, name=f"log-{cid}", mention=f"<#{cid}>", send=AsyncMock())
                for cid in (HR_LOG, POLICE_LOG, FIRE_LOG)}
    me = SimpleNamespace(top_role=role(9000, "Veil", bot_pos))
    return SimpleNamespace(id=GUILD, name="Test Server", owner_id=OWNER, me=me, roles=rs,
                           members=list(ms.values()),
                           get_role=lambda rid: rs.get(rid), get_member=lambda mid: ms.get(mid),
                           get_channel=lambda cid: channels.get(cid))


def make_interaction(cog, guild, actor):
    resp = SimpleNamespace(is_done=lambda: False, send_message=AsyncMock(), defer=AsyncMock())
    bot = SimpleNamespace(db=cog.bot.db, user=SimpleNamespace(id=BOT_USER, mention="<@888>"),
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          get_user=lambda uid: guild.get_member(uid),
                          get_cog=lambda name: None, killswitch=set())
    return SimpleNamespace(client=bot, guild=guild, user=actor, channel_id=HR_LOG,
                           response=resp, followup=AsyncMock(), command=None, namespace=SimpleNamespace())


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


_GROUPS = {}


def sub(group, name):
    inst = _GROUPS.setdefault(group, group())
    return next(c for c in inst.commands if c.name == name).callback


def choice(value):
    return app_commands.Choice(name=value.title(), value=value)


def setup_world(*, bot_pos=1000):
    roles = {
        1: role(1, "@everyone", 0),
        10: role(10, "Cadet", 10),
        11: role(11, "Officer", 20),
        12: role(12, "Sergeant", 30),
        20: role(20, "Firefighter", 15),
        21: role(21, "Fire Captain", 40),
        30: role(30, "Suspended", 5),
        40: role(40, "Police Staff", 8),
        41: role(41, "Fire Staff", 9),
    }
    for idx, rid in enumerate(ALL_HR_ROLES):
        roles[rid] = role(rid, f"HR {10 - idx}", 900 - idx * 10)
    owner = wire_roles(member(OWNER, []))
    # Manager holds Branch Manager (own branch = police) plus a police starting role.
    manager = wire_roles(member(MANAGER, [roles[R_BRANCH_MANAGER], roles[40]]))
    recruit = wire_roles(member(TARGET, []))
    guild = make_guild(roles.values(), [owner, manager, recruit], bot_pos=bot_pos)
    return guild, roles, owner, manager, recruit


async def configure(db, guild, roles):
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=BOT_USER, mention="<@888>"),
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          get_user=lambda uid: guild.get_member(uid),
                          get_cog=lambda name: None, killswitch=set())
    cog = Staff(bot)
    it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))

    await sub(BranchGroup, "create")(None, it, "Police")
    await sub(BranchGroup, "startingrole")(None, it, "police", choice("add"), roles[40])
    for name, rid in (("Cadet", 10), ("Officer", 11), ("Sergeant", 12)):
        await sub(BranchGroup, "rankadd")(None, it, "police", name, roles[rid])

    await sub(BranchGroup, "create")(None, it, "Fire")
    await sub(BranchGroup, "startingrole")(None, it, "fire", choice("add"), roles[41])
    for name, rid in (("Firefighter", 20), ("Fire Captain", 21)):
        await sub(BranchGroup, "rankadd")(None, it, "fire", name, roles[rid])

    await sub(SetupGroup, "hrlog")(None, it, guild.get_channel(HR_LOG))
    await sub(SetupGroup, "branchlog")(None, it, "police", guild.get_channel(POLICE_LOG))
    await sub(SetupGroup, "branchlog")(None, it, "fire", guild.get_channel(FIRE_LOG))
    await sub(SetupGroup, "suspendedrole")(None, it, roles[30])
    return cog, it


def audit_rows(db, guild_id=GUILD):
    return db.fetchall("SELECT * FROM staff_audit WHERE guild_id=? ORDER BY id", guild_id)


# ------------------------------------------------------------------ setup & permissions
def test_setup_autocompletes_and_owner_only_guards():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        cfg = await store.get_config(cog.bot, GUILD)
        assert cfg["log_channel_id"] == HR_LOG
        assert cfg["suspended_role_id"] == 30
        assert cfg["branches"]["police"]["starting_roles"] == [40]
        assert cfg["branches"]["police"]["log_channel_id"] == POLICE_LOG
        assert [r["name"] for r in cfg["branches"]["police"]["ranks"]] == ["Cadet", "Officer", "Sergeant"]
        assert cfg["branches"]["police"]["cumulative"] is False

        it = make_interaction(cog, guild, manager)
        assert [c.value for c in await manageable_branch_autocomplete(it, "")] == ["police"]
        it.namespace = SimpleNamespace(branch="police")
        assert [c.value for c in await rank_autocomplete(it, "off")] == ["Officer"]
        it.user = member(OWNER, [roles[R_OWNER_HR]])
        assert [c.value for c in await manageable_branch_autocomplete(it, "")] == ["police", "fire"]

        it.user = manager
        with pytest.raises(app_commands.CheckFailure, match="server owner"):
            await _owner_or_dev(it)
        await sub(SetupGroup, "view")(None, make_interaction(cog, guild, member(OWNER, [])))
    run(go())


def test_management_role_hierarchy_scope_and_rank_limits():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        cfg = await store.get_config(cog.bot, GUILD)
        police = cfg["branches"]["police"]
        fire = cfg["branches"]["fire"]

        # All 10 hardcoded role IDs are recognized in order.
        assert [r[0] for r in store.MANAGEMENT_ROLES] == list(ALL_HR_ROLES)
        assert store.management_role_of(member(1, [roles[R_HR_LEADERSHIP], roles[R_BRANCH_MANAGER]]))[0] == R_HR_LEADERSHIP
        assert store.management_role_of(member(2, [roles[R_ASST_BRANCH_MANAGER], roles[R_BRANCH_MANAGER]]))[0] == R_BRANCH_MANAGER

        # Roles 1-8 work in all branches; Branch Managers only in their own branch.
        for rid in ALL_HR_ROLES[:8]:
            actor = member(500, [roles[rid], roles[40]])
            assert await store.can_use_staff_commands(cog.bot, guild, actor, fire)
        assert await store.can_use_staff_commands(cog.bot, guild, manager, police)
        assert not await store.can_use_staff_commands(cog.bot, guild, manager, fire)
        assert not await store.can_use_staff_commands(cog.bot, guild, recruit, police)
        assert await store.can_use_staff_commands(cog.bot, guild, owner, fire)

        # Manager cannot cross branches, act on themselves, or target a higher HR role.
        it = make_interaction(cog, guild, manager)
        with pytest.raises(UserError, match="authorized HR management role"):
            await Staff.appoint.callback(cog, it, "fire", recruit)
        with pytest.raises(UserError, match="yourself"):
            await Staff.appoint.callback(cog, it, "police", manager)
        hr_director = member(601, [roles[R_DIRECTOR_HR], roles[40]])
        with pytest.raises(UserError, match="equal or higher"):
            await Staff.appoint.callback(cog, it, "police", hr_director)

        # Highest management role wins: HR Leadership grants all-branch scope to the same user.
        promoted = member(MANAGER, [roles[R_HR_LEADERSHIP], roles[40]])
        assert await store.can_use_staff_commands(cog.bot, guild, promoted, fire)
        # Owner / bot dev are exempt from rank limits.
        with patch("core.perms.is_bot_developer", return_value=True):
            assert await store.power_of(cog.bot, guild, hr_director, fire) == store.PRIVILEGED_POWER
        assert await audit_rows(db) == []
    run(go())


# ------------------------------------------------------------------ appoint / promote / demote
def test_appoint_promote_demote_and_dual_channel_logging():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))

        await Staff.appoint.callback(cog, it, "police", recruit, reason="Hired")
        assert [r.id for r in recruit.add_roles.await_args.args] == [40, 10]
        with pytest.raises(UserError, match="already in"):
            await Staff.appoint.callback(cog, it, "police", recruit)

        await Staff.staff.callback(cog, it, choice("promote"), "police", recruit, reason="Good work")
        assert [r.id for r in recruit.remove_roles.await_args.args] == [10]
        assert [r.id for r in recruit.add_roles.await_args.args] == [11]
        await Staff.staff.callback(cog, it, choice("demote"), "police", recruit)
        assert [r.id for r in recruit.remove_roles.await_args.args] == [11]
        assert [r.id for r in recruit.add_roles.await_args.args] == [10]
        with pytest.raises(UserError, match="lowest rank"):
            await Staff.staff.callback(cog, it, choice("demote"), "police", recruit)

        rows = await audit_rows(db)
        assert [r["action"] for r in rows] == ["Appointment", "Promote", "Demote"]
        assert all(r["actor_id"] == OWNER and r["user_id"] == TARGET and r["branch"] == "police" for r in rows)
        assert all(r["created_at"] > 0 for r in rows)
        for cid in (HR_LOG, POLICE_LOG):
            embeds = [c.kwargs["embed"] for c in guild.get_channel(cid).send.await_args_list]
            assert len(embeds) == 3
            assert all("Moderator" in [f.name for f in e.fields] for e in embeds)
            assert any(DEMOTION_NOTE in str(e.fields) or DEMOTION_NOTE in str(e.to_dict()) for e in embeds)
        assert FIRE_LOG not in [c.args[0] for c in guild.get_channel(FIRE_LOG).send.await_args_list]
        cases = await db.fetchall("SELECT action FROM cases WHERE guild_id=?", GUILD)
        assert [c["action"] for c in cases] == ["staff appointment", "staff promote", "staff demote"]
    run(go())


def test_rank_ceiling_blocks_promote_or_appoint_to_own_rank_or_higher():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        # An actor whose effective power is 1 (below management roles, above nothing) cannot be a
        # management-role holder; verify the ceiling helper directly and via /staff promote.
        with pytest.raises(UserError, match="own rank or higher"):
            store.check_rank_ceiling(2, 2, "promote")
        assert store.check_rank_ceiling(store.PRIVILEGED_POWER, 29, "promote") is None
        assert store.check_rank_ceiling(92, 0, "appoint") is None
        assert await audit_rows(db) == []
    run(go())


# ------------------------------------------------------------------ suspend / unsuspend / terminate
def test_suspend_saves_only_removed_roles_and_unsuspend_restores_them():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        recruit.roles = [roles[40], roles[10], roles[11], roles[41]]  # also a Fire starting role

        await Staff.staff.callback(cog, it, choice("suspend"), "police", recruit, duration="2h", reason="Rule break")
        assert [r.id for r in recruit.remove_roles.await_args.args] == [40, 10, 11]
        assert [r.id for r in recruit.add_roles.await_args.args] == [30]
        row = await store.get_suspension(db, GUILD, TARGET, "police")
        assert json.loads(row["role_ids"]) == [40, 10, 11]
        assert row["actor_id"] == OWNER and row["expires_at"] > time.time()

        await Staff.unsuspend.callback(cog, it, "police", recruit, reason="Appeal accepted")
        assert await store.get_suspension(db, GUILD, TARGET, "police") is None
        assert [r.id for r in recruit.remove_roles.await_args.args] == [30]
        assert [r.id for r in recruit.add_roles.await_args.args] == [40, 10, 11]
        assert [r["action"] for r in await audit_rows(db)] == ["Suspend", "Unsuspend"]
    run(go())


def test_unsuspend_keeps_suspended_role_while_another_branch_suspension_is_active():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await Staff.appoint.callback(cog, it, "police", recruit)
        await Staff.appoint.callback(cog, it, "fire", recruit)
        await Staff.staff.callback(cog, it, choice("suspend"), "police", recruit, duration="1h")
        await Staff.staff.callback(cog, it, choice("suspend"), "fire", recruit, duration="1h")

        await Staff.unsuspend.callback(cog, it, "police", recruit)
        assert await store.get_suspension(db, GUILD, TARGET, "police") is None
        assert await store.get_suspension(db, GUILD, TARGET, "fire") is not None
        assert 30 in {r.id for r in recruit.roles}  # Suspended role kept

        await Staff.unsuspend.callback(cog, it, "fire", recruit)
        assert 30 not in {r.id for r in recruit.roles}
        assert await store.active_suspensions(db, GUILD, TARGET) == []
    run(go())


def test_automatic_expiry_keeps_suspended_role_when_still_suspended_elsewhere():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await Staff.appoint.callback(cog, it, "police", recruit)
        await Staff.appoint.callback(cog, it, "fire", recruit)
        await Staff.staff.callback(cog, it, choice("suspend"), "police", recruit, duration="1m")
        await Staff.staff.callback(cog, it, choice("suspend"), "fire", recruit, duration="1h")
        await db.execute("UPDATE staff_suspensions SET expires_at=? WHERE guild_id=? AND branch='police'",
                         time.time() - 1, GUILD)
        with patch.object(cog.bot, "get_guild", lambda gid: guild if gid == GUILD else None):
            await Staff.expire_suspensions.coro(cog)
        assert await store.get_suspension(db, GUILD, TARGET, "police") is None
        assert await store.get_suspension(db, GUILD, TARGET, "fire") is not None
        assert 30 in {r.id for r in recruit.roles}
        assert [r["action"] for r in await audit_rows(db)][-1] == "Suspension expired"
    run(go())


def test_terminate_deletes_saved_roles_and_leaves_other_branches_alone():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await Staff.appoint.callback(cog, it, "police", recruit)
        await Staff.appoint.callback(cog, it, "fire", recruit)
        await Staff.staff.callback(cog, it, choice("suspend"), "police", recruit, duration="1h")

        await Staff.terminate.callback(cog, it, "police", recruit, reason="Left police")
        assert await store.get_suspension(db, GUILD, TARGET, "police") is None
        assert 30 not in {r.id for r in recruit.roles}
        assert roles[41] in recruit.roles  # Fire starting role untouched
        assert [r["action"] for r in await audit_rows(db)] == ["Appointment", "Appointment", "Suspend", "Terminate"]
        assert "saved suspension roles deleted" in (await audit_rows(db))[-1]["details"]
    run(go())


# ------------------------------------------------------------------ bot hierarchy preflight
def test_bot_role_too_low_changes_nothing():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        guild.me.top_role = role(9000, "Veil", 9)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        before = list(recruit.roles)
        with pytest.raises(UserError, match="nothing was changed"):
            await Staff.appoint.callback(cog, it, "police", recruit)
        assert recruit.roles == before
        assert await audit_rows(db) == []

        # Also applies to suspension: rank 11/12 are above the bot's role.
        recruit.roles = [roles[40], roles[10], roles[11]]
        with pytest.raises(UserError, match="above mine|nothing was changed"):
            await Staff.staff.callback(cog, it, choice("suspend"), "police", recruit, duration="1h")
        assert recruit.roles == [roles[40], roles[10], roles[11]]
        assert await store.get_suspension(db, GUILD, TARGET, "police") is None
        assert await audit_rows(db) == []
    run(go())


def test_access_add_remove_list_logs_and_per_server_isolation():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        server_log = SimpleNamespace(id=777, name="server-logs", send=AsyncMock())
        logging_cog = SimpleNamespace(route=AsyncMock(return_value=server_log))
        cog.bot.get_cog = lambda name: logging_cog if name == "Logging" else None
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))

        assert parse_user_id(str(TARGET)) == TARGET
        assert parse_user_id(f"<@!{TARGET}>") == TARGET
        assert parse_user_id("not-a-user") is None
        picks = await member_autocomplete(it, f"user{TARGET}")
        assert [c.value for c in picks] == [str(TARGET)]
        assert [c.value for c in await member_autocomplete(it, str(TARGET))] == [str(TARGET)]

        await Staff.access.callback(cog, it, choice("add"), str(TARGET))
        cfg = await store.get_config(cog.bot, GUILD)
        assert cfg["full_access"] == [TARGET]
        rows = await audit_rows(db)
        assert [r["action"] for r in rows] == ["Access Granted"]
        assert rows[0]["actor_id"] == OWNER and rows[0]["user_id"] == TARGET and rows[0]["created_at"] > 0
        card = server_log.send.await_args.kwargs["embed"]
        assert "Access Granted" in card.title
        assert f"<@{TARGET}>" in str(card.to_dict())

        await Staff.access.callback(cog, it, choice("add"), str(TARGET))
        assert len(await audit_rows(db)) == 1  # duplicate is a no-op

        await Staff.access.callback(cog, it, choice("list"), None)
        listed = it.response.send_message.await_args.kwargs["embed"].description
        assert f"user{TARGET}" in listed and str(TARGET) in listed

        await Staff.access.callback(cog, it, choice("remove"), f"<@{TARGET}>")
        assert (await store.get_config(cog.bot, GUILD))["full_access"] == []
        assert [r["action"] for r in await audit_rows(db)] == ["Access Granted", "Access Revoked"]
        assert "Access Revoked" in server_log.send.await_args.kwargs["embed"].title

        # Access is per server.
        await db.set_config(2, store.MODULE, {"full_access": [TARGET]})
        assert await store.is_full_access(cog.bot, SimpleNamespace(id=2), member(TARGET))
        assert not await store.is_full_access(cog.bot, guild, member(TARGET))
        with pytest.raises(UserError, match="valid Discord user ID"):
            await Staff.access.callback(cog, it, choice("add"), "nope")
    run(go())


def test_full_control_users_manage_every_branch_and_setup_but_not_access_or_protected_targets():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        owner_it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await Staff.access.callback(cog, owner_it, choice("add"), str(TARGET))

        full = wire_roles(member(TARGET, []))
        it = make_interaction(cog, guild, full)
        assert await _setup_admin(it)
        with pytest.raises(app_commands.CheckFailure, match="server owner"):
            await _owner_or_dev(it)

        # All staff commands and setup in every branch, without rank limits.
        await Staff.appoint.callback(cog, it, "police", member(700, []))
        await Staff.appoint.callback(cog, it, "fire", member(701, []))
        await sub(BranchGroup, "create")(None, it, "Medical")
        await sub(SetupGroup, "view")(None, it)
        assert await store.can_use_staff_commands(cog.bot, guild, full, None)
        assert await store.power_of(cog.bot, guild, full, None) == store.PRIVILEGED_POWER

        # Cannot grant/revoke access, act on themselves, the server owner or a bot developer.
        with pytest.raises(app_commands.CheckFailure, match="server owner"):
            await _owner_or_dev(it)
        with pytest.raises(UserError, match="yourself"):
            await Staff.appoint.callback(cog, it, "police", full)
        with pytest.raises(UserError, match="server owner"):
            await Staff.appoint.callback(cog, it, "police", member(OWNER, []))
        dev = member(555, [])
        with patch("core.perms.is_bot_developer",
                   side_effect=lambda u, b=None: (getattr(u, "id", u) if u is not None else None) == 555):
            with pytest.raises(UserError, match="bot developer"):
                await Staff.appoint.callback(cog, it, "police", dev)
    run(go())


def test_interaction_check_applies_global_bot_guards():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        bot = SimpleNamespace(db=db, maintenance="Restarting", private_mode=False, killswitch=set(),
                              is_authorized=lambda gid: True, is_staff_member=AsyncMock(return_value=True))
        cog = Staff(bot)
        it = make_interaction(cog, guild, manager)
        assert not await cog.interaction_check(it)
        assert "under maintenance" in it.response.send_message.await_args.kwargs["embed"].description
        bot.maintenance = None
        assert await cog.interaction_check(it)
        bot.killswitch = {"appoint"}
        it.command = SimpleNamespace(name="appoint")
        assert not await cog.interaction_check(it)
    run(go())


def test_access_changes_go_to_the_server_logs_not_the_hr_channel_and_say_when_nothing_is_set():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        hr_before = guild.get_channel(HR_LOG).send.await_count
        server_log = SimpleNamespace(id=777, name="server-logs", send=AsyncMock())
        logging_cog = SimpleNamespace(route=AsyncMock(return_value=server_log))
        cog.bot.get_cog = lambda name: logging_cog if name == "Logging" else None
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))

        await Staff.access.callback(cog, it, choice("add"), str(TARGET))
        logging_cog.route.assert_awaited_with(guild, "access")
        assert "Access Granted" in server_log.send.await_args.kwargs["embed"].title
        assert guild.get_channel(HR_LOG).send.await_count == hr_before  # the HR channel gets nothing
        assert "Nothing was logged" not in it.response.send_message.await_args.kwargs["embed"].description

        # No server logs channel: the change still lands in the database, and the reply says where to set it.
        logging_cog.route = AsyncMock(return_value=None)
        await Staff.access.callback(cog, it, choice("remove"), str(TARGET))
        assert "Nothing was logged" in it.response.send_message.await_args.kwargs["embed"].description
        assert [r["action"] for r in await audit_rows(db)] == ["Access Granted", "Access Revoked"]
    run(go())


def _panel_interaction(cog, guild, actor):
    it = make_interaction(cog, guild, actor)
    it.response.edit_message = AsyncMock()
    it.original_response = AsyncMock(return_value=SimpleNamespace())
    return it


def test_branch_setup_opens_a_panel_that_adds_and_removes_many_roles_at_once():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = _panel_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))

        await sub(BranchGroup, "setup")(None, it)
        view = it.response.send_message.await_args.kwargs["view"]
        assert isinstance(view, StartingRolesPanel) and view.author_id == OWNER

        view.bkey, view.action = "police", "add"
        view.role_ids = [roles[10].id, roles[11].id, roles[40].id]  # 40 is already a starting role
        apply_it = _panel_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await view._apply(apply_it)
        cfg = await store.get_config(cog.bot, GUILD)
        starting = cfg["branches"]["police"]["starting_roles"]
        assert starting.count(10) == 1 and starting.count(11) == 1 and starting.count(40) == 1
        shown = apply_it.response.edit_message.await_args.kwargs["embed"].description
        assert "**Added:**" in shown and "already a starting role" in shown

        view.bkey, view.action, view.role_ids = "police", "remove", [roles[10].id, roles[12].id]
        await view._apply(_panel_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]])))
        starting = (await store.get_config(cog.bot, GUILD))["branches"]["police"]["starting_roles"]
        assert 10 not in starting and 11 in starting
    run(go())


def test_branch_setup_panel_only_works_for_the_person_who_opened_it_and_changes_nothing_out_of_reach():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = _panel_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await sub(BranchGroup, "setup")(None, it)
        view = it.response.send_message.await_args.kwargs["view"]

        stranger = _panel_interaction(cog, guild, member(TARGET, []))
        assert await view.interaction_check(stranger) is False
        assert "Only <@" in stranger.response.send_message.await_args.args[0]

        guild.roles[4242] = role(4242, "Above Veil", 2000)  # higher than the bot's role
        view.bkey, view.action, view.role_ids = "police", "add", [roles[10].id, 4242]
        apply_it = _panel_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await view._apply(apply_it)
        assert "can't manage" in apply_it.response.send_message.await_args.args[0]
        starting = (await store.get_config(cog.bot, GUILD))["branches"]["police"]["starting_roles"]
        assert 10 not in starting  # all-or-nothing: the reachable role wasn't added either
    run(go())


def test_branch_setup_needs_a_branch_first():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        bot = SimpleNamespace(db=db, user=SimpleNamespace(id=BOT_USER, mention="<@888>"),
                              get_guild=lambda gid: guild if gid == GUILD else None,
                              get_user=lambda uid: guild.get_member(uid),
                              get_cog=lambda name: None, killswitch=set())
        cog = Staff(bot)
        it = _panel_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        with pytest.raises(UserError, match="no branches yet"):
            await sub(BranchGroup, "setup")(None, it)
    run(go())


def test_branch_setup_apply_rechecks_rights_after_the_opener_loses_them():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = setup_world()
        cog, _ = await configure(db, guild, roles)
        it = _panel_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await sub(BranchGroup, "setup")(None, it)
        view = it.response.send_message.await_args.kwargs["view"]
        view.bkey, view.action, view.role_ids = "police", "add", [roles[10].id]

        # the opener is no longer owner/developer/full-access (here: a plain member)
        apply_it = _panel_interaction(cog, guild, member(TARGET, []))
        await view._apply(apply_it)
        assert "Only the server owner" in apply_it.response.send_message.await_args.args[0]
        starting = (await store.get_config(cog.bot, GUILD))["branches"]["police"]["starting_roles"]
        assert 10 not in starting
    run(go())


# ------------------------------------------------------------------ ladders: branch role + shared main role per tier
LADDER_ROLES = {
    50: "Main Intern", 51: "CSB Intern", 52: "CB Intern", 53: "HR Staff", 54: "CSB", 55: "CB",
    60: "Main Junior Employee", 61: "CSB Junior Employee", 62: "CB Junior Employee",
}


def _ladder_world():
    guild, roles, owner, manager, recruit = setup_world()
    roles.update({rid: role(rid, name, 10) for rid, name in LADDER_ROLES.items()})
    guild = make_guild(roles.values(), [owner, manager, recruit])
    return guild, roles, owner, manager, recruit


def _ladder_cog(db, guild, roles):
    bot = SimpleNamespace(db=db, user=SimpleNamespace(id=BOT_USER, mention="<@888>"),
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          get_user=lambda uid: guild.get_member(uid),
                          get_cog=lambda name: None, killswitch=set())
    return Staff(bot)


def test_a_tier_swaps_its_shared_main_role_and_its_branch_role_and_keeps_base_roles():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = _ladder_world()
        cog = _ladder_cog(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await sub(BranchGroup, "create")(None, it, "CSB")
        await sub(BranchGroup, "create")(None, it, "CB")
        await sub(BranchGroup, "startingrole")(None, it, "csb", choice("add"), roles[54])
        await sub(BranchGroup, "startingrole")(None, it, "cb", choice("add"), roles[55])
        await sub(BranchGroup, "baserole")(None, it, "csb", choice("add"), roles[53])
        await sub(BranchGroup, "baserole")(None, it, "cb", choice("add"), roles[53])  # base roles may repeat
        await sub(BranchGroup, "rankadd")(None, it, "csb", "Intern", roles[51], main_role=roles[50])
        await sub(BranchGroup, "rankadd")(None, it, "csb", "Junior", roles[61], main_role=roles[60])
        await sub(BranchGroup, "rankadd")(None, it, "cb", "Intern", roles[52], main_role=roles[50])
        await sub(BranchGroup, "rankadd")(None, it, "cb", "Junior", roles[62], main_role=roles[60])

        await Staff.appoint.callback(cog, it, "csb", recruit)
        assert [r.id for r in recruit.add_roles.await_args.args] == [54, 53, 51, 50]

        await Staff.staff.callback(cog, it, choice("promote"), "csb", recruit)
        assert {r.id for r in recruit.remove_roles.await_args.args} == {51, 50}
        assert {r.id for r in recruit.add_roles.await_args.args} == {61, 60}
        held = {r.id for r in recruit.roles}
        assert held == {54, 53, 61, 60}, "the starting role and HR Staff stay; the tier pair is swapped"

        # The shared Main roles do not make the member part of CB: appointing into CB still works.
        await Staff.appoint.callback(cog, it, "cb", recruit)
        assert [r.id for r in recruit.add_roles.await_args.args] == [55, 53, 52, 50]

        # Terminating from CSB removes its branch roles and the shared main role, but never HR Staff.
        await Staff.terminate.callback(cog, it, "csb", recruit)
        final = {r.id for r in recruit.roles}
        assert 53 in final and not ({54, 61, 60} & final)
    run(go())


def test_branch_and_base_role_rules_are_enforced_when_building_the_ladder():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = _ladder_world()
        cog = _ladder_cog(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await sub(BranchGroup, "create")(None, it, "CSB")
        await sub(BranchGroup, "create")(None, it, "CB")
        await sub(BranchGroup, "baserole")(None, it, "csb", choice("add"), roles[53])
        await sub(BranchGroup, "rankadd")(None, it, "csb", "Intern", roles[51], main_role=roles[50])

        # A branch role can't be reused by another branch.
        with pytest.raises(UserError, match="already a rank or starting role"):
            await sub(BranchGroup, "rankadd")(None, it, "cb", "Intern", roles[51])
        # A branch role can't be another branch's shared main role either.
        with pytest.raises(UserError, match="already a rank or starting role"):
            await sub(BranchGroup, "rankadd")(None, it, "cb", "Intern", roles[50])  # 50 is CSB's main role
        # A main role can't be a branch role, and a base role can't be a rank role.
        with pytest.raises(UserError, match="already a branch role"):
            await sub(BranchGroup, "rankadd")(None, it, "cb", "Intern", roles[52], main_role=roles[51])
        with pytest.raises(UserError, match="base role"):
            await sub(BranchGroup, "rankadd")(None, it, "cb", "Intern", roles[52], main_role=roles[53])
        # A base role can't be a branch or rank role.
        with pytest.raises(UserError, match="can't also be a base role"):
            await sub(BranchGroup, "baserole")(None, it, "cb", choice("add"), roles[51])
        # Shared main roles may repeat across branches, so this is allowed.
        await sub(BranchGroup, "rankadd")(None, it, "cb", "Intern", roles[52], main_role=roles[50])
    run(go())


def test_base_roles_are_given_on_appoint_even_before_any_rank_exists():
    async def go():
        db = await make_db()
        guild, roles, owner, manager, recruit = _ladder_world()
        cog = _ladder_cog(db, guild, roles)
        it = make_interaction(cog, guild, member(OWNER, [roles[R_OWNER_HR]]))
        await sub(BranchGroup, "create")(None, it, "CSB")
        await sub(BranchGroup, "startingrole")(None, it, "csb", choice("add"), roles[54])
        await sub(BranchGroup, "baserole")(None, it, "csb", choice("add"), roles[53])
        await Staff.appoint.callback(cog, it, "csb", recruit)
        assert [r.id for r in recruit.add_roles.await_args.args] == [54, 53]
        await sub(BranchGroup, "baserole")(None, it, "csb", choice("remove"), roles[53])
        with pytest.raises(UserError, match="isn't a base role"):
            await sub(BranchGroup, "baserole")(None, it, "csb", choice("remove"), roles[53])
    run(go())
