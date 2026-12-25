"""Staff branch configuration, rank ladders, authorization and suspension storage.

A server's branches live in config module `branches`:

    {
      "branches": {
        "police": {
          "name": "Police",
          "ranks": [{"name": "Cadet", "role_id": 123}, ...],  # lowest to highest
          "manager_rank": 2,        # minimum rank index allowed to manage this branch (None = top rank)
          "manager_roles": [456],   # optional extra manager roles
          "manager_users": [789],   # optional extra manager users
          "suspended_role_id": 999, # optional per-branch Suspended role
        }
      },
      "log_channel_id": 111,        # optional staff action audit channel
    }

Suspensions and the audit trail are durable SQLite/PostgreSQL tables (see core/db.py).
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import discord

from core import perms
from core.utils import UserError, check_hierarchy_async, now

MODULE = "branches"
MAX_BRANCHES = 30
MAX_RANKS = 30
MAX_NAME = 60


def clean_branch_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")[:MAX_NAME]


def _int(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def clean_config(raw) -> dict:
    """Keep only the supported, bounded config shape (fail closed on malformed data)."""
    if not isinstance(raw, dict):
        return {"branches": {}, "log_channel_id": None}
    branches = {}
    raw_branches = raw.get("branches")
    if isinstance(raw_branches, dict):
        for key, item in list(raw_branches.items())[:MAX_BRANCHES]:
            if not isinstance(item, dict):
                continue
            bkey = clean_branch_key(key)
            if not bkey:
                continue
            ranks = []
            seen_roles = set()
            for r in (item.get("ranks") or [])[:MAX_RANKS]:
                if not isinstance(r, dict):
                    continue
                rid = _int(r.get("role_id"))
                rname = str(r.get("name", "")).strip()[:MAX_NAME]
                if rid is None or rid in seen_roles or not rname:
                    continue
                seen_roles.add(rid)
                ranks.append({"name": rname, "role_id": rid})
            n = len(ranks)
            mrank = _int(item.get("manager_rank"))
            if mrank is not None and not (0 <= mrank < max(n, 1)):
                mrank = None
            branches[bkey] = {
                "name": str(item.get("name") or bkey.replace("-", " ").title())[:MAX_NAME],
                "ranks": ranks,
                "cumulative": item.get("cumulative", True) is not False,
                "manager_rank": mrank,
                "manager_roles": sorted({_int(x) for x in (item.get("manager_roles") or []) if _int(x) is not None}),
                "manager_users": sorted({_int(x) for x in (item.get("manager_users") or []) if _int(x) is not None}),
                "suspended_role_id": _int(item.get("suspended_role_id")),
            }
    return {"branches": branches, "log_channel_id": _int(raw.get("log_channel_id")),
            "suspended_role_id": _int(raw.get("suspended_role_id"))}


async def get_config(bot, guild_id: int) -> dict:
    return clean_config(await bot.db.get_config(guild_id, MODULE))


async def save_config(bot, guild_id: int, cfg: dict) -> None:
    await bot.db.set_config_committed(guild_id, MODULE, clean_config(cfg))


def branch_by_key(cfg: dict, name: str) -> tuple[str, dict] | None:
    """Resolve a branch by key, display name or loose spelling."""
    if not name:
        return None
    key = clean_branch_key(name)
    branches = cfg.get("branches", {})
    if key in branches:
        return key, branches[key]
    flat = re.sub(r"[^a-z0-9]", "", str(name).lower())
    if flat:
        for bkey, data in branches.items():
            if re.sub(r"[^a-z0-9]", "", str(data.get("name", "")).lower()) == flat:
                return bkey, data
    return None


def rank_by_name(branch: dict, name: str) -> tuple[int, dict] | None:
    if not name:
        return None
    flat = re.sub(r"[^a-z0-9]", "", str(name).lower())
    for idx, rank in enumerate(branch.get("ranks", [])):
        if re.sub(r"[^a-z0-9]", "", rank["name"].lower()) == flat or str(idx + 1) == str(name).strip():
            return idx, rank
    return None


def role_ids_of(branch: dict) -> list[int]:
    return [r["role_id"] for r in branch.get("ranks", [])]


def ranks_held(branch: dict, member) -> list[int]:
    """Indexes of ranks whose role this member holds, lowest first."""
    held = {getattr(r, "id", None) for r in getattr(member, "roles", [])}
    return [i for i, r in enumerate(branch.get("ranks", [])) if r["role_id"] in held]


def rank_of(branch: dict, member) -> int | None:
    """Highest rank index held in this branch, or None if the member isn't in it."""
    held = ranks_held(branch, member)
    return held[-1] if held else None


