"""Restart, partial failure and write-ahead boundaries for recovery operations."""
import asyncio
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs.antinuke import Antinuke
from core.utils import UserError
from test_antiraid_mode import setup, run


def forbidden():
    return discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "denied")


def test_raid_restores_explicit_allow_and_preserves_unrelated_overwrites():
    cog, guild, _, (general, _, _) = setup({"lockdown": {"channels": True}})
    general.ow.send_messages = True
    general.ow.attach_files = False
    run(cog.start_raid(guild, "test"))
    # Independent change to another flag must survive recovery.
    general.ow.embed_links = True
    run(cog.end_raid(guild))
    assert general.ow.send_messages is True
    assert general.ow.attach_files is False and general.ow.embed_links is True


def test_failed_channel_recovery_survives_restart_and_can_be_retried():
    cog, guild, _, (general, _, _) = setup({"lockdown": {"channels": True}})
    general.ow.send_messages = True
    run(cog.start_raid(guild, "test"))
    general.set_permissions.side_effect = forbidden()
    run(cog.end_raid(guild))
    state = cog.bot.db.store["antiraid"]["raid_state"]
    assert state["locked"] == [general.id]
    assert state["channel_overwrites"] == {str(general.id): True}
    # A fresh cog uses only persisted records, not its predecessor's memory.
    restarted = Antinuke(cog.bot)
    async def apply(target, overwrite, reason):
        general.ow = overwrite
    general.set_permissions.side_effect = apply
    run(restarted.end_raid(guild))
    assert "raid_state" not in cog.bot.db.store["antiraid"]
    assert general.ow.send_messages is True


def test_channel_intent_is_durable_before_discord_request():
    cog, guild, _, (general, _, _) = setup({"lockdown": {"channels": True}})
    async def check(target, overwrite, reason):
        state = cog.bot.db.store["antiraid"]["raid_state"]
        assert general.id in state["locked"]
        assert str(general.id) in state["channel_overwrites"]
        raise forbidden()
    general.set_permissions.side_effect = check
    run(cog.start_raid(guild, "test"))
    assert general.id in cog.bot.db.store["antiraid"]["raid_state"]["locked"]


def test_save_failure_prevents_any_discord_changes():
    cog, guild, _, channels = setup({"lockdown": {"channels": True}})
    cog.bot.db.set_config = AsyncMock(side_effect=RuntimeError("database down"))
    with pytest.raises(RuntimeError):
        run(cog.start_raid(guild, "test"))
    guild.edit.assert_not_awaited()
    for channel in channels:
        channel.set_permissions.assert_not_awaited()


def test_recovery_restores_prior_invite_and_dm_restrictions():
    cog, guild, _, _ = setup()
    before = discord.utils.utcnow() + timedelta(hours=5)
    guild.invites_paused_until = before
    guild.dms_paused_until = before
    async def edit(**kwargs):
        guild.invites_paused_until = kwargs["invites_disabled_until"]
        guild.dms_paused_until = kwargs["dms_disabled_until"]
    guild.edit.side_effect = edit
    run(cog.start_raid(guild, "test"))
    run(cog.end_raid(guild))
    assert guild.invites_paused_until == before and guild.dms_paused_until == before


def test_independent_restriction_edit_is_not_overwritten():
    cog, guild, _, _ = setup()
    run(cog.start_raid(guild, "test"))
    guild.invites_paused_until = discord.utils.utcnow() + timedelta(hours=12)
    guild.edit.reset_mock()
    run(cog.end_raid(guild))
    guild.edit.assert_not_awaited()
    assert cog.bot.db.store["antiraid"]["raid_state"]["invites"]


def test_panic_retains_failed_role_recovery_and_blocks_overlap():
    from test_roleblacklist_enforcement import _mock_role
    cog, guild, _, _ = setup()
    role = _mock_role(42, pos=10)
    role.permissions = discord.Permissions(administrator=True, view_channel=True)
    original = role.permissions.value
    async def edit(**kwargs):
        role.permissions = kwargs["permissions"]
    role.edit = AsyncMock(side_effect=edit)
    guild.roles = [role]
    guild.me.top_role = _mock_role(99, pos=100)
    guild.get_role = lambda rid: role if rid == role.id else None
    # Antinuke's normal save contract is committed writes.
    cog.bot.db.set_config_committed = cog.bot.db.set_config
    run(cog.start_panic(guild, SimpleNamespace(id=1)))
    assert not role.permissions.administrator
    assert cog.bot.db.store["antinuke"]["panic"]["role_before"][str(role.id)] == original
    with pytest.raises(UserError, match="panic mode"):
        run(cog.start_raid(guild, "overlap"))
    role.edit.side_effect = forbidden()
    done = run(cog.end_panic(guild, SimpleNamespace(id=1)))
    assert any("incomplete" in line for line in done)
    assert str(role.id) in cog.bot.db.store["antinuke"]["panic"]["roles"]
    role.edit.side_effect = edit
    restarted = Antinuke(cog.bot)
    run(restarted.end_panic(guild, SimpleNamespace(id=1)))
    assert role.permissions.value == original
    assert "panic" not in cog.bot.db.store["antinuke"]


def test_journal_records_are_not_mutable_aliases():
    cog, guild, _, _ = setup()
    state = {"locked": [1]}
    run(cog._save_recovery_state(guild.id, "antiraid", "raid_state", state))
    snapshot = deepcopy(cog.bot.db.store)
    state["locked"].clear()
    assert cog.bot.db.store == snapshot


def test_start_end_are_serialized():
    cog, guild, _, _ = setup()
    original = guild.edit
    async def slow_edit(**kwargs):
        await asyncio.sleep(0.01)
    original.side_effect = slow_edit
    async def go():
        await asyncio.gather(cog.start_raid(guild, "test"), cog.end_raid(guild))
    run(go())
    assert "raid_state" not in cog.bot.db.store["antiraid"]
