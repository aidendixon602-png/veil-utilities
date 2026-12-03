import asyncio
from unittest.mock import AsyncMock

import discord
import pytest

from cogs.honeypot import Honeypot
from cogs.moderation import Moderation
from core.utils import UserError
from test_roleblacklist_enforcement import (
    _mock_context, _mock_guild, _mock_member, _mock_role, bot,  # noqa: F401
)


def test_concurrent_honeypot_and_manual_quarantine_preserve_first_snapshot(bot, monkeypatch):  # noqa: F811
    async def go():
        guild = _mock_guild(123)
        saved, qrole = _mock_role(101, pos=10), _mock_role(102, pos=5)
        guild.get_role.side_effect = lambda rid: {101: saved, 102: qrole}.get(rid)
        target = _mock_member(666, [saved])
        bot._storage[(123, 'quarantine')] = {'role': 102}
        ctx = _mock_context(bot, guild, _mock_member(guild.owner_id))
        entered, release = asyncio.Event(), asyncio.Event()
        async def edit(**kwargs):
            entered.set()
            await release.wait()
            target.roles = [qrole]
        target.edit.side_effect = edit
        monkeypatch.setattr('cogs.moderation.create_case', AsyncMock())
        first = asyncio.create_task(Honeypot(bot)._quarantine(guild, target, 'test'))
        await entered.wait()
        second = asyncio.create_task(Moderation.quarantine.callback(Moderation(bot), ctx, target))
        await asyncio.sleep(0)
        assert not second.done()
        release.set()
        assert await first is True
        with pytest.raises(UserError, match='already quarantined'):
            await second
        assert bot._storage[(123, 'quarantine')]['quarantined']['666'] == [101]
        assert target.edit.await_count == 1
    asyncio.run(go())


def test_rejoin_does_not_grant_newly_privileged_confinement_roles(bot):  # noqa: F811
    async def go():
        guild = _mock_guild(123)
        qrole, jrole = _mock_role(102, pos=5), _mock_role(103, pos=6)
        qrole.permissions = discord.Permissions(administrator=True)
        guild.get_role.side_effect = lambda rid: {102: qrole, 103: jrole}.get(rid)
        member = _mock_member(666)
        member.guild = guild
        bot._storage[(123, 'quarantine')] = {'role': 102, 'quarantined': {'666': []}}
        bot._storage[(123, 'jail')] = {'role': 103, 'jailed': {'666': []}}
        bot._storage[(123, 'permlevels')] = {'roles': {'103': 'admin'}}
        await Moderation(bot).on_member_join(member)
        member.add_roles.assert_not_awaited()
    asyncio.run(go())


def test_honeypot_quarantine_db_failure_never_strips(bot):  # noqa: F811
    async def go():
        guild = _mock_guild(123)
        qrole = _mock_role(102, pos=5)
        guild.get_role.return_value = qrole
        member = _mock_member(666, [_mock_role(101, pos=10)])
        bot._storage[(123, 'quarantine')] = {'role': 102}
        bot.db.set_config_committed.side_effect = RuntimeError('unavailable')
        with pytest.raises(RuntimeError):
            await Honeypot(bot)._quarantine(guild, member, 'test')
        member.edit.assert_not_awaited()
        assert 'quarantined' not in bot._storage[(123, 'quarantine')]
    asyncio.run(go())


def test_rejoin_quarantine_waits_for_release_and_rechecks_state(bot, monkeypatch):  # noqa: F811
    async def go():
        guild = _mock_guild(123)
        qrole, saved = _mock_role(102, pos=5), _mock_role(101, pos=10)
        guild.get_role.side_effect = lambda rid: {102: qrole, 101: saved}.get(rid)
        member = _mock_member(666, [qrole])
        member.guild = guild
        ctx = _mock_context(bot, guild, _mock_member(guild.owner_id))
        bot._storage[(123, 'quarantine')] = {'role': 102, 'quarantined': {'666': [101]}}
        monkeypatch.setattr('cogs.moderation.create_case', AsyncMock())
        entered, proceed = asyncio.Event(), asyncio.Event()
        async def edit(**kwargs):
            entered.set()
            await proceed.wait()
        member.edit.side_effect = edit
        cog = Moderation(bot)
        release = asyncio.create_task(Moderation.unquarantine.callback(cog, ctx, member))
        await entered.wait()
        rejoin = asyncio.create_task(cog._reapply_quarantine(guild, member))
        await asyncio.sleep(0)
        assert not rejoin.done()
        proceed.set()
        await release
        await rejoin
        member.add_roles.assert_not_awaited()
    asyncio.run(go())
