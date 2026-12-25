"""Linked roles (role connections) never keep dangerous permissions."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import discord

from cogs.antinuke import A, Antinuke
from core import linkedroles
from test_roleblacklist_enforcement import _mock_guild, _mock_role


def _linked(role_id, name, pos, linked=True, **perms):
    role = _mock_role(role_id, name, pos=pos)
    role.permissions = discord.Permissions(**perms)
    role.tags = MagicMock()
    role.tags.is_guild_connection = Mock(return_value=linked)
    role.edit = AsyncMock()
    return role


def test_detects_linked_roles_only_when_they_hold_dangerous_permissions():
    assert linkedroles.needs_strip(_linked(1, "domain-admin", 50, administrator=True))
    assert not linkedroles.needs_strip(_linked(2, "domain-cosmetic", 50, send_messages=True))
    assert not linkedroles.needs_strip(_linked(3, "plain-admin", 50, linked=False, administrator=True))
    default = _linked(0, "@everyone", 0, administrator=True)
    default.is_default = Mock(return_value=True)
    assert not linkedroles.needs_strip(default)
    managed = _linked(4, "bot", 50, administrator=True)
    managed.managed = True
    assert not linkedroles.needs_strip(managed)


def test_enforce_strips_dangerous_bits_and_keeps_the_rest():
    guild = _mock_guild(123)
    role = _linked(10, "domain-admin", 50, administrator=True, manage_guild=True, send_messages=True)
    assert asyncio.run(linkedroles.enforce(guild, role)) == linkedroles.STRIPPED
    role.edit.assert_awaited_once()
    kept = role.edit.await_args.kwargs["permissions"]
    assert not kept.administrator and not kept.manage_guild and kept.send_messages


def test_enforce_reports_roles_the_bot_cannot_touch_or_edit():
    guild = _mock_guild(123)
    above = _linked(11, "too high", 150, administrator=True)
    assert asyncio.run(linkedroles.enforce(guild, above)) == linkedroles.ABOVE_BOT
    above.edit.assert_not_awaited()
    guild.me.guild_permissions = discord.Permissions(send_messages=True)
    low = _linked(12, "no manage roles", 50, administrator=True)
    assert asyncio.run(linkedroles.enforce(guild, low)) == linkedroles.NO_PERMISSION
    low.edit.assert_not_awaited()


def _fake_cog(guild):
    channel = SimpleNamespace(send=AsyncMock())
    fake = SimpleNamespace(
        cfg=AsyncMock(return_value={}),
        _log_channel=AsyncMock(return_value=channel),
        _role_actor=AsyncMock(return_value=SimpleNamespace(id=77, mention="<@77>")),
    )
    fake._guard_linked_role = Antinuke._guard_linked_role.__get__(fake, SimpleNamespace)
    fake._alert_linked_role = Antinuke._alert_linked_role.__get__(fake, SimpleNamespace)
    return fake, channel


def test_guard_strips_a_linked_role_and_alerts_the_log_channel_with_the_actor():
    guild = _mock_guild(123)
    guild.owner = SimpleNamespace(send=AsyncMock())
    role = _linked(20, "domain-admin", 50, administrator=True)
    role.guild = guild
    fake, channel = _fake_cog(guild)
    asyncio.run(fake._guard_linked_role(role, A.role_update))
    role.edit.assert_awaited_once()
    fake._role_actor.assert_awaited_once()
    embed = channel.send.await_args.kwargs["embed"]
    assert "Stripped" in embed.description and "<@77>" in embed.description
    guild.owner.send.assert_awaited_once()


def test_guard_ignores_roles_that_are_fine_and_is_quiet_about_them():
    guild = _mock_guild(123)
    role = _linked(21, "cosmetic", 50, send_messages=True)
    role.guild = guild
    fake, channel = _fake_cog(guild)
    asyncio.run(fake._guard_linked_role(role, A.role_update))
    role.edit.assert_not_awaited()
    channel.send.assert_not_awaited()
