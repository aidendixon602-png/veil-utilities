"""History imports are bounded observations, never moderation actions or a source of forged attribution."""
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from cogs.logging import Logging, OFF
from core import logembeds as fmt
from core.db import Database
from core.moderation_history import MAX_BACKFILL, backfill, collect_entries, deliver_entry
from core.utils import UserError
from test_logging import detail, make_guild, member, text_channel

GUILD_ID = 1556485316838293587
CHANNEL_ID = 1565246078628925451


@asynccontextmanager
async def setup(*, config=None, path=":memory:"):
    db = Database(path)
    await db.connect()
    channel = text_channel(CHANNEL_ID, "mod-logs")
    channel.send.return_value = SimpleNamespace(id=9000)
    guild = make_guild([channel], gid=GUILD_ID, view_audit_log=True)
    guild.ban, guild.unban, guild.fetch_ban = AsyncMock(), AsyncMock(), AsyncMock()
    guild.entries, guild.reads = [], []

    async def audit_logs(*, limit, action, before=None, oldest_first=False):
        guild.reads.append({"limit": limit, "action": action, "before": before, "oldest_first": oldest_first})
        entries = sorted(guild.entries, key=lambda e: e.id, reverse=not oldest_first)
        for entry in [e for e in entries if e.action == action][:limit]:
            yield entry
    guild.audit_logs = audit_logs
    bot = SimpleNamespace(db=db, owner_ids=set(), guilds=[guild])
    logs = Logging(bot)
    await db.set_config(guild.id, "logs", {"bans": channel.id} if config is None else config)

    @asynccontextmanager
    async def typing():
        yield
    ctx = SimpleNamespace(bot=bot, guild=guild, author=member(guild.owner_id, "owner"), typing=typing,
                          confirm=AsyncMock(return_value=True), send=AsyncMock(), neutral=AsyncMock())
    try:
        yield logs, guild, channel, ctx, db
    finally:
        await db.close()


def audit(guild, *, action=discord.AuditLogAction.ban, seconds=60, target_id=700, actor=None, reason="spam", index=0):
    created = discord.utils.utcnow() - timedelta(seconds=seconds)
    return SimpleNamespace(id=discord.utils.time_snowflake(created) + index, guild=guild, action=action,
                           created_at=created, target=member(target_id, "target"),
                           user=actor or member(800, "other-bot", bot=True), reason=reason)


def assert_no_moderation(guild):
    guild.ban.assert_not_awaited()
    guild.unban.assert_not_awaited()
    guild.fetch_ban.assert_not_awaited()


def test_import_preserves_other_bot_reason_executor_time_and_audit_id_without_buttons():
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, db):
            reason = "Genreban - authorised by thesimisear (843909457616044092)"
            entry = audit(guild, seconds=86400, reason=reason)
            guild.entries = [entry]
            await backfill(logs, ctx)
            kwargs = channel.send.await_args.kwargs
            embed = kwargs["embed"]
            assert embed.title == "Member Banned" and detail(embed, "Target") == "<@700>"
            assert detail(embed, "Moderator") == "<@800>" and detail(embed, "Reason") == reason
            assert detail(embed, "Source").startswith("Imported audit history")
            assert embed.timestamp == entry.created_at and str(entry.id) in embed.footer.text
            assert "view" not in kwargs
            assert kwargs["allowed_mentions"].everyone is False and kwargs["allowed_mentions"].users is False
            row = await db.fetchone("SELECT * FROM moderation_log_deliveries")
            assert row["guild_id"] == GUILD_ID and row["channel_id"] == CHANNEL_ID
            assert row["audit_id"] == entry.id and row["state"] == "sent" and row["message_id"] == 9000
            assert set(row.keys()) == {"guild_id", "channel_id", "audit_id", "message_id", "state"}
            assert_no_moderation(guild)
    asyncio.run(scenario())


def test_newest_limit_combines_bans_and_unbans_then_posts_oldest_first():
    async def scenario():
        async with setup() as (_, guild, _, _, _):
            guild.entries = [audit(guild, seconds=100 - i, index=i,
                                   action=discord.AuditLogAction.ban if i % 2 else discord.AuditLogAction.unban)
                             for i in range(10)]
            found = await collect_entries(guild, 3)
            assert [e.id for e in found] == [e.id for e in guild.entries[-3:]]
            assert len(guild.reads) == 2 and all(read["limit"] == 3 for read in guild.reads)
            assert guild.reads[0]["before"].id == guild.reads[1]["before"].id
    asyncio.run(scenario())


