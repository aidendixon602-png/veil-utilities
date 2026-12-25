import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from core.bot import Veil


def test_guild_join_does_not_register_guild_scoped_slash_commands():
    bot = SimpleNamespace(blacklist=set(), tree=SimpleNamespace(sync=AsyncMock()),
                          update_dynamic_status=AsyncMock(), user=object())
    asyncio.run(Veil.on_guild_join(bot, SimpleNamespace(id=123)))
    bot.tree.sync.assert_not_awaited()
    bot.update_dynamic_status.assert_awaited_once()


def test_startup_clears_stale_guild_slash_overrides_once():
    stale = SimpleNamespace(id=1)
    fresh = SimpleNamespace(id=2)
    failing = SimpleNamespace(id=3)
    tree = SimpleNamespace(
        fetch_commands=AsyncMock(side_effect=lambda *, guild:
                                 [object()] if guild.id == stale.id else
                                 (_ for _ in ()).throw(RuntimeError("down")) if guild.id == failing.id else []),
        clear_commands=Mock(),
        sync=AsyncMock(),
    )
    bot = SimpleNamespace(user=object(), guilds=[stale, fresh, failing], tree=tree,
                          update_dynamic_status=AsyncMock(), check_restart_notification=AsyncMock(),
                          _ready_logged=True)
    bot._cleanup_guild_slash_commands = Veil._cleanup_guild_slash_commands.__get__(bot, SimpleNamespace)

    asyncio.run(Veil.on_ready(bot))
    asyncio.run(Veil.on_ready(bot))  # reconnect must not repeat the cleanup

    assert tree.fetch_commands.await_count == 3
    assert [c.kwargs["guild"].id for c in tree.clear_commands.call_args_list] == [stale.id]
    assert [c.kwargs["guild"].id for c in tree.sync.await_args_list] == [stale.id]
    assert bot._guild_slash_cleanup_done is True


def test_sync_slash_commands_pushes_the_global_tree_and_reports_failures():
    tree = SimpleNamespace(sync=AsyncMock(return_value=[object(), object()]))
    bot = SimpleNamespace(user=object(), tree=tree)
    bot.sync_slash_commands = Veil.sync_slash_commands.__get__(bot, SimpleNamespace)
    assert asyncio.run(bot.sync_slash_commands()) == 2
    tree.sync.assert_awaited_once_with()
    tree.sync.side_effect = RuntimeError("discord down")
    assert asyncio.run(bot.sync_slash_commands()) is None


def test_reloading_a_cog_resyncs_slash_commands():
    from unittest.mock import MagicMock
    from cogs.owner import Owner
    sync = AsyncMock(return_value=None)
    bot = SimpleNamespace(reload_extension=AsyncMock(), extensions={"cogs.staff": object()},
                          sync_slash_commands=sync, owner_ids=set(), owner_id=None)
    owner = Owner(bot)
    ctx = MagicMock()
    ctx.approve = AsyncMock()
    ctx.warn = AsyncMock()
    ctx.clean_prefix = ","
    asyncio.run(Owner.reload.callback(owner, ctx, "staff"))
    bot.reload_extension.assert_awaited_once_with("cogs.staff")
    sync.assert_awaited_once()
