"""Linked roles (Discord role connections) never keep dangerous permissions.

An app's verification (a domain check, for example) hands a linked role out automatically. Nobody, human or bot, can
strip a linked role from a member; only the role itself can be changed or deleted. So a linked role with admin-level
permissions is a way to give that power to everyone who passes the check, and it stays hidden from bots. Veil strips
the dangerous permissions from such a role as soon as it sees them, whoever made the change.
"""
from __future__ import annotations

import discord

from core.utils import DANGEROUS_PERMS, is_dangerous

DANGEROUS_MASK = discord.Permissions(**{p: True for p in DANGEROUS_PERMS})
REASON = "Veil: linked role can't keep dangerous permissions"

# Outcomes of enforce(); None means nothing needed doing.
STRIPPED = "stripped"
ABOVE_BOT = "above_bot"
NO_PERMISSION = "no_permission"


def is_linked(role) -> bool:
    """True for a guild's linked role (Discord role connection), as reported by the role's tags."""
    tags = getattr(role, "tags", None)
    if tags is None:
        return False
    check = getattr(tags, "is_guild_connection", None)
    return bool(check()) if callable(check) else False


def needs_strip(role) -> bool:
    """A linked role holding a dangerous permission that Veil should take off."""
    if role is None or getattr(role, "is_default", lambda: False)() or getattr(role, "managed", False):
        return False
    return is_linked(role) and is_dangerous(role.permissions)


def dangerous_names(perms: discord.Permissions) -> list[str]:
    return [p.replace("_", " ").title() for p in DANGEROUS_PERMS if getattr(perms, p, False)]


async def enforce(guild, role) -> str | None:
    """Strip the dangerous permissions off a linked role. Returns the outcome, or None if the role was fine."""
    if not needs_strip(role):
        return None
    me = guild.me
    if not me.guild_permissions.manage_roles:
        return NO_PERMISSION
    try:
        editable = role < me.top_role
    except Exception:
        editable = False
    if not editable:
        return ABOVE_BOT
    kept = discord.Permissions(role.permissions.value & ~DANGEROUS_MASK.value)
    await role.edit(permissions=kept, reason=REASON)
    return STRIPPED