def test_collection_rejects_foreign_guild_missing_targets_future_and_expired_entries():
    async def scenario():
        async with setup() as (_, guild, _, _, _):
            good = audit(guild)
            foreign = audit(SimpleNamespace(id=999), seconds=50)
            missing = audit(guild, seconds=40)
            missing.target = None
            guild.entries = [good, foreign, missing, audit(guild, seconds=-60), audit(guild, seconds=46 * 86400)]
            assert await collect_entries(guild, 10) == [good]
    asyncio.run(scenario())


@pytest.mark.parametrize("limit", [0, -1, MAX_BACKFILL + 1, True, "100"])
def test_invalid_limits_fail_before_api_or_confirmation(limit):
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, _):
            with pytest.raises(UserError, match="between"):
                await backfill(logs, ctx, limit)
            assert not guild.reads
            ctx.confirm.assert_not_awaited()
            channel.send.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize("obstacle", ["not_owner", "no_audit_permission", "off", "no_send_permission", "foreign_channel"])
def test_preflight_fails_closed(obstacle):
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, db):
            if obstacle == "not_owner":
                ctx.author = member(555, "administrator")
                ctx.author.guild_permissions = discord.Permissions(administrator=True)
            elif obstacle == "no_audit_permission":
                guild.me.guild_permissions.view_audit_log = False
            elif obstacle == "off":
                await db.set_config(guild.id, "logs", {"bans": OFF})
            elif obstacle == "no_send_permission":
                channel.permissions_for.return_value.send_messages = False
            else:
                channel.guild = SimpleNamespace(id=999)
            with pytest.raises(UserError):
                await backfill(logs, ctx)
            assert not guild.reads
            ctx.confirm.assert_not_awaited()
            channel.send.assert_not_awaited()
            assert_no_moderation(guild)
    asyncio.run(scenario())


def test_cancel_and_empty_history_never_create_journal_claims():
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, db):
            await backfill(logs, ctx)
            ctx.confirm.assert_not_awaited()
            guild.entries = [audit(guild)]
            ctx.confirm.return_value = False
            await backfill(logs, ctx)
            channel.send.assert_not_awaited()
            assert not await db.fetchall("SELECT * FROM moderation_log_deliveries")
            assert "cancelled" in ctx.neutral.await_args.args[0]
    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["owner", "route", "audit_permission", "send_permission"])
def test_access_and_destination_are_rechecked_after_confirmation(change):
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, db):
            guild.entries = [audit(guild)]
            async def confirm(*args, **kwargs):
                if change == "owner":
                    guild.owner_id = 555
                elif change == "route":
                    await db.set_config(guild.id, "logs", {"bans": OFF})
                elif change == "audit_permission":
                    guild.me.guild_permissions.view_audit_log = False
                else:
                    channel.permissions_for.return_value.send_messages = False
                return True
            ctx.confirm.side_effect = confirm
            await backfill(logs, ctx)
            channel.send.assert_not_awaited()
            assert "Import stopped" in ctx.send.await_args.kwargs["embed"].description
            assert not await db.fetchall("SELECT * FROM moderation_log_deliveries")
    asyncio.run(scenario())


def test_ignored_targets_and_disabled_routes_are_not_bypassed():
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, db):
            guild.entries = [audit(guild)]
            await db.set_config(guild.id, "logs", {"bans": channel.id, "ignore": {"users": [700]}})
            await backfill(logs, ctx)
            channel.send.assert_not_awaited()
            assert "**Ignored targets:** 1" in ctx.send.await_args.kwargs["embed"].description
            assert not await db.fetchall("SELECT * FROM moderation_log_deliveries")
    asyncio.run(scenario())


def test_repeated_imports_stay_deduplicated_after_restart(tmp_path):
    async def scenario():
        async with setup(path=str(tmp_path / "history.db")) as (logs, guild, channel, ctx, db):
            guild.entries = [audit(guild)]
            await backfill(logs, ctx)
            await db.close()
            await db.connect()
            await backfill(Logging(logs.bot), ctx)
            channel.send.assert_awaited_once()
            assert "**Already recorded:** 1" in ctx.send.await_args.kwargs["embed"].description
    asyncio.run(scenario())


@pytest.mark.parametrize("first", ["live", "import"])
def test_live_and_history_share_the_journal_and_live_keeps_the_unban_button(first, monkeypatch):
    monkeypatch.setattr(fmt, "AUDIT_SETTLE", 0)
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, _):
            entry = audit(guild, seconds=1)
            guild.entries = [entry]
            if first == "live":
                await logs.on_member_ban(guild, entry.target)
                await backfill(logs, ctx)
                button = channel.send.await_args.kwargs["view"].children[0]
                assert button.item.custom_id == f"banlog:{GUILD_ID}:700:1"
            else:
                await backfill(logs, ctx)
                await logs.on_member_ban(guild, entry.target)
                assert "view" not in channel.send.await_args.kwargs
            channel.send.assert_awaited_once()
            assert_no_moderation(guild)
    asyncio.run(scenario())


