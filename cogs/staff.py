"""Slash commands for branch-scoped staff management.

`/appoint`, `/staff` (promote/demote/suspend), `/unsuspend` and `/terminate` are the day-to-day
commands; `/branch` and `/setup` are owner/developer-only configuration. Authorization uses the
hardcoded HR management role hierarchy in core/staff.py. Every action is recorded in `staff_audit`
and posted to the HR leadership+ log channel and the branch's log channel with actor and timestamp.
"""
from __future__ import annotations

import json
import logging
import re
from types import SimpleNamespace

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core import logembeds as fmt
from core import perms
from core import staff as store
from core.command_access import roles_allow_command
from core.loops import resilient
from core.modlog import create_case
from core.utils import Colors, OwnedView, UserError, audit_reason, check_target, fmt_duration, now, parse_duration, ts

log = logging.getLogger("veil.staff")

STAFF_ACTIONS = [
    app_commands.Choice(name="Promote", value="promote"),
    app_commands.Choice(name="Demote", value="demote"),
    app_commands.Choice(name="Suspend", value="suspend"),
]
MANAGER_ACTIONS = [
    app_commands.Choice(name="Add", value="add"),
    app_commands.Choice(name="Remove", value="remove"),
]
ACCESS_ACTIONS = [
    app_commands.Choice(name="Add", value="add"),
    app_commands.Choice(name="Remove", value="remove"),
    app_commands.Choice(name="List", value="list"),
]
USER_ID_RE = re.compile(r"(?:<@!?([0-9]{3,25})>|([0-9]{3,25}))")
ACTIVITY_COLORS = {
    "Appointment": Colors.approve,
    "Promote": Colors.main,
    "Demote": Colors.caution,
    "Suspend": Colors.caution,
    "Unsuspend": Colors.approve,
    "Suspension expired": Colors.approve,
    "Terminate": Colors.error,
}
DEMOTION_NOTE = "Staff must still submit their own demotion logs manually"


async def _owner_or_dev(interaction: discord.Interaction) -> bool:
    bot = interaction.client
    if perms.is_bot_developer(interaction.user, bot):
        return True
    guild = interaction.guild
    if guild is not None and interaction.user.id == guild.owner_id:
        return True
    raise app_commands.CheckFailure("Only the server owner or a bot developer can use this command")


async def _setup_admin(interaction: discord.Interaction) -> bool:
    """Owner, bot developer, or a user explicitly granted full staff-system control."""
    bot = interaction.client
    if perms.is_bot_developer(interaction.user, bot):
        return True
    guild = interaction.guild
    if guild is not None and interaction.user.id == guild.owner_id:
        return True
    if await store.is_full_access(bot, guild, interaction.user):
        return True
    raise app_commands.CheckFailure("Only the server owner, a bot developer or someone with full staff access can configure branches")


async def _branch_choices(interaction: discord.Interaction, current: str, *, manageable_only: bool = False):
    try:
        bot = interaction.client
        guild = interaction.guild
        if guild is None or getattr(bot, "db", None) is None:
            return []
        cfg = await store.get_config(bot, guild.id)
        actor = interaction.user
        choices = []
        for key, branch in cfg["branches"].items():
            if manageable_only and not await store.can_use_staff_commands(bot, guild, actor, branch):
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


def parse_user_id(text: str | None) -> int | None:
    """Accept a pasted Discord user ID or a mention, returning the numeric ID."""
    if text is None:
        return None
    match = USER_ID_RE.fullmatch(str(text).strip())
    if not match:
        return None
    uid = int(match.group(1) or match.group(2))
    return uid if 0 < uid < 2**64 else None


async def member_autocomplete(interaction: discord.Interaction, current: str):
    """Offer server members (picking inserts their ID); pasted IDs also work."""
    try:
        guild = interaction.guild
        if guild is None:
            return []
        members = list(getattr(guild, "members", None) or [])
        needle = (current or "").casefold()
        choices = []
        for m in members:
            name = getattr(m, "display_name", None) or getattr(m, "name", str(m.id))
            if needle and needle not in name.casefold() and needle not in str(m.id):
                continue
            choices.append(app_commands.Choice(name=f"{name[:60]} · {m.id}", value=str(m.id)))
            if len(choices) >= 25:
                break
        if needle.isdigit() and not any(c.value == needle for c in choices):
            choices.append(app_commands.Choice(name=f"User ID {needle}", value=needle))
        return choices[:25]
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


def _command_names(command) -> tuple[str, set[str]]:
    """The full name (``branch create``) and every group name above it (``branch``), matching prefix commands."""
    if command is None:
        return "", set()
    qualified = getattr(command, "qualified_name", None) or getattr(command, "name", "")
    names = {qualified}
    parent = getattr(command, "parent", None)
    while parent is not None:
        names.add(parent.name)
        parent = getattr(parent, "parent", None)
    return qualified, names


def _restriction_view(command):
    """Shape an app command like a prefix command for roles_allow_command: its own name plus its groups'."""
    chain = []
    parent = getattr(command, "parent", None)
    while parent is not None:
        chain.append(SimpleNamespace(qualified_name=parent.qualified_name))
        parent = getattr(parent, "parent", None)
    return SimpleNamespace(qualified_name=getattr(command, "qualified_name", None) or command.name, parents=chain)


