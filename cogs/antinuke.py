"""Antinuke (audit-log driven, threshold based) and Antiraid (join filters)."""
from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord
from discord.ext import commands

from core.antinukepanel import AntinukePanel, status_embed
from core.config import settings
from core.recovery import (serialized_recovery, restriction_snapshot, lock_channels,
                           restore_channels as restore_locked_channels, restore_restrictions)
from core.nukerestore import Snapshots, collapse, display, restore_channels, restore_roles
from core import linkedroles
from core.utils import DANGEROUS_PERMS, Colors, Context, UserError, antinuke_admin, has_discord_administrator, has_perms, is_dangerous, is_server_owner, shorten
from core import perms as _perms

log = logging.getLogger("veil.antinuke")


class TrustLookupError(Exception):
    """Trust could not be verified; do not punish on an uncertain exemption."""

OVERLAP_NOTE = ("⚠️ Another protection bot is also running here. Turn off its overlapping rules so the same "
                "action isn't punished twice. Veil can only read and change its own settings.")

# verbs for the "that would … at once" message
VERBS = {"ban": "ban", "kick": "kick", "channeldelete": "delete channels for", "roledelete": "delete roles for",
         "rolecreate": "create roles for", "permissions": "grant staff permissions to", "timeout": "time out",
         "unban": "unban"}

A = discord.AuditLogAction
MODULES = {
    "ban": "Mass banning members", "kick": "Mass kicking members",
    "channeldelete": "Deleting channels", "channelcreate": "Creating channels",
    "roledelete": "Deleting roles", "rolecreate": "Creating roles",
    "webhook": "Creating webhooks", "emoji": "Deleting emojis/stickers",
    "botadd": "Adding bots", "vanity": "Changing the vanity URL",
    "permissions": "Granting dangerous permissions to roles/members",
    "prune": "Pruning members",
    "timeout": "Mass timing out members", "unban": "Mass unbanning users",
    "channelupdate": "Mass editing channels", "roleupdate": "Mass editing roles",
    "memberroles": "Mass adding or removing members' roles",
}
# modules that default to a higher threshold than 3 when turned on with `antinuke enable`
DEFAULT_THRESHOLDS = {"timeout": 5}

ANTINUKE_RULES = [
    {"key": "ban", "name": "Ban", "threshold": 3, "window": 60, "punishment": "ban", "tags": "[revert]"},
    {"key": "botadd", "name": "Bot Add", "threshold": 1, "window": 60, "punishment": "ban", "tags": "[revert]"},
    {"key": "channelcreate", "name": "Channel Create", "threshold": 2, "window": 120, "punishment": "kick", "tags": "[revert]"},
    {"key": "channeldelete", "name": "Channel Delete", "threshold": 2, "window": 120, "punishment": "ban", "tags": None},
    {"key": "kick", "name": "Kick", "threshold": 3, "window": 120, "punishment": "ban", "tags": None},
    {"key": "permissions", "name": "Permission Grant", "extra": " (administrator, ban_members, kick_members, manage_channels, manage_guild, manage_webhooks)", "threshold": 1, "window": 60, "punishment": "strip", "tags": "[revert, user]"},
    {"key": "rolecreate", "name": "Role Create", "threshold": 5, "window": 120, "punishment": "strip", "tags": "[revert]"},
    {"key": "roledelete", "name": "Role Delete", "threshold": 5, "window": 120, "punishment": "strip", "tags": None},
    {"key": "roleinvite", "name": "Role Invite", "threshold": 10, "window": 60, "punishment": "strip", "tags": "[revert]"},
    {"key": "serverupdate", "name": "Server Update", "threshold": 1, "window": 60, "punishment": "strip", "tags": None},
    {"key": "timeout", "name": "Timeout", "threshold": 5, "window": 120, "punishment": "strip", "tags": "[revert]"},
    {"key": "webhook", "name": "Webhook", "threshold": 1, "window": 60, "punishment": "kick", "tags": "[revert]"},
    # added after studying Wick / Bleed / Security: the quieter steps of a nuke
    {"key": "memberroles", "name": "Member Roles", "threshold": 5, "window": 60, "punishment": "strip",
     "tags": "[revert]"},
    {"key": "channelupdate", "name": "Channel Edit", "threshold": 4, "window": 60, "punishment": "strip",
     "tags": "[revert]"},
    {"key": "roleupdate", "name": "Role Edit", "threshold": 4, "window": 60, "punishment": "strip", "tags": "[revert]"},
    {"key": "emoji", "name": "Emoji Delete", "threshold": 3, "window": 60, "punishment": "strip", "tags": None},
    {"key": "prune", "name": "Member Prune", "threshold": 1, "window": 60, "punishment": "ban", "tags": None},
]
NEW_RULES = ("memberroles", "channelupdate", "roleupdate", "emoji", "prune")  # available for explicit configuration
RULE_LOOKUP = {r["key"]: r for r in ANTINUKE_RULES}

PRESETS = {
    "default": {
        "ban": {"threshold": 3, "window": 60, "punishment": "ban"},
        "botadd": {"threshold": 1, "window": 60, "punishment": "ban"},
        "channelcreate": {"threshold": 2, "window": 120, "punishment": "kick"},
        "channeldelete": {"threshold": 2, "window": 120, "punishment": "ban"},
        "kick": {"threshold": 3, "window": 120, "punishment": "ban"},
        "permissions": {"threshold": 1, "window": 60, "punishment": "strip"},
        "rolecreate": {"threshold": 5, "window": 120, "punishment": "strip"},
        "roledelete": {"threshold": 5, "window": 120, "punishment": "strip"},
        "roleinvite": {"threshold": 10, "window": 60, "punishment": "strip"},
        "serverupdate": {"threshold": 1, "window": 60, "punishment": "strip"},
        "timeout": {"threshold": 5, "window": 120, "punishment": "strip"},
        "webhook": {"threshold": 1, "window": 60, "punishment": "kick"},
        "memberroles": {"on": False, "threshold": 5, "window": 60, "punishment": "strip"},
        "channelupdate": {"on": False, "threshold": 4, "window": 60, "punishment": "strip"},
        "roleupdate": {"on": False, "threshold": 4, "window": 60, "punishment": "strip"},
        "emoji": {"on": False, "threshold": 3, "window": 60, "punishment": "strip"},
        "prune": {"on": False, "threshold": 1, "window": 60, "punishment": "ban"},
    },
    "strict": {
        "ban": {"threshold": 1, "window": 60, "punishment": "ban"},
        "botadd": {"threshold": 1, "window": 60, "punishment": "ban"},
        "channelcreate": {"threshold": 1, "window": 60, "punishment": "ban"},
        "channeldelete": {"threshold": 1, "window": 60, "punishment": "ban"},
        "kick": {"threshold": 1, "window": 60, "punishment": "ban"},
        "permissions": {"threshold": 1, "window": 60, "punishment": "strip"},
        "rolecreate": {"threshold": 1, "window": 60, "punishment": "strip"},
        "roledelete": {"threshold": 1, "window": 60, "punishment": "strip"},
        "roleinvite": {"threshold": 5, "window": 60, "punishment": "strip"},
        "serverupdate": {"threshold": 1, "window": 60, "punishment": "strip"},
        "timeout": {"threshold": 2, "window": 60, "punishment": "strip"},
        "webhook": {"threshold": 1, "window": 60, "punishment": "ban"},
        "memberroles": {"threshold": 3, "window": 60, "punishment": "ban"},
        "channelupdate": {"threshold": 2, "window": 60, "punishment": "ban"},
        "roleupdate": {"threshold": 2, "window": 60, "punishment": "ban"},
        "emoji": {"threshold": 1, "window": 60, "punishment": "ban"},
        "prune": {"threshold": 1, "window": 60, "punishment": "ban"},
    },
    "relaxed": {
        "ban": {"threshold": 5, "window": 120, "punishment": "ban"},
        "botadd": {"threshold": 2, "window": 60, "punishment": "ban"},
        "channelcreate": {"threshold": 5, "window": 180, "punishment": "kick"},
        "channeldelete": {"threshold": 3, "window": 180, "punishment": "ban"},
        "kick": {"threshold": 5, "window": 180, "punishment": "ban"},
        "permissions": {"threshold": 2, "window": 60, "punishment": "strip"},
        "rolecreate": {"threshold": 10, "window": 180, "punishment": "strip"},
        "roledelete": {"threshold": 10, "window": 180, "punishment": "strip"},
        "roleinvite": {"threshold": 20, "window": 60, "punishment": "strip"},
        "serverupdate": {"threshold": 2, "window": 60, "punishment": "strip"},
        "timeout": {"threshold": 10, "window": 180, "punishment": "strip"},
        "webhook": {"threshold": 2, "window": 60, "punishment": "kick"},
        "memberroles": {"threshold": 10, "window": 120, "punishment": "strip"},
        "channelupdate": {"threshold": 8, "window": 120, "punishment": "strip"},
        "roleupdate": {"threshold": 8, "window": 120, "punishment": "strip"},
        "emoji": {"threshold": 6, "window": 120, "punishment": "strip"},
        "prune": {"threshold": 1, "window": 60, "punishment": "ban"},
    },
}


def parse_timeframe(tf: str | int) -> int:
    if isinstance(tf, int):
        return max(5, min(tf, 86400))
    s = str(tf).strip().lower()
    multiplier = 1
    if s.endswith(("s", "m", "h")):
        multiplier = {"s": 1, "m": 60, "h": 3600}[s[-1]]
        s = s[:-1]
    try:
        val = int(float(s) * multiplier)
        return max(5, min(val, 86400))
    except (ValueError, TypeError, OverflowError):
        raise UserError(f"Invalid timeframe `{tf}`. Example: `60s`, `120s`, `2m`")


# channel-overwrite permissions that are staff powers inside a channel (administrator can't be set there)
OVERWRITE_DANGEROUS = discord.Permissions(manage_roles=True, manage_channels=True, manage_webhooks=True,
                                          mention_everyone=True, manage_messages=True)
CHANNEL_FIELDS = ("name", "topic", "nsfw", "slowmode_delay", "bitrate", "user_limit")  # what Channel Edit restores
ROLE_FIELDS = ("name", "colour", "hoist", "mentionable", "permissions")  # what Role Edit restores
ACTION_MAP = {
    A.ban: "ban", A.kick: "kick", A.member_prune: "prune",
    A.channel_delete: "channeldelete", A.channel_create: "channelcreate",
    A.role_delete: "roledelete", A.role_create: "rolecreate",
    A.webhook_create: "webhook", A.emoji_delete: "emoji", A.sticker_delete: "emoji",
    A.bot_add: "botadd", A.guild_update: "serverupdate",
    A.role_update: "permissions",
    A.overwrite_create: "permissions", A.overwrite_update: "permissions",
    A.member_update: "timeout", A.unban: "unban",
    A.invite_create: "roleinvite",
    A.member_role_update: "memberroles",  # or "permissions" when the role handed out is dangerous (module_for)
    A.channel_update: "channelupdate",
}
WEBHOOK_SPAM = (2, 30)  # a webhook pinging @everyone/@here this many times in this many seconds gets deleted
INSTANT = {"botadd", "vanity", "permissions", "prune", "serverupdate"}  # threshold of 1
# what the antinuke puts right for each kind of action once it catches someone (shown as [revert] in `.an`)
UNDOES = {
    "ban": "unbans the people they banned", "unban": "bans the people they unbanned again",
    "channeldelete": "rebuilds the channels they deleted", "channelcreate": "deletes the channels they made",
    "roledelete": "rebuilds the roles they deleted and gives them back", "rolecreate": "deletes the roles they made",
    "webhook": "deletes the webhooks they made", "roleinvite": "deletes the invites they made",
    "botadd": "bans the bot they added", "permissions": "takes the permissions back",
    "timeout": "removes the timeouts they gave", "serverupdate": "restores the server name and vanity URL",
    "memberroles": "gives back the roles they took and takes the ones they gave",
    "channelupdate": "restores the channels' names, topics and settings",
    "roleupdate": "restores the roles' names, colours and permissions",
}
# things other bots create as part of their normal job; destructive actions by bots still count
BOT_JOBS = {"channelcreate", "rolecreate", "webhook", "roleinvite",
            "memberroles", "channelupdate", "roleupdate"}  # role, ticket and colour bots do these all day
RAID_QUIET = 300  # seconds without a new join wave before raid mode ends by itself
RAID_PAUSE_FOR = 3600  # invites/DMs are paused this long at most (Discord resumes them itself if I'm offline)
RAID_LOCK_DEFAULTS = {"invites": True, "channels": False}  # what raid mode does unless a server changes it
LOOKBACK = 600  # seconds: when someone is caught, everything they did in this long is undone
CAUGHT_FOR = 120  # seconds after being caught during which anything else they do is undone straight away
LABELS = {
    "ban": "Mass Ban", "kick": "Mass Kick", "prune": "Member Prune",
    "channeldelete": "Channel Delete", "channelcreate": "Channel Create",
    "roledelete": "Role Delete", "rolecreate": "Role Create", "webhook": "Webhook Create",
    "emoji": "Emoji Delete", "botadd": "Bot Add", "vanity": "Vanity Change",
    "serverupdate": "Server Update", "permissions": "Permission Grant",
    "timeout": "Mass Timeout", "unban": "Mass Unban", "roleinvite": "Role Invite",
    "memberroles": "Member Roles", "channelupdate": "Channel Edit", "roleupdate": "Role Edit",
    "webhookspam": "Webhook Spam",
}


DANGEROUS_MASK = discord.Permissions(**{p: True for p in DANGEROUS_PERMS})


def is_owner_or_dev(bot, guild, user_id: int) -> bool:
    """The server owner or one of the bot's developers: the only people who can switch protection off."""
    from core import perms as _perms
    return user_id == getattr(guild, "owner_id", None) or _perms.is_bot_developer(user_id, bot)


class ApproveBotButton(discord.ui.DynamicItem[discord.ui.Button], template=r"anbot:(?P<g>\d+):(?P<b>\d+)"):
    """On a "new bot quarantined" alert: the owner gives the bot its permissions back. Survives restarts."""

    def __init__(self, guild_id: int = 0, bot_id: int = 0):
        self.guild_id, self.bot_id = guild_id, bot_id
        super().__init__(discord.ui.Button(label="Approve bot", style=discord.ButtonStyle.success,
                                           custom_id=f"anbot:{guild_id}:{bot_id}"))

    @classmethod
    async def from_custom_id(cls, it, item, match):
        return cls(int(match["g"]), int(match["b"]))

    async def callback(self, it: discord.Interaction):
        guild = it.client.get_guild(self.guild_id)
        cog = it.client.get_cog("Antinuke")
        if guild is None or cog is None:
            return await it.response.send_message("That server or the antinuke isn't available.", ephemeral=True)
        if not is_owner_or_dev(it.client, guild, it.user.id):
            return await it.response.send_message("🔒 Only the server owner can approve a bot.", ephemeral=True)
        text = await cog.approve_bot(guild, self.bot_id, it.user)
        await it.response.edit_message(view=None)
        await it.followup.send(text, ephemeral=True)


def _given_roles(entry) -> list:
    """The roles an audit entry handed out, as real roles where possible: Discord sends a bare ID for a role
    it hasn't cached, and that still has to be checked for dangerous permissions."""
    guild = getattr(entry, "guild", None)
    out = []
    for role in getattr(entry.after, "roles", None) or []:
        if getattr(role, "permissions", None) is None and guild is not None and hasattr(guild, "get_role"):
            role = guild.get_role(getattr(role, "id", 0)) or role
        out.append(role)
    return out


def role_failure(error: discord.HTTPException) -> str:
    """Describe a role API error without guessing what a generic 404 means."""
    if isinstance(error, discord.NotFound):
        if error.code == 10007:
            return "member not found; Discord 404"
        if error.code == 10011:
            return "role not found; Discord 404"
    return f"Discord {error.status}"


def gained_dangerous(before: discord.Permissions | None, after: discord.Permissions | None) -> bool:
    """True if `after` has a dangerous permission that `before` didn't (bit-wise, not by total value:
    swapping Manage Server for Administrator lowers the number but is a big escalation)."""
    if after is None:
        return False
    added = discord.Permissions(after.value & ~(before.value if before is not None else 0))
    return is_dangerous(added)


def overwrite_gained(before, after) -> bool:
    """For channel overwrite audit entries: did the allow set gain a staff power?"""
    allow_after = getattr(after, "allow", None)
    if allow_after is None:
        return False
    allow_before = getattr(before, "allow", None)
    added = allow_after.value & ~(allow_before.value if allow_before is not None else 0)
    return bool(added & OVERWRITE_DANGEROUS.value)


ALERT_MERGE_WINDOW = 60  # seconds: repeat triggers by the same user + module update one alert instead of new ones


class Incident:
    """One antinuke incident: what happened, and the alert messages sent about it (edited when it repeats)."""

    def __init__(self, *, guild, user, actor_id, module, threshold, window, via, roles, result, undone, problems):
        self.guild, self.user, self.actor_id, self.module = guild, user, actor_id, module
        self.threshold, self.window, self.via, self.roles = threshold, window, via, roles
        self.result, self.undone, self.problems = result, list(undone), list(problems)
        self.count = 1
        self.first = self.last = time.monotonic()
        self.messages: list[discord.Message] = []

    def merge(self, *, result, undone, problems, roles) -> None:
        self.count += 1
        self.last = time.monotonic()
        self.result = result
        self.roles = roles or self.roles
        for line in undone:
            if line not in self.undone:
                self.undone.append(line)
        for line in problems:
            if line not in self.problems:
                self.problems.append(line)