def test_live_unban_by_another_bot_keeps_reason_and_reban_button(monkeypatch):
    monkeypatch.setattr(fmt, "AUDIT_SETTLE", 0)
    async def scenario():
        async with setup() as (logs, guild, channel, _, _):
            entry = audit(guild, action=discord.AuditLogAction.unban, seconds=1, reason="external unban reason")
            guild.entries = [entry]
            await logs.on_member_unban(guild, entry.target)
            kwargs = channel.send.await_args.kwargs
            assert kwargs["embed"].title == "Member Unbanned"
            assert detail(kwargs["embed"], "Reason") == entry.reason
            assert kwargs["view"].children[0].item.label == "Reban"
            assert str(entry.id) in kwargs["embed"].footer.text
    asyncio.run(scenario())


def test_concurrent_journal_claims_with_independent_locks_send_only_once():
    async def scenario():
        async with setup() as (logs, guild, channel, _, _):
            entry = audit(guild)
            embed = fmt.moderation_audit_card(entry, historical=True)
            other = Logging(logs.bot)
            results = await asyncio.gather(deliver_entry(logs, guild, channel, entry, embed),
                                           deliver_entry(other, guild, channel, entry, embed))
            assert results.count("sent") == 1 and set(results) <= {"sent", "duplicate", "pending"}
            channel.send.assert_awaited_once()
    asyncio.run(scenario())


def test_unknown_targets_full_audit_reasons_and_missing_actors_render_safely():
    guild = SimpleNamespace(id=GUILD_ID)
    entry = audit(guild, reason="x" * 512)
    entry.target, entry.user = discord.Object(id=700), None
    embed = fmt.moderation_audit_card(entry, historical=True)
    assert detail(embed, "Reason") == "x" * 512
    assert detail(embed, "Target") == "<@700>" and detail(embed, "Moderator") == "Unknown"
    assert len(embed) <= 6000


@pytest.mark.parametrize("failure", ["timeout", "http_500", "http_403", "journal_claim", "journal_commit"])
def test_failed_and_uncertain_deliveries_are_honest_and_never_leak_errors(failure, caplog):
    caplog.set_level("WARNING", logger="veil.logs")
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, db):
            entry = audit(guild)
            guild.entries = [entry]
            if failure == "timeout":
                channel.send.side_effect = asyncio.TimeoutError("private-sensitive-value")
            elif failure in {"http_500", "http_403"}:
                status = 500 if failure == "http_500" else 403
                channel.send.side_effect = discord.HTTPException(SimpleNamespace(status=status, reason="x"), "private-sensitive-value")
            else:
                original = db.execute
                async def execute(query, *args):
                    operation = "INSERT" if failure == "journal_claim" else "UPDATE"
                    if query.startswith(operation):
                        raise OSError("private-sensitive-value")
                    return await original(query, *args)
                db.execute = execute
            await backfill(logs, ctx)
            summary = ctx.send.await_args.kwargs["embed"].description
            assert "Import stopped" in summary and "private-sensitive-value" not in summary
            if failure == "journal_claim":
                channel.send.assert_not_awaited()
            elif failure == "http_403":
                assert not await db.fetchall("SELECT * FROM moderation_log_deliveries")
                channel.send.side_effect = None
                await backfill(logs, ctx)  # A definite rejection can be explicitly retried.
                assert "**Posted:** 1" in ctx.send.await_args.kwargs["embed"].description
            else:
                row = await db.fetchone("SELECT state FROM moderation_log_deliveries")
                assert row["state"] == "pending"
                await backfill(Logging(logs.bot), ctx)
                channel.send.assert_awaited_once()
                assert "**Unconfirmed / pending review:** 1" in ctx.send.await_args.kwargs["embed"].description
            assert_no_moderation(guild)
    asyncio.run(scenario())
    assert "private-sensitive-value" not in caplog.text


def test_audit_read_failure_posts_nothing_and_exposes_no_raw_error():
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, _):
            async def fail(**kwargs):
                raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "private-sensitive-value")
                yield
            guild.audit_logs = fail
            with pytest.raises(UserError, match="Nothing was imported") as caught:
                await backfill(logs, ctx)
            assert "private-sensitive-value" not in str(caught.value)
            channel.send.assert_not_awaited()
            ctx.confirm.assert_not_awaited()
    asyncio.run(scenario())


def test_command_requires_owner_and_prevents_parallel_imports_in_one_guild():
    command = Logging.logs_backfill
    assert command._max_concurrency.number == 1 and not command._max_concurrency.wait
    assert any(getattr(check, "__veil_owner_only__", False) for check in command.checks)
    assert "importbans" in command.aliases