class Staff(commands.Cog):
    """Manage staff across branches"""

    emoji = "🏢"

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.branch_group = BranchGroup()
        self.branch_group.binding = self
        self.bot.tree.add_command(self.branch_group, override=True)
        self.setup_group = SetupGroup()
        self.setup_group.binding = self
        self.bot.tree.add_command(self.setup_group, override=True)
        if not self.expire_suspensions.is_running():
            self.expire_suspensions.start()

    async def cog_unload(self):
        if self.expire_suspensions.is_running():
            self.expire_suspensions.cancel()
        self.bot.tree.remove_command("branch")
        self.bot.tree.remove_command("setup")

    # ------------------------------------------------------------- global interaction guard
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        bot = self.bot
        if interaction.guild is None:
            await _ephemeral(interaction, "Staff commands only work in a server", danger=True)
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
        command = getattr(interaction, "command", None)
        qualified, names = _command_names(command)
        if names & (set(bot.killswitch) | set(settings.get("disabled", []))):
            await _ephemeral(interaction, f"`/{qualified}` has been temporarily disabled", danger=True)
            return False
        # Per-server role restrictions apply to slash commands too, the same as prefix commands: every restriction
        # on the command or its group must match one of the member's roles. The server owner bypasses them.
        if command is not None and interaction.user.id != interaction.guild.owner_id:
            restrictions = await bot.db.get_config(interaction.guild.id, "command_restrictions")
            role_ids = {str(r.id) for r in getattr(interaction.user, "roles", [])}
            if not roles_allow_command(_restriction_view(command), role_ids, restrictions):
                await _ephemeral(interaction, f"`/{qualified}` is restricted to specific roles", danger=True)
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

    # ------------------------------------------------------------- role preflight & mutation
    @staticmethod
    def _preflight(guild, *, add_ids=(), remove_ids=(), allow_missing=False) -> tuple[list, list]:
        """Validate bot hierarchy for every role before any role is added or removed."""
        add = store.check_mutable_roles(guild, list(add_ids), allow_missing=allow_missing)
        remove = store.check_mutable_roles(guild, list(remove_ids), allow_missing=allow_missing)
        return add, remove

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

    # ------------------------------------------------------------- audit trail
    async def _audit(self, guild: discord.Guild, bkey: str, branch_name: str, target, actor,
                     action: str, details: str, *, reason: str | None = None,
                     fields: tuple = (), extra_ids: tuple = ()) -> None:
        cfg = await store.get_config(self.bot, guild.id)
        branch = cfg["branches"].get(bkey, {})
        entry = await store.audit_action(self.bot.db, guild.id, bkey, target.id, actor.id, action,
                                         f"{details} | Reason: {reason or 'None'}" if details else (reason or ""))
        detail_lines = []
        if reason:
            detail_lines.append(("Reason", reason))
        if action == "Demote":
            detail_lines.append(("Manual demotion log", DEMOTION_NOTE))
        embed = fmt.field_card(ACTIVITY_COLORS.get(action, Colors.main), f"Staff {action}",
                               subject=target,
                               fields=[("Branch", branch_name, True),
                                       ("Moderator", getattr(actor, "mention", str(actor)), True),
                                       *((label, value, inline) for label, value, inline in fields)],
                               details=detail_lines,
                               ids=[("User ID", target.id), ("Moderator ID", actor.id),
                                    ("Audit #", entry), *extra_ids])
        try:
            await create_case(self.bot, guild, f"staff {action.lower()}", target, actor, reason)
        except Exception:
            log.debug("Couldn't write modlog case for staff action", exc_info=True)
        destinations = []
        for cid in dict.fromkeys([cfg.get("log_channel_id"), branch.get("log_channel_id")]):
            if not cid:
                continue
            ch = guild.get_channel(cid)
            if ch is not None and ch not in destinations:
                destinations.append(ch)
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

    # ------------------------------------------------------------- full staff-system access
    async def _audit_access(self, guild: discord.Guild, actor, target_id: int, action: str,
                            username: str | None = None) -> bool:
        """Record an access change and post it to the server logs channel (Logging's normal logs).

        Returns whether the card reached a channel, so the reply can say when nothing did.
        """
        entry = await store.audit_action(self.bot.db, guild.id, "all branches", target_id, actor.id, action,
                                         f"User: {username or target_id}")
        embed = fmt.field_card(Colors.approve if action == "Access Granted" else Colors.caution,
                               f"Staff {action}",
                               fields=[("Branch", "All branches", True),
                                       ("Moderator", getattr(actor, "mention", str(actor)), True),
                                       ("Affected User", f"<@{target_id}>"
                                        + (f" · **{discord.utils.escape_markdown(username)}**" if username else ""),
                                        False)],
                               ids=[("User ID", target_id), ("Moderator ID", actor.id), ("Audit #", entry)])
        destination = None
        get_cog = getattr(self.bot, "get_cog", None)
        logging_cog = get_cog("Logging") if get_cog else None
        if logging_cog is not None:
            try:
                destination = await logging_cog.route(guild, "access")  # its own channel, else the server logs
            except Exception:
                log.debug("Couldn't resolve the server logs channel for access changes", exc_info=True)
        if destination is None:
            return False
        try:
            await destination.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.debug("Couldn't post staff access log to %s", getattr(destination, "id", None))
            return False
        return True

    @app_commands.command(name="access", description="Manage users with full control of the staff system")
    @app_commands.check(_owner_or_dev)
    @app_commands.choices(action=ACCESS_ACTIONS)
    @app_commands.autocomplete(user=member_autocomplete)
    @app_commands.describe(action="Add, remove or list full-control users",
                           user="Member or pasted Discord user ID (required for add/remove, ignored for list)")
    async def access(self, interaction: discord.Interaction, action: app_commands.Choice[str],
                     user: str | None = None):
        guild = interaction.guild
        actor = interaction.user
        verb = action.value
        cfg = await store.get_config(self.bot, guild.id)
        if verb == "list":
            lines = []
            for uid in store.full_access_users(cfg):
                resolved = guild.get_member(uid) or self.bot.get_user(uid)
                if resolved is None:
                    try:
                        resolved = await self.bot.fetch_user(uid)
                    except (AttributeError, discord.HTTPException):
                        resolved = None
                name = (getattr(resolved, "display_name", None) or getattr(resolved, "name", None)
                        or f"<@{uid}>")
                lines.append(f"• **{discord.utils.escape_markdown(str(name))}** · `{uid}`")
            body = "\n".join(lines) if lines else "Nobody has full staff-system control in this server."
            return await _ephemeral(interaction, body, title=f"Full staff access · {len(store.full_access_users(cfg))}")

        uid = parse_user_id(user)
        if uid is None:
            raise UserError("Give a member from the list or a valid Discord user ID")
        resolved = guild.get_member(uid) or self.bot.get_user(uid)
        if resolved is None:
            try:
                resolved = await self.bot.fetch_user(uid)
            except (AttributeError, discord.HTTPException):
                resolved = None
        if getattr(resolved, "bot", False):
            raise UserError("You can't grant full staff control to a bot")
        username = (getattr(resolved, "display_name", None) or getattr(resolved, "name", None)) if resolved else None
        try:
            changed = await store.modify_full_access(self.bot, guild.id, uid, add=(verb == "add"))
        except ValueError as exc:
            raise UserError(str(exc)) from None
        if not changed:
            label = f"**{username}** (`{uid}`)" if username else f"<@{uid}> (`{uid}`)"
            return await _ephemeral(interaction,
                                    f"{label} already has full staff control" if verb == "add"
                                    else f"{label} doesn't have full staff control",
                                    danger=(verb == "remove"))
        posted = await self._audit_access(guild, actor, uid, "Access Granted" if verb == "add" else "Access Revoked",
                                          username)
        label = f"**{discord.utils.escape_markdown(username)}** (`{uid}`)" if username else f"<@{uid}> (`{uid}`)"
        note = "" if posted else "\n-# Nothing was logged to a channel: set the Server logs channel with `.logs`."
        await _ephemeral(interaction,
                         f"{'Granted' if verb == 'add' else 'Revoked'} full staff-system control for {label}{note}")

    # ------------------------------------------------------------- staff actions
    @app_commands.command(name="appoint", description="Hire a user into a branch and give its starting roles")
    @app_commands.autocomplete(branch=manageable_branch_autocomplete)
    @app_commands.describe(branch="Branch to hire into", user="Member to appoint", reason="Audit reason")
    async def appoint(self, interaction: discord.Interaction, branch: str, user: discord.Member,
                      reason: str | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await self._branch(guild.id, branch)
        actor_power = await store.authorize_action(self.bot, guild, interaction.user, user, cfg, bkey, branch_cfg,
                                                   "appoint", require_target_in_branch=False)
        if store.is_in_branch(branch_cfg, user):
            raise UserError(f"{user.mention} is already in **{branch_cfg['name']}** — use `/staff` to change their rank")
        if await store.get_suspension(self.bot.db, guild.id, user.id, bkey):
            raise UserError(f"{user.mention} is suspended from **{branch_cfg['name']}** — use `/unsuspend` first")
        role_ids = list(store.starting_roles(branch_cfg))
        for rid in store.base_roles(branch_cfg):
            if rid not in role_ids:
                role_ids.append(rid)
        rank_name = "Starting roles"
        if branch_cfg["ranks"]:
            rank_name = branch_cfg["ranks"][0]["name"]
            store.check_rank_ceiling(actor_power, 0, "appoint")
            for rid in store.roles_for_rank(branch_cfg, 0):
                if rid not in role_ids:
                    role_ids.append(rid)
        roles, _ = self._preflight(guild, add_ids=role_ids)
        if not roles:
            raise UserError(f"No manageable starting roles are configured for **{branch_cfg['name']}**")
        await self._apply_roles(user, add=roles, actor=interaction.user, action="staff appoint", reason=reason)
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, "Appointment",
                          f"Rank: {rank_name} · Roles: {', '.join(r.name for r in roles)}", reason=reason,
                          fields=[("Rank", rank_name, True), ("Roles Granted", ", ".join(r.mention for r in roles), False)])
        await _ephemeral(interaction,
                         f"Appointed {user.mention} to **{branch_cfg['name']}** with **{rank_name}**"
                         + self._reason_note(reason))

    @app_commands.command(name="staff", description="Promote, demote or suspend a member in a branch")
    @app_commands.autocomplete(branch=manageable_branch_autocomplete)
    @app_commands.choices(action=STAFF_ACTIONS)
    @app_commands.describe(action="Promote, demote or suspend", branch="Branch of the member",
                           user="Member to manage", duration="Suspension length, e.g. 1h or 7d",
                           reason="Audit reason")
    async def staff(self, interaction: discord.Interaction, action: app_commands.Choice[str],
                    branch: str, user: discord.Member, duration: str | None = None,
                    reason: str | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await self._branch(guild.id, branch)
        verb = action.value
        if verb == "suspend":
            if not duration:
                raise UserError("Give a suspension duration, e.g. `1h`, `24h` or `7d`")
            return await self._suspend(interaction, cfg, bkey, branch_cfg, user, duration, reason)

        actor_power = await store.authorize_action(self.bot, guild, interaction.user, user, cfg, bkey, branch_cfg, verb)
        current = store.rank_of(branch_cfg, user)
        if current is None:
            raise UserError(f"{user.mention} doesn't hold a rank in **{branch_cfg['name']}**")
        target_idx = current + 1 if verb == "promote" else current - 1
        ranks = branch_cfg["ranks"]
        if not (0 <= target_idx < len(ranks)):
            edge = "highest" if verb == "promote" else "lowest"
            raise UserError(f"{user.mention} is already at the {edge} rank of **{branch_cfg['name']}**")
        if verb == "promote":
            store.check_rank_ceiling(actor_power, target_idx, "promote")
        old_ids = set(store.roles_for_rank(branch_cfg, current))
        new_ids = set(store.roles_for_rank(branch_cfg, target_idx))
        to_add, to_remove = self._preflight(guild, add_ids=sorted(new_ids - old_ids),
                                            remove_ids=sorted(old_ids - new_ids))
        await self._apply_roles(user, add=to_add, remove=to_remove, actor=interaction.user,
                                action=f"staff {verb}", reason=reason)
        rank_name = ranks[target_idx]["name"]
        title = "Promote" if verb == "promote" else "Demote"
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, title,
                          f"Rank: {ranks[current]['name']} → {rank_name}", reason=reason,
                          fields=[("New Rank", rank_name, True)])
        suffix = f" ({DEMOTION_NOTE})" if verb == "demote" else ""
        await _ephemeral(interaction,
                         f"{title}d {user.mention} to **{rank_name}** in **{branch_cfg['name']}**"
                         + self._reason_note(reason) + suffix)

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
            raise UserError("No Suspended role is configured — set one with `/setup suspendedrole` "
                            "or `/branch settings suspended_role:@Suspended`")
        held = {r.id for r in getattr(user, "roles", [])}
        branch_ids = [rid for rid in store.role_ids_of(branch_cfg) if rid in held]
        if not branch_ids:
            raise UserError(f"{user.mention} has no **{branch_cfg['name']}** staff roles to remove")
        # Preflight every role before changing anything.
        to_add, to_remove = self._preflight(guild, add_ids=[suspended_id], remove_ids=branch_ids)
        if not to_add:
            raise UserError("The configured Suspended role no longer exists in this server")
        await self._apply_roles(user, add=to_add, remove=to_remove, actor=interaction.user,
                                action="staff suspend", reason=reason)
        saved = [r.id for r in to_remove]
        await store.record_suspension(self.bot.db, guild.id, user.id, bkey, saved,
                                      interaction.user.id, reason, expires_at)
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, "Suspend",
                          f"Duration: {fmt_duration(span.total_seconds())} · Until {ts(expires_at)}",
                          reason=reason,
                          fields=[("Until", ts(expires_at), True), ("Roles Saved", str(len(saved)), True)])
        await _ephemeral(interaction,
                         f"Suspended {user.mention} from **{branch_cfg['name']}** for "
                         f"**{fmt_duration(span.total_seconds())}** (until {ts(expires_at)})"
                         + self._reason_note(reason))

    @app_commands.command(name="unsuspend", description="Remove Suspended and restore a branch member's saved roles")
    @app_commands.autocomplete(branch=manageable_branch_autocomplete)
    @app_commands.describe(branch="Branch to restore", user="Suspended member", reason="Audit reason")
    async def unsuspend(self, interaction: discord.Interaction, branch: str, user: discord.User,
                        reason: str | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await self._branch(guild.id, branch)
        row = await store.get_suspension(self.bot.db, guild.id, user.id, bkey)
        if row is None:
            raise UserError(f"{user.mention} has no active suspension in **{branch_cfg['name']}**")
        member = guild.get_member(user.id)
        if member is not None:
            await store.authorize_action(self.bot, guild, interaction.user, member, cfg, bkey, branch_cfg,
                                         "unsuspend", require_target_in_branch=False)
        else:
            check_target(interaction, user, "unsuspend")
            if not await store.can_use_staff_commands(self.bot, guild, interaction.user, branch_cfg):
                raise UserError("Only authorized HR management roles can unsuspend in this branch")
        await self._restore_suspension(guild, cfg, branch_cfg, user, member, row,
                                       interaction.user, "Unsuspend", reason=reason)
        await _ephemeral(interaction, f"Unsuspended {user.mention} from **{branch_cfg['name']}**"
                         + self._reason_note(reason))

    async def _restore_suspension(self, guild: discord.Guild, cfg: dict, branch_cfg: dict,
                                  user, member, row: dict, actor, action: str,
                                  *, reason: str | None = None, automatic: bool = False) -> None:
        bkey = row["branch"]
        try:
            saved_ids = json.loads(row["role_ids"] or "[]")
        except (TypeError, ValueError):
            saved_ids = []
        suspend_ids = [rid for rid in (store.default_suspended_role(cfg, branch_cfg),
                                       branch_cfg.get("suspended_role_id")) if rid]
        if member is not None:
            held = {r.id for r in getattr(member, "roles", [])}
            to_remove_ids = [rid for rid in suspend_ids if rid in held]
            # Only drop the Suspended role once no other branch suspension is still active.
            others = [r for r in await store.active_suspensions(self.bot.db, guild.id, user.id)
                      if r["branch"] != bkey]
            if others:
                to_remove_ids = []
            to_add, to_remove = self._preflight(guild, add_ids=saved_ids,
                                                remove_ids=to_remove_ids, allow_missing=True)
            await self._apply_roles(member, add=to_add, remove=to_remove,
                                    actor=actor, action="staff restore",
                                    reason=reason or ("Suspension expired" if automatic else None))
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
        remove_ids = [rid for rid in store.role_ids_of(branch_cfg) if rid in held]
        suspension = await store.get_suspension(self.bot.db, guild.id, user.id, bkey)
        others = [r for r in await store.active_suspensions(self.bot.db, guild.id, user.id) if r["branch"] != bkey]
        suspend_ids = []
        if suspension and not others:
            suspend_ids = [rid for rid in (store.default_suspended_role(cfg, branch_cfg),
                                           branch_cfg.get("suspended_role_id")) if rid and rid in held]
        if not remove_ids and not suspend_ids:
            raise UserError(f"{user.mention} has no **{branch_cfg['name']}** staff roles to remove")
        # Preflight before any mutation (including deleting saved suspension roles).
        _, to_remove = self._preflight(guild, remove_ids=[*remove_ids, *suspend_ids], allow_missing=True)
        await self._apply_roles(user, remove=to_remove, actor=interaction.user,
                                action="staff terminate", reason=reason)
        if suspension:
            await store.delete_suspension(self.bot.db, guild.id, user.id, bkey)
        await self._audit(guild, bkey, branch_cfg["name"], user, interaction.user, "Terminate",
                          f"Roles removed: {', '.join(r.name for r in to_remove)}"
                          + (" · saved suspension roles deleted" if suspension else ""),
                          reason=reason)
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


class StartingRolesPanel(OwnedView):
    """`/branch setup`: one panel to pick a branch, add or remove starting roles, and pick several roles at once.

    Only the person who opened it can use it. Apply re-checks staff access and the bot's role hierarchy, and changes
    nothing if any picked role is out of reach.
    """

    def __init__(self, author_id: int, guild: discord.Guild, branches: dict):
        super().__init__(author_id, timeout=600)
        self.guild = guild
        self.bkey: str | None = None
        self.action = "add"
        self.role_ids: list[int] = []
        self.result = ""
        self.message: discord.Message | None = None
        self.total_branches = len(branches)

        options = [discord.SelectOption(label=str(b["name"])[:100], value=k) for k, b in list(branches.items())[:25]]
        self.branch_select = discord.ui.Select(placeholder="1. Choose a branch", options=options, row=0)
        self.branch_select.callback = self._pick_branch
        self.add_item(self.branch_select)

        self.action_select = discord.ui.Select(placeholder="2. Add or remove starting roles", row=1, options=[
            discord.SelectOption(label="Add", value="add", default=True),
            discord.SelectOption(label="Remove", value="remove"),
        ])
        self.action_select.callback = self._pick_action
        self.add_item(self.action_select)

        self.role_select = discord.ui.RoleSelect(placeholder="3. Pick roles (select several at once)",
                                                 min_values=1, max_values=25, row=2)
        self.role_select.callback = self._pick_roles
        self.add_item(self.role_select)

        apply_button = discord.ui.Button(label="Apply", style=discord.ButtonStyle.success, row=3)
        apply_button.callback = self._apply
        self.add_item(apply_button)
        close_button = discord.ui.Button(label="Close", style=discord.ButtonStyle.secondary, row=3)
        close_button.callback = self._close
        self.add_item(close_button)

    def _mention(self, rid: int) -> str:
        role = self.guild.get_role(rid)
        return role.mention if role else f"`{rid}`"

    def embed(self, cfg: dict) -> discord.Embed:
        branch = cfg["branches"].get(self.bkey) if self.bkey else None
        current = ", ".join(self._mention(rid) for rid in branch["starting_roles"]) if branch else "_pick a branch_"
        lines = [
            f"**Branch:** {discord.utils.escape_markdown(branch['name']) if branch else 'not chosen'}",
            f"**Action:** {self.action.title()}",
            f"**Roles picked:** {', '.join(self._mention(rid) for rid in self.role_ids) or 'none'}",
            "",
            f"**Current starting roles:** {current or '_none_'}",
        ]
        if self.total_branches > 25:
            lines.append(f"-# Showing the first 25 of {self.total_branches} branches; use `/branch startingrole` for the rest.")
        if self.result:
            lines += ["", self.result]
        embed = discord.Embed(title="Starting roles", description="\n".join(lines), color=Colors.main)
        embed.set_footer(text="Pick a branch, add or remove, pick roles, then Apply · only the person who opened this can use it")
        return embed

    async def _show(self, it: discord.Interaction) -> None:
        cfg = await store.get_config(it.client, self.guild.id)
        await it.response.edit_message(embed=self.embed(cfg), view=self)

    async def _reply(self, it: discord.Interaction, text: str) -> None:
        await it.response.send_message(text, ephemeral=True)

    async def _pick_branch(self, it: discord.Interaction) -> None:
        picked = self.branch_select.values[0] if self.branch_select.values else None
        self.bkey = picked
        self.result = ""
        await self._show(it)

    async def _pick_action(self, it: discord.Interaction) -> None:
        self.action = self.action_select.values[0] if self.action_select.values else "add"
        for option in self.action_select.options:
            option.default = option.value == self.action
        self.result = ""
        await self._show(it)

    async def _pick_roles(self, it: discord.Interaction) -> None:
        self.role_ids = [r.id for r in self.role_select.values]
        self.result = ""
        await self._show(it)

    async def _apply(self, it: discord.Interaction) -> None:
        try:
            await _setup_admin(it)  # rights are checked again: the opener may have lost them since
        except app_commands.CheckFailure as exc:
            return await self._reply(it, str(exc))
        if not self.bkey:
            return await self._reply(it, "Choose a branch first")
        if not self.role_ids:
            return await self._reply(it, "Pick at least one role first")
        cfg = await store.get_config(it.client, self.guild.id)
        branch = cfg["branches"].get(self.bkey)
        if branch is None:
            return await self._reply(it, "That branch no longer exists; pick another")
        try:
            store.check_mutable_roles(self.guild, self.role_ids)
        except UserError as exc:
            return await self._reply(it, str(exc))

        current = list(branch["starting_roles"])
        added, removed, skipped = [], [], []
        for rid in self.role_ids:
            mention = self._mention(rid)
            if self.action == "add":
                if rid in current:
                    skipped.append(f"{mention} (already a starting role)")
                elif len(current) >= store.MAX_ROLES:
                    skipped.append(f"{mention} (starting-role limit reached)")
                else:
                    current.append(rid)
                    added.append(mention)
            elif rid not in current:
                skipped.append(f"{mention} (not a starting role)")
            else:
                current.remove(rid)
                removed.append(mention)
        branch["starting_roles"] = current
        await store.save_config(it.client, self.guild.id, cfg)

        parts = []
        if added:
            parts.append(f"**Added:** {', '.join(added)}")
        if removed:
            parts.append(f"**Removed:** {', '.join(removed)}")
        if skipped:
            parts.append(f"**Skipped:** {'; '.join(skipped)}")
        self.result = "\n".join(parts) or "Nothing changed"
        self.role_ids = []
        await it.response.edit_message(embed=self.embed(cfg), view=self)

    async def _close(self, it: discord.Interaction) -> None:
        self.stop()
        await it.response.edit_message(view=None)


class BranchGroup(app_commands.Group, name="branch",
                  description="Create branches and ordered ranks linked to Discord roles"):
    """Staff branch setup commands"""

    @app_commands.command(name="create", description="Create a staff branch")
    @app_commands.check(_setup_admin)
    @app_commands.describe(name="Branch name")
    async def branch_create(self, interaction: discord.Interaction, name: str):
        guild = interaction.guild
        cfg = await store.get_config(interaction.client, guild.id)
        bkey = store.clean_branch_key(name)
        if not bkey:
            raise UserError("Give a valid branch name")
        if len(cfg["branches"]) >= store.MAX_BRANCHES:
            raise UserError(f"This server has reached the {store.MAX_BRANCHES}-branch limit")
        if bkey in cfg["branches"]:
            raise UserError(f"Branch **{name}** already exists")
        cfg["branches"][bkey] = {"name": name.strip()[:store.MAX_NAME], "starting_roles": [],
                                 "ranks": [], "cumulative": False, "suspended_role_id": None,
                                 "log_channel_id": None}
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction,
                         f"Created branch **{cfg['branches'][bkey]['name']}**. "
                         "Add ranks with `/branch rankadd` and starting roles with `/branch startingrole`.")

    @app_commands.command(name="delete", description="Delete a branch configuration")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_setup_admin)
    @app_commands.describe(branch="Branch to delete", confirm="Type True to confirm deletion")
    async def branch_delete(self, interaction: discord.Interaction, branch: str, confirm: bool = False):
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, interaction.guild.id, branch)
        if not confirm:
            raise UserError(f"Pass `confirm: True` to delete branch **{branch_cfg['name']}**")
        del cfg["branches"][bkey]
        await store.save_config(interaction.client, interaction.guild.id, cfg)
        await _ephemeral(interaction, f"Deleted branch **{branch_cfg['name']}**")

    @app_commands.command(name="rankadd", description="Add an ordered rank linked to an existing Discord role")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_setup_admin)
    @app_commands.describe(branch="Branch", name="Rank name", role="Branch role for this rank (unique to the branch)",
                           position="1-based position in the ladder (defaults to highest)",
                           main_role="Main rank role for this tier (may be shared with other branches)")
    async def branch_rankadd(self, interaction: discord.Interaction, branch: str, name: str,
                             role: discord.Role, position: int | None = None,
                             main_role: discord.Role | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        ranks = branch_cfg["ranks"]
        if len(ranks) >= store.MAX_RANKS:
            raise UserError(f"A branch can have at most {store.MAX_RANKS} ranks")
        if position is not None and not (1 <= position <= len(ranks) + 1):
            raise UserError(f"Position must be between 1 and {len(ranks) + 1}")
        store.check_mutable_roles(guild, [role.id] + ([main_role.id] if main_role else []))
        if role.is_default() or role.managed:
            raise UserError(f"{role.mention} can't be used as a staff rank")
        # Branch markers (starting and rank roles) must be unique across every branch.
        markers = {rid for b in cfg["branches"].values() for rid in store.marker_role_ids(b)}
        shared_used = {r["shared_role_id"] for b in cfg["branches"].values() for r in b["ranks"]
                       if r.get("shared_role_id")}
        if role.id in markers or role.id in shared_used:
            raise UserError(f"{role.mention} is already a rank or starting role in another branch")
        base = {rid for b in cfg["branches"].values() for rid in store.base_roles(b)}
        if main_role is not None:
            if main_role.is_default() or main_role.managed:
                raise UserError(f"{main_role.mention} can't be used as a staff rank")
            if main_role.id == role.id or main_role.id in markers:
                raise UserError(f"{main_role.mention} is already a branch role — use a different main role")
            if main_role.id in base:
                raise UserError(f"{main_role.mention} is a base role — it can't also be a rank role")
        entry = {"name": name.strip()[:store.MAX_NAME], "role_id": role.id}
        if main_role is not None:
            entry["shared_role_id"] = main_role.id
        idx = (position - 1) if position is not None else len(ranks)
        ranks.insert(idx, entry)
        await store.save_config(interaction.client, guild.id, cfg)
        extra = f" with main role {main_role.mention}" if main_role is not None else ""
        await _ephemeral(interaction,
                         f"Added rank **{entry['name']}** ({role.mention}){extra} at position {idx + 1} "
                         f"in **{branch_cfg['name']}**.")

    @app_commands.command(name="rankremove", description="Remove a rank from a branch")
    @app_commands.autocomplete(branch=branch_autocomplete, rank=rank_autocomplete)
    @app_commands.check(_setup_admin)
    @app_commands.describe(branch="Branch", rank="Rank to remove")
    async def branch_rankremove(self, interaction: discord.Interaction, branch: str, rank: str):
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, interaction.guild.id, branch)
        found = store.rank_by_name(branch_cfg, rank)
        if found is None:
            raise UserError(f"Rank **{rank}** doesn't exist in **{branch_cfg['name']}**")
        idx, removed = found
        branch_cfg["ranks"].pop(idx)
        await store.save_config(interaction.client, interaction.guild.id, cfg)
        await _ephemeral(interaction, f"Removed rank **{removed['name']}** from **{branch_cfg['name']}**")

    @app_commands.command(name="startingrole", description="Set the roles given to new hires in a branch")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.choices(action=MANAGER_ACTIONS)
    @app_commands.check(_setup_admin)
    @app_commands.describe(branch="Branch", action="Add or remove a starting role",
                           role="Existing Discord role to give on /appoint")
    async def branch_startingrole(self, interaction: discord.Interaction, branch: str,
                                  action: app_commands.Choice[str], role: discord.Role):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        store.check_mutable_roles(guild, [role.id])
        current = list(branch_cfg["starting_roles"])
        if action.value == "add":
            if role.id in current:
                raise UserError(f"{role.mention} is already a starting role of **{branch_cfg['name']}**")
            if len(current) >= store.MAX_ROLES:
                raise UserError(f"**{branch_cfg['name']}** has reached its starting-role limit")
            current.append(role.id)
        else:
            if role.id not in current:
                raise UserError(f"{role.mention} isn't a starting role of **{branch_cfg['name']}**")
            current.remove(role.id)
        branch_cfg["starting_roles"] = current
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction,
                         f"{'Added' if action.value == 'add' else 'Removed'} {role.mention} "
                         f"as a starting role of **{branch_cfg['name']}**")

    @app_commands.command(name="baserole", description="Set roles every member of a branch keeps (e.g. HR Staff)")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.choices(action=MANAGER_ACTIONS)
    @app_commands.check(_setup_admin)
    @app_commands.describe(branch="Branch", action="Add or remove a base role",
                           role="Role every member keeps (given on /appoint, never removed by the bot)")
    async def branch_baserole(self, interaction: discord.Interaction, branch: str,
                              action: app_commands.Choice[str], role: discord.Role):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        store.check_mutable_roles(guild, [role.id])
        if role.is_default() or role.managed:
            raise UserError(f"{role.mention} can't be a base role")
        markers = {rid for b in cfg["branches"].values() for rid in store.marker_role_ids(b)}
        shared = {r["shared_role_id"] for b in cfg["branches"].values() for r in b["ranks"]
                  if r.get("shared_role_id")}
        if action.value == "add" and (role.id in markers or role.id in shared):
            raise UserError(f"{role.mention} is already a branch or rank role — it can't also be a base role")
        current = list(branch_cfg.get("base_role_ids", []))
        if action.value == "add":
            if role.id in current:
                raise UserError(f"{role.mention} is already a base role of **{branch_cfg['name']}**")
            if len(current) >= store.MAX_ROLES:
                raise UserError(f"**{branch_cfg['name']}** has reached its role limit")
            current.append(role.id)
        else:
            if role.id not in current:
                raise UserError(f"{role.mention} isn't a base role of **{branch_cfg['name']}**")
            current.remove(role.id)
        branch_cfg["base_role_ids"] = current
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction,
                         f"{'Added' if action.value == 'add' else 'Removed'} {role.mention} "
                         f"as a base role of **{branch_cfg['name']}**")

    @app_commands.command(name="setup", description="Open a panel to add or remove starting roles for many roles at once")
    @app_commands.check(_setup_admin)
    async def branch_setup(self, interaction: discord.Interaction):
        guild = interaction.guild
        cfg = await store.get_config(interaction.client, guild.id)
        if not cfg["branches"]:
            raise UserError("There are no branches yet; create one with `/branch create <name>` first")
        panel = StartingRolesPanel(interaction.user.id, guild, cfg["branches"])
        await interaction.response.send_message(embed=panel.embed(cfg), view=panel)
        panel.message = await interaction.original_response()

    @app_commands.command(name="settings", description="Set a branch's Suspended role or rank ladder mode")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_setup_admin)
    @app_commands.describe(branch="Branch", suspended_role="Suspended role for this branch only",
                           cumulative="Give all lower ranks as well when promoting")
    async def branch_settings(self, interaction: discord.Interaction, branch: str,
                              suspended_role: discord.Role | None = None,
                              cumulative: bool | None = None):
        guild = interaction.guild
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, guild.id, branch)
        changes = []
        if suspended_role is not None:
            store.check_mutable_roles(guild, [suspended_role.id])
            branch_cfg["suspended_role_id"] = suspended_role.id
            changes.append(f"Suspended role = {suspended_role.mention}")
        if cumulative is not None:
            branch_cfg["cumulative"] = cumulative
            changes.append(f"cumulative ranks = **{'on' if cumulative else 'off'}**")
        if not changes:
            raise UserError("Give at least one setting to change")
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction, f"Updated **{branch_cfg['name']}**: " + ", ".join(changes))

    @app_commands.command(name="list", description="List branches, ranks, starting roles and log channels")
    @app_commands.check(_setup_admin)
    async def branch_list(self, interaction: discord.Interaction):
        guild = interaction.guild
        cfg = await store.get_config(interaction.client, guild.id)
        hr_ch = guild.get_channel(cfg["log_channel_id"] or 0)
        sus = guild.get_role(cfg["suspended_role_id"] or 0)
        lines = [f"**HR leadership+ log:** {hr_ch.mention if hr_ch else 'not set'} · "
                 f"**Default Suspended role:** {sus.mention if sus else 'not set'}", ""]
        if not cfg["branches"]:
            lines.append("No branches yet — create one with `/branch create <name>`.")
        for bkey, b in cfg["branches"].items():
            bch = guild.get_channel(b.get("log_channel_id") or 0)
            bsus = guild.get_role(b.get("suspended_role_id") or 0)
            lines.append(f"**{b['name']}** (`{bkey}`) · log: {bch.mention if bch else 'HR log'} · "
                         f"Suspended: {bsus.mention if bsus else sus.mention if sus else 'not set'}")
            starting = [guild.get_role(rid).mention if guild.get_role(rid) else f"`{rid}`"
                        for rid in b["starting_roles"]]
            lines.append("  Starting roles: " + (", ".join(starting) if starting else "_none_"))
            lines.append("  Ranks: " + (" → ".join(r["name"] for r in b["ranks"]) if b["ranks"] else "_none_"))
            if b.get("base_role_ids"):
                lines.append("  Base roles: " + ", ".join(f"<@&{rid}>" for rid in b["base_role_ids"]))
        body = "\n".join(lines)
        if len(body) > 4000:
            body = body[:3990] + "\n…"
        await _ephemeral(interaction, body, title="Staff branches")

    @app_commands.command(name="staff", description="Show a branch's current ranks and suspensions")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_setup_admin)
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


