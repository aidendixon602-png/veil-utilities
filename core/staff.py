"""Staff branch configuration, HR management hierarchy, authorization and suspension storage.

A server's branches live in config module `branches`:

    {
      "log_channel_id": 111,        # HR leadership+ log channel
      "suspended_role_id": 999,     # default Suspended role
      "full_access": [123, 456],    # user IDs with full staff-system control in this server
      "branches": {
        "police": {
          "name": "Police",
          "starting_roles": [100, 101],          # roles handed out on /appoint
          "ranks": [{"name": "Cadet", "role_id": 10}, ...],  # lowest to highest
          "cumulative": False,                   # rank promotion swaps roles by default
          "suspended_role_id": 998,              # optional branch override
          "log_channel_id": 222,                 # branch log channel
        }
      },
    }

Suspensions and the audit trail are durable SQLite/PostgreSQL tables (see core/db.py).
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

import discord

from core import perms
from core.utils import UserError, check_hierarchy_async, check_target, now

MODULE = "branches"
MAX_BRANCHES = 30
MAX_RANKS = 30
MAX_ROLES = 40
MAX_NAME = 60
MAX_ACCESS = 100

# HR management roles, highest to lowest: (role ID, label, power).
# Roles 1-8 (power >= 93) may act in every branch; Branch Manager and Assistant Branch Manager
# (power 92 / 91) may only act in their own branch. Branch rank indexes (0..29) are always below
# every management role, so a management role holder outranks every branch rank.
MANAGEMENT_ROLES: tuple[tuple[int, str, int], ...] = (
    (1533969201570779386, "Owner of Human Resources", 100),
    (1543424675072188479, "Co-Owner of Human Resources", 99),
    (1554530303056416778, "Human Resources Oversight", 98),
    (1536454459377455134, "Director of Human Resources", 97),
    (1474359081270775902, "Deputy Director of Human Resources", 96),
    (1565016728239476766, "Associate Deputy Director", 95),
    (1527910666776739941, "HR Leadership", 94),
    (1585153192822444032, "Operations Manager", 93),
    (1474359000232366080, "Branch Manager", 92),
    (1474358940732096595, "Assistant Branch Manager", 91),
)
HR_LEADERSHIP_ID = 1527910666776739941
ALL_BRANCH_POWER = 93
PRIVILEGED_POWER = 10**9
MANAGEMENT_BY_ID = {rid: (label, power) for rid, label, power in MANAGEMENT_ROLES}


def clean_branch_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")[:MAX_NAME]


def _int(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _roles(raw) -> list[int]:
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:MAX_ROLES]:
        rid = _int(item)
        if rid is not None and rid not in out:
            out.append(rid)
    return out


def clean_config(raw) -> dict:
    """Keep only the supported, bounded config shape (fail closed on malformed data)."""
    if not isinstance(raw, dict):
        return {"branches": {}, "log_channel_id": None, "suspended_role_id": None}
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
                entry = {"name": rname, "role_id": rid}
                shared = _int(r.get("shared_role_id"))
                if shared is not None and shared != rid:
                    entry["shared_role_id"] = shared  # the main rank role, which several branches may share
                ranks.append(entry)
            branches[bkey] = {
                "name": str(item.get("name") or bkey.replace("-", " ").title())[:MAX_NAME],
                "starting_roles": _roles(item.get("starting_roles")),
                "base_role_ids": _roles(item.get("base_role_ids")),
                "ranks": ranks,
                "cumulative": item.get("cumulative", False) is True,
                "suspended_role_id": _int(item.get("suspended_role_id")),
                "log_channel_id": _int(item.get("log_channel_id")),
            }
    return {"branches": branches, "log_channel_id": _int(raw.get("log_channel_id")),
            "suspended_role_id": _int(raw.get("suspended_role_id")),
            "full_access": _roles(raw.get("full_access"))[:MAX_ACCESS]}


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


def starting_roles(branch: dict) -> list[int]:
    return list(branch.get("starting_roles", []))


def base_roles(branch: dict) -> list[int]:
    """Roles every member keeps (e.g. HR Staff): given on /appoint, never removed by the bot, and not branch markers."""
    return list(branch.get("base_role_ids", []))


def marker_role_ids(branch: dict) -> list[int]:
    """Roles that show a member belongs to this branch: starting roles plus each rank's own role.

    Shared main rank roles are left out, because several branches use the same ones.
    """
    return list(dict.fromkeys([*starting_roles(branch), *(r["role_id"] for r in branch.get("ranks", []))]))


def role_ids_of(branch: dict) -> list[int]:
    """Every role removed when a member leaves the branch: markers plus shared main rank roles. Base roles stay."""
    shared = [r["shared_role_id"] for r in branch.get("ranks", []) if r.get("shared_role_id")]
    return list(dict.fromkeys([*marker_role_ids(branch), *shared]))


def ranks_held(branch: dict, member) -> list[int]:
    """Indexes of ranks whose role this member holds, lowest first."""
    held = {getattr(r, "id", None) for r in getattr(member, "roles", [])}
    return [i for i, r in enumerate(branch.get("ranks", [])) if r["role_id"] in held]


def rank_of(branch: dict, member) -> int | None:
    """Highest rank index held in this branch, or None if the member isn't in it."""
    held = ranks_held(branch, member)
    return held[-1] if held else None