def _bullets(lines: list[str]) -> str:
    text = "\n".join(f"• {line}" for line in lines)
    return text if len(text) <= 1024 else text[:1020] + "…"


def alert_embed(inc: Incident, footer: str) -> discord.Embed:
    """Structured security incident card for antinuke alerts."""
    from core import logembeds as fmt

    label = LABELS.get(inc.module, inc.module)
    name = getattr(inc.user, "name", None) or "Unknown user"
    title, color = f"Antinuke — {label}", Colors.error
    mention = getattr(inc.user, "mention", None) or (f"<@{inc.actor_id}>" if inc.actor_id else None)
    who = mention or f"**{discord.utils.escape_markdown(name)}**"
    if getattr(inc.user, "bot", False):
        who = f"{who} (Bot)"

    trigger = f"{inc.threshold} in {inc.window}s" + (f" (`{inc.via}`)" if inc.via else "")
    action_taken = fmt.strip_lead_emoji(str(inc.result))
    inline_action = len(action_taken) <= 42

    e = discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())
    if inc.user is not None:
        e.set_author(name=shorten(name, 256), icon_url=fmt.avatar_of(inc.user))
    elif getattr(inc.guild, "name", None):
        e.set_author(name=shorten(inc.guild.name, 256), icon_url=fmt._icon(inc.guild))

    e.add_field(name="Actor", value=who, inline=True)
    e.add_field(name="Threshold", value=trigger, inline=True)
    e.add_field(name="Punishment", value=shorten(action_taken, 1024), inline=inline_action)

    undone = collapse(inc.undone)
    if undone:
        e.add_field(name="Response Actions", value=_bullets(undone), inline=False)
    if inc.problems:
        e.add_field(name="Problems", value=_bullets(inc.problems), inline=False)
    if inc.roles:
        unique_roles = list(dict.fromkeys(inc.roles))
        roles_str = ", ".join(unique_roles)
        e.add_field(name="Roles", value=(roles_str[:1020] + "…") if len(roles_str) > 1024 else roles_str, inline=False)
    if inc.count > 1:
        secs = max(1, int(inc.last - inc.first))
        e.add_field(name="Repeated", value=f"{inc.count} times in {secs}s", inline=False)

    footer_prefix = f"Actor ID: {inc.actor_id} • {inc.guild.name}"
    e.set_footer(text=f"{footer_prefix} • {footer}")
    return e


DEFAULT = {"enabled": False, "punishment": "ban", "window": 60, "whitelist": [], "whitelist_roles": [], "admins": [],
           "modules": {}, "presets": {}, "log": None}


