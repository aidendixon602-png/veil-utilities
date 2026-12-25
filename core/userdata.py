"""A user's own data: what the bot holds about them, and erasing the personal parts on request.

The policy in docs/PRIVACY.md describes this same split. Personal records are erased when the user asks.
Safety records are kept, because they protect the servers the user shares with the bot: bans, the blacklist,
rank locks, security incidents, staff audit entries, staff suspensions and role-change journals. Server
settings that a server's staff typed (for example a trusted-user list) belong to that server and aren't touched.
"""
from __future__ import annotations

from collections.abc import Iterable

PRIVACY_URL = "https://github.com/aidendixon602-png/veil-utilities/blob/main/docs/PRIVACY.md"

# (label shown to the user, table, column that holds the user's Discord ID)
PERSONAL: tuple[tuple[str, str, str], ...] = (
    ("custom prefix", "selfprefix", "user_id"),
    ("Last.fm link", "lastfm", "user_id"),
    ("Roblox link", "roblox_links", "user_id"),
    ("XP and level", "levels", "user_id"),
    ("message counts", "msgstats", "user_id"),
    ("reminders", "reminders", "user_id"),
    ("AFK status", "afk", "user_id"),
    ("giveaway entries", "giveaway_entries", "user_id"),
    ("roles saved when leaving", "departed_member_roles", "user_id"),
    ("warnings", "warns", "user_id"),
    ("moderation cases", "cases", "user_id"),
    ("staff notes about you", "member_notes", "user_id"),
    ("ticket records", "tickets", "user_id"),
    ("voice channel records", "vm_channels", "owner_id"),
)

# Kept on purpose: (label, table, column). Listed so the status command can say what is retained and why.
KEPT: tuple[tuple[str, str, str], ...] = (
    ("bans and global bans", "globalbans", "user_id"),
    ("blacklist entry", "blacklist", "id"),
    ("rank locks", "roblox_rank_locks", "discord_id"),
    ("security incidents", "security_incidents", "actor_id"),
    ("staff audit entries", "staff_audit", "user_id"),
    ("staff suspensions", "staff_suspensions", "user_id"),
    ("role-change journal", "roblox_role_actions", "user_id"),
)


TEXT_ID_TABLES = frozenset({"security_incidents", "roblox_role_actions"})


async def counts(db, user_id: int) -> dict[str, int]:
    """How many rows of each personal kind the bot holds for this user. Zero-count kinds are included."""
    result: dict[str, int] = {}
    for label, table, column in PERSONAL:
        row = await db.fetchone(f"SELECT COUNT(*) AS c FROM {table} WHERE {column}=?", user_id)
        result[label] = int(row["c"]) if row else 0
    return result


async def kept_counts(db, user_id: int) -> dict[str, int]:
    """How many safety rows still mention this user, so the status can say what stays and why."""
    result: dict[str, int] = {}
    for label, table, column in KEPT:
        value = str(user_id) if table in TEXT_ID_TABLES else user_id  # these two store IDs as TEXT
        row = await db.fetchone(f"SELECT COUNT(*) AS c FROM {table} WHERE {column}=?", value)
        result[label] = int(row["c"]) if row else 0
    return result


async def erase(db, user_id: int) -> dict[str, int]:
    """Delete the personal rows for this user. Returns how many rows went per kind."""
    removed: dict[str, int] = {}
    for label, table, column in PERSONAL:
        cur = await db.execute(f"DELETE FROM {table} WHERE {column}=?", user_id)
        removed[label] = int(getattr(cur, "rowcount", 0) or 0)
    return removed


def forget_memory(cogs: Iterable, user_id: int) -> int:
    """Drop what the bot keeps only in memory about this user: AI chat history, deleted and edited
    messages from the snipe commands, and reaction removals. Returns how many entries were dropped."""
    from collections import deque

    dropped = 0
    for cog in cogs:
        history = getattr(cog, "history", None)
        if isinstance(history, dict):
            for key in [k for k in history if isinstance(k, tuple) and len(k) == 2 and k[1] == user_id]:
                dropped += len(history.pop(key))
        for attr, field in (("deleted", "author"), ("edited", "author"), ("reactions", "user")):
            store = getattr(cog, attr, None)
            if not isinstance(store, dict):
                continue
            for channel_id, entries in list(store.items()):
                kept = []
                for entry in entries:
                    who = entry.get(field) if isinstance(entry, dict) else None
                    if getattr(who, "id", who) == user_id:
                        dropped += 1
                    else:
                        kept.append(entry)
                if len(kept) != len(entries):
                    store[channel_id] = deque(kept, maxlen=entries.maxlen)
    return dropped