def is_in_branch(branch: dict, member) -> bool:
    """Whether the member holds any starting or rank role of this branch."""
    held = {getattr(r, "id", None) for r in getattr(member, "roles", [])}
    return bool(held.intersection(marker_role_ids(branch)))


def _rank_role_ids(rank: dict) -> list[int]:
    return [rank["role_id"], *([rank["shared_role_id"]] if rank.get("shared_role_id") else [])]


def roles_for_rank(branch: dict, index: int) -> list[int]:
    ranks = branch.get("ranks", [])
    if not (0 <= index < len(ranks)):
        return []
    if branch.get("cumulative", False) is True:
        return list(dict.fromkeys(rid for r in ranks[:index + 1] for rid in _rank_role_ids(r)))
    return _rank_role_ids(ranks[index])


def default_suspended_role(cfg: dict, branch: dict) -> int | None:
    """Suspended role for a branch: per-branch override, else the server-wide default."""
    return _int(branch.get("suspended_role_id")) or _int(cfg.get("suspended_role_id"))


def branch_log_channel(cfg: dict, bkey: str, branch: dict) -> int | None:
    """Branch log channel, falling back to the HR leadership+ channel."""
    return _int(branch.get("log_channel_id")) or _int(cfg.get("log_channel_id"))


def management_role_of(member) -> tuple[int, str, int] | None:
    """Highest HR management role held by a member: (role_id, label, power)."""
    held = {getattr(r, "id", None) for r in getattr(member, "roles", [])}
    for rid, label, power in MANAGEMENT_ROLES:  # already highest to lowest
        if rid in held:
            return rid, label, power
    return None


def is_privileged(bot, guild, user) -> bool:
    return perms.is_bot_developer(user, bot) or getattr(user, "id", None) == getattr(guild, "owner_id", None)


def full_access_users(cfg: dict) -> list[int]:
    """User IDs with explicit full control of the staff system in this server."""
    return list(cfg.get("full_access", []))


async def is_full_access(bot, guild, user) -> bool:
    """Whether this user was granted full staff-system control in this specific server."""
    if guild is None or getattr(bot, "db", None) is None:
        return False
    uid = getattr(user, "id", user)
    if uid is None:
        return False
    cfg = await get_config(bot, guild.id)
    return uid in cfg["full_access"]


async def modify_full_access(bot, guild_id: int, user_id: int, *, add: bool) -> bool:
    """Grant or revoke full staff-system control for one user ID in one server."""
    cfg = await get_config(bot, guild_id)
    users = full_access_users(cfg)
    if add:
        if user_id in users:
            return False
        if len(users) >= MAX_ACCESS:
            raise ValueError(f"This server has reached its {MAX_ACCESS}-user full-access limit")
        users.append(user_id)
    else:
        if user_id not in users:
            return False
        users.remove(user_id)
    cfg["full_access"] = users
    await save_config(bot, guild_id, cfg)
    return True


async def can_use_staff_commands(bot, guild, actor, branch: dict | None = None) -> bool:
    """Owner/dev and explicit full-access users everywhere; roles 1-8 in all branches;
    Branch Manager / Assistant Branch Manager only in their own branch."""
    if is_privileged(bot, guild, actor) or await is_full_access(bot, guild, actor):
        return True
    mgmt = management_role_of(actor)
    if mgmt is None:
        return False
    if mgmt[2] >= ALL_BRANCH_POWER:
        return True
    return branch is not None and is_in_branch(branch, actor)