def is_cumulative(branch: dict) -> bool:
    # Cumulative ladders are the default: each rank holds every role below it too.
    return branch.get("cumulative", True) is not False


def roles_for_rank(branch: dict, index: int) -> list[int]:
    ranks = branch.get("ranks", [])
    if not (0 <= index < len(ranks)):
        return []
    if is_cumulative(branch):
        return [r["role_id"] for r in ranks[:index + 1]]
    return [ranks[index]["role_id"]]


def default_suspended_role(cfg: dict, branch: dict) -> int | None:
    """Suspended role for a branch: per-branch override, else the server-wide default."""
    return _int(branch.get("suspended_role_id")) or _int(cfg.get("suspended_role_id"))


def manager_rank_index(branch: dict) -> int:
    n = len(branch.get("ranks", []))
    idx = _int(branch.get("manager_rank"))
    if idx is None:
        return max(n - 1, 0)
    return min(max(idx, 0), max(n - 1, 0))


def is_explicit_manager(branch: dict, member) -> bool:
    uid = getattr(member, "id", None)
    roles = {getattr(r, "id", None) for r in getattr(member, "roles", [])}
    return (uid in branch.get("manager_users", [])
            or bool(roles.intersection(branch.get("manager_roles", []))))


async def uperm_is_manager(bot, guild, member) -> bool:
    """Manager-level Veil permission (manager / co-owner / owner / developer)."""
    if perms.is_bot_developer(member, bot) or getattr(member, "id", None) == getattr(guild, "owner_id", None):
        return True
    db = getattr(bot, "db", None)
    if db is None:
        return False
    cfg = await db.get_config(guild.id, "permlevels")
    info = perms.member_level_info(cfg, member,
                                   is_owner=getattr(member, "id", None) == getattr(guild, "owner_id", None),
                                   is_dev=perms.is_bot_developer(member, bot))
    return info[2] >= perms.PRESETS["manager"][1]


async def is_branch_manager(bot, guild, actor, cfg: dict, branch: dict, *, pl_checked: bool = False) -> bool:
    """Owner/dev always manage; everyone else must be in the branch and hold a manager position."""
    uid = getattr(actor, "id", None)
    if perms.is_bot_developer(actor, bot) or uid == getattr(guild, "owner_id", None):
        return True
    if rank_of(branch, actor) is None:
        return False
    if is_explicit_manager(branch, actor):
        return True
    idx = rank_of(branch, actor)
    if idx is not None and idx >= manager_rank_index(branch):
        return True
    return await uperm_is_manager(bot, guild, actor)


