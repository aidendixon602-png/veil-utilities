"""Explicit delegation of strip commands, per server and globally for bot operators.

A server owner can allow named members to run `,strip`, `,stripstaff` and `,stripbled` in that
server; bot operators can maintain a global list in config guild 0. Delegation never bypasses
hierarchy, protected-target checks, bot permissions or global authorization checks.
"""
from __future__ import annotations

MAX_USERS = 100


def _clean(raw) -> list[int]:
    if not isinstance(raw, list):
        return []
    users = set()
    for item in raw:
        if isinstance(item, bool):
            continue
        if isinstance(item, int) or (isinstance(item, str) and item.isdigit()):
            users.add(int(item))
    return sorted(users)


async def user_ids(bot, guild_id: int) -> list[int]:
    cfg = await bot.db.get_config(guild_id, "stripaccess") or {}
    return _clean(cfg.get("users", [])) if isinstance(cfg, dict) else []


async def allowed(bot, guild_id: int | None, user_id: int) -> bool:
    """Whether this user was explicitly granted strip access in this server or globally."""
    if guild_id is None or getattr(bot, "db", None) is None:
        return False
    return user_id in await user_ids(bot, 0) or user_id in await user_ids(bot, guild_id)


async def modify(bot, guild_id: int, user_id: int, *, add: bool) -> bool:
    """Add or remove one user from the allowlist; returns False when nothing changed."""
    cfg = await bot.db.get_config(guild_id, "stripaccess") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    users = await user_ids(bot, guild_id)
    if add:
        if user_id in users:
            return False
        if len(users) >= MAX_USERS:
            raise ValueError("This allowlist has reached its limit")
        users.append(user_id)
    else:
        if user_id not in users:
            return False
        users.remove(user_id)
    cfg["users"] = sorted(users)
    await bot.db.set_config_committed(guild_id, "stripaccess", cfg)
    return True


async def clear(bot, guild_id: int) -> int:
    count = len(await user_ids(bot, guild_id))
    if count:
        await bot.db.set_config_committed(guild_id, "stripaccess", {"users": []})
    return count
