"""Write-ahead recovery helpers for panic/raid changes.

Discord and SQL cannot commit atomically. Intent is persisted before every request;
failed or ambiguous requests retain their records for operator review/retry.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from functools import wraps

import discord


def serialized_recovery(func):
    """Serialize start/end transitions per guild in this cog/process."""
    @wraps(func)
    async def wrapped(self, subject, *args, **kwargs):
        guild = getattr(subject, "guild", None) or subject
        if not hasattr(self, "_recovery_locks"):
            self._recovery_locks = {}
        lock = self._recovery_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            return await func(self, subject, *args, **kwargs)
    return wrapped


def serialized_quarantine(func):
    """Share the quarantine lock between commands and automated honeypot actions."""
    @wraps(func)
    async def wrapped(self, subject, *args, **kwargs):
        guild = getattr(subject, "guild", None) or subject
        locks = getattr(self.bot, "_quarantine_locks", None)
        if locks is None:
            locks = self.bot._quarantine_locks = {}
        async with locks.setdefault(guild.id, asyncio.Lock()):
            return await func(self, subject, *args, **kwargs)
    return wrapped


def restriction_snapshot(guild):
    return {key: value.isoformat() if isinstance(value, datetime) else None
            for key, value in (("invites_disabled_until", getattr(guild, "invites_paused_until", None)),
                               ("dms_disabled_until", getattr(guild, "dms_paused_until", None)))}


async def lock_channels(guild, state, persist, *, reason):
    """Save original send_messages tri-state before each attempted change."""
    state.setdefault("channel_overwrites", {})
    state.setdefault("locked", [])
    for channel in getattr(guild, "text_channels", []):
        ow = channel.overwrites_for(guild.default_role)
        if ow.send_messages is False:
            continue
        state["channel_overwrites"][str(channel.id)] = ow.send_messages
        state["locked"].append(channel.id)
        await persist()
        ow.send_messages = False
        try:
            await channel.set_permissions(guild.default_role, overwrite=ow, reason=reason)
        except discord.HTTPException:
            # The response may be uncertain; keep the intent, not a success claim.
            pass
    return len(state["locked"])


async def restore_channels(guild, state, persist):
    restored = 0
    for channel_id in list(state.get("locked", [])):
        channel = guild.get_channel(channel_id)
        if channel is None:
            # Deleted channels cannot be repaired here; keep their records.
            continue
        ow = channel.overwrites_for(guild.default_role)
        original = state.get("channel_overwrites", {}).get(str(channel_id))
        if ow.send_messages is not False and ow.send_messages != original:
            continue  # changed by an operator: never overwrite the new setting
        if ow.send_messages is False:
            ow.send_messages = original
            try:
                await channel.set_permissions(guild.default_role, overwrite=ow, reason="Veil: recovery")
            except discord.HTTPException:
                continue
        state["locked"].remove(channel_id)
        state.get("channel_overwrites", {}).pop(str(channel_id), None)
        await persist()
        restored += 1
    return restored


async def restore_restrictions(guild, state, persist, *, reason):
    if not state.get("invites"):
        return True
    before = state.get("restriction_before", {})
    values = {key: datetime.fromisoformat(before[key]) if before.get(key) else None
              for key in ("invites_disabled_until", "dms_disabled_until")}
    # New journals record what Veil requested. Preserve independent operator edits.
    expected = state.get("restriction_applied")
    if expected is not None:
        current = restriction_snapshot(guild)
        for key in values:
            observed = current[key]
            allowed = (expected, before.get(key))
            matches = observed in allowed
            if observed is not None:
                matches = matches or any(value is not None and abs(
                    (datetime.fromisoformat(observed) - datetime.fromisoformat(value)).total_seconds()) < 0.001
                    for value in allowed)
            else:
                matches = matches or datetime.fromisoformat(expected) <= discord.utils.utcnow()
            if not matches:
                return False
    try:
        await guild.edit(**values, reason=reason)
    except (discord.HTTPException, TypeError):
        return False
    state["invites"] = False
    await persist()
    return True
