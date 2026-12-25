"""Slash commands for branch-scoped staff management: appoint, promote/demote/suspend, unsuspend, terminate.

Setup is owner/developer-only via `/branch`; day-to-day actions are limited to managers of the target
branch acting below their own rank. Every action is recorded in `staff_audit` and posted to the
configured staff log channel (as well as the modlog case stream), with actor and timestamp.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core import logembeds as fmt
from core import perms
from core import staff as store
from core.loops import resilient
from core.modlog import create_case
from core.utils import Colors, UserError, audit_reason, fmt_duration, now, parse_duration, ts

log = logging.getLogger("veil.staff")

MANAGE_ACTIONS = [
    app_commands.Choice(name="Promote", value="promote"),
    app_commands.Choice(name="Demote", value="demote"),
    app_commands.Choice(name="Suspend", value="suspend"),
]
MANAGER_ACTIONS = [
    app_commands.Choice(name="Add", value="add"),
    app_commands.Choice(name="Remove", value="remove"),
]
ACTIVITY_COLORS = {
    "Appointment": Colors.approve,
    "Promote": Colors.main,
    "Demote": Colors.caution,
    "Suspend": Colors.caution,
    "Unsuspend": Colors.approve,
    "Suspension expired": Colors.approve,
    "Terminate": Colors.error,
}


async def _owner_or_dev(interaction: discord.Interaction) -> bool:
    bot = interaction.client
    if perms.is_bot_developer(interaction.user, bot):
        return True
    guild = interaction.guild
    if guild is not None and interaction.user.id == guild.owner_id:
        return True
    raise app_commands.CheckFailure("Only the server owner or a bot developer can configure branches")


async def _branch_choices(interaction: discord.Interaction, current: str, *, manageable_only: bool = False):
    try:
        bot = interaction.client
        guild = interaction.guild
        if guild is None or getattr(bot, "db", None) is None:
            return []
        cfg = await store.get_config(bot, guild.id)
        actor = interaction.user
        privileged = perms.is_bot_developer(actor, bot) or actor.id == guild.owner_id
        choices = []
        for key, branch in cfg["branches"].items():
            if manageable_only and not privileged:
                if not await store.is_branch_manager(bot, guild, actor, cfg, branch):
                    continue
            label = branch["name"] + (f" · {len(branch['ranks'])} rank(s)" if branch["ranks"] else " · no ranks")
            if current and current.casefold() not in label.casefold() and current.casefold() not in key.casefold():
                continue
            choices.append(app_commands.Choice(name=label[:100], value=key))
        return choices[:25]
    except Exception:
        return []


async def branch_autocomplete(interaction: discord.Interaction, current: str):
    return await _branch_choices(interaction, current)


async def manageable_branch_autocomplete(interaction: discord.Interaction, current: str):
    return await _branch_choices(interaction, current, manageable_only=True)


async def rank_autocomplete(interaction: discord.Interaction, current: str):
    try:
        bot = interaction.client
        guild = interaction.guild
        if guild is None or getattr(bot, "db", None) is None:
            return []
        cfg = await store.get_config(bot, guild.id)
        bkey = getattr(getattr(interaction, "namespace", None), "branch", None)
        found = store.branch_by_key(cfg, bkey or "")
        if found is None:
            return []
        branch = found[1]
        return [app_commands.Choice(name=f"{i + 1}. {r['name']}", value=r["name"])
                for i, r in enumerate(branch["ranks"])
                if not current or current.casefold() in r["name"].casefold()][:25]
    except Exception:
        return []


async def _ephemeral(interaction: discord.Interaction, text: str, *, danger: bool = False,
                     title: str | None = None):
    embed = discord.Embed(title=title, description=text, color=Colors.error if danger else Colors.approve)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
    except discord.HTTPException:
        pass


async def _resolve_branch(bot, guild_id: int, name: str):
    cfg = await store.get_config(bot, guild_id)
    found = store.branch_by_key(cfg, name)
    if found is None:
        raise UserError(f"Branch **{name}** doesn't exist — see `/branch list`")
    return cfg, *found


class Staff(commands.Cog):
    """Manage staff across branches"""

    emoji = "🏢"

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.branch_group = BranchGroup()
        self.branch_group.binding = self
        self.bot.tree.add_command(self.branch_group, override=True)
        if not self.expire_suspensions.is_running():
            self.expire_suspensions.start()

    async def cog_unload(self):
        if self.expire_suspensions.is_running():
            self.expire_suspensions.cancel()
        self.bot.tree.remove_command("branch")

    # ------------------------------------------------------------- global interaction guard
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        bot = self.bot
        if interaction.guild is None:
            await _ephemeral(interaction, "Branch management only works in a server", danger=True)
            return False
        if perms.is_bot_developer(interaction.user, bot):
            return True
        if bot.maintenance is not None:
            await _ephemeral(interaction, "🛠️ The bot is under maintenance right now"
                                  + (f": **{bot.maintenance}**" if bot.maintenance else "") + ".", danger=True)
            return False
        channel = interaction.guild.get_channel(interaction.channel_id) if interaction.channel_id else None
        probe = SimpleNamespace(bot=bot, guild=interaction.guild, author=interaction.user,
                                channel=channel, command=getattr(interaction, "command", None))
        if bot.private_mode and not await bot.is_trusted(probe):
            return False
        if not bot.is_authorized(interaction.guild.id):
            return False
        settings = await bot.db.get_config(interaction.guild.id, "settings")
        owner = interaction.user.id == interaction.guild.owner_id
        if not owner and (interaction.channel_id in settings.get("ignored_channels", [])
                          or interaction.user.id in settings.get("ignored_users", [])):
            return False
        allowed_channels = settings.get("bot_channels", [])
        if settings.get("staff_only") or (allowed_channels and interaction.channel_id not in allowed_channels):
            if not await bot.is_staff_member(probe):
                await _ephemeral(interaction, "Commands in this server are currently restricted to staff", danger=True)
                return False
        cmd_name = getattr(getattr(interaction, "command", None), "name", "")
        if cmd_name in bot.killswitch or cmd_name in settings.get("disabled", []):
            await _ephemeral(interaction, f"`/{cmd_name}` has been temporarily disabled", danger=True)
            return False
        return True

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        original = getattr(error, "original", error)
        if isinstance(original, app_commands.CheckFailure):
            text = str(original) or "You can't use this command"
        elif isinstance(original, UserError):
            text = str(original)
        elif isinstance(original, discord.HTTPException):
            log.warning("Staff slash command failed: %s", original, exc_info=True)
            text = "Discord rejected that role change — check my permissions and role positions"
        else:
            log.exception("Staff slash command failed")
            text = "Something went wrong while running that command"
        if not interaction.response.is_done():
            await _ephemeral(interaction, text, danger=True)
        else:
            try:
                await interaction.followup.send(embed=discord.Embed(description=text, color=Colors.error),
                                                ephemeral=True)
            except discord.HTTPException:
                pass


    # ------------------------------------------------------------- config resolution
    async def _branch(self, guild_id: int, name: str):
        return await _resolve_branch(self.bot, guild_id, name)

    # ------------------------------------------------------------- audit trail
    async def _audit(self, guild: discord.Guild, bkey: str, branch_name: str, target, actor,
                     action: str, details: str, *, reason: str | None = None,
                     fields: tuple = (), extra_ids: tuple = ()) -> None:
        cfg = await store.get_config(self.bot, guild.id)
        entry = await store.audit_action(self.bot.db, guild.id, bkey, target.id, actor.id, action,
                                         f"{details} | Reason: {reason or 'None'}" if details else (reason or ""))
        embed = fmt.field_card(ACTIVITY_COLORS.get(action, Colors.main), f"Staff {action}",
                               subject=target,
                               fields=[("Branch", branch_name, True),
                                       ("Moderator", getattr(actor, "mention", str(actor)), True),
                                       *((label, value, inline) for label, value, inline in fields)],
                               details=[("Reason", reason)] if reason else (),
                               ids=[("User ID", target.id), ("Moderator ID", actor.id),
                                    ("Audit #", entry), *extra_ids])
        try:
            await create_case(self.bot, guild, f"staff {action.lower()}", target, actor, reason)
        except Exception:
            log.debug("Couldn't write modlog case for staff action", exc_info=True)
        destinations = []
        channel = guild.get_channel(cfg.get("log_channel_id") or 0)
        if channel is not None:
            destinations.append(channel)
        get_cog = getattr(self.bot, "get_cog", None)
        logging_cog = get_cog("Logging") if get_cog else None
        if logging_cog is not None:
            try:
                routed = await logging_cog.route(guild, "commands")
                if routed is not None and routed not in destinations:
                    destinations.append(routed)
            except Exception:
                pass
        for dest in destinations:
            try:
                await dest.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.debug("Couldn't post staff audit card to %s", getattr(dest, "id", None))

    @staticmethod
    async def _apply_roles(member, *, add=(), remove=(), actor, action: str, reason: str | None):
        add = list(dict.fromkeys(r for r in add if r.id not in {x.id for x in remove}))
        remove = list(dict.fromkeys(remove))
        audit = audit_reason(actor, reason, action=action)
        if remove:
            await member.remove_roles(*remove, reason=audit)
        if add:
            await member.add_roles(*add, reason=audit)

    @staticmethod
    def _reason_note(reason: str | None) -> str:
        return f" Reason: {reason}" if reason else ""

    # ------------------------------------------------------------- staff actions
    @app_commands.command(name="appoint", description="Hire a user into a branch and give them its ranks")
    @app_commands.autocomplete(branch=manageable_branch_autocomplete, rank=rank_autocomplete)
    @app_commands.describe(branch="Branch to hire into", user="Member to appoint",
                           rank="Starting rank (defaults to the entry rank)", reason="Audit reason")
    async def appoint(self, interaction: discord.Interaction, branch: str, user: discord.Member,
                      rank: str | None = None, reason: str | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await self._branch(guild.id, branch)
        await store.authorize_action(self.bot, guild, interaction.user, user, cfg, bkey, branch_cfg,
                                     "appoint", require_target_in_branch=False)
        if store.rank_of(branch_cfg, user) is not None:
            raise UserError(f"{user.mention} is already in **{branch_cfg['name']}** — use `/manage` to change their rank")
        if await store.get_suspension(self.bot.db, guild.id, user.id, bkey):
            raise UserError(f"{user.mention} is suspended from **{branch_cfg['name']}** — use `/unsuspend` first")
        if rank is None:
            idx = 0
        else:
            found = store.rank_by_name(branch_cfg, rank)
            if found is None:
                raise UserError(f"Rank **{rank}** doesn't exist in **{branch_cfg['name']}**")
            idx = found[0]
        role_ids = store.roles_for_rank(branch_cfg, idx)
        roles = store.assignable_roles(guild, role_ids)
        if not roles:
            raise UserError(f"No manageable roles are configured for **{branch_cfg['name']}**")
        await self._apply_roles(user, add=roles, actor=interaction.user, action="staff appoint", reason=reason)
        rank_name = branch_cfg["ranks"][idx]["name"]
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, "Appointment",
                          f"Rank: {rank_name} · Roles: {', '.join(r.name for r in roles)}", reason=reason,
                          fields=[("Rank", rank_name, True), ("Roles Granted", ", ".join(r.mention for r in roles), False)])
        await _ephemeral(interaction,
                              f"Appointed {user.mention} to **{rank_name}** in **{branch_cfg['name']}**"
                              + self._reason_note(reason))

    @app_commands.command(name="manage", description="Promote, demote or suspend a member in a branch")
    @app_commands.autocomplete(branch=manageable_branch_autocomplete)
    @app_commands.choices(action=MANAGE_ACTIONS)
    @app_commands.describe(branch="Branch of the member", user="Member to manage",
                           action="Promote, demote or suspend", duration="Suspension length, e.g. 1h or 7d",
                           reason="Audit reason")
    async def manage(self, interaction: discord.Interaction, branch: str, user: discord.Member,
                     action: app_commands.Choice[str], duration: str | None = None,
                     reason: str | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await self._branch(guild.id, branch)
        verb = action.value
        if verb == "suspend":
            if not duration:
                raise UserError("Give a suspension duration, e.g. `1h`, `24h` or `7d`")
            return await self._suspend(interaction, cfg, bkey, branch_cfg, user, duration, reason)

        await store.authorize_action(self.bot, guild, interaction.user, user, cfg, bkey, branch_cfg, verb)
        current = store.rank_of(branch_cfg, user)
        if current is None:
            raise UserError(f"{user.mention} isn't in **{branch_cfg['name']}**")
        target_idx = current + 1 if verb == "promote" else current - 1
        ranks = branch_cfg["ranks"]
        if not (0 <= target_idx < len(ranks)):
            edge = "highest" if verb == "promote" else "lowest"
            raise UserError(f"{user.mention} is already at the {edge} rank of **{branch_cfg['name']}**")
        old_ids = set(store.roles_for_rank(branch_cfg, current))
        new_ids = set(store.roles_for_rank(branch_cfg, target_idx))
        to_add = store.assignable_roles(guild, sorted(new_ids - old_ids))
        to_remove = store.assignable_roles(guild, sorted(old_ids - new_ids))
        actor_rank = store.rank_of(branch_cfg, interaction.user)
        if actor_rank is not None and target_idx >= actor_rank:
            raise UserError("You can't move someone to a rank at or above your own level")
        await self._apply_roles(user, add=to_add, remove=to_remove, actor=interaction.user,
                                action=f"staff {verb}", reason=reason)
        rank_name = ranks[target_idx]["name"]
        title = "Promote" if verb == "promote" else "Demote"
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, title,
                          f"Rank: {ranks[current]['name']} → {rank_name}", reason=reason,
                          fields=[("New Rank", rank_name, True)])
        await _ephemeral(interaction,
                              f"{title}d {user.mention} to **{rank_name}** in **{branch_cfg['name']}**"
                              + self._reason_note(reason))

    async def _suspend(self, interaction: discord.Interaction, cfg: dict, bkey: str, branch_cfg: dict,
                       user: discord.Member, duration: str, reason: str | None):
        guild = interaction.guild
        await store.authorize_action(self.bot, guild, interaction.user, user, cfg, bkey, branch_cfg, "suspend")
        if await store.get_suspension(self.bot.db, guild.id, user.id, bkey):
            raise UserError(f"{user.mention} is already suspended from **{branch_cfg['name']}**")
        span = parse_duration(duration)
        expires_at = now() + span.total_seconds()
        suspended_id = store.default_suspended_role(cfg, branch_cfg)
        if suspended_id is None:
            raise UserError("No Suspended role is configured — set one with `/branch log suspended_role:@Suspended` "
                            "or `/branch settings suspended_role:@Suspended`")
        suspended_role = guild.get_role(suspended_id)
        if suspended_role is None:
            raise UserError("The configured Suspended role no longer exists in this server")
        suspended_role = store.assignable_roles(guild, [suspended_id])[0]
        branch_roles = store.assignable_roles(guild, store.role_ids_of(branch_cfg))
        held = {r.id for r in getattr(user, "roles", [])}
        to_remove = [r for r in branch_roles if r.id in held]
        if not to_remove:
            raise UserError(f"{user.mention} has no **{branch_cfg['name']}** staff roles to remove")
        snapshot = sorted({r.id for r in getattr(user, "roles", [])
                           if not r.is_default() and not r.managed})
        await self._apply_roles(user, add=[suspended_role], remove=to_remove, actor=interaction.user,
                                action="staff suspend", reason=reason)
        await store.record_suspension(self.bot.db, guild.id, user.id, bkey, snapshot,
                                      interaction.user.id, reason, expires_at)
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, "Suspend",
                          f"Duration: {fmt_duration(span.total_seconds())} · Until {ts(expires_at)}",
                          reason=reason,
                          fields=[("Until", ts(expires_at), True), ("Roles Saved", str(len(snapshot)), True)])
        await _ephemeral(interaction,
                              f"Suspended {user.mention} from **{branch_cfg['name']}** for "
                              f"**{fmt_duration(span.total_seconds())}** (until {ts(expires_at)})"
                              + self._reason_note(reason))

    @app_commands.command(name="unsuspend", description="Restore a suspended member's branch roles")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.describe(user="Suspended user", branch="Branch to unsuspend (all active if omitted)",
                           reason="Audit reason")
    async def unsuspend(self, interaction: discord.Interaction, user: discord.User,
                        branch: str | None = None, reason: str | None = None):
        guild = interaction.guild
        cfg = await store.get_config(self.bot, guild.id)
        rows = await store.active_suspensions(self.bot.db, guild.id, user.id)
        if branch is not None:
            found = store.branch_by_key(cfg, branch)
            if found is None:
                raise UserError(f"Branch **{branch}** doesn't exist")
            bkey, branch_cfg = found
            rows = [r for r in rows if r["branch"] == bkey]
            if not rows:
                raise UserError(f"{user.mention} has no active suspension in **{branch_cfg['name']}**")
        elif not rows:
            raise UserError(f"{user.mention} has no active suspensions in this server")
        member = guild.get_member(user.id)
        for row in rows:
            bkey = row["branch"]
            branch_cfg = cfg["branches"].get(bkey)
            if branch_cfg is None:
                await store.delete_suspension(self.bot.db, guild.id, user.id, bkey)
                continue
            if member is not None:
                await store.authorize_action(self.bot, guild, interaction.user, member, cfg, bkey, branch_cfg,
                                             "unsuspend", require_target_in_branch=False)
            else:
                from core.utils import check_target
                check_target(interaction, user, "unsuspend")
                if not await store.is_branch_manager(self.bot, guild, interaction.user, cfg, branch_cfg):
                    raise UserError(f"Only managers of **{branch_cfg['name']}** can unsuspend there")
            await self._restore_suspension(guild, cfg, branch_cfg, user, member, row,
                                           interaction.user, "Unsuspend", reason=reason)
        names = ", ".join(f"**{cfg['branches'][r['branch']]['name']}**" for r in rows if r["branch"] in cfg["branches"])
        await _ephemeral(interaction, f"Unsuspended {user.mention} from {names}"
                              + self._reason_note(reason))

    async def _restore_suspension(self, guild: discord.Guild, cfg: dict, branch_cfg: dict,
                                  user, member, row: dict, actor, action: str,
                                  *, reason: str | None = None, automatic: bool = False) -> None:
        bkey = row["branch"]
        try:
            saved_ids = json.loads(row["role_ids"] or "[]")
        except (TypeError, ValueError):
            saved_ids = []
        suspended_id = store.default_suspended_role(cfg, branch_cfg)
        if member is not None:
            held = {r.id for r in getattr(member, "roles", [])}
            to_remove = store.assignable_roles(guild, [suspended_id]) if suspended_id and suspended_id in held else []
            # Also remove a stale per-branch suspended role if the config changed mid-suspension.
            if branch_cfg.get("suspended_role_id") and branch_cfg["suspended_role_id"] in held:
                to_remove += store.assignable_roles(guild, [branch_cfg["suspended_role_id"]])
            valid = {r.id for r in store.assignable_roles(guild, saved_ids)}
            to_add = [r for r in (guild.get_role(rid) for rid in dict.fromkeys(saved_ids)) if r and r.id in valid]
            await self._apply_roles(member, add=to_add, remove=to_remove,
                                    actor=actor, action="staff restore", reason=reason or ("Suspension expired" if automatic else None))
        await store.delete_suspension(self.bot.db, guild.id, user.id, bkey)
        await self._audit(guild, bkey, branch_cfg["name"], user, actor, action,
                          f"Roles restored: {len(saved_ids)}" + (" (member had left)" if member is None else ""),
                          reason=reason or ("Suspension expired" if automatic else None))

    @app_commands.command(name="terminate", description="Remove a user from one branch only")
    @app_commands.autocomplete(branch=manageable_branch_autocomplete)
    @app_commands.describe(branch="Branch to remove the user from", user="Member to terminate",
                           reason="Audit reason")
    async def terminate(self, interaction: discord.Interaction, branch: str, user: discord.Member,
                        reason: str | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await self._branch(guild.id, branch)
        await store.authorize_action(self.bot, guild, interaction.user, user, cfg, bkey, branch_cfg, "terminate")
        held = {r.id for r in getattr(user, "roles", [])}
        to_remove = [r for r in store.assignable_roles(guild, store.role_ids_of(branch_cfg)) if r.id in held]
        if not to_remove:
            raise UserError(f"{user.mention} has no **{branch_cfg['name']}** staff roles to remove")
        await self._apply_roles(user, remove=to_remove, actor=interaction.user,
                                action="staff terminate", reason=reason)
        suspension = await store.get_suspension(self.bot.db, guild.id, user.id, bkey)
        if suspension:
            await store.delete_suspension(self.bot.db, guild.id, user.id, bkey)
            remaining = await store.active_suspensions(self.bot.db, guild.id, user.id)
            if not remaining:
                sid = store.default_suspended_role(cfg, branch_cfg)
                if sid and sid in held:
                    try:
                        role = guild.get_role(sid)
                        if role and role in store.assignable_roles(guild, [sid]):
                            await user.remove_roles(role, reason=audit_reason(interaction.user, reason, action="staff terminate"))
                    except discord.HTTPException:
                        pass
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, "Terminate",
                          f"Roles removed: {', '.join(r.name for r in to_remove)}", reason=reason)
        await _ephemeral(interaction,
                              f"Removed {user.mention} from **{branch_cfg['name']}**"
                              + self._reason_note(reason))

    # ------------------------------------------------------------- automatic expiry
    @tasks.loop(minutes=1)
    @resilient
    async def expire_suspensions(self):
        db = getattr(self.bot, "db", None)
        if db is None:
            return
        due = await store.due_suspensions(db)
        for row in due:
            guild = self.bot.get_guild(row["guild_id"])
            if guild is None:
                continue
            cfg = await store.get_config(self.bot, guild.id)
            bkey = row["branch"]
            branch_cfg = cfg["branches"].get(bkey)
            user = self.bot.get_user(row["user_id"]) or discord.Object(id=row["user_id"])
            actor = self.bot.user or discord.Object(id=0)
            if branch_cfg is None:
                await store.delete_suspension(db, guild.id, row["user_id"], bkey)
                continue
            member = guild.get_member(row["user_id"])
            try:
                await self._restore_suspension(guild, cfg, branch_cfg, user, member, row, actor,
                                               "Suspension expired", automatic=True)
            except discord.HTTPException:
                log.debug("Retrying expired suspension for %s in %s", row["user_id"], guild.id)

    @expire_suspensions.before_loop
    async def _before_expire(self):
        await self.bot.wait_until_ready()

class BranchGroup(app_commands.Group, name="branch",
                  description="Configure staff branches, ranks and managers"):
    """Staff branch setup commands"""

    @app_commands.command(name="create", description="Create a staff branch")
    @app_commands.check(_owner_or_dev)
    @app_commands.describe(name="Branch name", suspended_role="Default Suspended role for this server",
                           log_channel="Channel where staff actions are logged")
    async def branch_create(self, interaction: discord.Interaction, name: str,
                            suspended_role: discord.Role | None = None,
                            log_channel: discord.TextChannel | None = None):
        guild = interaction.guild
        cfg = await store.get_config(interaction.client, guild.id)
        bkey = store.clean_branch_key(name)
        if not bkey:
            raise UserError("Give a valid branch name")
        if len(cfg["branches"]) >= store.MAX_BRANCHES:
            raise UserError(f"This server has reached the {store.MAX_BRANCHES}-branch limit")
        if bkey in cfg["branches"]:
            raise UserError(f"Branch **{name}** already exists")
        cfg["branches"][bkey] = {"name": name.strip()[:store.MAX_NAME], "ranks": [], "cumulative": True,
                                 "manager_rank": None, "manager_roles": [], "manager_users": [],
                                 "suspended_role_id": None}
        if suspended_role is not None:
            store.assignable_roles(guild, [suspended_role.id])
            cfg["suspended_role_id"] = suspended_role.id
        if log_channel is not None:
            cfg["log_channel_id"] = log_channel.id
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction,
                         f"Created branch **{cfg['branches'][bkey]['name']}**. "
                         "Add ranks with `/branch rankadd <branch> <name> <role>`.")

    @app_commands.command(name="delete", description="Delete a branch configuration")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_owner_or_dev)
    @app_commands.describe(branch="Branch to delete", confirm="Type True to confirm deletion")
    async def branch_delete(self, interaction: discord.Interaction, branch: str, confirm: bool = False):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        if not confirm:
            raise UserError(f"Pass `confirm: True` to delete branch **{branch_cfg['name']}**")
        del cfg["branches"][bkey]
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction, f"Deleted branch **{branch_cfg['name']}**")

    @app_commands.command(name="rankadd", description="Add a rank mapped to an existing Discord role")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_owner_or_dev)
    @app_commands.describe(branch="Branch", name="Rank name", role="Existing Discord role for this rank",
                           position="1-based position in the ladder (defaults to highest)")
    async def branch_rankadd(self, interaction: discord.Interaction, branch: str, name: str,
                             role: discord.Role, position: int | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        ranks = branch_cfg["ranks"]
        if len(ranks) >= store.MAX_RANKS:
            raise UserError(f"A branch can have at most {store.MAX_RANKS} ranks")
        if position is not None and not (1 <= position <= len(ranks) + 1):
            raise UserError(f"Position must be between 1 and {len(ranks) + 1}")
        store.assignable_roles(guild, [role.id])
        if role.is_default() or role.managed:
            raise UserError(f"{role.mention} can't be used as a staff rank")
        used = {r["role_id"] for b in cfg["branches"].values() for r in b["ranks"]}
        if role.id in used:
            raise UserError(f"{role.mention} is already mapped to a rank in another branch")
        entry = {"name": name.strip()[:store.MAX_NAME], "role_id": role.id}
        idx = (position - 1) if position is not None else len(ranks)
        ranks.insert(idx, entry)
        if branch_cfg["manager_rank"] is not None and idx <= branch_cfg["manager_rank"]:
            branch_cfg["manager_rank"] += 1
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction,
                         f"Added rank **{entry['name']}** ({role.mention}) at position {idx + 1} "
                         f"in **{branch_cfg['name']}**.")

    @app_commands.command(name="rankremove", description="Remove a rank from a branch")
    @app_commands.autocomplete(branch=branch_autocomplete, rank=rank_autocomplete)
    @app_commands.check(_owner_or_dev)
    @app_commands.describe(branch="Branch", rank="Rank to remove")
    async def branch_rankremove(self, interaction: discord.Interaction, branch: str, rank: str):
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, interaction.guild.id, branch)
        found = store.rank_by_name(branch_cfg, rank)
        if found is None:
            raise UserError(f"Rank **{rank}** doesn't exist in **{branch_cfg['name']}**")
        idx, removed = found
        branch_cfg["ranks"].pop(idx)
        if branch_cfg["manager_rank"] is not None:
            branch_cfg["manager_rank"] = min(branch_cfg["manager_rank"], max(len(branch_cfg["ranks"]) - 1, 0))
        await store.save_config(interaction.client, interaction.guild.id, cfg)
        await _ephemeral(interaction, f"Removed rank **{removed['name']}** from **{branch_cfg['name']}**")

    @app_commands.command(name="settings", description="Set a branch's manager rank, Suspended role or ladder mode")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_owner_or_dev)
    @app_commands.describe(branch="Branch", manager_rank="1-based minimum rank allowed to manage this branch",
                           suspended_role="Suspended role for this branch only",
                           cumulative="Give all lower ranks as well when appointing/promoting")
    async def branch_settings(self, interaction: discord.Interaction, branch: str,
                              manager_rank: int | None = None, suspended_role: discord.Role | None = None,
                              cumulative: bool | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        changes = []
        if manager_rank is not None:
            n = len(branch_cfg["ranks"])
            if not n or not (1 <= manager_rank <= n):
                raise UserError(f"manager_rank must be between 1 and {max(n, 1)}")
            branch_cfg["manager_rank"] = manager_rank - 1
            changes.append(f"manager rank = **{branch_cfg['ranks'][manager_rank - 1]['name']}**")
        if suspended_role is not None:
            store.assignable_roles(guild, [suspended_role.id])
            branch_cfg["suspended_role_id"] = suspended_role.id
            changes.append(f"Suspended role = {suspended_role.mention}")
        if cumulative is not None:
            branch_cfg["cumulative"] = cumulative
            changes.append(f"cumulative ranks = **{'on' if cumulative else 'off'}**")
        if not changes:
            raise UserError("Give at least one setting to change")
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction, f"Updated **{branch_cfg['name']}**: " + ", ".join(changes))

    @app_commands.command(name="manager", description="Add or remove an extra manager role or user for a branch")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.choices(action=MANAGER_ACTIONS)
    @app_commands.check(_owner_or_dev)
    @app_commands.describe(branch="Branch", action="Add or remove", role="Manager role", user="Manager member")
    async def branch_manager(self, interaction: discord.Interaction, branch: str,
                             action: app_commands.Choice[str],
                             role: discord.Role | None = None, user: discord.Member | None = None):
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, interaction.guild.id, branch)
        if (role is None) == (user is None):
            raise UserError("Give exactly one of `role` or `user`")
        bucket = "manager_roles" if role is not None else "manager_users"
        value = role.id if role is not None else user.id
        current = branch_cfg[bucket]
        if action.value == "add":
            if value in current:
                raise UserError("That manager is already configured")
            if len(current) >= 50:
                raise UserError(f"This branch has reached its {bucket} limit")
            current.append(value)
        else:
            if value not in current:
                raise UserError("That manager isn't configured")
            current.remove(value)
        branch_cfg[bucket] = sorted(current)
        await store.save_config(interaction.client, interaction.guild.id, cfg)
        label = role.mention if role is not None else user.mention
        await _ephemeral(interaction,
                         f"{'Added' if action.value == 'add' else 'Removed'} {label} "
                         f"as a manager of **{branch_cfg['name']}**")

    @app_commands.command(name="log", description="Set the staff audit channel and default Suspended role")
    @app_commands.check(_owner_or_dev)
    @app_commands.describe(channel="Channel for staff action cards (omit to keep)",
                           suspended_role="Default Suspended role (omit to keep)")
    async def branch_log(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None,
                         suspended_role: discord.Role | None = None):
        guild = interaction.guild
        cfg = await store.get_config(interaction.client, guild.id)
        changes = []
        if channel is not None:
            cfg["log_channel_id"] = channel.id
            changes.append(f"staff log = {channel.mention}")
        if suspended_role is not None:
            store.assignable_roles(guild, [suspended_role.id])
            cfg["suspended_role_id"] = suspended_role.id
            changes.append(f"Suspended role = {suspended_role.mention}")
        if not changes:
            cfg["log_channel_id"] = None
            changes.append("staff log cleared")
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction, "Updated staff settings: " + ", ".join(changes))

    @app_commands.command(name="list", description="List branches, their ranks, managers and Suspended role")
    @app_commands.check(_owner_or_dev)
    async def branch_list(self, interaction: discord.Interaction):
        guild = interaction.guild
        cfg = await store.get_config(interaction.client, guild.id)
        log_ch = guild.get_channel(cfg["log_channel_id"] or 0)
        sus = guild.get_role(cfg["suspended_role_id"] or 0)
        lines = [f"**Staff log:** {log_ch.mention if log_ch else 'not set'} · "
                 f"**Default Suspended role:** {sus.mention if sus else 'not set'}", ""]
        if not cfg["branches"]:
            lines.append("No branches yet — create one with `/branch create <name>`.")
        for bkey, b in cfg["branches"].items():
            mr = b["ranks"][store.manager_rank_index(b)]["name"] if b["ranks"] else "—"
            bsus = guild.get_role(b["suspended_role_id"] or 0)
            lines.append(f"**{b['name']}** (`{bkey}`) · manager rank: **{mr}** · "
                         f"Suspended: {bsus.mention if bsus else sus.mention if sus else 'not set'}")
            if b["ranks"]:
                lines.append("  " + " → ".join(r["name"] for r in b["ranks"]))
            else:
                lines.append("  _no ranks configured_")
        body = "\n".join(lines)
        if len(body) > 4000:
            body = body[:3990] + "\n…"
        await _ephemeral(interaction, body, title="Staff branches")

    @app_commands.command(name="staff", description="Show a branch's current ranks and suspensions")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_owner_or_dev)
    async def branch_staff(self, interaction: discord.Interaction, branch: str):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        lines = []
        for idx, rank in enumerate(branch_cfg["ranks"]):
            role = guild.get_role(rank["role_id"])
            holders = sorted(getattr(role, "members", []), key=lambda m: m.display_name.casefold()) if role else []
            lines.append(f"**{idx + 1}. {rank['name']}**" + (f" ({role.mention})" if role else " _(role missing)_"))
            lines.extend(f"  • {m.mention}" for m in holders[:40])
            if len(holders) > 40:
                lines.append(f"  …and {len(holders) - 40} more")
        suspended = await interaction.client.db.fetchall(
            "SELECT user_id, expires_at FROM staff_suspensions WHERE guild_id=? AND branch=? ORDER BY expires_at",
            guild.id, bkey,
        )
        if suspended:
            lines.append("", "**Suspended**")
            lines.extend(f"  • <@{r['user_id']}> until {ts(r['expires_at'])}" for r in suspended[:40])
        body = "\n".join(lines) or "No ranks configured."
        if len(body) > 4000:
            body = body[:3990] + "\n…"
        await _ephemeral(interaction, body, title=f"Staff · {branch_cfg['name']}")


async def setup(bot):
    await bot.add_cog(Staff(bot))
