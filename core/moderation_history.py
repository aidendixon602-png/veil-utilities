"""Explicit, bounded moderation-audit imports and a delivery journal shared with live logs.

An audit entry is an observation, never an instruction to ban/unban. Other bots'
reason text is not proof that a named human authorized their action. The journal
stores IDs only and fails closed on uncertain sends rather than duplicating them.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta
import logging

import aiohttp
import discord

from core import logembeds as fmt
from core.utils import Colors, UserError, owner_or_developer

log = logging.getLogger("veil.logs")
MAX_BACKFILL = 500
ACTIONS = (discord.AuditLogAction.ban, discord.AuditLogAction.unban)


def _id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


async def collect_entries(guild, limit: int, *, before=None) -> list:
    """Merge the newest N bans/unbans from two bounded reads; return them oldest first.

    Freeze the upper boundary before asking for confirmation. Discord normally
    retains audit history for 45 days; never claim this is a complete ban history.
    """
    if type(limit) is not int or not 1 <= limit <= MAX_BACKFILL:
        raise UserError(f"Choose between 1 and {MAX_BACKFILL} audit entries.")
    before = before or discord.utils.utcnow()
    cutoff = discord.Object(id=discord.utils.time_snowflake(before, high=True))
    oldest = before - timedelta(days=45)
    found = {}
    for action in ACTIONS:
        scanned = 0
        async for entry in guild.audit_logs(limit=limit, action=action, before=cutoff, oldest_first=False):
            scanned += 1
            if (getattr(getattr(entry, "guild", None), "id", None) == guild.id
                    and entry.action == action and _id(getattr(entry, "id", None))
                    and _id(getattr(getattr(entry, "target", None), "id", None))
                    and oldest <= entry.created_at <= before and entry.id <= cutoff.id):
                found[entry.id] = entry
            if scanned >= limit:
                break
    return sorted(found.values(), key=lambda entry: entry.id)[-limit:]


async def deliver_entry(logs, guild, channel, entry, embed, *, view=None) -> str:
    """Claim before sending, then remember success. Pending/uncertain rows need review.

    A unique SQL key also protects against another process claiming the same ID;
    the lock avoids an import racing a live listener within this bot process.
    """
    if (not all(_id(value) for value in (guild.id, channel.id, getattr(entry, "id", None)))
            or getattr(getattr(channel, "guild", None), "id", None) != guild.id
            or getattr(getattr(entry, "guild", None), "id", None) != guild.id
            or entry.action not in ACTIONS):
        return "invalid"
    key = (guild.id, channel.id, entry.id)
    db = logs.bot.db
    async with logs._audit_delivery_locks[channel.id % len(logs._audit_delivery_locks)]:
        try:
            claim = await db.execute(
                "INSERT OR IGNORE INTO moderation_log_deliveries "
                "(guild_id, channel_id, audit_id, state) VALUES(?,?,?,'pending')", *key)
            if claim.rowcount != 1:
                row = await db.fetchone(
                    "SELECT state FROM moderation_log_deliveries WHERE guild_id=? AND channel_id=? AND audit_id=?", *key)
                return "duplicate" if row and row["state"] == "sent" else "pending"
        except Exception as exc:
            log.warning("Moderation audit journal unavailable: guild %s channel %s audit %s (%s)", *key, type(exc).__name__)
            return "storage_error"
        kwargs = {"embed": embed, "allowed_mentions": discord.AllowedMentions.none()}
        if view is not None:
            kwargs["view"] = view
        try:
            message = await channel.send(**kwargs)
        except Exception as exc:
            log.warning("Moderation audit delivery failed: guild %s channel %s audit %s (%s)", *key, type(exc).__name__)
            # A definite HTTP rejection did not create a message, so a later explicit retry is safe.
            if isinstance(exc, discord.HTTPException) and 400 <= exc.status < 500 and exc.status != 429:
                try:
                    await db.execute(
                        "DELETE FROM moderation_log_deliveries "
                        "WHERE guild_id=? AND channel_id=? AND audit_id=? AND state='pending'", *key)
                    return "failed"
                except Exception:
                    pass
            return "uncertain"
        message_id = getattr(message, "id", None)
        if not _id(message_id):
            return "uncertain"
        try:
            saved = await db.execute(
                "UPDATE moderation_log_deliveries SET state='sent', message_id=? "
                "WHERE guild_id=? AND channel_id=? AND audit_id=?", message_id, *key)
            if saved.rowcount != 1:
                raise RuntimeError("Delivery journal row disappeared")
        except Exception as exc:
            log.warning("Moderation audit delivery save not confirmed: guild %s channel %s audit %s (%s)",
                        *key, type(exc).__name__)
            return "sent_unconfirmed"
    return "sent"


def _audit_access(guild) -> bool:
    return bool(getattr(getattr(getattr(guild, "me", None), "guild_permissions", None), "view_audit_log", False))


def _can_post(channel, guild) -> bool:
    if channel is None or getattr(getattr(channel, "guild", None), "id", None) != guild.id:
        return False
    perms = channel.permissions_for(guild.me)
    return bool(perms.view_channel and perms.send_messages and perms.embed_links)


async def backfill(logs, ctx, limit: int = 100):
    """Preview, confirm and import into the guild's existing moderation destination only."""
    guild = ctx.guild
    if guild is None or not owner_or_developer(ctx.author, guild, ctx.bot):
        raise UserError("Only the server owner or a bot developer can import moderation history.")
    if type(limit) is not int or not 1 <= limit <= MAX_BACKFILL:
        raise UserError(f"Choose between 1 and {MAX_BACKFILL} audit entries.")
    if not _audit_access(guild):
        raise UserError("I need View Audit Log to import real ban/unban entries.")
    channel = await logs.channel_for(guild, "bans")
    if channel is None:
        raise UserError("Choose the moderation destination first with `logs set bans #mod-logs`.")
    if not _can_post(channel, guild):
        raise UserError("I need View Channel, Send Messages and Embed Links in the moderation destination.")
    try:
        async with ctx.typing():
            entries = await asyncio.wait_for(collect_entries(guild, limit), timeout=30)
    except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError) as exc:
        log.warning("Could not read moderation history for guild %s (%s)", guild.id, type(exc).__name__)
        raise UserError("Could not read Discord's audit history. Check View Audit Log and try again. Nothing was imported.") from None
    if not entries:
        return await ctx.neutral("No available ban/unban audit entries were found. Nothing was imported.")
    confirmed = await ctx.confirm(
        f"Import up to **{len(entries)}** historical ban/unban entries into {channel.mention}?\n"
        f"**{discord.utils.format_dt(entries[0].created_at, 'f')}** to "
        f"**{discord.utils.format_dt(entries[-1].created_at, 'f')}**.\n"
        "Already journaled entries and ignored targets are skipped. Older cards without audit IDs may overlap. "
        "History cards are labeled and have no moderation buttons. No bans or unbans will be performed.", timeout=90)
    if not confirmed:
        return await ctx.neutral("Import cancelled. Nothing was imported.")
    counts = Counter()
    stopped = ""
    async with ctx.typing():
        for entry in entries:
            if not owner_or_developer(ctx.author, guild, ctx.bot) or not _audit_access(guild):
                stopped = "Import stopped: owner/developer access or View Audit Log changed."
                break
            current = await logs.channel_for(guild, "bans")
            if current is None or current.id != channel.id or not _can_post(channel, guild):
                stopped = "Import stopped: the destination or its permissions changed."
                break
            cfg = await logs.config(guild)
            if entry.target.id in (cfg.get("ignore") or {}).get("users", []):
                counts["ignored"] += 1
                continue
            status = await deliver_entry(logs, guild, channel, entry, fmt.moderation_audit_card(entry, historical=True))
            counts[status] += 1
            if status in {"uncertain", "sent_unconfirmed", "storage_error", "failed", "invalid"}:
                stopped = "Import stopped after a delivery or journal failure; review the destination before retrying."
                break
    posted = counts["sent"] + counts["sent_unconfirmed"]
    pending = counts["pending"] + counts["uncertain"] + counts["sent_unconfirmed"]
    description = (f"**Posted:** {posted}\n**Already recorded:** {counts['duplicate']}\n"
                   f"**Ignored targets:** {counts['ignored']}\n**Unconfirmed / pending review:** {pending}")
    if stopped:
        description += f"\n**Not attempted:** {len(entries) - sum(counts.values())}\n\n" + stopped
    if pending:
        description += "\nPending audit IDs are not automatically reposted; a timed-out send may have succeeded."
    return await ctx.send(embed=discord.Embed(
        title="Moderation history import", description=description,
        color=Colors.warn if stopped or pending else Colors.success))