class Antinuke(commands.Cog):
    """Stop rogue admins and raids before they wreck your server"""
    emoji = "🛡️"

    def __init__(self, bot):
        self.bot = bot
        self.hits: dict[tuple[int, int, str], deque] = defaultdict(deque)
        self._seen_audit_entries: dict[tuple[int, int], float] = {}
        self.joins: dict[int, deque] = defaultdict(deque)
        self.raid_until: dict[int, float] = {}
        self.raid_tasks: dict[int, asyncio.Task] = {}  # guild -> waits for the raid to go quiet, then ends it
        self.incidents: dict[tuple[int, int, str], Incident] = {}
        self.snapshots = Snapshots()  # recently deleted channels/roles, so they can be rebuilt
        self.recent: dict[tuple[int, int], deque] = defaultdict(deque)  # (guild, user) -> (time, module, entry)
        self.caught: dict[tuple[int, int], float] = {}  # (guild, user) -> until when follow-ups are undone at once
        self.intercepted_role_grants: dict[tuple[int, int], set[tuple[int, int]]] = {}
        self.incident_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self.webhook_pings: dict[tuple[int, int], deque] = defaultdict(deque)  # (guild, webhook) -> @everyone sends

    async def cog_check(self, ctx: Context) -> bool:
        # The status card is read-only. All other commands, including the interactive
        # panel and its aliases, retain the owner/developer-only settings gate.
        root = getattr(ctx.command, "root_parent", None) or ctx.command
        if getattr(root, "name", None) == "antinuke":
            if (ctx.guild is not None
                    and getattr(ctx.command, "qualified_name", "") in {"antinuke", "antinuke status"}):
                if _perms.is_app_operator(ctx.author, self.bot) or ctx.author.id == ctx.guild.owner_id:
                    return True
                cfg = await self.bot.db.get_config(ctx.guild.id, "permlevels")
                if _perms.rank_of(cfg, ctx.author) >= _perms.PRESETS["headadmin"][1]:
                    return True
            return await antinuke_admin(ctx)
        return True

    async def cog_load(self):
        add = getattr(self.bot, "add_dynamic_items", None)
        if add:
            add(ApproveBotButton)

    async def cog_unload(self):
        remove = getattr(self.bot, "remove_dynamic_items", None)
        if remove:
            remove(ApproveBotButton)

    async def cfg(self, gid):
        return deepcopy(await self.bot.db.get_config(gid, "antinuke", DEFAULT))

    @staticmethod
    def migrate(cfg: dict) -> bool:
        """Do not rewrite thresholds or enable rules while reading saved configuration."""
        return False

    async def save(self, gid, data):
        await self.bot.db.set_config_committed(gid, "antinuke", data)

    # ================================================================ detection
    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        self.snapshots.channel_deleted(channel)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        self.snapshots.role_deleted(role)

    @commands.Cog.listener()
    async def on_guild_role_create(self, role):
        await self._guard_linked_role(role, A.role_create)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before, after):
        await self._guard_linked_role(after, A.role_update)

    # ================================================================ linked roles
    async def _guard_linked_role(self, role, action) -> None:
        """A linked role is handed out automatically and can't be stripped from members, so it never keeps dangerous
        permissions: strip them the moment they show up, whoever changed the role, and tell the server."""
        if not linkedroles.needs_strip(role):
            return
        names = linkedroles.dangerous_names(role.permissions)
        guild = role.guild
        try:
            outcome = await linkedroles.enforce(guild, role)
            problem = None
        except discord.HTTPException as e:
            outcome, problem = "failed", e.status
        if outcome is None:
            return
        actor = await self._role_actor(guild, role.id, action)
        await self._alert_linked_role(guild, role, names, actor, outcome, problem)

    async def _scan_linked_roles(self) -> None:
        """On startup, check every existing role (a linked role may have been changed while Veil was offline)."""
        for guild in list(self.bot.guilds):
            for role in list(getattr(guild, "roles", []) or []):
                try:
                    await self._guard_linked_role(role, A.role_update)
                except Exception:
                    log.exception("Linked-role check failed in guild %s", getattr(guild, "id", "?"))

    async def _role_actor(self, guild: discord.Guild, role_id: int, action):
        try:
            async for entry in guild.audit_logs(limit=6, action=action):
                if getattr(entry.target, "id", None) == role_id:
                    return entry.user
        except (discord.HTTPException, AttributeError):
            pass
        return None

    async def _alert_linked_role(self, guild, role, names, actor, outcome, problem) -> None:
        who = f"{actor.mention} (`{actor.id}`)" if actor else "unknown (not in the audit log yet)"
        perms = ", ".join(f"**{n}**" for n in names) or "dangerous permissions"
        if outcome == linkedroles.STRIPPED:
            text = (f"Stripped {perms} from linked role {role.mention}. Linked roles are handed out automatically "
                    "and nobody can take them back off a member, so Veil keeps dangerous permissions off them.")
        elif outcome == linkedroles.ABOVE_BOT:
            text = (f"Couldn't strip {perms} from linked role {role.mention}: it's above Veil's role. Move Veil's role "
                    "above it, or delete the role. Until then the permissions stay live for everyone it's given to.")
        elif outcome == linkedroles.NO_PERMISSION:
            text = (f"Couldn't strip {perms} from linked role {role.mention}: Veil needs **Manage Roles**. "
                    "Until then the permissions stay live for everyone it's given to.")
        else:
            text = (f"Discord refused to strip {perms} from linked role {role.mention} (HTTP {problem}). "
                    "Until then the permissions stay live for everyone it's given to.")
        embed = discord.Embed(title="Linked role with dangerous permissions", color=Colors.error,
                              description=f"{text}\n\nChanged by: {who}", timestamp=discord.utils.utcnow())
        cfg = await self.cfg(guild.id)
        log_channel = await self._log_channel(guild, cfg)
        for dest in (log_channel, guild.owner):
            if dest is None:
                continue
            try:
                if dest is log_channel:
                    await dest.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                else:
                    await dest.send(embed=embed)
            except (discord.HTTPException, AttributeError):
                log.debug("Couldn't post linked-role alert in %s", getattr(guild, "id", "?"))

    @staticmethod
    def module_for(entry) -> str | None:
        """Which rule an audit entry counts towards. Role and member-role changes split in two: handing out or
        adding a dangerous permission is a Permission Grant; anything else is a Role Edit / Member Roles."""
        module = ACTION_MAP.get(entry.action)
        if entry.action == A.role_update:
            return "permissions" if gained_dangerous(getattr(entry.before, "permissions", None),
                                                     getattr(entry.after, "permissions", None)) else "roleupdate"
        if entry.action == A.member_role_update:
            if any(is_dangerous(getattr(r, "permissions", None)) for r in _given_roles(entry)):
                return "permissions"
        return module

    @staticmethod
    def _matters(module: str, entry) -> bool:
        """Filter the noisy audit events down to the ones that can hurt."""
        if module in ("vanity", "serverupdate"):  # renaming the server or changing its icon isn't an attack
            return getattr(entry.before, "vanity_url_code", None) != getattr(entry.after, "vanity_url_code", None)
        if module in BOT_JOBS and getattr(getattr(entry, "user", None), "bot", False):
            return False  # ticket, logging and role bots make channels, webhooks and invites all day
        if module == "timeout":
            # member_update covers nick changes etc. — only count a timeout being applied
            return getattr(entry.after, "timed_out_until", None) is not None
        if module == "memberroles":
            return bool(getattr(entry.before, "roles", None) or getattr(entry.after, "roles", None))
        if module in ("channelupdate", "roleupdate"):  # dragging things into a new order isn't an attack
            fields = CHANNEL_FIELDS if module == "channelupdate" else ROLE_FIELDS
            return any(getattr(entry.before, f, None) != getattr(entry.after, f, None) for f in fields)
        if module == "permissions":
            if entry.action == A.role_update:
                return gained_dangerous(getattr(entry.before, "permissions", None),
                                        getattr(entry.after, "permissions", None))
            if entry.action in (A.overwrite_create, A.overwrite_update):
                return overwrite_gained(entry.before, entry.after)
            return any(is_dangerous(getattr(r, "permissions", None)) for r in _given_roles(entry))
        return True

    def _native_admin_role_action(self, entry) -> bool:
        """Exempt only identifiable role operations below a currently verified native admin.

        Discord audit entries do not carry historical actor permissions/hierarchy. Cached
        state can be stale; if necessary details are missing, keep normal detection.
        """
        action = getattr(entry, "action", None)
        if action not in (A.role_create, A.role_delete, A.role_update, A.member_role_update):
            return False
        guild = entry.guild
        actor_id = getattr(entry, "user_id", None)
        member = guild.get_member(actor_id) if actor_id else None
        if member is None or not has_discord_administrator(member):
            return False
        top = getattr(member, "top_role", None)
        if top is None:
            return False
        target_id = getattr(getattr(entry, "target", None), "id", None)
        if not isinstance(target_id, int):
            return False
        changed_ids = set()
        try:
            if action == A.member_role_update:
                target = guild.get_member(target_id)
                if target is None or (target.id != member.id and target.top_role >= top):
                    return False
                changes = ((getattr(entry.before, "roles", None) or [])
                           + (getattr(entry.after, "roles", None) or []))
                if not changes:
                    return False
                changed_ids = {r.id for r in changes}
                roles = [guild.get_role(rid) for rid in changed_ids]
            elif action == A.role_delete:
                snap = self.snapshots.roles.get(target_id)
                if (not snap or snap.get("managed") is not False or target_id == guild.id
                        or not isinstance(snap.get("position"), int)
                        or snap["position"] >= top.position):
                    return False
                changed_ids = {target_id}
                roles = []
            else:
                changed_ids = {target_id}
                roles = [guild.get_role(target_id)]
            if any(role is None or role.is_default() or role.managed or not role < top for role in roles):
                return False
            # An action must not establish its own exemption by newly giving its actor
            # Administrator. Require an independent currently-held Administrator role.
            return any(r.id not in changed_ids and isinstance(r.permissions, discord.Permissions)
                       and r.permissions.administrator for r in member.roles)
        except (AttributeError, TypeError, ValueError):
            return False

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry):
        module = self.module_for(entry)
        if not module:
            return
        guild = entry.guild
        # Discord can deliver an audit entry more than once. Do not count or undo it twice
        # in this process; bounded in-memory state is not a durable exactly-once guarantee.
        entry_id = getattr(entry, "id", None)
        if isinstance(entry_id, int) and not isinstance(entry_id, bool) and entry_id > 0:
            now = time.monotonic()
            seen = self._seen_audit_entries
            while seen and now - next(iter(seen.values())) > 300:
                del seen[next(iter(seen))]
            key = (guild.id, entry_id)
            if key in seen:
                return
            if len(seen) >= 10000:
                del seen[next(iter(seen))]
            seen[key] = now
        get_cog = getattr(self.bot, "get_cog", None)
        if (module == "ban" and _perms.is_bot_developer(getattr(getattr(entry, "target", None), "id", None), self.bot)
                and get_cog and get_cog("DeveloperProtection")):
            return  # independently handled by DeveloperProtection, regardless of antinuke settings
        cfg = await self.cfg(guild.id)
        if not cfg.get("enabled"):
            return
        if module == "serverupdate" and cfg.get("name_change_monitor"):
            # This monitor only reports observed audit entries, including trusted actors.
            # It does not infer malicious intent or take punitive/restorative action.
            before = getattr(entry.before, "name", None)
            after = getattr(entry.after, "name", None)
            if before is not None and after is not None and before != after:
                try:
                    dest = await self._log_channel(guild, cfg)
                    if dest is not None:
                        actor = getattr(entry, "user_id", None)
                        text = f"Audit actor ID: `{actor}`" if actor else "Audit actor unavailable."
                        await dest.send(embed=discord.Embed(title="Antinuke · Server name changed",
                                                           description=text + "\n-# This name-change monitor is alert-only.",
                                                           color=Colors.warn))
                except Exception:
                    log.exception("Failed to send server name monitor alert for guild %s", guild.id)
        actor_id = entry.user_id
        if not actor_id:
            return
        # The role-delete gateway event can trail its audit entry. Give its snapshot
        # a short chance to arrive without consuming it or weakening other rules.
        if getattr(entry, "action", None) == A.role_delete:
            actor = guild.get_member(actor_id)
            rid = getattr(getattr(entry, "target", None), "id", None)
            if has_discord_administrator(actor) and isinstance(rid, int) and rid not in self.snapshots.roles:
                deadline = time.monotonic() + 1.0
                while rid not in self.snapshots.roles and time.monotonic() < deadline:
                    await asyncio.sleep(0.05)
        if self._native_admin_role_action(entry):
            return
        try:
            if await self._trusted(guild, cfg, actor_id):
                return
            if module == "botadd":
                target_id = getattr(entry.target, "id", None)
                if target_id is None:
                    return  # cannot establish whether the bot is explicitly trusted
                if (_perms.is_trusted_bot(target_id)
                        or await self._explicit_whitelist(guild, cfg, target_id)):
                    return
        except TrustLookupError:
            log.warning("Antinuke skipped an event in guild %s because trust could not be verified", guild.id)
            return
        if not self._matters(module, entry):
            return
        who = (guild.id, actor_id)
        t = time.monotonic()
        if self.caught.get(who, 0) > t:  # already caught: undo whatever else lands straight away
            async with self.incident_locks.setdefault(who, asyncio.Lock()):
                return await self._follow_up(guild, actor_id, module, entry)
        if module in UNDOES:  # remembered even when its own rule is off, so it can be undone if they trip another
            recent = self.recent[who]
            recent.append((t, module, entry))
            while recent and t - recent[0][0] > LOOKBACK:
                recent.popleft()
        mod = cfg["modules"].get(module)
        if not mod or not mod.get("on"):
            return

        rule_def = RULE_LOOKUP.get(module)
        def_th = rule_def["threshold"] if rule_def else 3
        def_win = rule_def["window"] if rule_def else 60
        threshold = 1 if module in INSTANT else max(1, int(mod.get("threshold", def_th)))
        window = int(mod.get("window", cfg.get("window", def_win)))
        key = (guild.id, actor_id, module)
        q = self.hits[key]
        q.append(t)
        while q and t - q[0] > window:
            q.popleft()
        if len(q) < threshold:
            return
        del self.hits[key]  # don't keep an empty deque per (guild, user, module) forever
        entries = [(m, e) for _, m, e in self.recent.pop(who, ())]
        if all(e is not entry for _, e in entries):
            entries.append((module, entry))
        self._mark_caught(who, t)
        async with self.incident_locks.setdefault(who, asyncio.Lock()):
            await self.respond(guild, cfg, actor_id, module, entry, threshold, entries=entries)

    @commands.Cog.listener("on_message")
    async def webhook_spam(self, message: discord.Message):
        """A webhook pinging @everyone / @here again and again (a stolen webhook URL, a nuke's last step): delete
        the webhook and what it sent. Only while the antinuke and its Webhook rule are on."""
        if not message.webhook_id or message.guild is None or not getattr(message, "mention_everyone", False):
            return
        cfg = await self.cfg(message.guild.id)
        if not cfg.get("enabled") or not (cfg.get("modules", {}).get("webhook") or {}).get("on"):
            return
        count, window = WEBHOOK_SPAM
        key = (message.guild.id, message.webhook_id)
        now = time.monotonic()
        sent = self.webhook_pings[key]
        sent.append((now, message))
        while sent and now - sent[0][0] > window:
            sent.popleft()
        if len(sent) < count:
            return
        messages = [m for _, m in sent]
        del self.webhook_pings[key]
        reason = "Antinuke: webhook spamming @everyone"
        done, problems, name = [], [], f"webhook {message.webhook_id}"
        try:
            hook = await self.bot.fetch_webhook(message.webhook_id)
            name = display(hook)
            await hook.delete(reason=reason)
            done.append(f"deleted the webhook {name}")
        except discord.NotFound:
            done.append("the webhook was already gone")
        except discord.HTTPException as e:
            problems.append(f"couldn't delete the webhook (Discord said {e.status})")
        removed = 0
        for m in messages:
            try:
                await m.delete()
                removed += 1
            except discord.HTTPException:
                pass
        if removed:
            done.append(f"deleted {removed} message{'s' if removed != 1 else ''} it sent")
        channel = await self._log_channel(message.guild, cfg)
        if channel is None:
            return
        from core import logembeds as fmt
        e = fmt.field_card(Colors.error, "Antinuke — Webhook Spam",
                           header=message.guild.name, icon=fmt._icon(message.guild), fields=[
                               ("Webhook", name, True),
                               ("Channel", message.channel.mention, True),
                               ("Trigger", f"{len(messages)} @everyone pings in {window}s", True),
                               ("Response Actions", "\n".join(f"• {d}" for d in done) if done else None, False),
                               ("Problems", "\n".join(f"• {p}" for p in problems) if problems else None, False),
                           ])
        e.set_footer(text=f"{message.guild.name} • Antinuke alert")
        try:
            await channel.send(embed=e)
        except discord.HTTPException:
            pass

    # ================================================================ hardening: off switch, notices, panic, bots
    def _owner_to_turn_off(self, guild: discord.Guild, user_id: int) -> None:
        """Only the owner (or a developer) can switch the antinuke off."""
        if not is_owner_or_dev(self.bot, guild, user_id):
            raise UserError("Only the **server owner** or a **bot developer** can turn the antinuke off")

    async def security_notice(self, guild: discord.Guild, actor, text: str) -> None:
        """Someone changed who the antinuke trusts, or switched protection off: post it in the antinuke log and DM
        the owner (unless the owner did it), so a hacked staff account can't do it quietly. Best effort: a notice
        that can't be sent never undoes or blocks the change itself."""
        try:
            await self._security_notice(guild, actor, text)
        except Exception:
            pass

    async def _security_notice(self, guild: discord.Guild, actor, text: str) -> None:
        from core import logembeds as fmt
        clean_text = text[:1].upper() + text[1:] if text else text
        subject = actor if hasattr(actor, "name") else None
        e = fmt.field_card(Colors.warn, "Antinuke Updated", subject=subject,
                           header=None if subject else getattr(guild, "name", "Server"),
                           icon=None if subject else fmt._icon(guild), fields=[
                               ("Actor", getattr(actor, "mention", str(actor)), True),
                               ("Change", clean_text, True),
                           ])
        e.set_footer(text=f"{getattr(guild, 'name', 'Server')} • Security notice")
        cfg = await self.cfg(guild.id)
        targets = [await self._log_channel(guild, cfg)]
        owner = getattr(guild, "owner", None)
        if owner is not None and getattr(actor, "id", None) != guild.owner_id:
            targets.append(owner)
        for dest in targets:
            if dest is None:
                continue
            try:
                await dest.send(embed=e)
            except (discord.HTTPException, AttributeError):
                pass

    async def _save_recovery_state(self, guild_id, module, key, state):
        def mutate(cfg):
            if state is None:
                cfg.pop(key, None)
            else:
                cfg[key] = deepcopy(state)
        update = getattr(self.bot.db, "update_config", None)
        if callable(update):
            await update(guild_id, module, mutate)
        else:
            cfg = deepcopy(await self.bot.db.get_config(guild_id, module))
            mutate(cfg)
            writer = getattr(self.bot.db, "set_config_committed", self.bot.db.set_config)
            await writer(guild_id, module, cfg)

    @serialized_recovery
    async def start_panic(self, guild: discord.Guild, by, why: str | None = None) -> list[str]:
        """Panic mode: lock every channel for @everyone, pause invites and DMs, and take the dangerous permissions
        off editable roles. Recovery is best-effort and may require manual repair."""
        cfg = await self.cfg(guild.id)
        if cfg.get("panic"):
            raise UserError("Panic mode is already on. The server owner can lift it with `.an unpanic`")
        if (await self._raid_cfg(guild.id)).get("raid_state"):
            raise UserError("End raid mode and complete recovery before starting panic mode")
        state = {"since": time.time(), "by": getattr(by, "id", None), "roles": {}, "locked": [],
                 "invites": False, "role_before": {}, "restriction_before": restriction_snapshot(guild)}
        async def persist():
            await self._save_recovery_state(guild.id, "antinuke", "panic", state)
        await persist()
        done = []
        for role in sorted(getattr(guild, "roles", []), key=lambda r: -getattr(r, "position", 0)):
            if getattr(role, "managed", False) or not is_dangerous(role.permissions):
                continue
            try:
                if not role < guild.me.top_role:
                    continue
            except Exception:
                continue
            removed = role.permissions.value & DANGEROUS_MASK.value
            state["roles"][str(role.id)] = removed
            state["role_before"][str(role.id)] = role.permissions.value
            await persist()
            try:
                await role.edit(permissions=discord.Permissions(role.permissions.value & ~DANGEROUS_MASK.value),
                                reason="Antinuke: panic mode")
            except discord.HTTPException:
                done.append(f"⚠️ couldn't take the dangerous permissions off @{display(role)}")
        if state["roles"]:
            done.append(f"attempted dangerous-permission removal on {len(state['roles'])} role(s); verify results")
        await lock_channels(guild, state, persist, reason="Antinuke: panic mode")
        done.append(f"attempted lockdown on {len(state['locked'])} channel(s); verify results")
        try:
            until = discord.utils.utcnow() + timedelta(hours=24)
            state["invites"] = True
            state["restriction_applied"] = until.isoformat()
            await persist()
            await guild.edit(invites_disabled_until=until, dms_disabled_until=until, reason="Antinuke: panic mode")
            done.append("paused invites and DMs between members")
        except (discord.HTTPException, TypeError):
            done.append("⚠️ couldn't pause invites: Manage Server required")
        await persist()
        from core import logembeds as fmt
        e = fmt.field_card(Colors.error, "Panic Mode Enabled",
                           subject=by if hasattr(by, "name") else None, fields=[
                               ("Actor", getattr(by, "mention", "Unknown"), True),
                               ("Reason", why or "None", True),
                               ("Response Actions", "\n".join(f"• {fmt.strip_lead_emoji(d)}" for d in done), False),
                               ("Recovery", "Run `.an unpanic` (owner or bot developer); review permissions afterwards.", False),
                           ])
        await self._panic_post(guild, cfg, e)
        return done

    @serialized_recovery
    async def end_panic(self, guild: discord.Guild, by) -> list[str]:
        """Attempt to reverse recorded panic changes; prior settings may not be preserved."""
        cfg = await self.cfg(guild.id)
        state = deepcopy(cfg.get("panic"))
        if not state:
            raise UserError("Panic mode isn't on")
        async def persist():
            await self._save_recovery_state(guild.id, "antinuke", "panic", state)
        done, restored = [], 0
        for role_id, removed in list((state.get("roles") or {}).items()):
            role = guild.get_role(int(role_id))
            if role is None:
                continue
            original = state.get("role_before", {}).get(role_id)
            current = role.permissions.value
            if original is not None and current not in (original, original & ~int(removed)):
                done.append(f"⚠️ @{display(role)} changed independently; recovery retained for manual review")
                continue
            try:
                await role.edit(permissions=discord.Permissions(original if original is not None else current | int(removed)),
                                reason="Antinuke: panic over")
                state["roles"].pop(role_id, None)
                state.get("role_before", {}).pop(role_id, None)
                await persist()
                restored += 1
            except discord.HTTPException:
                done.append(f"⚠️ couldn't give @{display(role)} its permissions back")
        if restored:
            done.append(f"gave {restored} role(s) their permissions back")
        if state.get("locked"):
            done.append(f"unlocked {await restore_locked_channels(guild, state, persist)} channel(s)")
        if state.get("invites"):
            if await restore_restrictions(guild, state, persist, reason="Antinuke: panic over"):
                done.append("restored prior invite and DM restrictions")
            else:
                done.append("⚠️ invite/DM recovery incomplete; records retained")
        pending = bool(state.get("roles") or state.get("locked") or state.get("invites"))
        await self._save_recovery_state(guild.id, "antinuke", "panic", state if pending else None)
        if pending:
            done.append("⚠️ recovery incomplete; retry unpanic or review settings manually")
        from core import logembeds as fmt
        e = fmt.field_card(Colors.warn if pending else Colors.success,
                           "Panic Recovery Incomplete" if pending else "Panic Mode Disabled",
                           subject=by if hasattr(by, "name") else None, fields=[
                               ("Actor", getattr(by, "mention", "Unknown"), True),
                               ("Response Actions", "\n".join(f"• {fmt.strip_lead_emoji(d)}" for d in done) if done else None, False),
                           ])
        await self._panic_post(guild, cfg, e)
        return done

    async def _panic_post(self, guild: discord.Guild, cfg: dict, e: discord.Embed) -> None:
        e.set_footer(text=f"{getattr(guild, 'name', 'Server')} • Antinuke")
        for dest in (await self._log_channel(guild, cfg), getattr(guild, "owner", None)):
            if dest is None:
                continue
            try:
                await dest.send(embed=e)
            except (discord.HTTPException, AttributeError):
                pass

    @commands.Cog.listener("on_member_join")
    async def quarantine_new_bot(self, member: discord.Member):
        """A bot that joins loses its dangerous permissions until the owner approves it, whoever added it (a
        whitelisted account can be hacked too). Bots the owner adds themselves are trusted straight away."""
        if not getattr(member, "bot", False) or member.guild is None:
            return
        from core import perms as _perms
        if _perms.is_trusted_bot(member.id):
            return  # built-in trusted bots keep their permissions
        guild = member.guild
        cfg = await self.cfg(guild.id)
        if not cfg.get("enabled") or cfg.get("bot_quarantine") is False:
            return
        await asyncio.sleep(2)  # let Discord attach the bot's own role and write the audit entry
        cfg = await self.cfg(guild.id)
        if not cfg.get("enabled") or cfg.get("bot_quarantine") is False:
            return
        # Use the member's current roles; do not turn a whitelist role into a permanent ID entry.
        current = guild.get_member(member.id) or member
        if await self._explicit_whitelist(guild, cfg, member.id, member=current):
            return
        member = current
        adder = None
        try:
            async for e in guild.audit_logs(limit=5, action=A.bot_add):
                if getattr(e.target, "id", None) == member.id:
                    adder = e.user
                    break
        except Exception:
            pass
        if adder is not None and is_owner_or_dev(self.bot, guild, adder.id):
            return
        record = {"roles": {}, "removed": []}
        lines = []
        for role in getattr(member, "roles", []):
            if role.is_default() or not is_dangerous(role.permissions):
                continue
            try:
                if not role < guild.me.top_role:
                    lines.append(f"⚠️ @{display(role)} is above bot role hierarchy; could not modify")
                    continue
            except Exception:
                lines.append(f"⚠️ Could not verify hierarchy for @{display(role)}; review manually")
                continue
            try:
                if getattr(role, "managed", False):  # the bot's own role: take the permissions off it
                    removed = role.permissions.value & DANGEROUS_MASK.value
                    await role.edit(permissions=discord.Permissions(role.permissions.value & ~DANGEROUS_MASK.value),
                                    reason="Antinuke: new bot quarantined until the owner approves it")
                    record["roles"][str(role.id)] = removed
                    lines.append(f"Removed elevated permissions from managed role @{display(role)}")
                else:
                    await member.remove_roles(role, reason="Antinuke: new bot quarantined until the owner approves it")
                    record["removed"].append(role.id)
                    lines.append(f"Removed role @{display(role)}")
            except discord.HTTPException as e:
                lines.append(f"⚠️ Failed to modify @{display(role)} (HTTP {e.status})")
        changed = bool(record["roles"] or record["removed"])
        if not changed and not lines:
            return  # no dangerous roles were found
        if changed:
            cfg.setdefault("quarantined_bots", {})[str(member.id)] = record
            await self.save(guild.id, cfg)
        from core import logembeds as fmt
        partial = any(line.startswith("⚠️") for line in lines)
        title = "Bot Quarantined" if changed else "Bot Quarantine Failed"
        status_note = ("Some role updates failed — review permissions manually"
                       if partial else "Elevated permissions restricted pending owner approval")
        clean_lines = "\n".join(f"• {fmt.strip_lead_emoji(x)}" for x in lines)
        e = fmt.field_card(Colors.warn if changed and not partial else Colors.error, title,
                           subject=member if hasattr(member, "name") else None, fields=[
                               ("Bot", member.mention, True),
                               ("Added By", adder.mention if adder is not None else "Unknown", True),
                               ("Status", status_note, False),
                               ("Response Actions", shorten(clean_lines, 1024), False),
                           ])
        e.set_footer(text=(f"Bot ID: {member.id} • {guild.name} • Approve via button or .an approve @bot" if changed
                           else f"Bot ID: {member.id} • {guild.name} • Manual review required"))
        view = discord.ui.View(timeout=None).add_item(ApproveBotButton(guild.id, member.id)) if changed else None
        for dest in (await self._log_channel(guild, cfg), getattr(guild, "owner", None)):
            if dest is None:
                continue
            try:
                await dest.send(embed=e, view=view)
            except (discord.HTTPException, AttributeError):
                pass

    async def approve_bot(self, guild: discord.Guild, bot_id: int, by) -> str:
        """Give a quarantined bot back what was taken from it."""
        cfg = await self.cfg(guild.id)
        records = cfg.get("quarantined_bots") or {}
        record = records.get(str(bot_id))
        if record is None:
            return "That bot isn't quarantined (already approved, or it left)."
        # Do not consume the quarantine record if protections cannot be read.
        protected = await self.bot.db.get_config(guild.id, "roleblacklist")
        hard_roles = set(protected.get("hard_roles", []))
        records.pop(str(bot_id))
        await self.save(guild.id, cfg)
        member = guild.get_member(bot_id)
        reason = f"Antinuke: bot approved by {by}"
        for role_id, removed in record.get("roles", {}).items():
            role = guild.get_role(int(role_id))
            if role is not None:
                try:
                    await role.edit(permissions=discord.Permissions(role.permissions.value | int(removed)), reason=reason)
                except discord.HTTPException:
                    pass
        withheld = [rid for rid in record.get("removed", []) if rid in hard_roles]
        give = [r for r in (guild.get_role(rid) for rid in record.get("removed", [])) if r is not None and r.id not in hard_roles]
        if member is not None and give:
            try:
                await member.add_roles(*give, reason=reason)
            except discord.HTTPException:
                pass
        name = getattr(member, "mention", f"<@{bot_id}>")
        note = f" · {len(withheld)} hard-blacklisted role(s) not restored" if withheld else ""
        await self.security_notice(guild, by, f"approved the bot {name}{note}")
        return f"approved {name}{note}"

    def _mark_caught(self, who: tuple[int, int], now: float) -> None:
        for key in [k for k, until in self.caught.items() if until <= now]:
            del self.caught[key]
            self.intercepted_role_grants.pop(key, None)
            lock = self.incident_locks.get(key)
            if lock is not None and not lock.locked():
                self.incident_locks.pop(key, None)
        self.caught[who] = now + CAUGHT_FOR

    def _remember_role_grants(self, who: tuple[int, int], entries: list[tuple[str, object]]) -> set[tuple[int, int]]:
        """Do not restore a role we intercepted as a dangerous grant in the same caught window."""
        grants = self.intercepted_role_grants.setdefault(who, set())
        for module, entry in entries:
            if module != "permissions" or entry is None or entry.action != A.member_role_update:
                continue
            member_id = getattr(getattr(entry, "target", None), "id", None)
            for role in _given_roles(entry):
                role_id = getattr(role, "id", None)
                permissions = getattr(role, "permissions", None)
                if member_id and role_id and (permissions is None or is_dangerous(permissions)):
                    grants.add((member_id, role_id))
        return grants

    async def _follow_up(self, guild: discord.Guild, actor_id: int, module: str, entry) -> None:
        """Something else done by a user who was just caught (requests already in flight): undo it and add it to
        their alert."""
        reason = f"Antinuke: {MODULES.get(module, module)}"
        grants = self._remember_role_grants((guild.id, actor_id), [(module, entry)])
        lines = await self._revert_all(guild, [(module, entry)], reason, {}, protected_grants=grants, actor_id=actor_id)
        inc = next((i for k, i in self.incidents.items() if k[0] == guild.id and k[1] == actor_id), None)
        if inc is None or not lines:
            return
        inc.undone += [x for x in lines if not x.startswith("⚠️")]
        inc.problems += [x.removeprefix("⚠️ ") for x in lines if x.startswith("⚠️") and x.removeprefix("⚠️ ")
                         not in inc.problems]
        for msg, footer in list(inc.messages):
            try:
                await msg.edit(embed=alert_embed(inc, footer))
            except discord.HTTPException:
                pass

    # ================================================================ bot-command guard
    async def _explicit_whitelist(self, guild, cfg: dict, user_id: int, *, member=None) -> bool:
        """Explicit user/bot or role exemption; role membership must be verifiable."""
        if user_id in cfg.get("whitelist", []):
            return True
        trusted_roles = set(cfg.get("whitelist_roles", []))
        if not trusted_roles:
            return False
        if member is None:
            member = guild.get_member(user_id)
        if member is None:
            fetch = getattr(guild, "fetch_member", None)
            if not callable(fetch):
                raise TrustLookupError("Member role data unavailable")
            try:
                member = await fetch(user_id)
            except (discord.HTTPException, asyncio.TimeoutError, OSError) as exc:
                raise TrustLookupError("Member role data unavailable") from exc
        roles = getattr(member, "roles", None)
        if roles is None:
            raise TrustLookupError("Member role data unavailable")
        return any(getattr(role, "id", None) in trusted_roles for role in roles)

    async def _trusted(self, guild: discord.Guild, cfg: dict, user_id: int) -> bool:
        from core import perms as _perms
        if user_id in (guild.owner_id, self.bot.user.id) or user_id in cfg.get("admins", []) \
                or _perms.is_bot_developer(user_id, self.bot) \
                or _perms.is_trusted_bot(user_id) or _perms.is_whitelisted_person(user_id):
            return True
        if await self._explicit_whitelist(guild, cfg, user_id):
            return True
        try:
            rbl_cfg = await self.bot.db.get_config(guild.id, "roleblacklist")
            if user_id in rbl_cfg.get("authorized", []):
                return True
        except Exception as exc:
            raise TrustLookupError("Role blacklist trust unavailable") from exc
        return False

    async def guard(self, ctx: Context, module: str, amount: int = 1) -> None:
        """Count a destructive action done *through the bot* against the member who ran the command.

        Discord's audit log credits those actions to the bot, which the audit-log listener ignores, so without
        this anyone with bot permissions (a permission level or fake perms) could ban/delete freely while
        antinuke watched nothing. Uses the same modules, thresholds, window and counter as direct actions,
        but *blocks* the action that would hit the threshold instead of reacting after it happened.
        """
        guild = ctx.guild
        cfg = await self.cfg(guild.id)
        mod = cfg["modules"].get(module)
        if not cfg.get("enabled") or not mod or not mod.get("on") or mod.get("command", True) is False:
            return
        try:
            trusted = await self._trusted(guild, cfg, ctx.author.id)
        except TrustLookupError as exc:
            raise UserError("Cannot verify antinuke trust right now; the action was not run") from exc
        if trusted:
            return
        rule_def = RULE_LOOKUP.get(module)
        def_th = rule_def["threshold"] if rule_def else 3
        def_win = rule_def["window"] if rule_def else 60
        threshold = 1 if module in INSTANT else max(1, int(mod.get("threshold", def_th)))
        window = int(mod.get("window", cfg.get("window", def_win)))
        key = (guild.id, ctx.author.id, module)
        q = self.hits[key]
        t = time.monotonic()
        while q and t - q[0] > window:
            q.popleft()
        if amount > 1 and amount >= threshold:
            # one bulk request (e.g. massban) over the limit: refuse, but don't treat it as an attack
            if not q:
                self.hits.pop(key, None)
            raise UserError(f"🛡️ That would {VERBS.get(module, module)} **{amount}** at once — over this server's "
                            f"antinuke limit ({threshold} per {window}s). The server owner or a bot developer "
                            f"has to do this.")
        if len(q) + amount >= threshold:
            del self.hits[key]
            who = (guild.id, ctx.author.id)
            earlier = [(m, e) for _, m, e in self.recent.pop(who, ())]  # what they did directly in Discord
            self._mark_caught(who, t)
            async with self.incident_locks.setdefault(who, asyncio.Lock()):
                await self.respond(guild, cfg, ctx.author.id, module, None, threshold, via=ctx.command.qualified_name,
                                   entries=earlier)
            raise UserError(f"🛡️ Antinuke blocked this: **{LABELS.get(module, module)}** limit reached "
                            f"({threshold} per {window}s). The server owner has been alerted.")
        q.extend([t] * amount)

    async def _revoke_bot_perms(self, guild: discord.Guild, user_id: int,
                                removed_ids: dict[int, set[int]] | None = None, member=None) -> list[str]:
        """Take away powers granted *through the bot*: a permission level and roles carrying fake perms."""
        done = []
        levels = await self.bot.db.get_config(guild.id, "permlevels")
        if (levels.get("users") or {}).pop(str(user_id), None) is not None:
            await self.bot.db.set_config(guild.id, "permlevels", levels)
            done.append("revoked their bot permission level")
        member = member or guild.get_member(user_id)
        if member:
            fake = await self.bot.db.get_config(guild.id, "fakeperms")
            fake_roles = [r for r in member.roles if fake.get(str(r.id))]
            roles = [r for r in fake_roles if self._manageable_role(guild, r)]
            for role in fake_roles:
                if role not in roles:
                    done.append(f"⚠️ couldn't remove fake-permission role {role.name} (not removable by the bot; "
                                "check manually)")
            removed = 0
            for role in roles:
                try:
                    await member.remove_roles(role, reason="Antinuke: revoke fake permissions")
                    if removed_ids is not None:
                        removed_ids.setdefault(user_id, set()).add(role.id)
                    removed += 1
                except discord.HTTPException as e:
                    done.append(f"⚠️ couldn't remove fake-permission role {role.name} ({role_failure(e)})")
            if removed:
                done.append(f"removed {removed} fake-permission role(s)")
        return done

    async def respond(self, guild: discord.Guild, cfg: dict, actor_id: int, module: str, entry, threshold: int = 1,
                      via: str | None = None, entries: list[tuple[str, object]] | None = None):
        if entries is None:
            entries = [(module, entry)] if entry is not None else []
        grants = self._remember_role_grants((guild.id, actor_id), entries)
        removed_ids: dict[int, set[int]] = {}
        actor = guild.get_member(actor_id)
        mod = cfg.get("modules", {}).get(module, {})
        rule_def = RULE_LOOKUP.get(module)
        if module == "permissions":
            punishment = "strip"  # granting dangerous permissions is answered by taking them back, never a ban
        else:
            punishment = mod.get("punishment") or cfg.get("punishment", rule_def["punishment"] if rule_def else "ban")
        resolution_error = None
        if actor is None and punishment == "strip":
            actor, resolution_error = await self._resolve_strip_actor(guild, actor_id)
        user = actor or self.bot.get_user(actor_id)
        if user is None:
            try:
                user = await self.bot.fetch_user(actor_id)
            except discord.HTTPException:
                user = None
        # snapshot before punishment strips anything; highest role first
        roles_held = [r.name for r in reversed(actor.roles[1:])] if actor else []
        window = mod.get("window") or cfg.get("window", rule_def["window"] if rule_def else 60)
        reason = f"Antinuke: {MODULES.get(module, module)}"

        # member id -> (member, removed role names, "target" | "actor"), for the notice DMs
        stripped: dict[int, tuple] = {}
        undone = [f"blocked the `{via}` command"] if via else []
        # Strip bot-granted powers first, so a kick (or a failed punishment) doesn't leave them armed.
        undone += await self._revoke_bot_perms(guild, actor_id, removed_ids, actor)
        # permission grants are taken back before the punishment (it decides what is left to strip); everything
        # slow (rebuilding channels and roles, unbanning) comes after it, so the attacker is stopped first
        undone += await self._revert_all(guild, [x for x in entries if x[0] == "permissions"], reason, stripped,
                                         protected_grants=grants, removed_ids=removed_ids, actor_id=actor_id)
        result = await self._punish(guild, actor, actor_id, module, punishment, reason, stripped, removed_ids, resolution_error)
        undone += await self._revert_all(guild, [x for x in entries if x[0] != "permissions"], reason, stripped,
                                         protected_grants=grants, removed_ids=removed_ids, actor_id=actor_id)
        problems = [line.removeprefix("⚠️ ") for line in undone if line.startswith("⚠️")]
        undone = [line for line in undone if not line.startswith("⚠️")]

        await self._notify_stripped(guild, stripped)
        await self._send_alert(guild, cfg, actor_id, module, dict(
            guild=guild, user=user, actor_id=actor_id, module=module, threshold=threshold, window=window,
            via=via, roles=roles_held, result=result, undone=undone, problems=problems))

    @staticmethod
    def _manageable_role(guild: discord.Guild, role) -> bool:
        is_default = getattr(role, "is_default", None)
        if (getattr(role, "id", None) == getattr(guild, "id", None) or (callable(is_default) and is_default())
                or getattr(role, "managed", False)):
            return False
        top_role = getattr(getattr(guild, "me", None), "top_role", None)
        if top_role is None:
            return False
        try:
            return role < top_role
        except (AttributeError, TypeError):
            return getattr(role, "position", 0) < getattr(top_role, "position", 0)

    @staticmethod
    def _strippable(guild: discord.Guild, role) -> bool:
        return is_dangerous(getattr(role, "permissions", None)) and Antinuke._manageable_role(guild, role)

    @staticmethod
    def _below_me(guild: discord.Guild, member) -> bool:
        try:
            return member.top_role < guild.me.top_role
        except Exception:
            return getattr(member.top_role, "position", 0) < getattr(guild.me.top_role, "position", 0)

    async def _revert_all(self, guild: discord.Guild, entries: list[tuple[str, object]], reason: str,
                          stripped: dict, *, protected_grants: set[tuple[int, int]] | None = None,
                          removed_ids: dict[int, set[int]] | None = None, actor_id: int | None = None) -> list[str]:
        """Undo everything in `entries`. Deleted roles are rebuilt before deleted channels, so channel overwrites
        that pointed at a deleted role point at its replacement."""
        lines: list[str] = []
        wanted: dict[str, list[int]] = {"role": [], "channel": []}
        for module, entry in entries:
            if entry is None:
                continue
            target_id = getattr(getattr(entry, "target", None), "id", None)
            if module == "roledelete" and target_id:
                wanted["role"].append(target_id)
            elif module == "channeldelete" and target_id:
                wanted["channel"].append(target_id)
            else:
                try:
                    lines += await self._revert(guild, module, entry, reason, stripped, protected_grants, removed_ids, actor_id)
                except Exception as e:  # never let one failed undo stop the rest or the alert
                    lines.append(f"⚠️ couldn't undo {LABELS.get(module, module).lower()} ({type(e).__name__})")
        snaps: dict[str, list[dict]] = {"role": [], "channel": []}
        for kind, ids in wanted.items():
            for i, object_id in enumerate(ids):
                snap = await self.snapshots.wait_for(kind, object_id, timeout=3.0 if i == 0 else 0.5)
                if snap:
                    snaps[kind].append(snap)
                else:
                    lines.append(f"⚠️ couldn't rebuild a deleted {kind}: I had no copy of it")
        role_map: dict[int, object] = {}
        if snaps["role"]:
            protection = await self.bot.db.get_config(guild.id, "roleblacklist")
            hard_roles = set(protection.get("hard_roles", []))
            held_back = [snap for snap in snaps["role"] if snap["id"] in hard_roles]
            snaps["role"] = [snap for snap in snaps["role"] if snap["id"] not in hard_roles]
            if held_back:
                lines.append(f"⚠️ didn't automatically rebuild {len(held_back)} hard-blacklisted role(s); review manually")
        if snaps["role"]:
            role_map, made = await restore_roles(guild, snaps["role"], reason)
            lines += made
            lines += await self._carry_role_settings(guild, role_map)
        if snaps["channel"]:
            lines += await restore_channels(guild, snaps["channel"], role_map, reason)
        return lines

    async def _revert(self, guild: discord.Guild, module: str, entry, reason: str, stripped: dict,
                      protected_grants: set[tuple[int, int]] | None = None,
                      removed_ids: dict[int, set[int]] | None = None, actor_id: int | None = None) -> list[str]:
        """Undo one thing the attacker did where that's safe. Returns lines for the alert ("⚠️ …" for failures)."""
        if entry is None:  # the bot-command guard blocked the action before it happened
            return []
        target = getattr(entry, "target", None)
        target_id = getattr(target, "id", None)
        try:
            if module == "botadd" and isinstance(target, (discord.Member, discord.User, discord.Object)):
                await guild.ban(target, reason="Antinuke: unauthorized bot")
                return [f"banned the bot {display(target)}"]
            if module == "ban" and target_id:
                await guild.unban(discord.Object(target_id), reason=reason)
                return [f"unbanned {display(target)}"]
            if module == "unban" and target_id:
                await guild.ban(discord.Object(target_id), reason=reason)
                return [f"banned again {display(target)}"]
            if module == "channelcreate" and target_id:
                channel = guild.get_channel(target_id)
                if channel is not None:
                    await channel.delete(reason=reason)
                    return [f"deleted #{display(channel)}"]
                return []
            if module == "rolecreate" and target_id:
                role = guild.get_role(target_id)
                if role is not None and not getattr(role, "managed", False):
                    await role.delete(reason=reason)
                    return [f"deleted @{display(role)}"]
                return []
            if module == "webhook" and target_id:
                hook = await self.bot.fetch_webhook(target_id)
                await hook.delete(reason=reason)
                return [f"deleted the webhook {display(hook)}"]
            if module == "roleinvite":
                code = getattr(target, "code", None) or getattr(entry.after, "code", None)
                if code:
                    await self.bot.delete_invite(code, reason=reason)
                    return [f"deleted the invite {code}"]
                return []
            if module == "permissions" and entry.action == A.role_update and isinstance(target, discord.Role):
                before = getattr(entry.before, "permissions", None)
                if before is not None:
                    await target.edit(permissions=before, reason=reason)
                    return [f"reverted the permissions on {target.name}"]
            elif module == "permissions" and entry.action in (A.overwrite_create, A.overwrite_update) \
                    and isinstance(target, discord.abc.GuildChannel):
                ow_target = getattr(entry.extra, "id", None) and (
                    guild.get_role(entry.extra.id) or guild.get_member(entry.extra.id))
                if ow_target is not None:
                    ow = target.overwrites_for(ow_target)
                    for perm, value in OVERWRITE_DANGEROUS:
                        if value and getattr(ow, perm) is True:
                            setattr(ow, perm, None)
                    await target.set_permissions(ow_target, overwrite=ow, reason=reason)
                    return [f"removed staff overwrites in #{target.name}"]
            elif module == "permissions" and entry.action in (A.member_role_update, A.member_update) \
                    and (target := guild.get_member(target_id) or target) is not None \
                    and hasattr(target, "remove_roles"):  # by ID: an uncached member arrives as a bare object
                given = _given_roles(entry)
                if not given:
                    return ["⚠️ couldn't identify the granted roles; review the member manually"]
                already = (removed_ids or {}).get(target.id, set())
                added = [r for r in given if self._strippable(guild, r) and r.id not in already]
                failed = [r for r in given if getattr(r, "permissions", None) is None or
                          (is_dangerous(getattr(r, "permissions", None)) and not self._strippable(guild, r))]
                lines = []
                if failed:
                    lines.append("⚠️ couldn't remove or verify granted role(s): " +
                                 ", ".join(getattr(r, "name", str(r.id)) for r in failed))
                removed = []
                for role in added:
                    try:
                        await target.remove_roles(role, reason=reason)
                        removed.append(role)
                        if removed_ids is not None:
                            removed_ids.setdefault(target.id, set()).add(role.id)
                    except discord.HTTPException as e:
                        lines.append(f"⚠️ couldn't remove granted role {role.name} ({role_failure(e)})")
                if removed:
                    previous = stripped.get(target.id)
                    names = list(previous[1]) if previous else []
                    names.extend(r.name for r in removed)
                    stripped[target.id] = (target, names, "target")
                    lines.insert(0, f"removed {', '.join(r.name for r in removed)} from {display(target)}")
                return lines
            elif module == "memberroles" and (member := guild.get_member(target_id or 0)) is not None:
                return await self._revert_member_roles(guild, member, entry, reason, protected_grants, actor_id)
            elif module == "channelupdate" and isinstance(target, discord.abc.GuildChannel):
                changes = {f: getattr(entry.before, f) for f in CHANNEL_FIELDS
                           if getattr(entry.before, f, None) is not None
                           and getattr(entry.before, f, None) != getattr(entry.after, f, None)}
                if changes:
                    await target.edit(reason=reason, **changes)
                    return [f"restored #{changes.get('name', target.name)}"]
            elif module == "roleupdate" and isinstance(target, discord.Role):
                changes = {f: getattr(entry.before, f) for f in ROLE_FIELDS
                           if getattr(entry.before, f, None) is not None
                           and getattr(entry.before, f, None) != getattr(entry.after, f, None)}
                if changes and not getattr(target, "managed", False):
                    await target.edit(reason=reason, **changes)
                    return [f"restored @{changes.get('name', target.name)}"]
            elif module == "timeout" and isinstance(target, discord.Member):
                await target.timeout(None, reason=reason)
                return [f"removed the timeout from {target}"]
            elif module in ("vanity", "serverupdate"):
                changes, done = {}, []
                before_name = getattr(entry.before, "name", None)
                if before_name and before_name != getattr(entry.after, "name", None):
                    changes["name"], done = before_name, done + ["restored the server name"]
                before_vanity = getattr(entry.before, "vanity_url_code", None)
                if before_vanity and before_vanity != getattr(entry.after, "vanity_url_code", None):
                    changes["vanity_code"], done = before_vanity, done + ["restored the vanity URL"]
                if changes:
                    await guild.edit(reason=reason, **changes)
                return done
        except discord.NotFound:
            return []  # already gone
        except discord.HTTPException as e:
            return [f"⚠️ couldn't undo {LABELS.get(module, module).lower()} (Discord said {e.status})"]
        return []

    async def _carry_role_settings(self, guild: discord.Guild, role_map: dict) -> list[str]:
        """A rebuilt role gets a new ID from Discord. Move everything this bot keyed by the old ID onto the new one,
        so a rebuilt blacklisted role is still blacklisted, and permission levels, fake permissions and antinuke
        whitelists given to the role still apply."""
        moved = {int(old): getattr(new, "id", None) for old, new in role_map.items() if getattr(new, "id", None)}
        if not moved:
            return []
        db, kept = self.bot.db, set()

        def swap_list(values: list) -> bool:
            hit = False
            for i, v in enumerate(values):
                if v in moved:
                    values[i], hit = moved[v], True
            return hit

        def swap_keys(mapping: dict) -> bool:
            hit = False
            for old, new in moved.items():
                if str(old) in mapping:
                    mapping[str(new)], hit = mapping.pop(str(old)), True
            return hit

        problems = []
        for module, label in (("roleblacklist", "role blacklist"), ("permlevels", "permission levels"),
                              ("fakeperms", "fake permissions"), ("antinuke", "antinuke whitelist")):
            try:
                doc = deepcopy(await db.get_config(guild.id, module))
                if not isinstance(doc, dict):
                    raise ValueError("invalid configuration")
                if module == "roleblacklist":
                    changed = swap_list(doc.setdefault("roles", [])) | swap_list(doc.setdefault("authorized", []))
                elif module == "permlevels":
                    changed = swap_keys(doc.setdefault("roles", {}))
                elif module == "fakeperms":
                    changed = swap_keys(doc)
                else:
                    changed = swap_list(doc.setdefault("whitelist_roles", []))
                if changed:
                    await db.set_config_committed(guild.id, module, doc)
                    kept.add(label)
            except Exception as exc:
                log.warning("Rebuilt role settings not confirmed in guild %s (%s)", guild.id, type(exc).__name__)
                problems.append(f"⚠️ {label} transfer was not confirmed; review configuration before retrying")
        return ([f"kept the rebuilt roles' {', '.join(sorted(kept))}"] if kept else []) + problems

    async def _blacklist_allows(self, guild: discord.Guild, member) -> tuple[set[int], bool]:
        """(blacklisted role IDs, whether this member may hold them): the same people the role blacklist lets
        keep them (developers, the owner, authorized members and roles)."""
        from core import perms as _perms
        cfg = await self.bot.db.get_config(guild.id, "roleblacklist")
        authorized = set(cfg.get("authorized", []))
        allowed = (_perms.is_bot_developer(member.id, self.bot) or member.id == guild.owner_id
                   or member.id in authorized
                   or any(getattr(r, "id", 0) in authorized for r in getattr(member, "roles", [])))
        return set(cfg.get("roles", [])), allowed

    async def _revert_member_roles(self, guild: discord.Guild, member: discord.Member, entry, reason: str,
                                   protected_grants: set[tuple[int, int]] | None = None,
                                   actor_id: int | None = None) -> list[str]:
        """Give back the roles that were taken and take back the ones that were given (ones I'm allowed to touch).
        A blacklisted role is only given back to someone the blacklist lets hold it: the bot giving a role counts
        as authorized there, so putting it back on anyone else would quietly authorize them."""
        def mine(role) -> bool:
            real = guild.get_role(getattr(role, "id", 0))
            if real is None or getattr(real, "managed", False) or real.is_default():
                return False
            try:
                return real < guild.me.top_role
            except Exception:
                return False
        removed = [guild.get_role(r.id) for r in (getattr(entry.before, "roles", None) or []) if mine(r)]
        added = [guild.get_role(r.id) for r in (getattr(entry.after, "roles", None) or []) if mine(r)]
        lines = []
        conflicts = [r for r in removed if (member.id, r.id) in (protected_grants or set())]
        if conflicts:
            removed = [r for r in removed if r not in conflicts]
            lines.append(f"⚠️ didn't restore {', '.join(r.name for r in conflicts)} to {display(member)}: "
                         "a conflicting permission grant was intercepted; review manually")
        if member.id == actor_id and removed:
            # Any role may grant bot-only permissions or other access, even if Discord permissions look safe.
            lines.append(f"⚠️ didn't restore role {', '.join(r.name for r in removed)} to the attacker; check manually")
            removed = []
        blacklisted, allowed = await self._blacklist_allows(guild, member)
        protection_cfg = await self.bot.db.get_config(guild.id, "roleblacklist")
        hard_roles = set(protection_cfg.get("hard_roles", []))
        held_back = [r for r in removed if r.id in hard_roles or (r.id in blacklisted and not allowed)]
        if held_back:
            removed = [r for r in removed if r not in held_back]
            lines.append(f"didn't give {display(member)} back {', '.join(r.name for r in held_back)}: "
                         "blacklisted, and they aren't authorized")
        if removed:
            await member.add_roles(*removed, reason=reason)
            lines.append(f"gave {display(member)} back {', '.join(r.name for r in removed)}")
        if added:
            await member.remove_roles(*added, reason=reason)
            lines.append(f"took {', '.join(r.name for r in added)} from {display(member)}")
        return lines

    @staticmethod
    async def _resolve_strip_actor(guild: discord.Guild, actor_id: int):
        fetch = getattr(guild, "fetch_member", None)
        if fetch is None:
            return None, "⚠️ Strip not attempted: attacker is not cached; membership could not be verified"
        try:
            actor = await fetch(actor_id)
        except discord.NotFound as e:
            if e.code == 10007:
                return None, "Nothing to strip: Discord reports the attacker is no longer a member"
            return None, "⚠️ Strip not attempted: Discord could not resolve the attacker (404)"
        except discord.HTTPException as e:
            return None, f"⚠️ Strip not attempted: couldn't fetch the attacker (Discord said {e.status})"
        except (OSError, asyncio.TimeoutError):
            return None, "⚠️ Strip not attempted: couldn't reach Discord to verify the attacker"
        if actor is None:
            return None, "⚠️ Strip not attempted: attacker could not be resolved"
        return actor, None

    async def _punish(self, guild: discord.Guild, actor, actor_id: int, module: str, punishment: str, reason: str,
                      stripped: dict, removed_ids: dict[int, set[int]] | None = None,
                      resolution_error: str | None = None) -> str:
        """Punish the attacker and report individual strip successes and failures."""
        word = {"ban": "Ban", "kick": "Kick", "strip": "Strip"}.get(punishment, punishment.title())
        removed_ids = removed_ids if removed_ids is not None else {}
        try:
            if actor is None:
                if module == "permissions" or punishment == "strip":
                    if resolution_error:
                        return resolution_error
                    actor, error = await self._resolve_strip_actor(guild, actor_id)
                    if error:
                        return error
                else:
                    await guild.ban(discord.Object(actor_id), reason=reason)
                    return "Banned (they had already left the server)"
            if not self._below_me(guild, actor):
                return "⚠️ Not punished: their top role is above mine. Move my role higher."
            if punishment == "kick":
                await actor.kick(reason=reason)
                return "Kicked"
            if punishment == "strip" or module == "permissions":
                already = removed_ids.get(actor_id, set())
                dangerous = [r for r in actor.roles if is_dangerous(getattr(r, "permissions", None))
                             and r.id not in already]
                roles = [r for r in dangerous if self._manageable_role(guild, r)]
                prev = stripped.get(actor.id)
                names = list(prev[1]) if prev else []
                failed = [f"{r.name} (not removable by the bot; check manually)"
                          for r in dangerous if r not in roles]
                missing_member = False
                for role in roles:
                    try:
                        await actor.remove_roles(role, reason=reason)
                        removed_ids.setdefault(actor_id, set()).add(role.id)
                        names.append(role.name)
                    except discord.HTTPException as e:
                        failed.append(f"{role.name} ({role_failure(e)})")
                        if isinstance(e, discord.NotFound) and e.code == 10007:
                            missing_member = True
                            break  # Discord confirmed the member no longer exists in this guild
                if names:
                    stripped[actor.id] = (actor, names, "actor")
                if failed:
                    prefix = f"removed {len(names)} staff role(s); " if names else ""
                    note = ("; member not found, remaining roles not attempted. Discord reports the member is "
                            "not in this server; verify membership and review any rejoin" if missing_member else "")
                    return f"⚠️ Strip incomplete: {prefix}couldn't remove {', '.join(failed)}{note}"
                if names:
                    return f"Stripped {len(names)} staff role(s)"
                return "Nothing to strip: they have no remaining staff roles"
            await actor.ban(reason=reason)
            return "Banned"
        except discord.HTTPException as e:
            return f"⚠️ {word} failed (Discord said {e.status})"

    async def _notify_stripped(self, guild: discord.Guild, stripped: dict) -> None:
        """Tell people whose roles the antinuke removed what happened, so it isn't a mystery."""
        for member, names, kind in stripped.values():
            if getattr(member, "bot", False) or not names:
                continue
            roles = ", ".join(f"**{discord.utils.escape_markdown(n)}**" for n in names)
            if kind == "actor":
                text = (f"Veil removed your staff roles ({roles}) in **{discord.utils.escape_markdown(guild.name)}** "
                        f"because you gave out dangerous permissions without being trusted by the server's antinuke.")
            else:
                text = (f"Veil removed {roles} from you in **{discord.utils.escape_markdown(guild.name)}**. "
                        f"They were given to you by someone the server's antinuke doesn't trust.")
            embed = discord.Embed(title="Antinuke · Security notice", color=Colors.error,
                                  description=text + "\n\nIf this was a mistake, ask the server owner to restore them.")
            try:
                await member.send(embed=embed)
            except (discord.HTTPException, AttributeError):
                pass

    async def _log_channel(self, guild: discord.Guild, cfg: dict) -> discord.TextChannel | None:
        """Where alerts are posted: this module's own `log` channel, else the Antinuke channel from `.logs`."""
        channel = guild.get_channel(cfg.get("log") or 0)
        if channel:
            return channel
        get_cog = getattr(self.bot, "get_cog", None)
        logs = get_cog("Logging") if get_cog else None
        return await logs.channel_for(guild, "antinuke") if logs else None

    async def _send_alert(self, guild: discord.Guild, cfg: dict, actor_id: int, module: str, details: dict) -> None:
        """Send the alert card, or update the existing one if the same user tripped the same module just now."""
        now = time.monotonic()
        for k in [k for k, inc in self.incidents.items() if now - inc.last > ALERT_MERGE_WINDOW]:
            del self.incidents[k]
        key = (guild.id, actor_id, module)
        inc = self.incidents.get(key)
        if inc is not None:
            inc.merge(result=details["result"], undone=details["undone"], problems=details["problems"],
                      roles=details["roles"])
            for msg, footer in list(inc.messages):
                try:
                    await msg.edit(embed=alert_embed(inc, footer))
                except discord.HTTPException:
                    pass
            return
        inc = self.incidents[key] = Incident(**details)
        queued = False
        queued_recipients = set()
        manager = getattr(self.bot, "incident_manager", None)
        if manager:
            try:
                await manager.record(kind="antinuke", severity="critical", guild_id=guild.id, actor_id=actor_id,
                                     summary=f"Antinuke threshold reached: {LABELS.get(module, module)}.",
                                     action=inc.result,
                                     details={"Server": guild.name, "Threshold": f"{inc.threshold} in {inc.window}s",
                                              "Restored": ", ".join(inc.undone) or "None reported",
                                              "Rollback issues": ", ".join(inc.problems) or "None reported"},
                                     notify=settings.antinuke_dev_alerts)
                if settings.antinuke_dev_alerts:
                    from core.incidents import recipients
                    queued_recipients = recipients(self.bot)
                    queued = bool(queued_recipients)
            except Exception:
                log.exception("Failed to persist antinuke incident for guild %s; using direct alerts", guild.id)

        jump = discord.ui.View()
        jump.add_item(discord.ui.Button(label="Open server", url=f"https://discord.com/channels/{guild.id}"))
        log_channel = await self._log_channel(guild, cfg)

        targets = [(d, "antinuke alert") for d in (log_channel, guild.owner)
                   if d and not (d is guild.owner and guild.owner_id in queued_recipients)]
        dev_ids, dev_footer = [], "antinuke alert · sent to developers"
        if settings.antinuke_dev_alerts and not queued:
            from cogs.authorization import developers
            dev_ids = sorted(await developers(self.bot))
        for uid in dev_ids:
            if uid == guild.owner_id:
                continue  # already got the owner copy
            try:
                dev = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
            except discord.HTTPException:
                dev = None
            if dev:
                targets.append((dev, dev_footer))

        for dest, footer in targets:
            in_server = dest is log_channel
            try:
                if in_server:
                    msg = await dest.send(embed=alert_embed(inc, footer))
                else:  # a DM: a button back to the server helps; in the server's own channel it doesn't
                    msg = await dest.send(embed=alert_embed(inc, footer), view=jump)
            except (discord.HTTPException, AttributeError, TypeError):
                continue
            if msg is not None and hasattr(msg, "edit"):
                inc.messages.append((msg, footer))
    # ================================================================ status & rules
    async def build_status_embed(self, guild_id: int, prefix: str = ".", guild=None) -> discord.Embed:
        embed = status_embed(await self.cfg(guild_id), prefix)
        if _perms.ghost_guards(guild):
            embed.description += "\n\n" + OVERLAP_NOTE
        return embed

    async def send_status(self, ctx: Context) -> None:
        embed = await self.build_status_embed(ctx.guild.id, ctx.clean_prefix, ctx.guild)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @staticmethod
    def enable_rules(cfg: dict) -> None:
        """Turn the antinuke on, filling in any rule the server hasn't set with its default."""
        cfg["enabled"] = True
        modules = cfg.setdefault("modules", {})
        advanced = set(NEW_RULES)
        for r in ANTINUKE_RULES:
            modules.setdefault(r["key"], {"on": r["key"] not in advanced, "threshold": r["threshold"],
                                          "window": r["window"], "punishment": r["punishment"]})
        for m in MODULES:
            modules.setdefault(m, {"on": m not in advanced, "threshold": DEFAULT_THRESHOLDS.get(m, 3)})

    @staticmethod
    def apply_preset(cfg: dict, target: dict) -> None:
        for k, v in target.items():
            rule_def = RULE_LOOKUP.get(k)
            cfg.setdefault("modules", {})[k] = {
                "on": v.get("on", True),
                "threshold": v.get("threshold", rule_def["threshold"] if rule_def else 3),
                "window": v.get("window", rule_def["window"] if rule_def else 60),
                "punishment": v.get("punishment", rule_def["punishment"] if rule_def else "ban"),
                "command": v.get("command", True),
            }

    async def send_panel(self, ctx: Context) -> None:
        cfg = await self.cfg(ctx.guild.id)
        panel = AntinukePanel(self, ctx.guild, ctx.author.id, cfg, ctx.clean_prefix)
        panel.message = await ctx.send(embed=panel.embed(), view=panel)

    def resolve_action(self, name: str) -> str | None:
        s = name.lower().replace("_", "").replace(" ", "").replace("-", "")
        alias_map = {
            "ban": "ban", "bans": "ban",
            "botadd": "botadd", "bot": "botadd", "bots": "botadd",
            "channelcreate": "channelcreate", "createchannel": "channelcreate",
            "channeldelete": "channeldelete", "deletechannel": "channeldelete",
            "kick": "kick", "kicks": "kick",
            "permissions": "permissions", "permission": "permissions", "perm": "permissions", "perms": "permissions", "grant": "permissions",
            "rolecreate": "rolecreate", "createrole": "rolecreate",
            "roledelete": "roledelete", "deleterole": "roledelete",
            "roleinvite": "roleinvite", "invite": "roleinvite", "invites": "roleinvite",
            "serverupdate": "serverupdate", "guild": "serverupdate", "vanity": "serverupdate", "server": "serverupdate",
            "timeout": "timeout", "mute": "timeout", "timeouts": "timeout",
            "webhook": "webhook", "webhooks": "webhook",
            "emoji": "emoji", "emojidelete": "emoji", "prune": "prune", "memberprune": "prune", "unban": "unban",
            "channelupdate": "channelupdate", "roleupdate": "roleupdate", "memberroles": "memberroles",
        }
        return alias_map.get(s)

    async def _update_rule(self, ctx: Context, action: str, count: int, punishment: str, timeframe: str | int):
        await antinuke_admin(ctx)
        action_key = self.resolve_action(action)
        if not action_key:
            valid = ", ".join(f"`{r['key']}`" for r in ANTINUKE_RULES)
            raise UserError(f"Unknown action `{action}`. Valid actions:\n{valid}")
        punishment = punishment.lower()
        if punishment not in ("ban", "kick", "strip"):
            raise UserError("Punishment must be `ban`, `kick`, or `strip`")
        seconds = parse_timeframe(timeframe)
        if count < 1 or count > 100:
            raise UserError("Count must be between 1 and 100")

        cfg = await self.cfg(ctx.guild.id)
        mod = cfg["modules"].setdefault(action_key, {"on": True})
        mod["on"] = True
        mod["threshold"] = count
        mod["punishment"] = punishment
        mod["window"] = seconds
        await self.save(ctx.guild.id, cfg)

        rule_def = RULE_LOOKUP.get(action_key)
        name = rule_def["name"] if rule_def else action_key
        await ctx.approve(f"set the **{name}** rule to **{count} in {seconds}s** → {punishment}")

    async def _show_rule(self, ctx: Context, action: str):
        cfg = await self.cfg(ctx.guild.id)
        mod = cfg.get("modules", {}).get(action, {})
        rule = RULE_LOOKUP.get(action)
        if not rule:
            if action not in MODULES:
                raise UserError(f"Unknown action `{action}`")
            rule = {"name": LABELS.get(action, action), "threshold": 3, "window": 60, "punishment": "ban"}
        name = rule["name"]
        th = 1 if action in INSTANT else mod.get("threshold", rule["threshold"])
        win = mod.get("window") or cfg.get("window", rule["window"])
        pun = "strip" if action == "permissions" else (mod.get("punishment") or cfg.get("punishment", rule["punishment"]))
        tag_str = f" · {UNDOES[action]}" if action in UNDOES else ""
        state = "on" if mod.get("on") else "off"
        command_note = " · Veil command detection off" if mod.get("command") is False else ""
        await ctx.neutral(f"**{name}** rule: **{th} in {win}s** → {pun}{tag_str} · {state}{command_note}")

    # ================================================================ commands
    @commands.group(aliases=["an"], invoke_without_command=True)
    @commands.guild_only()
    async def antinuke(self, ctx: Context):
        """Show the compact antinuke status and rules

        The status card is read-only. Use `.an panel` for interactive controls.
        """
        await self.send_status(ctx)

    @antinuke.command(name="status", aliases=["config", "settings"])
    async def an_status(self, ctx: Context):
        """Show the compact antinuke status, rules and whitelist"""
        await self.send_status(ctx)

    @antinuke.command(name="panel")
    async def an_panel(self, ctx: Context):
        """Open interactive antinuke settings and advanced rules"""
        await self.send_panel(ctx)

    @antinuke.command(name="health", aliases=["diagnose"])
    async def an_health(self, ctx: Context):
        """Check antinuke readiness and bot permissions"""
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        guild = ctx.guild
        active = sum(bool(mod.get("on")) for mod in cfg.get("modules", {}).values() if isinstance(mod, dict))
        lines = [f"Antinuke: **{'on' if cfg.get('enabled') else 'off'}** · **{active}** rules enabled"]
        if not cfg.get("enabled"):
            lines.append(f"⚠️ Rules won't run until `{ctx.clean_prefix}an toggle on`.")
        elif not active:
            lines.append("⚠️ No rules are enabled.")
        if _perms.ghost_guards(guild):
            lines.append(OVERLAP_NOTE)
        me = getattr(guild, "me", None)
        perms = getattr(me, "guild_permissions", None)
        checks = (("view_audit_log", "View Audit Log"), ("manage_roles", "Manage Roles"),
                  ("manage_channels", "Manage Channels"), ("ban_members", "Ban Members"),
                  ("kick_members", "Kick Members"), ("moderate_members", "Moderate Members"))
        missing = [label for key, label in checks if not getattr(perms, key, False)]
        if perms is None:
            lines.append("⚠️ Bot permissions couldn't be checked.")
        elif missing:
            lines.append("⚠️ Missing permissions: " + ", ".join(missing))
        else:
            lines.append("✅ Core audit and response permissions are present.")
        intents = getattr(self.bot, "intents", None)
        if intents is not None and not getattr(intents, "members", False):
            lines.append("⚠️ Server Members intent is off; member-based checks and restoration may be incomplete.")
        lines.append("-# Permission checks can't guarantee protection: role hierarchy, channel permissions, "
                     "audit events and Discord availability still matter.")
        await ctx.send(embed=discord.Embed(title="Antinuke health", description="\n".join(lines), color=Colors.neutral))

    @antinuke.command(name="namemonitor")
    @commands.guild_only()
    @is_server_owner()
    async def an_namemonitor(self, ctx: Context, enabled: bool = None):
        """Monitor server name changes without automatic punishment

        Opt in with `.an namemonitor on`; alerts are best effort and require audit logs and an antinuke log channel.
        """
        cfg = deepcopy(await self.bot.db.get_config(ctx.guild.id, "antinuke", DEFAULT))
        if enabled is None:
            return await ctx.neutral(f"Server name monitoring is **{'on' if cfg.get('name_change_monitor') else 'off'}**")
        cfg["name_change_monitor"] = enabled
        await self.bot.db.set_config_committed(ctx.guild.id, "antinuke", cfg)
        await ctx.approve(f"turned server name monitoring **{'on' if enabled else 'off'}** · alerts only, no punishment")

    @antinuke.command(name="enable", aliases=["on"])
    async def an_enable(self, ctx: Context):
        """Turn antinuke on"""
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        self.enable_rules(cfg)
        await self.save(ctx.guild.id, cfg)
        await ctx.approve("turned antinuke **on**")

    @antinuke.command(name="disable", aliases=["off"])
    async def an_disable(self, ctx: Context):
        """Turn antinuke off (server owner only)"""
        await antinuke_admin(ctx)
        self._owner_to_turn_off(ctx.guild, ctx.author.id)
        cfg = await self.cfg(ctx.guild.id)
        cfg["enabled"] = False
        await self.save(ctx.guild.id, cfg)
        await self.security_notice(ctx.guild, ctx.author, "turned the antinuke **off**")
        await ctx.approve("turned antinuke **off**")

    @antinuke.command(name="toggle", aliases=["on/off"])
    async def an_toggle(self, ctx: Context, state: str = None):
        """Toggle antinuke, or explicitly set it to on or off"""
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        if state is not None and state.lower() not in ("on", "off"):
            raise UserError("State must be `on` or `off`")
        desired = not cfg.get("enabled") if state is None else state.lower() == "on"
        if not desired:
            self._owner_to_turn_off(ctx.guild, ctx.author.id)
            cfg["enabled"] = False
            await self.security_notice(ctx.guild, ctx.author, "turned the antinuke **off**")
        else:
            self.enable_rules(cfg)
        await self.save(ctx.guild.id, cfg)
        await ctx.approve(f"turned antinuke **{'on' if cfg['enabled'] else 'off'}**")

    @antinuke.command(name="set", aliases=["rule", "configure"])
    async def an_set(self, ctx: Context, action: str, arg2: str, arg3: str = None, arg4: str = None):
        """Configure an antinuke rule

        Example: `.an set ban 3 ban 60s`
        """
        await antinuke_admin(ctx)
        if arg2.lower() in ("on", "enable", "true", "yes", "off", "disable", "false", "no"):
            state = arg2.lower()
            if arg3 is not None and (not arg3.isdigit() or not 1 <= int(arg3) <= 100):
                raise UserError("Threshold must be a number from 1 to 100")
            k = self.resolve_action(action) or action.lower()
            cfg = await self.cfg(ctx.guild.id)
            if k not in MODULES and k not in RULE_LOOKUP:
                raise UserError(f"Unknown module `{action}`")
            threshold = int(arg3) if arg3 else cfg["modules"].get(k, {}).get("threshold", 3)
            cfg["modules"].setdefault(k, {}).update({"on": state in ("on", "enable", "true", "yes"),
                                                       "threshold": threshold})
            await self.save(ctx.guild.id, cfg)
            return await ctx.approve(f"turned `{k}` **{'on' if cfg['modules'][k]['on'] else 'off'}** (threshold **{threshold}**)")
        if arg3 is None or arg4 is None:
            raise UserError(f"Usage: `{ctx.clean_prefix}an set <action> <count> <punishment> <timeframe>` (e.g. `{ctx.clean_prefix}an set ban 3 ban 60s`)")
        try:
            count = int(arg2)
        except ValueError:
            raise UserError(f"Count must be a number, got `{arg2}`")
        await self._update_rule(ctx, action, count, arg3, arg4)

    @antinuke.command(name="module")
    async def an_module(self, ctx: Context, module: str, state: str, threshold: int = None):
        """Turn one antinuke rule on or off

        Example: `.antinuke module ban on 3`
        """
        await antinuke_admin(ctx)
        k = self.resolve_action(module) or module.lower()
        if k not in MODULES and k not in RULE_LOOKUP:
            raise UserError(f"Unknown module. Options: {', '.join(f'`{m}`' for m in MODULES)}")
        cfg = await self.cfg(ctx.guild.id)
        state = state.lower()
        if state not in ("on", "enable", "true", "yes", "off", "disable", "false", "no"):
            raise UserError("State must be `on` or `off`")
        if threshold is None:
            threshold = cfg["modules"].get(k, {}).get("threshold", 3)
        elif not 1 <= threshold <= 100:
            raise UserError("Threshold must be a number from 1 to 100")
        cfg["modules"].setdefault(k, {}).update({"on": state in ("on", "enable", "true", "yes"),
                                                   "threshold": threshold})
        await self.save(ctx.guild.id, cfg)
        await ctx.approve(f"turned `{k}` **{'on' if cfg['modules'][k]['on'] else 'off'}**"
                          + ("" if k in INSTANT else f" (threshold **{threshold}**)"))

    async def _configure_direct(self, ctx: Context, actions: tuple[str, ...], count=None, punishment=None,
                                timeframe=None, flags=None):
        """Configure existing rules without resetting settings not named by the user."""
        if count is None:
            for action in actions:
                await self._show_rule(ctx, action)
            return
        state = str(count).lower()
        if state not in ("on", "off"):
            if len(actions) != 1 or punishment is None or timeframe is None or flags:
                raise UserError(f"Usage: `{ctx.clean_prefix}an {actions[0]} <count> <punishment> <timeframe>`")
            try:
                number = int(count)
            except ValueError:
                raise UserError("Use `on`, `off`, or a numeric count")
            return await self._update_rule(ctx, actions[0], number, punishment, timeframe)

        await antinuke_admin(ctx)
        tokens = " ".join(str(x) for x in (punishment, timeframe, flags) if x is not None).split()
        options = {}
        while tokens:
            flag = tokens.pop(0).lower()
            if flag not in ("--threshold", "--do", "--window", "--command") or not tokens or flag in options:
                raise UserError("Use `--threshold <1-100>`, `--do <ban|kick|strip>`, "
                                "`--window <time>` or `--command <on|off>` once each")
            options[flag] = tokens.pop(0).lower()
        if "--threshold" in options:
            try:
                threshold = int(options["--threshold"])
            except ValueError:
                raise UserError("Threshold must be a number from 1 to 100")
            if not 1 <= threshold <= 100:
                raise UserError("Threshold must be a number from 1 to 100")
            if threshold != 1 and any(a in INSTANT for a in actions):
                raise UserError("This rule always triggers on the first action; its threshold must be 1")
        if "--do" in options and options["--do"] not in ("ban", "kick", "strip"):
            raise UserError("Punishment must be `ban`, `kick`, or `strip`")
        if "permissions" in actions and options.get("--do", "strip") != "strip":
            raise UserError("The permission grant rule always strips roles")
        if "--command" in options and options["--command"] not in ("on", "off"):
            raise UserError("`--command` must be `on` or `off`")
        window = parse_timeframe(options["--window"]) if "--window" in options else None
        cfg = await self.cfg(ctx.guild.id)
        modules = cfg.setdefault("modules", {})
        for action in actions:
            rule = RULE_LOOKUP.get(action, {"threshold": 3, "window": 60, "punishment": "ban"})
            mod = modules.setdefault(action, {"threshold": rule["threshold"], "window": rule["window"],
                                               "punishment": rule["punishment"]})
            mod["on"] = state == "on"
            if "--threshold" in options:
                mod["threshold"] = threshold
            if "--do" in options:
                mod["punishment"] = options["--do"]
            if window is not None:
                mod["window"] = window
            if "--command" in options:
                mod["command"] = options["--command"] == "on"
            if action == "roleinvite":
                cfg["invite_rule_v2"] = True  # an explicitly chosen threshold isn't legacy data
        await self.save(ctx.guild.id, cfg)
        if state == "off" or options.get("--command") == "off":
            await self.security_notice(ctx.guild, ctx.author,
                                       f"changed antinuke rules {', '.join(actions)} "
                                       + ("to off" if state == "off" else "to ignore Veil commands"))
        message = f"turned **{', '.join(actions)}** {state}"
        if len(actions) > 1:
            message += " (each action has its own counter)"
        if options.get("--command") == "off":
            message += "; actions through Veil won't count for these rules"
        if state == "on" and not cfg.get("enabled"):
            message += "; antinuke is still off — enable it to enforce rules"
        await ctx.approve(message)

    @antinuke.command(name="ban")
    async def an_cmd_ban(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure ban rule"""
        await self._configure_direct(ctx, ("ban",), count, punishment, timeframe, flags)

    @antinuke.command(name="botadd", aliases=['bot', 'bots', 'bot_add'])
    async def an_cmd_botadd(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure bot add rule"""
        await self._configure_direct(ctx, ("botadd",), count, punishment, timeframe, flags)

    @antinuke.command(name="channelcreate", aliases=['channel_create'])
    async def an_cmd_channelcreate(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure channel create rule"""
        await self._configure_direct(ctx, ("channelcreate",), count, punishment, timeframe, flags)

    @antinuke.command(name="channeldelete", aliases=['channel_delete'])
    async def an_cmd_channeldelete(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure channel delete rule"""
        await self._configure_direct(ctx, ("channeldelete",), count, punishment, timeframe, flags)

    @antinuke.command(name="kick")
    async def an_cmd_kick(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure kick rule"""
        await self._configure_direct(ctx, ("kick",), count, punishment, timeframe, flags)

    @antinuke.command(name="permissions", aliases=['permission', 'perms'])
    async def an_cmd_permissions(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure permission grant rule"""
        await self._configure_direct(ctx, ("permissions",), count, punishment, timeframe, flags)

    @antinuke.command(name="rolecreate", aliases=['role_create'])
    async def an_cmd_rolecreate(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure role create rule"""
        await self._configure_direct(ctx, ("rolecreate",), count, punishment, timeframe, flags)

    @antinuke.command(name="roledelete", aliases=['role_delete'])
    async def an_cmd_roledelete(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure role delete rule"""
        await self._configure_direct(ctx, ("roledelete",), count, punishment, timeframe, flags)

    @antinuke.command(name="roleinvite", aliases=['invite'])
    async def an_cmd_roleinvite(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure invite spam rule"""
        await self._configure_direct(ctx, ("roleinvite",), count, punishment, timeframe, flags)

    @antinuke.command(name="serverupdate", aliases=['server', 'guild_update'])
    async def an_cmd_serverupdate(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure server update rule"""
        await self._configure_direct(ctx, ("serverupdate",), count, punishment, timeframe, flags)

    @antinuke.command(name="timeout", aliases=['mute'])
    async def an_cmd_timeout(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure timeout rule"""
        await self._configure_direct(ctx, ("timeout",), count, punishment, timeframe, flags)

    @antinuke.command(name="webhook", aliases=['webhooks'])
    async def an_cmd_webhook(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure webhook rule"""
        await self._configure_direct(ctx, ("webhook",), count, punishment, timeframe, flags)

    @antinuke.command(name="channelupdate", aliases=['channel_update'])
    async def an_cmd_channelupdate(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure channel edit rule"""
        await self._configure_direct(ctx, ("channelupdate",), count, punishment, timeframe, flags)

    @antinuke.command(name="roleupdate", aliases=['role_update'])
    async def an_cmd_roleupdate(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure role edit rule"""
        await self._configure_direct(ctx, ("roleupdate",), count, punishment, timeframe, flags)

    @antinuke.command(name="memberroles", aliases=['member_roles'])
    async def an_cmd_memberroles(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure member roles rule"""
        await self._configure_direct(ctx, ("memberroles",), count, punishment, timeframe, flags)

    @antinuke.command(name="emoji", aliases=['emoji_delete'])
    async def an_cmd_emoji(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure emoji delete rule"""
        await self._configure_direct(ctx, ("emoji",), count, punishment, timeframe, flags)

    @antinuke.command(name="unban")
    async def an_cmd_unban(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure unban rule"""
        await self._configure_direct(ctx, ("unban",), count, punishment, timeframe, flags)

    @antinuke.command(name="prune", aliases=['member_prune'])
    async def an_cmd_prune(self, ctx: Context, count: str = None, punishment: str = None,
                           timeframe: str = None, *, flags: str = None):
        """Configure member prune rule"""
        await self._configure_direct(ctx, ("prune",), count, punishment, timeframe, flags)

    @antinuke.command(name="role")
    async def an_cmd_role(self, ctx: Context, state: str = None, punishment: str = None,
                            timeframe: str = None, *, flags: str = None):
        """Configure role create and delete rules (separate counters)"""
        await self._configure_direct(ctx, ('rolecreate', 'roledelete'), state, punishment, timeframe, flags)

    @antinuke.command(name="channel")
    async def an_cmd_channel(self, ctx: Context, state: str = None, punishment: str = None,
                            timeframe: str = None, *, flags: str = None):
        """Configure channel create and delete rules (separate counters)"""
        await self._configure_direct(ctx, ('channelcreate', 'channeldelete'), state, punishment, timeframe, flags)

    @antinuke.command(name="whitelist", aliases=["wl", "trust"])
    async def an_whitelist(self, ctx: Context, target: discord.Role | discord.Member | discord.User = None):
        """Trust a user, bot or role in the antinuke

        Trusting a role trusts its current human and bot holders; no target lists entries.
        Trusted bots are also exempt from bot-add detection and new-bot quarantine.
        Example: `.an whitelist @Mods`
        """
        await antinuke_admin(ctx)
        cfg = deepcopy(await self.bot.db.get_config(ctx.guild.id, "antinuke", DEFAULT))
        if target is None:
            return await self._show_whitelist(ctx, cfg)
        key = "whitelist_roles" if isinstance(target, discord.Role) else "whitelist"
        if isinstance(target, discord.Role) and target.is_default():
            raise UserError("Whitelisting @everyone would turn the antinuke off for everyone. Pick a role.")
        listed = cfg.setdefault(key, [])
        if target.id in listed:
            return await ctx.warn(f"{target.mention} is already whitelisted")
        listed.append(target.id)
        await self.bot.db.set_config_committed(ctx.guild.id, "antinuke", cfg)
        await self.security_notice(ctx.guild, ctx.author, f"whitelisted {target.mention}: the antinuke now trusts "
                                   + ("everyone with that role" if key == "whitelist_roles" else "them"))
        if key == "whitelist_roles":
            holders = len(getattr(target, "members", []))
            return await ctx.approve(f"whitelisted {target.mention}: the antinuke now trusts everyone with it "
                                     f"(**{holders}** member{'s' if holders != 1 else ''} right now)")
        await ctx.approve(f"whitelisted {target.mention}")

    @antinuke.command(name="unwhitelist", aliases=["unwl", "untrust"])
    async def an_unwhitelist(self, ctx: Context, target: discord.Role | discord.Member | discord.User):
        """Stop trusting a user, bot or role"""
        await antinuke_admin(ctx)
        cfg = deepcopy(await self.bot.db.get_config(ctx.guild.id, "antinuke", DEFAULT))
        key = "whitelist_roles" if isinstance(target, discord.Role) else "whitelist"
        listed = cfg.setdefault(key, [])
        if target.id in listed:
            listed.remove(target.id)
            await self.bot.db.set_config_committed(ctx.guild.id, "antinuke", cfg)
            await self.security_notice(ctx.guild, ctx.author, f"removed {target.mention} from the whitelist")
            await ctx.approve(f"removed {target.mention} from the whitelist")
        else:
            await ctx.warn(f"{target.mention} isn't whitelisted")

    async def _show_whitelist(self, ctx: Context, cfg: dict) -> None:
        users = " ".join(f"<@{u}>" for u in cfg.get("whitelist", [])) or "none"
        roles = " ".join(f"<@&{r}>" for r in cfg.get("whitelist_roles", [])) or "none"
        from core import perms as _perms
        built_in = " ".join(f"<@{b}>" for b in _perms.TRUSTED_BOTS)
        always = f"**always trusted (built in):** {built_in}\n" if built_in else ""
        await ctx.neutral(f"**whitelisted users:** {users}\n**whitelisted roles:** {roles}\n{always}"
                          f"-# `{ctx.clean_prefix}an whitelist @user` or `@Role` to add, "
                          f"`{ctx.clean_prefix}an unwhitelist` to remove")

    @antinuke.command(name="reset")
    async def an_reset(self, ctx: Context, action: str = None):
        """Reset an action rule or all rules to defaults

        Example: `.an reset ban`
        """
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        if action and action.lower() != "all":
            k = self.resolve_action(action)
            if not k or k not in RULE_LOOKUP:
                raise UserError(f"Unknown action `{action}` to reset")
            default_r = RULE_LOOKUP[k]
            cfg["modules"][k] = {
                "on": True,
                "threshold": default_r["threshold"],
                "window": default_r["window"],
                "punishment": default_r["punishment"],
            }
            await self.save(ctx.guild.id, cfg)
            await ctx.approve(f"reset the **{default_r['name']}** rule to its default")
        else:
            for r in ANTINUKE_RULES:
                k = r["key"]
                cfg["modules"][k] = {
                    "on": True,
                    "threshold": r["threshold"],
                    "window": r["window"],
                    "punishment": r["punishment"],
                }
            await self.save(ctx.guild.id, cfg)
            await ctx.approve("reset every antinuke rule to its default")

    @antinuke.group(name="preset", invoke_without_command=True)
    async def an_preset(self, ctx: Context):
        """Save, load or list antinuke rule presets

        Example: `.an preset save strict`
        """
        p = ctx.clean_prefix
        await ctx.neutral(f"`{p}an preset save <name>` saves the current rules\n"
                          f"`{p}an preset load <name>` loads default, strict, relaxed or one of yours\n"
                          f"`{p}an preset list` shows every preset")

    @an_preset.command(name="save")
    async def an_preset_save(self, ctx: Context, name: str):
        """Save current antinuke rules as a named preset"""
        await antinuke_admin(ctx)
        name = name.lower().strip()
        if len(name) > 30:
            raise UserError("Preset name is too long (max 30 chars)")
        cfg = await self.cfg(ctx.guild.id)
        presets = cfg.setdefault("presets", {})
        presets[name] = {k: deepcopy(v) for k, v in cfg["modules"].items() if k in RULE_LOOKUP or k in MODULES}
        await self.save(ctx.guild.id, cfg)
        await ctx.approve(f"saved the current rules as preset **{name}**")

    @an_preset.command(name="load")
    async def an_preset_load(self, ctx: Context, name: str):
        """Load an antinuke preset (default, strict, relaxed, or saved custom)"""
        await antinuke_admin(ctx)
        name = name.lower().strip()
        cfg = await self.cfg(ctx.guild.id)
        target = None
        if name in PRESETS:
            target = PRESETS[name]
        elif name in cfg.get("presets", {}):
            target = cfg["presets"][name]
        else:
            available = list(PRESETS.keys()) + list(cfg.get("presets", {}).keys())
            raise UserError(f"Preset `{name}` not found. Available presets: {', '.join(f'`{p}`' for p in available)}")

        self.apply_preset(cfg, target)
        await self.save(ctx.guild.id, cfg)
        await ctx.approve(f"loaded preset **{name}**")

    @an_preset.command(name="list")
    async def an_preset_list(self, ctx: Context):
        """List available antinuke presets"""
        cfg = await self.cfg(ctx.guild.id)
        builtins = ", ".join(f"`{p}`" for p in PRESETS.keys())
        custom = ", ".join(f"`{p}`" for p in cfg.get("presets", {}).keys()) or "none"
        embed = discord.Embed(title="Antinuke Presets", color=Colors.mint)
        embed.add_field(name="Built-in Presets", value=builtins, inline=False)
        embed.add_field(name="Custom Server Presets", value=custom, inline=False)
        await ctx.send(embed=embed)

    @antinuke.command(name="admins", aliases=["adminlist", "details"])
    async def an_admins_list(self, ctx: Context):
        """List who antinuke trusts, and who can configure it"""
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        embed = discord.Embed(title="Antinuke Access", color=Colors.mint)
        embed.add_field(name="Can configure", inline=False,
                        value=f"Server owner <@{ctx.guild.owner_id}> and bot developers only")
        embed.add_field(name="Trusted admins", inline=False,
                        value=", ".join(f"<@{u}>" for u in cfg["admins"]) or "none")
        embed.add_field(name="Whitelisted", value=", ".join(f"<@{u}>" for u in cfg["whitelist"]) or "none", inline=False)
        embed.add_field(name="Whitelisted roles", inline=False,
                        value=", ".join(f"<@&{r}>" for r in cfg.get("whitelist_roles", [])) or "none")
        await ctx.send(embed=embed)

    @antinuke.command(name="punishment")
    async def an_punishment(self, ctx: Context, punishment: str):
        """Set the default punishment: ban, kick or strip"""
        await antinuke_admin(ctx)
        if punishment.lower() not in ("ban", "kick", "strip"):
            raise UserError("Punishment must be `ban`, `kick` or `strip`")
        cfg = await self.cfg(ctx.guild.id)
        cfg["punishment"] = punishment.lower()
        await self.save(ctx.guild.id, cfg)
        await ctx.approve(f"set the default punishment to **{punishment.lower()}**")

    @antinuke.command(name="window")
    async def an_window(self, ctx: Context, seconds: int):
        """Set the default time window thresholds are counted over"""
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        cfg["window"] = max(5, min(seconds, 3600))
        await self.save(ctx.guild.id, cfg)
        await ctx.approve(f"set the default window to **{cfg['window']}s**")

    @antinuke.command(name="admin")
    @is_server_owner()
    async def an_admin(self, ctx: Context, member: discord.Member):
        """Mark a member as antinuke-trusted (server owner or developer only)

        Appointed admins are never punished by antinuke, but only the server owner and bot
        developers can change antinuke settings.
        """
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        if not is_owner_or_dev(self.bot, ctx.guild, ctx.author.id):
            raise UserError("Only the server owner or a bot developer can manage antinuke admins")
        cfg = await self.cfg(ctx.guild.id)
        if member.id in cfg["admins"]:
            cfg["admins"].remove(member.id); msg = f"removed {member.mention} from antinuke trust"
        else:
            cfg["admins"].append(member.id); msg = f"trusted {member.mention} for antinuke"
        await self.save(ctx.guild.id, cfg)
        await self.security_notice(ctx.guild, ctx.author, msg)
        await ctx.approve(msg)

    # ================================================================ owner-confirmed setup
    @commands.Cog.listener("on_guild_join")
    async def autosetup_on_join(self, guild: discord.Guild):
        await asyncio.sleep(8)  # wait for authorization and logging setup
        if self.bot.get_guild(guild.id) is None:
            return
        if not self.bot.is_authorized(guild.id):
            authorization = self.bot.get_cog("Authorization")
            if authorization is None or not await authorization.wait_for_pending_approval(guild.id):
                return
        if self.bot.get_guild(guild.id) is None or not self.bot.is_authorized(guild.id):
            return
        from core import autosetup
        await autosetup.prompt_owner(self.bot, guild)

    @commands.command(name="autosetup", aliases=["autoprotect"])
    @commands.guild_only()
    async def cmd_autosetup(self, ctx: Context):
        """Review and confirm recommended protection defaults

        Only the server owner can confirm. Saved Veil module settings are left unchanged; a separate Discord
        AutoMod slur rule may be created if none exists. Nothing is enabled until confirmation.
        """
        if ctx.author.id != ctx.guild.owner_id:
            raise UserError("Only the **server owner** can confirm protection setup")
        from core import autosetup
        if not await ctx.confirm(autosetup.SETUP_PREVIEW + "\n\n**Apply these defaults?**", timeout=120):
            return await ctx.warn("setup cancelled or timed out; no protection settings were changed")
        if (ctx.author.id != ctx.guild.owner_id or self.bot.get_guild(ctx.guild.id) is None
                or not self.bot.is_authorized(ctx.guild.id)):
            return await ctx.warn("setup cancelled: server ownership or authorization changed")
        try:
            done = await autosetup.run_once(self.bot, ctx.guild, force=True, prefix=ctx.clean_prefix)
        except Exception:
            return await ctx.warn("setup failed; some changes may have been applied. Review your settings before retrying")
        if not done:
            return await ctx.warn("no changes were made; review existing settings and bot permissions")
        await ctx.approve("setup complete: " + "; ".join(line.split(" · ")[0] for line in done))

    @antinuke.command(name="panic", aliases=["emergency"])
    async def an_panic(self, ctx: Context, *, reason: str = None):
        """Attempt an emergency server lockdown

        Attempts to lock channels, pause invites and remove dangerous role permissions.
        """
        await antinuke_admin(ctx)
        done = await self.start_panic(ctx.guild, ctx.author, reason)
        await ctx.approve("panic mode was attempted: " + "; ".join(done)
                          + f"\n-# the server owner lifts it with `{ctx.clean_prefix}an unpanic`")

    @antinuke.command(name="unpanic", aliases=["calm", "endpanic"])
    async def an_unpanic(self, ctx: Context):
        """Attempt to end panic mode; review changes manually (owner/developer)"""
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        if not is_owner_or_dev(self.bot, ctx.guild, ctx.author.id):
            raise UserError("Only the **server owner** can lift panic mode")
        done = await self.end_panic(ctx.guild, ctx.author)
        await ctx.approve("panic recovery was attempted; verify all settings manually: " + "; ".join(done)
                          if done else "panic recovery was attempted; verify all settings manually")

    @antinuke.command(name="approve", aliases=["approvebot"])
    async def an_approve(self, ctx: Context, bot: discord.Member):
        """Give a quarantined new bot its permissions back (server owner only)"""
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        if not is_owner_or_dev(self.bot, ctx.guild, ctx.author.id):
            raise UserError("Only the **server owner** can approve a bot")
        await ctx.approve(await self.approve_bot(ctx.guild, bot.id, ctx.author))

    @antinuke.command(name="botquarantine", aliases=["botq"])
    async def an_botquarantine(self, ctx: Context, state: str = None):
        """Hold new bots' dangerous permissions until you approve them

        Example: `.an botq on`
        """
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        if state is None:
            on = cfg.get("bot_quarantine") is not False
            return await ctx.neutral(f"new bots are **{'quarantined' if on else 'not quarantined'}** until approved")
        on = state.lower() in ("on", "true", "yes", "enable")
        if not on:
            self._owner_to_turn_off(ctx.guild, ctx.author.id)
        cfg["bot_quarantine"] = on
        await self.save(ctx.guild.id, cfg)
        if not on:
            await self.security_notice(ctx.guild, ctx.author, "turned off quarantine for new bots")
        await ctx.approve(f"new bots will {'be quarantined until you approve them' if on else 'keep their permissions'}")

    @antinuke.command(name="log")
    async def an_log(self, ctx: Context, channel: discord.TextChannel = None):
        """Set the destination for antinuke alerts"""
        await antinuke_admin(ctx)
        cfg = await self.cfg(ctx.guild.id)
        cfg["log"] = channel.id if channel else None
        await self.save(ctx.guild.id, cfg)
        await ctx.approve(f"antinuke alerts will go to {channel.mention}" if channel else "cleared the antinuke alert channel")

    # ================================================================ antiraid
    @commands.group(aliases=["raid"], invoke_without_command=True)
    @has_perms(administrator=True)
    async def antiraid(self, ctx: Context):
        """Filter suspicious joins: mass joins, new accounts, no avatar"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "antiraid")
        embed = discord.Embed(title="Antiraid", color=Colors.main)
        if _perms.ghost_guards(ctx.guild):
            embed.description = OVERLAP_NOTE
        mj = cfg.get("massjoin")
        embed.add_field(name="Mass join", value=f"{mj['joins']} joins / {mj['seconds']}s" if mj else "off")
        embed.add_field(name="Account age", value=f"< {cfg['age']} days" if cfg.get("age") else "off")
        embed.add_field(name="No avatar", value="on" if cfg.get("avatar") else "off")
        embed.add_field(name="Punishment", value=cfg.get("punishment", "kick"))
        embed.add_field(name="Whitelist", value=str(len(cfg.get("whitelist", []))) + " users")
        lock = {**RAID_LOCK_DEFAULTS, **(cfg.get("lockdown") or {})}
        embed.add_field(name="During a raid", value=(
            f"pause invites & DMs: **{'on' if lock['invites'] else 'off'}**\n"
            f"lock channels: **{'on' if lock['channels'] else 'off'}**"))
        state = cfg.get("raid_state")
        embed.add_field(name="Raid mode", value=f"**on** since <t:{int(state['since'])}:R>" if state else "off")
        embed.set_footer(text=f"{ctx.clean_prefix}antiraid start / end · "
                              f"{ctx.clean_prefix}antiraid lockdown <invites|channels> <on|off>")
        await ctx.send(embed=embed)

    async def _ar_set(self, ctx, key, value, msg):
        cfg = await self.bot.db.get_config(ctx.guild.id, "antiraid")
        if value is None:
            cfg.pop(key, None)
        else:
            cfg[key] = value
        await self.bot.db.set_config(ctx.guild.id, "antiraid", cfg)
        await ctx.approve(msg)

    @antiraid.command(name="massjoin")
    @has_perms(administrator=True)
    async def ar_massjoin(self, ctx: Context, joins: int = 0, seconds: int = 10):
        """Punish everyone who joins in a wave

        `0` turns it off.
        Example: `.antiraid massjoin 10 10`
        """
        if joins and not (2 <= joins <= 100 and 1 <= seconds <= 300):
            raise UserError("Use 2–100 joins within 1–300 seconds, e.g. `antiraid massjoin 10 10`")
        await self._ar_set(ctx, "massjoin", {"joins": joins, "seconds": seconds} if joins else None,
                           f"mass join filter set to **{joins} joins in {seconds}s**" if joins else "turned off the mass join filter")

    @antiraid.command(name="age")
    @has_perms(administrator=True)
    async def ar_age(self, ctx: Context, days: int = 0):
        """Punish accounts younger than a number of days

        `0` turns it off.
        """
        await self._ar_set(ctx, "age", days or None, f"account age filter set to **under {days} days**" if days else "turned off the account age filter")

    @antiraid.command(name="avatar")
    @has_perms(administrator=True)
    async def ar_avatar(self, ctx: Context, state: str):
        """Punish accounts with no avatar (on/off)"""
        on = state.lower() in ("on", "true", "enable")
        await self._ar_set(ctx, "avatar", on or None, f"turned the avatar filter **{'on' if on else 'off'}**")

    @antiraid.command(name="punishment")
    @has_perms(administrator=True)
    async def ar_punishment(self, ctx: Context, punishment: str):
        """Choose what happens to suspicious joiners: kick, ban or timeout"""
        if punishment not in ("kick", "ban", "timeout"):
            raise UserError("Use `kick`, `ban` or `timeout`")
        await self._ar_set(ctx, "punishment", punishment, f"antiraid punishment set to **{punishment}**")

    @antiraid.command(name="whitelist")
    @has_perms(administrator=True)
    async def ar_whitelist(self, ctx: Context, user: discord.User):
        """Let a specific user bypass antiraid"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "antiraid")
        wl = cfg.setdefault("whitelist", [])
        if user.id in wl:
            wl.remove(user.id)
            msg = f"removed {user.mention} from the antiraid whitelist"
        else:
            wl.append(user.id)
            msg = f"added {user.mention} to the antiraid whitelist"
        await self.bot.db.set_config(ctx.guild.id, "antiraid", cfg)
        await ctx.approve(msg)

    @antiraid.command(name="start", aliases=["on", "now"])
    @has_perms(administrator=True)
    async def ar_start(self, ctx: Context):
        """Turn raid mode on now

        Pauses invites and DMs and locks channels if set, until joins go quiet.
        """
        done = await self.start_raid(ctx.guild, "Raid mode was started by hand", by=ctx.author)
        await ctx.approve("raid mode is **on**" + (": " + "; ".join(x.removeprefix("⚠️ ") for x in done) if done else ""))

    @antiraid.command(name="end", aliases=["stop", "off", "over"])
    @has_perms(administrator=True)
    async def ar_end(self, ctx: Context):
        """End raid mode now

        Resumes invites and DMs and unlocks the channels it locked.
        """
        cfg = await self._raid_cfg(ctx.guild.id)
        if not cfg.get("raid_state"):
            return await ctx.neutral("raid mode isn't on")
        done = await self.end_raid(ctx.guild, f"ended by {ctx.author}")
        await ctx.approve("raid mode is **off**" + (": " + "; ".join(x.removeprefix("⚠️ ") for x in done) if done else ""))

    @antiraid.command(name="lockdown", aliases=["lock"])
    @has_perms(administrator=True)
    async def ar_lockdown(self, ctx: Context, what: str, state: str):
        """Choose what raid mode locks down

        `invites` pauses invites and DMs, `channels` locks every channel.
        Example: `.antiraid lockdown invites on`
        """
        what = {"invite": "invites", "invites": "invites", "dms": "invites", "channel": "channels",
                "channels": "channels", "chat": "channels"}.get(what.lower())
        if what is None:
            raise UserError("Use `invites` (pause invites & DMs) or `channels` (lock channels for @everyone)")
        on = state.lower() in ("on", "true", "enable", "yes")
        if not on and state.lower() not in ("off", "false", "disable", "no"):
            raise UserError("Use `on` or `off`")
        cfg = await self._raid_cfg(ctx.guild.id)
        cfg["lockdown"] = {**RAID_LOCK_DEFAULTS, **(cfg.get("lockdown") or {}), what: on}
        await self.bot.db.set_config(ctx.guild.id, "antiraid", cfg)
        label = "pause invites and DMs" if what == "invites" else "lock channels for @everyone"
        await ctx.approve(f"during a raid I'll **{'' if on else 'not '}{label}**")

    # ================================================================ antialt
    @commands.group(name="antialt", aliases=["alt", "antialts"], invoke_without_command=True)
    @has_perms(administrator=True)
    async def antialt(self, ctx: Context):
        """Configure Anti-Alt security to screen newly created burner accounts"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "antiraid")
        embed = discord.Embed(title="🛡️ Anti-Alt Account Protection", color=Colors.main)
        age = cfg.get("age")
        embed.add_field(name="Minimum Account Age", value=f"`< {age} day(s)`" if age else "`Off`", inline=True)
        embed.add_field(name="Require Avatar", value="`Enabled`" if cfg.get("avatar") else "`Disabled`", inline=True)
        embed.add_field(name="Enforcement Action", value=f"`{cfg.get('punishment', 'kick').title()}`", inline=True)
        embed.add_field(name="Whitelisted Users", value=f"`{len(cfg.get('whitelist', []))} account(s)`", inline=True)
        embed.set_footer(text=f"Configure with {ctx.clean_prefix}antialt minage <days> or {ctx.clean_prefix}antialt action <kick|ban|timeout>")
        await ctx.send(embed=embed)

    @antialt.command(name="minage", aliases=["age", "days"])
    @has_perms(administrator=True)
    async def aa_minage(self, ctx: Context, days: int = 0):
        """Set how old an account must be to join

        In days. `0` turns it off.
        """
        await self._ar_set(ctx, "age", days or None, f"anti-alt minimum account age set to **{days} days**" if days else "turned off the anti-alt age filter")

    @antialt.command(name="action", aliases=["punish", "punishment"])
    @has_perms(administrator=True)
    async def aa_action(self, ctx: Context, action: str):
        """Choose what happens to alt accounts

        `kick`, `ban` or `timeout`.
        Example: `.antialt action kick`
        """
        action = action.lower()
        if action not in ("kick", "ban", "timeout"):
            raise UserError("Action must be `kick`, `ban` or `timeout`")
        await self._ar_set(ctx, "punishment", action, f"anti-alt action set to **{action}**")

    @antialt.command(name="avatar")
    @has_perms(administrator=True)
    async def aa_avatar(self, ctx: Context, state: str):
        """Block accounts without a custom avatar

        Example: `.antialt avatar on`
        """
        on = state.lower() in ("on", "true", "enable", "yes")
        await self._ar_set(ctx, "avatar", on or None, f"turned the anti-alt avatar requirement **{'on' if on else 'off'}**")

    @antialt.command(name="whitelist", aliases=["allow", "trust"])
    @has_perms(administrator=True)
    async def aa_whitelist(self, ctx: Context, user: discord.User):
        """Whitelist an alt account so it can join without being blocked"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "antiraid")
        wl = cfg.setdefault("whitelist", [])
        if user.id in wl:
            wl.remove(user.id)
            msg = f"removed {user.mention} from the anti-alt whitelist"
        else:
            wl.append(user.id)
            msg = f"added {user.mention} to the anti-alt whitelist"
        await self.bot.db.set_config(ctx.guild.id, "antiraid", cfg)
        await ctx.approve(msg)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        from core import perms as _perms
        if _perms.is_bot_developer(member.id, self.bot) or _perms.is_whitelisted_person(member.id):
            return  # developers and built-in whitelisted people are never touched
        cfg = await self.bot.db.get_config(member.guild.id, "antiraid")
        if not cfg or member.id in cfg.get("whitelist", []):
            return
        reason = None
        if cfg.get("age") and (discord.utils.utcnow() - member.created_at).days < cfg["age"]:
            reason = f"account younger than {cfg['age']} days"
        elif cfg.get("avatar") and member.avatar is None:
            reason = "no avatar"
        mj = cfg.get("massjoin")
        wave: list[int] = []
        if mj and not reason:
            gid = member.guild.id
            q = self.joins[gid]
            t = time.monotonic()
            q.append((t, member.id))
            while q and t - q[0][0] > mj["seconds"]:
                q.popleft()
            if len(q) >= mj["joins"]:
                starting = self.raid_until.get(gid, 0) <= t
                self.raid_until[gid] = t + RAID_QUIET  # raid mode lasts until joins stay quiet this long
                if starting:
                    # raid mode just started: the earlier joiners in this wave are part of it too
                    wave = [uid for _, uid in q if uid != member.id]
                    asyncio.create_task(self.start_raid(member.guild, f"**{len(q)}** members joined within "
                                                                      f"{mj['seconds']}s"))
            if self.raid_until.get(gid, 0) > t:
                reason = "mass join (raid mode)"
            elif not q:
                self.joins.pop(gid, None)
        if wave:
            for uid in wave:
                m = member.guild.get_member(uid)
                if m and uid not in cfg.get("whitelist", []):
                    await self._raid_punish(m, cfg, "mass join (raid mode)")
        if not reason:
            return
        await self._raid_punish(member, cfg, reason)

    async def _raid_punish(self, member: discord.Member, cfg: dict, reason: str) -> None:
        p = cfg.get("punishment", "kick")
        try:
            if p == "ban":
                await member.ban(reason=f"Antiraid: {reason}", delete_message_seconds=3600)
            elif p == "timeout":
                await member.timeout(timedelta(days=1), reason=f"Antiraid: {reason}")
            else:
                await member.kick(reason=f"Antiraid: {reason}")
        except discord.HTTPException:
            pass

    # ================================================================ raid mode
    async def _raid_cfg(self, guild_id: int) -> dict:
        return await self.bot.db.get_config(guild_id, "antiraid")

    async def _raid_post(self, guild: discord.Guild, embed: discord.Embed) -> None:
        """Raid notices go where antinuke alerts go (the antinuke log channel) and to the server owner."""
        channel = await self._log_channel(guild, await self.cfg(guild.id))
        for dest in (channel, guild.owner):
            if dest is None:
                continue
            try:
                await dest.send(embed=embed)
            except (discord.HTTPException, AttributeError):
                pass

    @serialized_recovery
    async def start_raid(self, guild: discord.Guild, why: str, by=None) -> list[str]:
        """Raid mode: pause invites and member DMs (and lock channels if that's turned on) until joins go quiet."""
        cfg = await self._raid_cfg(guild.id)
        if cfg.get("raid_state"):  # already on (a second wave, or a manual start during one)
            self.raid_until[guild.id] = max(self.raid_until.get(guild.id, 0), time.monotonic() + RAID_QUIET)
            return ["raid mode was already on; it now lasts longer"]
        lock = {**RAID_LOCK_DEFAULTS, **(cfg.get("lockdown") or {})}
        if (await self.cfg(guild.id)).get("panic"):
            raise UserError("End panic mode and complete recovery before starting raid mode")
        state = {"since": time.time(), "invites": False, "locked": [],
                 "restriction_before": restriction_snapshot(guild)}
        async def persist():
            await self._save_recovery_state(guild.id, "antiraid", "raid_state", state)
        await persist()
        done = []
        if lock["invites"]:
            until = discord.utils.utcnow() + timedelta(seconds=RAID_PAUSE_FOR)
            state["invites"] = True
            state["restriction_applied"] = until.isoformat()
            await persist()
            try:
                await guild.edit(invites_disabled_until=until, dms_disabled_until=until,
                                 reason="Antiraid: raid mode")
                done.append("paused invites and DMs between members")
            except (discord.HTTPException, TypeError) as e:
                done.append(f"⚠️ couldn't pause invites ({getattr(e, 'status', 'error')}): I need Manage Server; recovery retained")
        if lock["channels"]:
            await lock_channels(guild, state, persist, reason="Antiraid: raid mode")
            done.append(f"attempted lockdown on {len(state['locked'])} channel(s); verify results")
        await persist()
        self.raid_until[guild.id] = max(self.raid_until.get(guild.id, 0), time.monotonic() + RAID_QUIET)
        self._watch_raid(guild)

        e = discord.Embed(title="Antiraid · Raid mode on", color=Colors.error, timestamp=discord.utils.utcnow(),
                          description=f"{why} in **{discord.utils.escape_markdown(guild.name)}**."
                                      + (f" Started by {by.mention}." if by is not None else ""))
        e.add_field(name="What I did", value="\n".join(f"• {x}" for x in done) or "• punishing new joiners",
                    inline=False)
        e.add_field(name="Ends", value=f"after {RAID_QUIET // 60} minutes without a new join wave, "
                                       "or with `.antiraid end`", inline=False)
        await self._raid_post(guild, e)
        return done

    @serialized_recovery
    async def end_raid(self, guild: discord.Guild, why: str = "joins went quiet") -> list[str]:
        """Undo raid mode's lockdown: resume invites and DMs, unlock exactly the channels raid mode locked."""
        self.raid_until.pop(guild.id, None)
        task = self.raid_tasks.pop(guild.id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        cfg = await self._raid_cfg(guild.id)
        state = deepcopy(cfg.get("raid_state"))
        if not state:
            return []
        async def persist():
            await self._save_recovery_state(guild.id, "antiraid", "raid_state", state)
        done = []
        if state.get("invites"):
            if await restore_restrictions(guild, state, persist, reason="Antiraid: raid over"):
                done.append("resumed invites and DMs")
            else:
                done.append("⚠️ invite/DM recovery incomplete; records retained")
        if state.get("locked"):
            unlocked = await restore_locked_channels(guild, state, persist)
            done.append(f"unlocked {unlocked} channel(s)")
        pending = bool(state.get("invites") or state.get("locked"))
        await self._save_recovery_state(guild.id, "antiraid", "raid_state", state if pending else None)
        e = discord.Embed(title="Antiraid · Recovery incomplete" if pending else "Antiraid · Raid mode off",
                          color=Colors.warn if pending else Colors.success, timestamp=discord.utils.utcnow(),
                          description=f"Raid recovery in **{discord.utils.escape_markdown(guild.name)}**: {why}."
                                      + (" Retry ending raid mode after reviewing the failures." if pending else ""))
        if done:
            e.add_field(name="Undone", value="\n".join(f"• {x}" for x in done), inline=False)
        await self._raid_post(guild, e)
        return done

    def _watch_raid(self, guild: discord.Guild) -> None:
        old = self.raid_tasks.get(guild.id)
        if old is not None and not old.done():
            return

        async def watch():
            while True:
                wait = self.raid_until.get(guild.id, 0) - time.monotonic()
                if wait <= 0:
                    break
                await asyncio.sleep(min(wait, 30))
            await self.end_raid(guild)
        self.raid_tasks[guild.id] = asyncio.create_task(watch())

    async def _lock_channels(self, guild: discord.Guild, reason: str = "Antiraid: raid mode") -> list[int]:
        """Stop @everyone sending in text channels that are open; returns the ones it locked (to unlock later)."""
        locked = []
        for channel in getattr(guild, "text_channels", []):
            ow = channel.overwrites_for(guild.default_role)
            if ow.send_messages is False:
                continue  # already locked by someone: leave it exactly as it is
            ow.send_messages = False
            try:
                await channel.set_permissions(guild.default_role, overwrite=ow, reason=reason)
                locked.append(channel.id)
            except discord.HTTPException:
                pass
        return locked

    async def _unlock_channels(self, guild: discord.Guild, channel_ids: list[int]) -> int:
        unlocked = 0
        for channel_id in channel_ids:
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue
            ow = channel.overwrites_for(guild.default_role)
            if ow.send_messages is not False:
                continue
            ow.send_messages = None
            try:
                await channel.set_permissions(guild.default_role, overwrite=ow, reason="Antiraid: raid over")
                unlocked += 1
            except discord.HTTPException:
                pass
        return unlocked

    @commands.Cog.listener()
    async def on_ready(self):
        """Raid mode survives a restart: pick up where it was, or end it if it should be over."""
        await self._scan_linked_roles()
        if getattr(self, "_raids_resumed", False):
            return
        self._raids_resumed = True
        for guild in list(self.bot.guilds):
            cfg = await self._raid_cfg(guild.id)
            state = cfg.get("raid_state")
            if not state:
                continue
            self.raid_until[guild.id] = time.monotonic() + RAID_QUIET
            self._watch_raid(guild)


async def setup(bot):
    await bot.add_cog(Antinuke(bot))
