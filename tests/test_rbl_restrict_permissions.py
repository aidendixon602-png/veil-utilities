"""`,roleblacklist add` also takes the dangerous Discord permissions off the blacklisted role."""
import asyncio
from unittest.mock import AsyncMock

import discord
import pytest

from cogs.moderation import Moderation
from core.utils import UserError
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


def test_restrictpermissions_command_matches_roleblacklist_add(role_bot):  # noqa: F811
    cmd = Moderation.restrictpermissions
    assert cmd.name == "restrictpermissions"
    assert {"restrictpermission", "restrictperms"} <= set(cmd.aliases)
    names = {c.__qualname__ for c in cmd.checks}
    assert {c.__qualname__ for c in Moderation.rbl_add.checks} <= names  # same uperm/manage-roles/owner gates
    role = _mock_role(704, "zpersec", pos=50)
    role.permissions = discord.Permissions(administrator=True, send_messages=True)
    role.edit = AsyncMock()
    guild = _mock_guild(123)
    ctx = _mock_context(role_bot, guild, _mock_member(guild.owner_id))
    role_bot._storage[(123, "roleblacklist")] = {"roles": [], "authorized": []}
    asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target=role))
    assert 704 in role_bot._storage[(123, "roleblacklist")]["roles"]
    role.edit.assert_awaited_once()
    assert not role.edit.await_args.kwargs["permissions"].administrator


def _restrict_member_ctx(bot, guild=None):
    guild = guild or _mock_guild(123)
    ctx = _mock_context(bot, guild, _mock_member(guild.owner_id))
    return guild, ctx


def test_restrictpermissions_on_a_member_removes_only_dangerous_roles(role_bot):  # noqa: F811
    admin_role = _mock_role(800, "admins", pos=50)
    admin_role.permissions = discord.Permissions(administrator=True)
    cosmetic = _mock_role(801, "colour", pos=40)
    cosmetic.permissions = discord.Permissions(send_messages=True)
    above = _mock_role(802, "too high", pos=150)
    above.permissions = discord.Permissions(manage_guild=True)
    guild = _mock_guild(123)
    member = _mock_member(600, [admin_role, cosmetic, above])
    guild, ctx = _restrict_member_ctx(role_bot, guild)
    asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target=member))
    member.remove_roles.assert_awaited_once()
    removed = member.remove_roles.await_args.args
    assert removed == (admin_role,)
    text = ctx.approve.await_args.args[0]
    assert "restricted <@600>" in text and "<@&802>" in text and "above my top role" in text


def test_restrictpermissions_member_with_nothing_dangerous_is_left_alone(role_bot):  # noqa: F811
    cosmetic = _mock_role(801, "colour", pos=40)
    cosmetic.permissions = discord.Permissions(send_messages=True)
    guild, ctx = _restrict_member_ctx(role_bot)
    member = _mock_member(601, [cosmetic])
    asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target=member))
    member.remove_roles.assert_not_awaited()
    assert "no roles with dangerous permissions" in ctx.warn.await_args.args[0]


def test_restrictpermissions_never_targets_the_server_owner(role_bot):  # noqa: F811
    admin_role = _mock_role(800, "admins", pos=50)
    admin_role.permissions = discord.Permissions(administrator=True)
    guild = _mock_guild(123)
    owner = _mock_member(guild.owner_id, [admin_role])
    guild, ctx = _restrict_member_ctx(role_bot, guild)
    with pytest.raises(UserError):
        asyncio.run(Moderation.restrictpermissions.callback(Moderation(role_bot), ctx, target=owner))
    owner.remove_roles.assert_not_awaited()
