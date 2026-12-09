"""The Antinuke status is readable by senior staff without granting control."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.ext import commands

from cogs.antinuke import Antinuke
from core.utils import UserError


def test_senior_staff_can_view_status_but_not_change_settings():
    async def go():
        bot = commands.Bot(command_prefix=',', intents=discord.Intents.default())
        bot.owner_ids = set()
        cfg = {}
        bot.db = SimpleNamespace(get_config=AsyncMock(side_effect=lambda gid, key, default=None: cfg if key == 'permlevels' else {}))
        await bot.add_cog(Antinuke(bot))
        guild = SimpleNamespace(id=1, owner_id=10)
        author = SimpleNamespace(id=20, roles=[], guild_permissions=discord.Permissions(administrator=True))
        ctx = SimpleNamespace(guild=guild, author=author, bot=bot, command=None)
        try:
            for level in ('headadmin', 'manager', 'coowner'):
                cfg['users'] = {'20': level}
                for name in ('an', 'an status', 'an config', 'an settings'):
                    ctx.command = bot.get_command(name)
                    assert await ctx.command.can_run(ctx), name
                for name in ('an panel', 'an on', 'an off', 'an whitelist', 'an health'):
                    ctx.command = bot.get_command(name)
                    with pytest.raises(UserError):
                        await ctx.command.can_run(ctx)
            for level in ('admin', 'moderator'):
                cfg['users'] = {'20': level}
                ctx.command = bot.get_command('an')
                with pytest.raises(UserError):
                    await ctx.command.can_run(ctx)
            cfg.clear()  # Discord Administrator alone is not a Veil Head Admin level
            with pytest.raises(UserError):
                await ctx.command.can_run(ctx)
            cfg['roles'] = {'55': 'headadmin'}
            author.roles = [SimpleNamespace(id=55, mention='<@&55>')]
            assert await ctx.command.can_run(ctx)
            ctx.command = bot.get_command('an panel')
            with pytest.raises(UserError):
                await ctx.command.can_run(ctx)
        finally:
            await bot.close()
    asyncio.run(go())
