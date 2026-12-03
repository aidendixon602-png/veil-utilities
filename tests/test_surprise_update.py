import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cogs.ai import AI
from cogs.honeypot import Honeypot
from cogs.moderation import Moderation
from core.net import TooLarge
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
    return guild, role, target, ctx


def test_jail_writes_before_edit_and_retains_on_timeout(bot):  # noqa: F811
    async def go():
        guild, role, target, ctx = setup(bot)
        jail_role = _mock_role(102, pos=5)
        guild.get_role.side_effect = lambda rid: {role.id: role, jail_role.id: jail_role}.get(rid)
        bot._storage[(123, 'jail')] = {'role': jail_role.id}
        async def fail(**kwargs):
            assert bot._storage[(123, 'jail')]['jailed']['666'] == [role.id]
            raise TimeoutError()
        target.edit.side_effect = fail
        with pytest.raises(TimeoutError):
            await Moderation.jail.callback(Moderation(bot), ctx, target)
        assert bot._storage[(123, 'jail')]['jailed']['666'] == [role.id]
    asyncio.run(go())


def test_unjail_denies_sensitive_role_and_preserves_snapshot(bot, monkeypatch):  # noqa: F811
    async def go():
        _, role, target, ctx = setup(bot)
        ctx.author = _mock_member(444)
        cog = Moderation(bot)
        monkeypatch.setattr(cog, '_role_member_hierarchy', AsyncMock())
        bot._storage[(123, 'jail')] = {'jailed': {'666': [role.id]}}
        bot._storage[(123, 'permlevels')] = {'roles': {str(role.id): 'coowner'}}
        before = deepcopy(bot._storage)
        with pytest.raises(UserError, match='Veil'):
            await Moderation.unjail.callback(cog, ctx, target)
        target.edit.assert_not_awaited()
        assert bot._storage == before
    asyncio.run(go())


def test_unjail_failure_retains_state_and_skips_are_reviewable(bot, monkeypatch):  # noqa: F811
    async def go():
        _, role, target, ctx = setup(bot)
        cog = Moderation(bot)
        monkeypatch.setattr('cogs.moderation.create_case', AsyncMock())
        bot._storage[(123, 'jail')] = {'jailed': {'666': [role.id, 999]}, 'recovery_review': {'666': [998]}}
        target.edit.side_effect = TimeoutError()
        with pytest.raises(TimeoutError):
            await Moderation.unjail.callback(cog, ctx, target)
        assert bot._storage[(123, 'jail')]['jailed']['666'] == [101, 999]
        target.edit.side_effect = None
        await Moderation.unjail.callback(cog, ctx, target)
        assert bot._storage[(123, 'jail')]['recovery_review']['666'] == [998, 999]
        assert '1** skipped' in ctx.approve.await_args.args[0]
        ctx.paginate = AsyncMock()
        await Moderation.recovery_review.callback(cog, ctx)
        text = str(ctx.paginate.await_args.args[0][0].description)
        assert '`666`' in text and '`999`' in text and '<@' not in text
    asyncio.run(go())


def test_honeypot_snapshots_before_edit_and_repeated_trigger_does_not_overwrite(bot):  # noqa: F811
    async def go():
        guild, role, target, _ = setup(bot)
        jail_role = _mock_role(102, pos=5)
        guild.get_role.side_effect = lambda rid: {role.id: role, jail_role.id: jail_role}.get(rid)
        bot._storage[(123, 'quarantine')] = {'role': jail_role.id}
        cog = Honeypot(bot)
        async def fail(**kwargs):
            assert bot._storage[(123, 'quarantine')]['quarantined']['666'] == [role.id]
            raise TimeoutError()
        target.edit.side_effect = fail
        with pytest.raises(TimeoutError):
            await cog._quarantine(guild, target, 'test')
        assert not await cog._quarantine(guild, target, 'again')
        assert bot._storage[(123, 'quarantine')]['quarantined']['666'] == [role.id]
        assert target.edit.await_count == 1
    asyncio.run(go())


def test_honeypot_rejects_security_bearing_role_without_edit(bot):  # noqa: F811
    async def go():
        guild, role, target, _ = setup(bot)
        bot._storage[(123, 'quarantine')] = {'role': role.id}
        bot._storage[(123, 'permlevels')] = {'roles': {str(role.id): 'admin'}}
        assert not await Honeypot(bot)._quarantine(guild, target, 'test')
        target.edit.assert_not_awaited()
        assert 'quarantined' not in bot._storage[(123, 'quarantine')]
    asyncio.run(go())


def test_generated_image_response_is_capped_and_status_message_removed(bot, monkeypatch):  # noqa: F811
    async def go():
        ctx = _mock_context(bot, _mock_guild(123), _mock_member(1))
        status = SimpleNamespace(delete=AsyncMock())
        ctx.neutral.return_value = status
        # Special methods must be defined on the class for async context management.
        class Response:
            status = 200
            headers = {'Content-Type': 'image/png'}
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        bot.session = SimpleNamespace(get=lambda *args, **kwargs: Response())
        async def too_large(*args): raise TooLarge()
        monkeypatch.setattr('cogs.ai.read_capped', too_large)
        with pytest.raises(UserError, match='8MB'):
            await AI.imagegen.callback(AI(bot), ctx, prompt='test')
        status.delete.assert_awaited_once()
        ctx.send.assert_not_awaited()
    asyncio.run(go())
