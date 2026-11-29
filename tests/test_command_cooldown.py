"""Global command rate limiting, independent of Antinuke detection."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.bot import Veil
from core.db import Database
from core.utils import Ignored


def test_command_anti_spam_cooldown():
    async def _run():
        db = Database(":memory:")
        await db.connect()
        try:
            bot = Veil.__new__(Veil)
            bot.db = db
            bot.auth_required = False
            bot.private_mode = False
            bot.authorized = set()
            bot.maintenance = None
            bot.killswitch = set()
            from collections import defaultdict
            bot._cmd_cooldowns = defaultdict(list)
            bot._spam_warned = {}

            guild = SimpleNamespace(id=100, owner_id=1)
            # Regular user (not owner, not admin, no staff perms)
            regular_author = SimpleNamespace(
                id=500,
                guild_permissions=SimpleNamespace(
                    administrator=False,
                    manage_guild=False,
                    manage_messages=False,
                    moderate_members=False,
                ),
                roles=[],
            )
            ctx_regular = SimpleNamespace(
                guild=guild,
                author=regular_author,
                cog=None,
                command=SimpleNamespace(qualified_name="ping", name="ping", root_parent=None, hidden=False, parents=[]),
                channel=SimpleNamespace(id=200),
                send=AsyncMock(),
            )

            # Mock is_owner
            bot.is_owner = AsyncMock(return_value=False)

            # First command is allowed
            allowed = await bot._global_check(ctx_regular)
            assert allowed is True

            # Immediate 2nd command within the 5s cooldown window triggers warning and raises Ignored
            with pytest.raises(Ignored):
                await bot._global_check(ctx_regular)
            ctx_regular.send.assert_awaited_once()
            assert "Slow down, try again in" in ctx_regular.send.await_args.args[0]

            # Native Discord privileges or ordinary staff levels do not bypass the cooldown.
            staff_author = SimpleNamespace(
                id=600,
                guild_permissions=SimpleNamespace(
                    administrator=True,
                    manage_guild=True,
                    manage_messages=True,
                    moderate_members=True,
                ),
                roles=[],
            )
            ctx_staff = SimpleNamespace(
                guild=guild,
                author=staff_author,
                cog=None,
                command=SimpleNamespace(qualified_name="ban", name="ban", root_parent=None, hidden=False, parents=[]),
                channel=SimpleNamespace(id=200),
                send=AsyncMock(),
            )

            assert await bot._global_check(ctx_staff)
            with pytest.raises(Ignored):
                await bot._global_check(ctx_staff)

            # Developers and explicitly authorized / whitelisted users bypass the cooldown.
            await db.set_config(100, "roleblacklist", {"authorized_users": [600]})
            for _ in range(5):
                allowed = await bot._global_check(ctx_staff)
                assert allowed is True

            bot.is_owner = AsyncMock(return_value=True)
            for _ in range(5):
                assert await bot._global_check(ctx_regular) is True
        finally:
            await db.close()
    asyncio.run(_run())
