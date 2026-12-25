"""Automatic blacklisted-role sweep and Roblox rank-lock enforcement.

Every second Veil checks authorized servers for members holding unauthorized blacklisted Discord roles
(respecting the existing role-blacklist exceptions, hierarchy and permissions) and for linked Roblox
accounts that were ranked back above their configured rank-lock ceiling. Rank locks are opt-in per
server and use a verified Roblox link; demotion, when Open Cloud is configured for the group, is
journaled before the API call and never silently retried after an uncertain outcome.
"""
from __future__ import annotations

import asyncio
import logging
import time

import discord
from discord.ext import commands, tasks

from core import dashboard_roblox_roles as cloud_api
from core import perms
from core.loops import resilient
from core.roblox import RobloxAPI, parse_id
from core.utils import Colors, Context, UserError, chunk_embeds, is_server_owner, shorten, ts

log = logging.getLogger("veil.ranklock")

SWEEP_INTERVAL = 1.0
MAX_STRIPS_PER_TICK = 5       # bound Discord writes on a busy tick; leftovers run on the next tick
MAX_ENFORCE_PER_TICK = 5
MAX_LOCKS_PER_GUILD = 500
RETRY_COOLDOWN = 60.0         # after a failure or uncertain outcome, back off before checking again
CONFIRMED_COOLDOWN = 10.0


