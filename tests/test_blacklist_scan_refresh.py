import asyncio
from unittest.mock import AsyncMock

import pytest

from cogs.moderation import Moderation, _refresh_blacklist_action
from core.utils import UserError
from test_roleblacklist_enforcement import (
    _mock_context, _mock_guild, _mock_member, _mock_role, bot,  # noqa: F401
)


def test_scan_refresh_intersects_current_roles_with_preview(bot):  # noqa: F811
    from types import SimpleNamespace
    async def actual():
        guild = _mock_guild(123)
        shown, added = _mock_role(10, pos=10), _mock_role(11, pos=11)
        current = _mock_member(666, [added])
        guild.fetch_member = AsyncMock(return_value=current)
        ctx = _mock_context(bot, guild, _mock_member(guild.owner_id))
        bot._storage[(123, 'roleblacklist')] = {'roles': [shown.id, added.id]}
        member, valid, skipped = await _refresh_blacklist_action(
            Moderation(bot), ctx, SimpleNamespace(user=ctx.author), _mock_member(666, [shown]), [shown])
        assert member is current and not valid and skipped == 0
    asyncio.run(actual())


def test_scan_refresh_rejects_revoked_owner_access(bot):  # noqa: F811
    from types import SimpleNamespace
    async def go():
        guild = _mock_guild(123)
        ctx = _mock_context(bot, guild, _mock_member(444))
        with pytest.raises(UserError, match='authorization changed'):
            await _refresh_blacklist_action(Moderation(bot), ctx, SimpleNamespace(user=ctx.author),
                                             _mock_member(666), [])
        guild.fetch_member.assert_not_awaited()
    asyncio.run(go())
