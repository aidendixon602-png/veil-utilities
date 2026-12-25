import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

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
    ctx.clean_prefix = "."
    asyncio.run(Owner.reload.callback(owner, ctx, "staff"))
    bot.reload_extension.assert_awaited_once_with("cogs.staff")
    sync.assert_awaited_once()


def _http_error(status=400, text="Invalid Form Body"):
    response = SimpleNamespace(status=status, reason="Bad Request")
    err = discord.HTTPException(response, text)
    return err


def test_failed_sync_keeps_the_reason_and_success_clears_it():
    tree = SimpleNamespace(sync=AsyncMock(side_effect=_http_error()))
    bot = SimpleNamespace(user=object(), tree=tree, slash_sync_error=None)
    bot.sync_slash_commands = Veil.sync_slash_commands.__get__(bot, SimpleNamespace)
    assert asyncio.run(bot.sync_slash_commands()) is None
    assert "HTTP 400" in bot.slash_sync_error and "Invalid Form Body" in bot.slash_sync_error

    tree.sync.side_effect = None
    tree.sync.return_value = [object()]
    assert asyncio.run(bot.sync_slash_commands()) == 1
    assert bot.slash_sync_error is None


def test_sync_before_login_says_why_it_skipped():
    bot = SimpleNamespace(user=None, tree=SimpleNamespace(sync=AsyncMock()), slash_sync_error=None)
    bot.sync_slash_commands = Veil.sync_slash_commands.__get__(bot, SimpleNamespace)
    assert asyncio.run(bot.sync_slash_commands()) is None
    bot.tree.sync.assert_not_awaited()
    assert "isn't connected" in bot.slash_sync_error


def test_reload_reply_warns_when_the_sync_failed():
    from unittest.mock import MagicMock
    from cogs.owner import Owner
    bot = SimpleNamespace(reload_extension=AsyncMock(), extensions={"cogs.staff": object()},
                          sync_slash_commands=AsyncMock(return_value=None), owner_ids=set(), owner_id=None,
                          slash_sync_error="Discord rejected the command list (HTTP 400)")
    owner = Owner(bot)
    ctx = MagicMock()
    ctx.approve = AsyncMock()
    ctx.warn = AsyncMock()
    ctx.clean_prefix = "."
    asyncio.run(Owner.reload.callback(owner, ctx, "staff"))
    ctx.approve.assert_not_awaited()
    text = ctx.warn.await_args.args[0]
    assert "didn't sync" in text and "HTTP 400" in text