class RankLock(commands.Cog):
    """Blacklisted-role sweep and Roblox rank locks"""
    emoji = "🔒"

    def __init__(self, bot):
        self.bot = bot
        self.api = RobloxAPI(bot)
        self._stripping: set[tuple[int, int]] = set()
        self._enforcing: set[tuple[int, int]] = set()
        self._cooldowns: dict[tuple[int, int], float] = {}
        self._cloud_locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self):
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    @tasks.loop(seconds=SWEEP_INTERVAL)
    @resilient
    async def sweep(self):
        is_auth = getattr(self.bot, "is_authorized", None)
        for guild in list(getattr(self.bot, "guilds", ()) or ()):
            if callable(is_auth) and not is_auth(guild.id):
                continue
            try:
                await self._sweep_blacklisted_roles(guild)
                await self._sweep_rank_locks(guild)
            except Exception:
                log.exception("Rank-lock sweep failed in guild %s", guild.id)

    @sweep.before_loop
    async def _wait_ready(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        await self.bot.db.execute("DELETE FROM roblox_rank_locks WHERE guild_id=?", guild.id)
        for key in [k for k in self._cooldowns if k[0] == guild.id]:
            self._cooldowns.pop(key, None)

    # ------------------------------------------------------------ shared helpers
    def _denied_roles(self, guild, member, cfg: dict, exceptions: dict, roles: list) -> list:
        """Use the Moderation cog's own blacklist rules so the sweep matches its checks exactly."""
        mod = self.bot.get_cog("Moderation")
        if mod is not None and callable(getattr(mod, "_unauthorized_bled_roles", None)):
            return mod._unauthorized_bled_roles(guild, member, cfg, exceptions, roles)
        mid = getattr(member, "id", 0)
        if (perms.is_bot_developer(mid, self.bot) or perms.is_whitelisted_person(mid)
                or mid == getattr(guild, "owner_id", None)
                or mid in cfg.get("authorized", [])
                or any(getattr(r, "id", 0) in cfg.get("authorized", []) for r in getattr(member, "roles", ()))):
            return []
        allowed = exceptions.get(str(mid), [])
        return [r for r in roles if r.id in set(cfg.get("roles", []))
                and (r.id not in allowed or r.id in cfg.get("hard_roles", []))]

    async def _log(self, guild, kind: str, title: str, description: str, fields=()):
        embed = discord.Embed(title=title, description=shorten(description, 4000), color=Colors.caution)
        for name, value in fields:
            embed.add_field(name=name, value=shorten(str(value), 1000), inline=False)
        log.info("RankLock [%s] guild %s: %s · %s", kind, guild.id, title, description)
        logging_cog = self.bot.get_cog("Logging")
        if logging_cog is not None and callable(getattr(logging_cog, "send", None)):
            try:
                await logging_cog.send(guild, kind, embed)
            except Exception:
                log.debug("Could not post rank-lock log card in guild %s", guild.id, exc_info=True)

    # ------------------------------------------------------------ the 1-second sweeps
    async def _sweep_blacklisted_roles(self, guild) -> int:
        me = getattr(guild, "me", None)
        if not me or not getattr(getattr(me, "guild_permissions", None), "manage_roles", False):
            return 0
        sweep_cfg = await self.bot.db.get_config(guild.id, "blacklistsweep")
        if sweep_cfg.get("enabled") is False:
            return 0
        cfg = await self.bot.db.get_config(guild.id, "roleblacklist")
        b_roles = set(cfg.get("roles", []))
        if not b_roles:
            return 0
        exceptions = await self.bot.db.get_config(guild.id, "rbl_role_exceptions")
        if not isinstance(exceptions, dict):
            exceptions = {}
        top_pos = getattr(getattr(me, "top_role", None), "position", 999999)
        stripped = 0
        for member in list(getattr(guild, "members", ()) or ()):
            if stripped >= MAX_STRIPS_PER_TICK:
                break
            key = (guild.id, getattr(member, "id", 0))
            if key in self._stripping:
                continue
            held = [r for r in getattr(member, "roles", ()) or () if getattr(r, "id", 0) in b_roles]
            if not held:
                continue
            to_remove = [r for r in self._denied_roles(guild, member, cfg, exceptions, held)
                         if getattr(r, "position", 0) < top_pos]
            if not to_remove:
                continue
            self._stripping.add(key)
            try:
                await member.remove_roles(*to_remove, reason="Veil: blacklisted role (automatic sweep)")
                stripped += 1
                await self._log(guild, "roles", "🛡️ Blacklisted role removed",
                                f"{getattr(member, 'mention', getattr(member, 'id', '?'))} · automatic sweep",
                                [("Removed", ", ".join(f"`{getattr(r, 'name', r.id)}`" for r in to_remove))])
            except discord.HTTPException:
                pass
            finally:
                self._stripping.discard(key)
        return stripped

    async def _sweep_rank_locks(self, guild) -> int:
        cfg = await self.bot.db.get_config(guild.id, "ranklock")
        if not cfg.get("enabled"):
            return 0
        try:
            group_id = parse_id(str(cfg.get("group_id")), label="group ID")
            role_id = parse_id(str(cfg.get("role_id")), label="role ID")
            locked_rank = int(cfg.get("rank", 0))
        except (UserError, TypeError, ValueError):
            return 0
        rows = await self.bot.db.fetchall("SELECT * FROM roblox_rank_locks WHERE guild_id=?", guild.id)
        if not rows:
            return 0
        enforced = 0
        now = time.monotonic()
        for row in rows:
            if enforced >= MAX_ENFORCE_PER_TICK:
                break
            key = (guild.id, int(row["roblox_id"]))
            if key in self._enforcing or now < self._cooldowns.get(key, 0):
                continue
            self._enforcing.add(key)
            try:
                did = await self._enforce_one(guild, cfg, row, group_id, role_id, locked_rank)
                enforced += int(bool(did))
                self._cooldowns[key] = time.monotonic() + (CONFIRMED_COOLDOWN if did else RETRY_COOLDOWN)
            except Exception:
                log.exception("Rank-lock enforcement failed for guild %s roblox user %s", guild.id, row["roblox_id"])
                self._cooldowns[key] = time.monotonic() + RETRY_COOLDOWN
            finally:
                self._enforcing.discard(key)
        return enforced

    async def _strip_locked_member_roles(self, guild, member, cfg: dict) -> list:
        me = getattr(guild, "me", None)
        if not me or not getattr(getattr(me, "guild_permissions", None), "manage_roles", False):
            return []
        top_pos = getattr(getattr(me, "top_role", None), "position", 999999)
        wanted = {int(r) for r in cfg.get("discord_roles", [])
                  if isinstance(r, int) or (isinstance(r, str) and r.isdigit())}
        blacklist_cfg = await self.bot.db.get_config(guild.id, "roleblacklist")
        exceptions = await self.bot.db.get_config(guild.id, "rbl_role_exceptions")
        if not isinstance(exceptions, dict):
            exceptions = {}
        to_remove = []
        for role in getattr(member, "roles", ()) or ():
            if getattr(role, "position", 0) >= top_pos:
                continue
            if role.id in wanted or role in self._denied_roles(guild, member, blacklist_cfg, exceptions, [role]):
                to_remove.append(role)
        if not to_remove:
            return []
        try:
            await member.remove_roles(*to_remove, reason="Veil: Roblox rank lock enforced")
        except discord.HTTPException:
            return []
        return to_remove

    async def _enforce_one(self, guild, cfg: dict, row: dict, group_id: int, role_id: int, locked_rank: int) -> bool:
        """Check one locked Roblox account; if ranked back above the ceiling, demote and strip roles."""
        roblox_id = int(row["roblox_id"])
        try:
            current = await self.api.rank_in_group(roblox_id, group_id)
        except UserError:
            return False  # rate-limited or transient failure; the cooldown prevents a rapid retry loop
        if not current:
            return False  # no longer in the group
        role = current.get("role") or {}
        rank = role.get("rank")
        if not isinstance(rank, int) or isinstance(rank, bool) or rank <= locked_rank:
            return False

        actions = []
        outcome = "skipped"
        if cfg.get("auto_demote", True) and cloud_api.configured(group_id):
            lock = self._cloud_locks.setdefault(group_id, asyncio.Lock())
            outcome = await cloud_api.enforce_assigned_role(self.bot.db, group_id, roblox_id, role_id, lock=lock)
            if outcome in ("already", "confirmed", "rejected", "unknown"):
                actions.append(f"Open Cloud demote: {outcome}")
            else:
                actions.append("Open Cloud demote unavailable")
        else:
            actions.append("no Open Cloud demote configured")

        member = guild.get_member(int(row["discord_id"]))
        stripped = await self._strip_locked_member_roles(guild, member, cfg) if member is not None else []
        if stripped:
            actions.append(f"removed {len(stripped)} Discord role(s)")
        await self._log(guild, "moderation", "🔒 Rank lock enforced",
                        f"Linked Roblox ID `{roblox_id}` was ranked back to "
                        f"**{shorten(role.get('name', '?'), 80)}** (rank {rank}, ceiling {locked_rank})",
                        [("Actions", " · ".join(actions))])
        return outcome in ("already", "confirmed") or bool(stripped)

    # ------------------------------------------------------------ commands
    @commands.group(invoke_without_command=True)
    @commands.guild_only()
    @is_server_owner()
    async def ranklock(self, ctx: Context):
        """Manage Roblox rank locks and the 1-second blacklisted-role sweep"""
        await ctx.send_help(ctx.command)

    @ranklock.command(name="setup")
    async def ranklock_setup(self, ctx: Context, group_id: str, role_id: str, *discord_roles: discord.Role):
        """Set the Roblox group, locked role and Discord roles to strip

        Example: `.ranklock setup 1234567 987654 @RankRole`
        """
        group = parse_id(group_id, "groups", "communities", label="group ID")
        role = parse_id(role_id, label="Roblox role ID")
        roles = await self.api.group_roles(group)
        match = next((r for r in roles if isinstance(r.get("id"), int) and r["id"] == role), None)
        if not match or not isinstance(match.get("rank"), int):
            raise UserError(f"Roblox group `{group}` has no role with ID `{role}`")
        cfg = await self.bot.db.get_config(ctx.guild.id, "ranklock") or {}
        cfg.update({"enabled": True, "group_id": group, "role_id": role, "rank": match["rank"],
                    "discord_roles": sorted({r.id for r in discord_roles}),
                    "auto_demote": bool(cfg.get("auto_demote", True))})
        await self.bot.db.set_config(ctx.guild.id, "ranklock", cfg)
        cloud = ("Open Cloud demotion ready" if cloud_api.configured(group)
                 else "Open Cloud not configured for this group — Discord-side stripping only")
        await ctx.approve(f"rank lock set to **{shorten(match.get('name', '?'), 80)}** (rank {match['rank']}) in "
                          f"Roblox group `{group}` · {cloud}. Add members with "
                          f"`{ctx.clean_prefix}ranklock add @member`.")

    @ranklock.command(name="on", aliases=["enable"])
    async def ranklock_on(self, ctx: Context):
        """Enable rank-lock enforcement with the saved settings"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "ranklock") or {}
        if not cfg.get("group_id") or not cfg.get("role_id"):
            raise UserError(f"Configure it first with `{ctx.clean_prefix}ranklock setup <group_id> <role_id>`")
        cfg["enabled"] = True
        await self.bot.db.set_config(ctx.guild.id, "ranklock", cfg)
        await ctx.approve("rank-lock enforcement enabled")

    @ranklock.command(name="off", aliases=["disable"])
    async def ranklock_off(self, ctx: Context):
        """Pause rank-lock enforcement without deleting saved settings or locks"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "ranklock") or {}
        cfg["enabled"] = False
        await self.bot.db.set_config(ctx.guild.id, "ranklock", cfg)
        await ctx.approve("rank-lock enforcement disabled")

    @ranklock.command(name="demote")
    async def ranklock_demote(self, ctx: Context, mode: str):
        """Turn automatic Roblox rank demotion on or off

        Use `ranklock demote on` or `ranklock demote off`.
        """
        choice = mode.strip().lower()
        if choice not in ("on", "off", "enable", "disable", "true", "false"):
            raise UserError("Use `ranklock demote on` or `ranklock demote off`")
        enabled = choice in ("on", "enable", "true")
        cfg = await self.bot.db.get_config(ctx.guild.id, "ranklock") or {}
        if enabled and not cloud_api.configured(cfg.get("group_id")):
            raise UserError("Open Cloud is not configured for this group — automatic demotion is unavailable")
        cfg["auto_demote"] = enabled
        await self.bot.db.set_config(ctx.guild.id, "ranklock", cfg)
        await ctx.approve(f"automatic Roblox demotion **{'enabled' if enabled else 'disabled'}**")

    @ranklock.command(name="add", aliases=["lock"])
    async def ranklock_add(self, ctx: Context, member: discord.Member):
        """Rank-lock a member using their verified Roblox link"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "ranklock") or {}
        if not cfg.get("enabled") or not cfg.get("group_id") or not cfg.get("role_id"):
            raise UserError(f"Set up rank locking first with `{ctx.clean_prefix}ranklock setup <group_id> <role_id>`")
        row = await self.bot.db.fetchone("SELECT * FROM roblox_links WHERE user_id=? AND verified=1", member.id)
        if not row:
            raise UserError(f"{member.mention} must link and verify a Roblox account first "
                            f"(`{ctx.clean_prefix}roblox link <username>`)")
        group_id, role_id, locked_rank = int(cfg["group_id"]), int(cfg["role_id"]), int(cfg.get("rank", 0))
        roblox_id = int(row["roblox_id"])
        current = await self.api.rank_in_group(roblox_id, group_id)
        if not current:
            raise UserError(f"**{row['username']}** isn't in Roblox group `{group_id}`")
        rank = (current.get("role") or {}).get("rank")
        if not isinstance(rank, int):
            raise UserError("Roblox didn't return a valid rank for that account")
        existing = await self.bot.db.fetchone(
            "SELECT 1 FROM roblox_rank_locks WHERE guild_id=? AND roblox_id=?", ctx.guild.id, roblox_id)
        if not existing:
            count = (await self.bot.db.fetchone(
                "SELECT COUNT(*) c FROM roblox_rank_locks WHERE guild_id=?", ctx.guild.id))["c"]
            if count >= MAX_LOCKS_PER_GUILD:
                raise UserError("This server has reached the rank-lock limit")
        await self.bot.db.execute(
            "INSERT INTO roblox_rank_locks VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(guild_id, roblox_id) DO UPDATE SET discord_id=excluded.discord_id, "
            "group_id=excluded.group_id, role_id=excluded.role_id, rank=excluded.rank, "
            "created_at=excluded.created_at",
            ctx.guild.id, roblox_id, member.id, group_id, role_id, locked_rank, time.time())
        self._cooldowns.pop((ctx.guild.id, roblox_id), None)
        if rank > locked_rank:
            await self._enforce_one(ctx.guild, cfg, {"roblox_id": roblox_id, "discord_id": member.id},
                                    group_id, role_id, locked_rank)
        await ctx.approve(f"rank-locked {member.mention} (**{row['username']}**, rank {rank}, ceiling {locked_rank})")

    @ranklock.command(name="remove", aliases=["unlock"])
    async def ranklock_remove(self, ctx: Context, member: discord.Member):
        """Remove a member's rank lock"""
        result = await self.bot.db.execute(
            "DELETE FROM roblox_rank_locks WHERE guild_id=? AND discord_id=?", ctx.guild.id, member.id)
        if not getattr(result, "rowcount", 0):
            return await ctx.warn(f"{member.mention} isn't rank-locked")
        await ctx.approve(f"removed the rank lock on {member.mention}")

    @ranklock.command(name="list")
    async def ranklock_list(self, ctx: Context):
        """List rank-locked members in this server"""
        rows = await self.bot.db.fetchall(
            "SELECT discord_id, roblox_id, rank, created_at FROM roblox_rank_locks "
            "WHERE guild_id=? ORDER BY created_at DESC LIMIT ?", ctx.guild.id, MAX_LOCKS_PER_GUILD)
        if not rows:
            return await ctx.neutral("nobody is rank-locked in this server")
        lines = [f"<@{r['discord_id']}> · Roblox `{r['roblox_id']}` · ceiling {r['rank']} · "
                 f"{ts(float(r['created_at'] or 0))}" for r in rows]
        await ctx.paginate(chunk_embeds(f"Rank locks · {len(rows)}", lines, 10))

    @ranklock.command(name="status")
    async def ranklock_status(self, ctx: Context):
        """Show rank-lock and blacklisted-role sweep settings"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "ranklock") or {}
        sweep_cfg = await self.bot.db.get_config(ctx.guild.id, "blacklistsweep") or {}
        count = (await self.bot.db.fetchone(
            "SELECT COUNT(*) c FROM roblox_rank_locks WHERE guild_id=?", ctx.guild.id))["c"]
        group_id = cfg.get("group_id")
        lines = [f"Rank lock: **{'on' if cfg.get('enabled') else 'off'}**",
                 f"Blacklisted-role sweep (every {SWEEP_INTERVAL:g}s): "
                 f"**{'on' if sweep_cfg.get('enabled') is not False else 'off'}**",
                 f"Locked members: **{count}**"]
        if group_id:
            lines.append(f"Roblox group: `{group_id}` · locked role `{cfg.get('role_id')}` (rank {cfg.get('rank', '?')})")
            lines.append(f"Open Cloud demotion: **{'available' if cloud_api.configured(group_id) else 'not configured'}**"
                         f" · auto-demote: **{'on' if cfg.get('auto_demote', True) else 'off'}**")
        await ctx.send(embed=discord.Embed(title="Rank lock status", color=Colors.main, description="\n".join(lines)))

    @commands.command(name="blacklistsweep", aliases=["rblsweep"])
    @commands.guild_only()
    @is_server_owner()
    async def blacklistsweep(self, ctx: Context, mode: str = None):
        """Toggle the 1-second scan that removes unauthorized blacklisted roles

        Omit mode to check whether it is enabled.
        """
        cfg = await self.bot.db.get_config(ctx.guild.id, "blacklistsweep") or {}
        enabled = cfg.get("enabled") is not False
        if mode is None:
            return await ctx.neutral(f"blacklisted-role sweep is **{'on' if enabled else 'off'}** "
                                     f"(checks every {SWEEP_INTERVAL:g}s)")
        choice = mode.strip().lower()
        if choice not in ("on", "off", "enable", "disable", "true", "false"):
            raise UserError("Use `blacklistsweep on` or `blacklistsweep off`")
        cfg["enabled"] = choice in ("on", "enable", "true")
        await self.bot.db.set_config(ctx.guild.id, "blacklistsweep", cfg)
        await ctx.approve(f"blacklisted-role sweep **{'enabled' if cfg['enabled'] else 'disabled'}**")


async def setup(bot):
    await bot.add_cog(RankLock(bot))