class SetupGroup(app_commands.Group, name="setup",
                 description="Choose the HR leadership+ log channel and each branch's log channel"):
    """Owner/developer staff logging setup"""

    @app_commands.command(name="hrlog", description="Set the HR leadership+ log channel")
    @app_commands.check(_setup_admin)
    @app_commands.describe(channel="Channel for all staff action logs")
    async def setup_hrlog(self, interaction: discord.Interaction, channel: discord.TextChannel):
        cfg = await store.get_config(interaction.client, interaction.guild.id)
        cfg["log_channel_id"] = channel.id
        await store.save_config(interaction.client, interaction.guild.id, cfg)
        await _ephemeral(interaction, f"HR leadership+ log channel set to {channel.mention}")

    @app_commands.command(name="branchlog", description="Set a branch's log channel")
    @app_commands.autocomplete(branch=branch_autocomplete)
    @app_commands.check(_setup_admin)
    @app_commands.describe(branch="Branch", channel="Branch log channel")
    async def setup_branchlog(self, interaction: discord.Interaction, branch: str,
                              channel: discord.TextChannel):
        cfg, bkey, branch_cfg = await _resolve_branch(interaction.client, interaction.guild.id, branch)
        branch_cfg["log_channel_id"] = channel.id
        await store.save_config(interaction.client, interaction.guild.id, cfg)
        await _ephemeral(interaction, f"Log channel for **{branch_cfg['name']}** set to {channel.mention}")

    @app_commands.command(name="suspendedrole", description="Set the default Suspended role")
    @app_commands.check(_setup_admin)
    @app_commands.describe(role="Role applied when a staff member is suspended")
    async def setup_suspendedrole(self, interaction: discord.Interaction, role: discord.Role):
        guild = interaction.guild
        store.check_mutable_roles(guild, [role.id])
        cfg = await store.get_config(interaction.client, guild.id)
        cfg["suspended_role_id"] = role.id
        await store.save_config(interaction.client, guild.id, cfg)
        await _ephemeral(interaction, f"Default Suspended role set to {role.mention}")

    @app_commands.command(name="view", description="Show staff log channels and management hierarchy")
    @app_commands.check(_setup_admin)
    async def setup_view(self, interaction: discord.Interaction):
        guild = interaction.guild
        cfg = await store.get_config(interaction.client, guild.id)
        hr = guild.get_channel(cfg["log_channel_id"] or 0)
        sus = guild.get_role(cfg["suspended_role_id"] or 0)
        lines = [f"**HR leadership+ log:** {hr.mention if hr else 'not set'}",
                 f"**Default Suspended role:** {sus.mention if sus else 'not set'}", "",
                 "**Branch log channels**"]
        for bkey, b in cfg["branches"].items():
            ch = guild.get_channel(b.get("log_channel_id") or 0)
            lines.append(f"  • {b['name']}: {ch.mention if ch else 'HR leadership+ log'}")
        lines.extend(["", "**HR management hierarchy (highest to lowest)**"])
        lines.extend(f"  {i}. {label} (`{rid}`)" for i, (rid, label, _) in enumerate(store.MANAGEMENT_ROLES, 1))
        body = "\n".join(lines)
        if len(body) > 4000:
            body = body[:3990] + "\n…"
        await _ephemeral(interaction, body, title="Staff setup")


async def setup(bot):
    await bot.add_cog(Staff(bot))