async def power_of(bot, guild, member, branch: dict | None = None) -> int:
    """Effective rank power (high = more senior); owner/dev and full-access users return PRIVILEGED_POWER."""
    if is_privileged(bot, guild, member) or await is_full_access(bot, guild, member):
        return PRIVILEGED_POWER
    mgmt = management_role_of(member)
    power = mgmt[2] if mgmt else -1
    if branch is not None:
        idx = rank_of(branch, member)
        if idx is not None:
            power = max(power, idx)
    return power


def check_rank_ceiling(actor_power: int, target_rank: int, action: str) -> None:
    """Nobody may promote or appoint someone to their own rank or higher (owner/dev exempt)."""
    if actor_power != PRIVILEGED_POWER and target_rank >= actor_power:
        raise UserError(f"You can't {action} someone to your own rank or higher")


async def authorize_action(bot, guild, actor, target, cfg: dict, bkey: str, branch: dict,
                           action: str, *, require_target_in_branch: bool = True) -> int:
    """Validate who may act on whom. Returns actor's effective power (PRIVILEGED_POWER for owner/dev/full-access).

    Enforces HR management roles, branch scope for Branch Managers / Assistant Branch Managers,
    no self-management, protected people, Discord/uperm hierarchy, and that nobody can act on
    someone of equal or higher rank.
    """
    if not await can_use_staff_commands(bot, guild, actor, branch):
        raise UserError("Only the server owner, a bot developer or an authorized HR management role can use staff commands")
    if not branch.get("ranks") and not starting_roles(branch):
        raise UserError(f"**{branch['name']}** has no ranks or starting roles configured yet")

    probe = SimpleNamespace(bot=bot, guild=guild, author=actor)
    actor_power = await power_of(bot, guild, actor, branch)
    if actor_power == PRIVILEGED_POWER:
        # Owner/dev and explicit full-access users bypass rank hierarchy, but never protected
        # targets, self-moderation, or the bot's own role position.
        check_target(probe, target, action)
        bot_top = getattr(getattr(guild, "me", None), "top_role", None)
        target_top = getattr(target, "top_role", None)
        if bot_top is not None and target_top is not None and target_top >= bot_top:
            raise UserError(f"I can't {action} {target.mention}, their top role is above mine",
                            code="bot_target_hierarchy")
        return actor_power
    await check_hierarchy_async(probe, target, action)
    target_power = await power_of(bot, guild, target, branch)
    if target_power >= actor_power:
        raise UserError(f"You can't {action} {target.mention}: they're ranked equal or higher than you")
    if require_target_in_branch and not is_in_branch(branch, target):
        raise UserError(f"{target.mention} isn't in the **{branch['name']}** branch")
    return actor_power


def check_mutable_roles(guild, role_ids: list[int], *, allow_missing: bool = False) -> list[discord.Role]:
    """Fail-closed hierarchy check: bot's top role must be above every role we would change."""
    bot_role = getattr(getattr(guild, "me", None), "top_role", None)
    bot_pos = getattr(bot_role, "position", 10**9)
    roles = []
    blocked = []
    for rid in dict.fromkeys(role_ids):
        role = guild.get_role(rid)
        if role is None:
            if allow_missing:
                continue
            blocked.append(f"`{rid}` (deleted)")
            continue
        if getattr(role, "managed", False) or role.is_default() or getattr(role, "position", 0) >= bot_pos:
            blocked.append(role.mention)
        else:
            roles.append(role)
    if blocked:
        raise UserError(f"I can't manage {', '.join(blocked[:5])} — move those roles below my top role first; nothing was changed")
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
    await db.execute(
        """INSERT INTO staff_audit (guild_id, branch, user_id, actor_id, action, details, created_at)
           VALUES (?,?,?,?,?,?,?)""",
        guild_id, bkey[:MAX_NAME], user_id, actor_id, action[:40], (details or "")[:1000],
        created_at if created_at is not None else now(),
    )
    row = await db.fetchone("SELECT COALESCE(MAX(id), 0) AS n FROM staff_audit WHERE guild_id=?", guild_id)
    return int(row["n"]) if row else 0