def test_task_cancellation_leaves_a_claim_and_never_blindly_reposts():
    async def scenario():
        async with setup() as (logs, guild, channel, _, db):
            entry = audit(guild)
            embed = fmt.moderation_audit_card(entry, historical=True)
            sending = asyncio.Event()
            async def blocked(**kwargs):
                sending.set()
                await asyncio.Event().wait()
            channel.send.side_effect = blocked
            task = asyncio.create_task(deliver_entry(logs, guild, channel, entry, embed))
            await asyncio.wait_for(sending.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (await db.fetchone("SELECT state FROM moderation_log_deliveries"))["state"] == "pending"
            assert await deliver_entry(logs, guild, channel, entry, embed) == "pending"
            channel.send.assert_awaited_once()
    asyncio.run(scenario())


def test_delivery_rejects_foreign_audit_or_destination_before_claiming():
    async def scenario():
        async with setup() as (logs, guild, channel, _, db):
            entry = audit(SimpleNamespace(id=999))
            embed = fmt.moderation_audit_card(entry, historical=True)
            assert await deliver_entry(logs, guild, channel, entry, embed) == "invalid"
            entry.guild = guild
            channel.guild = SimpleNamespace(id=999)
            assert await deliver_entry(logs, guild, channel, entry, embed) == "invalid"
            channel.send.assert_not_awaited()
            assert not await db.fetchall("SELECT * FROM moderation_log_deliveries")
    asyncio.run(scenario())


def test_an_import_stops_if_the_route_changes_midway_instead_of_redirecting():
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, db):
            guild.entries = [audit(guild, seconds=60), audit(guild, seconds=30)]
            async def send(**kwargs):
                await db.set_config(guild.id, "logs", {"bans": OFF})
                return SimpleNamespace(id=9000)
            channel.send.side_effect = send
            await backfill(logs, ctx)
            channel.send.assert_awaited_once()
            summary = ctx.send.await_args.kwargs["embed"].description
            assert "**Posted:** 1" in summary and "**Not attempted:** 1" in summary
            assert "destination" in summary
    asyncio.run(scenario())


def test_live_card_uses_gateway_user_when_the_audit_target_is_only_an_id(monkeypatch):
    monkeypatch.setattr(fmt, "AUDIT_SETTLE", 0)
    async def scenario():
        async with setup() as (logs, guild, channel, _, _):
            entry = audit(guild, seconds=1)
            entry.target = discord.Object(id=700)
            guild.entries = [entry]
            await logs.on_member_ban(guild, member(700, "known-gateway-user"))
            assert channel.send.await_args.kwargs["embed"].author.name == "known-gateway-user"
    asyncio.run(scenario())


def test_history_keeps_the_raw_executor_and_reason_while_live_preserves_veil_staff_attribution(monkeypatch):
    monkeypatch.setattr(fmt, "AUDIT_SETTLE", 0)
    async def scenario():
        async with setup() as (logs, guild, channel, _, _):
            staff = member(843909457616044092, "staff")
            guild.get_member = lambda uid: staff if uid == staff.id else None
            reason = f"Ban by staff ({staff.id}): original reason"
            entry = audit(guild, seconds=1, actor=member(guild.me.id, "Veil", bot=True), reason=reason)
            guild.entries = [entry]
            history = fmt.moderation_audit_card(entry, historical=True)
            assert detail(history, "Moderator") == f"<@{guild.me.id}>" and detail(history, "Reason") == reason
            await logs.on_member_ban(guild, entry.target)
            live = channel.send.await_args.kwargs["embed"]
            assert detail(live, "Moderator") == staff.mention
            assert detail(live, "Reason") == "Ban: original reason"
    asyncio.run(scenario())


def test_history_keeps_an_executor_id_even_when_discord_cannot_resolve_the_user():
    entry = audit(SimpleNamespace(id=GUILD_ID))
    entry.user, entry.user_id = None, 800
    assert detail(fmt.moderation_audit_card(entry, historical=True), "Moderator") == "<@800>"


def test_bot_developers_can_import_without_being_the_server_owner():
    async def scenario():
        async with setup() as (logs, guild, channel, ctx, _):
            ctx.author = member(555, "developer")
            ctx.bot.owner_ids = {555}
            guild.entries = [audit(guild)]
            await backfill(logs, ctx)
            ctx.confirm.assert_awaited_once()
            channel.send.assert_awaited_once()
            assert_no_moderation(guild)
    asyncio.run(scenario())


def test_unsupported_actions_cannot_be_rendered_as_a_ban_or_unban():
    entry = audit(SimpleNamespace(id=GUILD_ID), action=discord.AuditLogAction.kick)
    with pytest.raises(ValueError, match="ban/unban"):
        fmt.moderation_audit_card(entry, historical=True)