async def authorize_action(bot, guild, actor, target, cfg: dict, bkey: str, branch: dict,
                           action: str, *, require_target_in_branch: bool = True) -> int | None:
    """Validate who may act on whom. Returns the actor's branch rank index (None for owner/dev).

    Enforces branch-scoped management, no self-management, protected people, Discord and uperm
    hierarchy, and that nobody can manage someone at or above their own branch rank.
    """
    if not await is_branch_manager(bot, guild, actor, cfg, branch):
        raise UserError(f"Only managers of the **{branch['name']}** branch (or the server owner / bot developers) can do that")
    if not branch.get("ranks"):
        raise UserError(f"**{branch['name']}** has no ranks configured yet")

    probe = SimpleNamespace(bot=bot, guild=guild, author=actor)
    await check_hierarchy_async(probe, target, action)

    uid = getattr(actor, "id", None)
    privileged = perms.is_bot_developer(actor, bot) or uid == getattr(guild, "owner_id", None)
    actor_rank = rank_of(branch, actor)
    if privileged:
        return None
    if actor_rank is None:
        raise UserError(f"You aren't in the **{branch['name']}** branch")
    target_rank = rank_of(branch, target)
    if require_target_in_branch and target_rank is None:
        raise UserError(f"{target.mention} isn't in the **{branch['name']}** branch")
    if target_rank is not None and target_rank >= actor_rank:
        raise UserError(f"You can't {action} {target.mention}: they're ranked at or above your level in **{branch['name']}**")
    return actor_rank


def assignable_roles(guild, role_ids: list[int]) -> list[discord.Role]:
    """Fetch roles that the bot can actually hand out (below its top role, not managed/default)."""
    bot_role = getattr(getattr(guild, "me", None), "top_role", None)
    bot_pos = getattr(bot_role, "position", 10**9)
    roles = []
    blocked = []
    for rid in dict.fromkeys(role_ids):
        role = guild.get_role(rid)
        if role is None:
            continue
        if getattr(role, "managed", False) or role.is_default() or getattr(role, "position", 0) >= bot_pos:
            blocked.append(role.mention)
        else:
            roles.append(role)
    if blocked:
        raise UserError(f"I can't manage {', '.join(blocked[:5])} — move them below my top role")
    return roles


async def get_suspension(db, guild_id: int, user_id: int, bkey: str) -> dict | None:
    return await db.fetchone(
        "SELECT * FROM staff_suspensions WHERE guild_id=? AND user_id=? AND branch=?",
        guild_id, user_id, bkey,
    )


async def active_suspensions(db, guild_id: int, user_id: int) -> list[dict]:
    return await db.fetchall(
        "SELECT * FROM staff_suspensions WHERE guild_id=? AND user_id=? ORDER BY branch",
        guild_id, user_id,
    )


async def due_suspensions(db, ts: float | None = None) -> list[dict]:
    return await db.fetchall("SELECT * FROM staff_suspensions WHERE expires_at <= ?", ts if ts is not None else now())


async def record_suspension(db, guild_id: int, user_id: int, bkey: str, role_ids: list[int],
                            actor_id: int, reason: str | None, expires_at: float) -> None:
    import json
    await db.execute(
        """INSERT OR REPLACE INTO staff_suspensions
           (guild_id, user_id, branch, role_ids, reason, actor_id, suspended_at, expires_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        guild_id, user_id, bkey, json.dumps([int(r) for r in dict.fromkeys(role_ids)]),
        (reason or "")[:400], actor_id, now(), expires_at,
    )


async def delete_suspension(db, guild_id: int, user_id: int, bkey: str) -> bool:
    cur = await db.execute(
        "DELETE FROM staff_suspensions WHERE guild_id=? AND user_id=? AND branch=?",
        guild_id, user_id, bkey,
    )
    return bool(getattr(cur, "rowcount", 0))


async def audit_action(db, guild_id: int, bkey: str, user_id: int, actor_id: int,
                       action: str, details: str = "", created_at: float | None = None) -> int:
    cur = await db.execute(
        """INSERT INTO staff_audit (guild_id, branch, user_id, actor_id, action, details, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        guild_id, bkey[:MAX_NAME], user_id, actor_id, action[:40], (details or "")[:1000],
        created_at if created_at is not None else now(),
    )
    row = await db.fetchone("SELECT COALESCE(MAX(id), 0) AS n FROM staff_audit WHERE guild_id=?", guild_id)
    return int(row["n"]) if row else int(getattr(cur, "lastrowid", 0) or 0)
