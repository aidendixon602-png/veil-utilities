"""`,roleblacklist add` and `,restrictpermissions` take away the dangerous Discord permissions."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.moderation import Moderation
from core.utils import UserError, is_user_role_blacklisted
from test_roleblacklist_enforcement import _mock_context, _mock_guild, _mock_member, _mock_role, bot as role_bot  # noqa: F401


def _run_add(bot, role, guild=None):
    guild = guild or _mock_guild(123)
    ctx = _mock_context(bot, guild, _mock_member(guild.owner_id))
    bot._storage[(123, "roleblacklist")] = {"roles": [], "authorized": []}
    asyncio.run(Moderation.rbl_add.callback(Moderation(bot), ctx, role=role))
    return ctx


def test_blacklisting_removes_dangerous_permissions_and_keeps_the_rest(role_bot):  # noqa: F811
    role = _mock_role(700, "zpersec", pos=50)
    role.permissions = discord.Permissions(administrator=True, manage_roles=True, send_messages=True, change_nickname=True)
    role.edit = AsyncMock()
    ctx = _run_add(role_bot, role)
    assert role_bot._storage[(123, "roleblacklist")]["roles"] == [700]
    role.edit.assert_awaited_once()
    new = role.edit.await_args.kwargs["permissions"]
    assert not new.administrator and not new.manage_roles
    assert new.send_messages and new.change_nickname
    assert "Removed dangerous permissions from it" in ctx.approve.await_args.args[0]
    assert "administrator" in ctx.approve.await_args.args[0]


def test_roles_above_the_bot_are_blacklisted_but_not_edited(role_bot):  # noqa: F811
    role = _mock_role(701, "above", pos=150)
    role.permissions = discord.Permissions(administrator=True)
    role.edit = AsyncMock()
    ctx = _run_add(role_bot, role)
    assert 701 in role_bot._storage[(123, "roleblacklist")]["roles"]
    role.edit.assert_not_awaited()
    assert "at or above my top role" in ctx.approve.await_args.args[0]


def test_cosmetic_roles_are_left_alone(role_bot):  # noqa: F811
    role = _mock_role(702, "cosmetic", pos=50)
    role.permissions = discord.Permissions(send_messages=True, mention_everyone=False)
    role.edit = AsyncMock()
    ctx = _run_add(role_bot, role)
    role.edit.assert_not_awaited()
    assert ctx.approve.await_args.args[0] == f"blacklisted {role.mention}"


def test_failed_permission_edit_keeps_the_blacklist_entry(role_bot):  # noqa: F811
    role = _mock_role(703, "stubborn", pos=50)
    role.permissions = discord.Permissions(manage_guild=True)
    role.edit = AsyncMock(side_effect=discord.HTTPException(AsyncMock(status=403, reason="Forbidden"), "missing"))
    ctx = _run_add(role_bot, role)
    assert 703 in role_bot._storage[(123, "roleblacklist")]["roles"]
    assert "couldn't remove its dangerous permissions (HTTP 403)" in ctx.approve.await_args.args[0]


def _restrict_setup(bot, *, roles=(), members=(), member_roles=None):
    """A guild whose role/member lookups answer from the given objects, plus an owner invoker."""
    guild = _mock_guild(123)
    by_role = {r.id: r for r in roles}
    by_member = {m.id: m for m in members}
    guild.get_role = MagicMock(side_effect=lambda rid: by_role.get(rid))
    guild.get_member = MagicMock(side_effect=lambda uid: by_member.get(uid))
    guild.fetch_member = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404, reason="Not Found"), "Unknown Member"))
    ctx = _mock_context(bot, guild, _mock_member(guild.owner_id))
    bot._storage[(123, "roleblacklist")] = {"roles": [], "authorized": []}
    return guild, ctx


def _admin_role(rid=800, pos=50):
    r = _mock_role(rid, "admins", pos=pos)
    r.permissions = discord.Permissions(administrator=True)
    return r


def test_restrictpermissions_role_id_blacklists_and_strips(role_bot):  # noqa: F811
    role = _mock_role(704, "zpersec", pos=50)
    role.permissions = discord.Permissions(administrator=True, send_messages=True)
    role.edit = AsyncMock()
    _, ctx = _restrict_setup(role_bot, roles=[role])
    asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target=str(role.id)))
    assert 704 in role_bot._storage[(123, "roleblacklist")]["roles"]
    role.edit.assert_awaited_once()
    assert not role.edit.await_args.kwargs["permissions"].administrator


def test_restrictpermissions_member_loses_all_removable_roles_and_is_blacklisted(role_bot):  # noqa: F811
    admin_role = _admin_role()
    cosmetic = _mock_role(801, "colour", pos=40)
    cosmetic.permissions = discord.Permissions(send_messages=True)
    above = _mock_role(802, "too high", pos=150)
    above.permissions = discord.Permissions(manage_guild=True)
    member = _mock_member(600, [admin_role, cosmetic, above])
    _, ctx = _restrict_setup(role_bot, members=[member])
    asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target="600"))
    member.remove_roles.assert_awaited_once()
    assert member.remove_roles.await_args.args == (admin_role, cosmetic)
    entry = role_bot._storage[(123, "userrolebl")]["entries"]["600"]
    assert entry["all"] is True and entry["kept_roles"] == []
    text = ctx.approve.await_args.args[0]
    assert "blacklisted from getting any role" in text and "<@&802>" in text and "above my top role" in text
    assert asyncio.run(is_user_role_blacklisted(123, 600, role_bot.db))


def test_restrictpermissions_member_not_cached_is_fetched_by_id(role_bot):  # noqa: F811
    admin_role = _admin_role()
    member = _mock_member(601, [admin_role])
    guild, ctx = _restrict_setup(role_bot)
    guild.fetch_member = AsyncMock(return_value=member)
    asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target="<@601>"))
    guild.fetch_member.assert_awaited_once_with(601)
    member.remove_roles.assert_awaited_once()


def test_restrictpermissions_user_not_in_server_says_so(role_bot):  # noqa: F811
    guild, ctx = _restrict_setup(role_bot)
    with pytest.raises(UserError, match="isn't in this server"):
        asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target="1446573101142769847"))


def test_restrictpermissions_member_with_no_roles_is_still_blacklisted(role_bot):  # noqa: F811
    member = _mock_member(602, [])
    _, ctx = _restrict_setup(role_bot, members=[member])
    asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target="602"))
    member.remove_roles.assert_not_awaited()
    assert role_bot._storage[(123, "userrolebl")]["entries"]["602"]["all"] is True
    assert "blacklisted from getting any role" in ctx.approve.await_args.args[0]


def test_restrictpermissions_never_targets_the_server_owner(role_bot):  # noqa: F811
    guild = _mock_guild(123)
    owner = _mock_member(guild.owner_id, [_admin_role()])
    _, ctx = _restrict_setup(role_bot, members=[owner])
    with pytest.raises(UserError):
        asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target=str(guild.owner_id)))
    owner.remove_roles.assert_not_awaited()


def test_restrictpermissions_command_is_registered_under_its_aliases(role_bot):  # noqa: F811
    cmd = Moderation.restrictpermissions
    assert cmd.name == "restrictpermissions"
    assert {"restrictpermission", "restrictperms"} <= set(cmd.aliases)
    names = {c.__qualname__ for c in cmd.checks}
    assert {c.__qualname__ for c in Moderation.rbl_add.checks} <= names  # same uperm/manage-roles/owner gates
