import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from cogs.moderation import Moderation
from core.utils import UserError
from test_roleblacklist_enforcement import (
    _mock_context, _mock_guild, _mock_member, _mock_role, bot,  # noqa: F401
)


def setup(client):
    guild = _mock_guild(123)
    role = _mock_role(101, pos=10)
    target = _mock_member(666, [role])
    guild.get_role.side_effect = lambda rid: role if rid == role.id else None
    ctx = _mock_context(client, guild, _mock_member(guild.owner_id))
    return Moderation(client), ctx, target, role


def test_quarantine_snapshot_persists_before_uncertain_discord_failure(bot):  # noqa: F811
    async def go():
        cog, ctx, target, role = setup(bot)
        async def fail(**kwargs):
            assert bot._storage[(123, 'quarantine')]['quarantined']['666'] == [role.id]
            raise TimeoutError()
        target.edit.side_effect = fail
        with pytest.raises(TimeoutError):
            await Moderation.quarantine.callback(cog, ctx, target)
        assert bot._storage[(123, 'quarantine')]['quarantined']['666'] == [role.id]
    asyncio.run(go())


def test_quarantine_save_failure_prevents_member_edit(bot):  # noqa: F811
    async def go():
        cog, ctx, target, _ = setup(bot)
        bot.db.set_config_committed.side_effect = RuntimeError('db down')
        with pytest.raises(RuntimeError):
            await Moderation.quarantine.callback(cog, ctx, target)
        target.edit.assert_not_awaited()
    asyncio.run(go())


def test_failed_release_does_not_pop_cached_recovery_record(bot):  # noqa: F811
    async def go():
        cog, ctx, target, role = setup(bot)
        bot._storage[(123, 'quarantine')] = {'quarantined': {'666': [role.id]}}
        before = deepcopy(bot._storage)
        target.edit.side_effect = TimeoutError()
        with pytest.raises(TimeoutError):
            await Moderation.unquarantine.callback(cog, ctx, target)
        assert bot._storage == before
    asyncio.run(go())


def test_release_rechecks_sensitive_role_authority(bot, monkeypatch):  # noqa: F811
    async def go():
        cog, ctx, target, role = setup(bot)
        ctx.author = _mock_member(444)
        bot._storage[(123, 'quarantine')] = {'quarantined': {'666': [role.id]}}
        bot._storage[(123, 'permlevels')] = {'roles': {str(role.id): 'coowner'}}
        monkeypatch.setattr(cog, '_role_member_hierarchy', AsyncMock())
        with pytest.raises(UserError, match='Veil'):
            await Moderation.unquarantine.callback(cog, ctx, target)
        target.edit.assert_not_awaited()
        assert bot._storage[(123, 'quarantine')]['quarantined']['666'] == [role.id]
    asyncio.run(go())
