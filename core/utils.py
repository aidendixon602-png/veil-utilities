"""Shared helpers: context, embeds, durations, variables, embed scripting, checks."""
from __future__ import annotations

import re
import time
import typing
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Iterable

import discord
from discord.ext import commands

if TYPE_CHECKING:
    from core.bot import Veil  # noqa: F401  (used in a string type hint)

# ---------------------------------------------------------------- style
class Colors:
    main = 0xB10F2E
    blurple = 0x5865F2
    mint = 0x57F287
    success = 0x57B88A
    warn = 0xE6B85C
    orange = 0xE67E22
    error = 0xDA6262
    neutral = 0x2B2D31
    # the reply palette (soft, like greed / bleed): ✅ green, ⚠️ yellow, ❌ red
    approve = success
    caution = warn
    deny = error


class E:  # emojis
    ok = "✅"
    warn = "⚠️"
    no = "❌"
    info = "ℹ️"


class UserError(commands.CommandError):
    """Raised for user-facing problems; optional allowlisted host diagnostic code."""

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.diagnostic_code = code


class AdminRoleGrantRequired(UserError):
    """The actor lacks rank for an Administrator-role assignment."""


class MissingRank(UserError):
    """The author's bot permission rank (uperm) is too low for a command."""

    def __init__(self, rank: str):
        self.rank = rank
        super().__init__(f"🔒 You need the **{rank}** permission level or higher to use this.")


class Ignored(commands.CheckFailure):
    """Silently swallowed (ignored channels/users)."""


# ---------------------------------------------------------------- context
class Context(commands.Context["Veil"]):
    async def send(self, *args, **kwargs):
        """Everything the bot sends replies to the invoking message (without pinging), so busy
        channels stay readable. Never pings: the bot's allowed_mentions has replied_user off.
        If the original message was deleted, Discord sends a plain message instead."""
        if getattr(self, "_private_rbl", False):
            kwargs.pop("reference", None)
            kwargs.pop("mention_author", None)
            return await self.author.send(*args, **kwargs)
        kwargs.setdefault("reference", self.message.to_reference(fail_if_not_exists=False))
        try:
            message = await self.channel.send(*args, **kwargs)
        except discord.HTTPException:
            kwargs.pop("reference", None)
            message = await self.channel.send(*args, **kwargs)
        return message

    # ---- replies: one line, greed / bleed style: "✅ @you · banned @x" (no author header, no footer)
    #   green  approve/done  it worked          yellow  warn     careful, empty, or nothing to do
    #   red    deny/fail     it did not work    grey    neutral  plain information (no emoji, no mention)
    def _line(self, emoji: str, text: str) -> str:
        """`✅ @you · text`. A reply that already opens with its own emoji (`🔒 ...`) keeps that one instead."""
        text = str(text)
        if text.startswith("failed: "):  # the ❌ already says so
            text = text[len("failed: "):]
        first, _, rest = text.partition(" ")
        if rest and first and not first[0].isascii() and not first[0].isalnum():
            emoji, text = first, rest
        author = getattr(self, "author", None)
        who = f"{author.mention} · " if author is not None and hasattr(author, "mention") else ""
        return f"{emoji} {who}{text}"

    async def compact(self, color: int, text: str, **kw):
        embed = discord.Embed(description=shorten(text, 4096), color=color)
        kw.setdefault("mention_author", False)
        if getattr(self, "message", None) is not None:
            kw.setdefault("reference", self.message.to_reference(fail_if_not_exists=False))
        try:
            return await self.send(embed=embed, **kw)
        except discord.HTTPException:
            try:
                return await self.send(text, mention_author=False)
            except Exception:
                return None

    async def approve(self, text: str, **kw):
        return await self.compact(Colors.approve, self._line(E.ok, text), **kw)

    async def warn(self, text: str, **kw):
        return await self.compact(Colors.caution, self._line(E.warn, text), **kw)

    async def deny(self, text: str, **kw):
        return await self.compact(Colors.deny, self._line(E.no, text), **kw)

    async def neutral(self, text: str, **kw):
        return await self.compact(Colors.neutral, text, **kw)

    done = approve  # the role commands' older names
    fail = deny

    async def paginate(self, embeds: list[discord.Embed]):
        if not embeds:
            return await self.warn("Nothing to show")
        if len(embeds) == 1:
            return await self.send(embed=embeds[0])
        # Do not modify the caller's embeds: a reused page should not accumulate footers.
        pages = [embed.copy() for embed in embeds]
        for i, e in enumerate(pages, 1):
            footer = f"Page {i}/{len(pages)}"
            old_footer = e.footer.text
            icon = e.footer.icon_url
            e.set_footer(text=f"{old_footer} · {footer}" if old_footer else footer, icon_url=icon)
        view = Paginator(self.author.id, pages, guild_id=self.guild.id if getattr(self, "_private_rbl", False) else None)
        view.message = await self.send(embed=pages[0], view=view)
        return view.message

    async def confirm(self, text: str, timeout: float = 30) -> bool:
        view = Confirm(self.author.id, timeout=timeout)
        msg = await self.warn(text, view=view)
        await view.wait()
        try:
            await msg.delete()
        except discord.HTTPException:
            pass
        return bool(view.value)


class OwnedView(discord.ui.View):
    """A button menu only the person who ran the command can use.

    Everyone else gets a private "this isn't yours" message, including bot developers.
    """

    def __init__(self, author_id: int, *, timeout: float | None = 180):
        super().__init__(timeout=timeout)
        self.author_id = author_id

    async def interaction_check(self, it: discord.Interaction) -> bool:
        if it.user.id == self.author_id:
            return True
        await it.response.send_message(
            f"🔒 Only <@{self.author_id}> can use these buttons. Run the command yourself to get your own.",
            ephemeral=True)
        return False


class Paginator(OwnedView):
    def __init__(self, author_id: int, embeds: list[discord.Embed], *, guild_id: int | None = None):
        super().__init__(author_id, timeout=180)
        self.guild_id = guild_id
        if not embeds:
            raise ValueError("Paginator needs at least one page")
        self.embeds, self.index = embeds, 0
        self.page_indicator.label = f"1 / {len(embeds)}"
        self.message: discord.Message | None = None

    async def interaction_check(self, it: discord.Interaction) -> bool:
        if not await super().interaction_check(it):
            return False
        if self.guild_id is not None:
            guild = it.client.get_guild(self.guild_id)
            if not owner_or_developer(it.user, guild, it.client):
                await it.response.send_message("This menu is no longer available.", ephemeral=True)
                return False
        return True

    async def _go(self, it: discord.Interaction, i: int):
        self.index = i % len(self.embeds)
        self.page_indicator.label = f"{self.index + 1} / {len(self.embeds)}"
        await it.response.edit_message(embed=self.embeds[self.index], view=self)

    # grey ◀ ▶ ✖, like greed / bleed. ◀ on the first page goes to the last, ▶ on the last to the first.
    @discord.ui.button(emoji="◀", style=discord.ButtonStyle.secondary)
    async def prev(self, it, _):
        await self._go(it, self.index - 1)

    @discord.ui.button(label="1 / 1", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_indicator(self, it, _):
        pass

    @discord.ui.button(emoji="▶", style=discord.ButtonStyle.secondary)
    async def next(self, it, _):
        await self._go(it, self.index + 1)

    @discord.ui.button(emoji="✖", style=discord.ButtonStyle.secondary)
    async def close(self, it: discord.Interaction, _):
        await it.response.defer()
        await it.delete_original_response()
        self.stop()

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class Confirm(OwnedView):
    # confirmations guard destructive actions (nuke, massban, resets), so only the person who ran it may answer
    def __init__(self, author_id: int, timeout: float = 30):
        super().__init__(author_id, timeout=timeout)
        self.value = None

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def yes(self, it, _):
        self.value = True
        await it.response.defer()
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger)
    async def no(self, it, _):
        self.value = False
        await it.response.defer()
        self.stop()


class DangerConfirm(OwnedView):
    """A red Confirm and a grey Cancel button, for actions that reach far (a network ban). Only the person who ran
    the command can answer, not even another developer."""

    def __init__(self, author_id: int, timeout: float = 30):
        super().__init__(author_id, timeout=timeout)
        self.value: bool | None = None

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def yes(self, it: discord.Interaction, _):
        self.value = True
        await it.response.defer()
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def no(self, it: discord.Interaction, _):
        self.value = False
        await it.response.defer()
        self.stop()


def chunk_embeds(title: str, lines: list[str], per_page: int = 10, color: int = Colors.main,
                 numbered: bool = True) -> list[discord.Embed]:
    pages = []
    for start in range(0, len(lines), per_page):
        chunk = lines[start:start + per_page]
        body = "\n".join(f"`{start + i + 1:02}` · {l}" if numbered else l for i, l in enumerate(chunk))
        pages.append(discord.Embed(title=title, description=body, color=color))
    return pages


# ---------------------------------------------------------------- durations
_DUR = re.compile(r"(\d+)\s*(w|d|h|m|s)", re.I)
_UNITS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}


MAX_DURATION = 5 * 365 * 86400


def parse_duration(text: str) -> timedelta:
    total = sum(int(n) * _UNITS[u.lower()] for n, u in _DUR.findall(text or ""))
    if total <= 0:
        raise UserError(f"`{text}` isn't a valid duration (try `10m`, `2h30m`, `7d`)")
    if total > MAX_DURATION:  # timedelta overflows on absurd values
        raise UserError("That duration is too long (5 years max)")
    return timedelta(seconds=total)


class Duration(commands.Converter):
    async def convert(self, ctx, argument) -> timedelta:
        if not _DUR.fullmatch(argument.replace(" ", "")) and not re.fullmatch(r"(\d+\s*[wdhms])+", argument, re.I):
            raise commands.BadArgument(f"`{argument}` isn't a valid duration (try `10m`, `2h30m`, `7d`)")
        return parse_duration(argument)


def fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    parts = []
    for name, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        n, seconds = divmod(seconds, size)
        if n:
            parts.append(f"{n} {name}{'s' if n != 1 else ''}")
    return ", ".join(parts[:3]) or "0 seconds"


def ordinal(n: int) -> str:
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def ts(dt: datetime | float, style: str = "R") -> str:
    if isinstance(dt, (int, float)):
        return f"<t:{int(dt)}:{style}>"
    return discord.utils.format_dt(dt, style)


def now() -> float:
    return time.time()


# ---------------------------------------------------------------- variables
_VAR = re.compile(r"\{([a-zA-Z_.]+)\}")


class _Vars(dict):
    """Variables dict whose expensive entries are computed on first lookup."""

    def __init__(self):
        super().__init__()
        self.lazy: dict[str, callable] = {}

    def get(self, key, default=None):
        if key not in self and key in self.lazy:
            self[key] = self.lazy.pop(key)()
        return super().get(key, default)


def _join_position(member: discord.Member) -> int:
    return sum(1 for m in member.guild.members if m.joined_at and m.joined_at <= member.joined_at)


def build_vars(member: discord.Member | discord.User | None = None, guild: discord.Guild | None = None,
               channel: discord.abc.GuildChannel | None = None, extra: dict | None = None) -> dict[str, str]:
    v = _Vars()
    n = datetime.now(timezone.utc)
    v["date"] = n.strftime("%B %d, %Y")
    v["time"] = n.strftime("%H:%M UTC")
    if member:
        v.update({
            "user": str(member), "user.mention": member.mention, "user.name": member.name,
            "user.display_name": member.display_name, "user.id": str(member.id),
            "user.avatar": member.display_avatar.url,
            "user.created_at": ts(member.created_at, "R"),
            "user.bot": "Yes" if member.bot else "No",
        })
        if isinstance(member, discord.Member):
            v["user.joined_at"] = ts(member.joined_at, "R") if member.joined_at else "unknown"
            v["user.top_role"] = member.top_role.name
            if member.guild and member.joined_at:
                # O(members) — only computed if a template actually uses it (sticky messages run on every message)
                v.lazy["user.join_position"] = lambda: str(_join_position(member))
                v.lazy["user.join_position.format"] = lambda: ordinal(_join_position(member))
    if guild:
        v.update({
            "guild.name": guild.name, "guild.id": str(guild.id),
            "guild.count": str(guild.member_count), "guild.count.format": ordinal(guild.member_count or 0),
            "guild.icon": guild.icon.url if guild.icon else "",
            "guild.banner": guild.banner.url if guild.banner else "",
            "guild.boost_count": str(guild.premium_subscription_count),
            "guild.boost_tier": str(guild.premium_tier),
            "guild.owner": str(guild.owner) if guild.owner else "",
            "guild.vanity": guild.vanity_url_code or "",
        })
    if channel:
        v.update({"channel.name": channel.name, "channel.mention": channel.mention, "channel.id": str(channel.id)})
    if extra:
        v.update(extra)
    return v


def replace_vars(text: str, variables: dict[str, str]) -> str:
    return _VAR.sub(lambda m: variables.get(m.group(1).lower(), m.group(0)), text)


# ---------------------------------------------------------------- embed scripting
def parse_color(value: str) -> int:
    value = value.strip().lower().lstrip("#")
    named = {"red": 0xF04747, "green": 0x43B581, "blue": 0x5865F2, "yellow": 0xFAA61A, "black": 0x010101,
             "white": 0xFFFFFF, "purple": 0x9B59B6, "pink": 0xFF73FA, "orange": 0xE67E22, "main": Colors.main,
             "invisible": Colors.neutral}
    if value in named:
        return named[value]
    if value.startswith("0x"):
        value = value[2:]
    if len(value) == 3 and all(c in "0123456789abcdef" for c in value):
        value = "".join(c * 2 for c in value)  # #f0a -> #ff00aa
    if not re.fullmatch(r"[0-9a-f]{1,6}", value):
        return Colors.main
    return int(value, 16)


def build_message(script: str, variables: dict[str, str] | None = None) -> dict:
    """Turn a script into send() kwargs.

    Plain text is sent as-is. Scripts starting with {embed} use `$v` separated blocks:
    {embed}$v{title: Hi}$v{description: Welcome {user.mention}}$v{color: #ff0000}
    $v{author: name && icon && url}$v{footer: text && icon}$v{image: url}$v{thumbnail: url}
    $v{field: name && value && inline}$v{button: label && url}$v{content: text}$v{timestamp}
    """
    variables = variables or {}
    if not script.lower().startswith("{embed}"):
        return {"content": replace_vars(script, variables)[:2000]}

    # Parse the script's structure *before* filling in variables. Otherwise a member whose name contains
    # `}$v{button: ...` or `&&` could inject their own blocks (links, images, buttons) into bot messages.
    embed = discord.Embed(color=Colors.main)
    content, view, has_embed = None, None, False
    for part in script[len("{embed}"):].split("$v"):
        part = part.strip()
        if not (part.startswith("{") and part.endswith("}")):
            continue
        key, _, raw_val = part[1:-1].partition(":")
        key = key.strip().lower()
        val = replace_vars(raw_val.strip(), variables)
        args = [replace_vars(a.strip(), variables) for a in raw_val.split("&&")]
        if key == "content":
            content = val
        elif key == "title":
            embed.title, has_embed = val[:256], True
        elif key == "description":
            embed.description, has_embed = val[:4096], True
        elif key == "url":
            embed.url = val
        elif key == "color":
            embed.color = parse_color(val)
        elif key == "image":
            embed.set_image(url=val or None); has_embed = True
        elif key == "thumbnail":
            embed.set_thumbnail(url=val or None); has_embed = True
        elif key == "timestamp":
            embed.timestamp = discord.utils.utcnow()
        elif key == "footer":
            embed.set_footer(text=args[0][:2048], icon_url=args[1] if len(args) > 1 and args[1] else None)
            has_embed = True
        elif key == "author":
            embed.set_author(name=args[0][:256], icon_url=args[1] if len(args) > 1 and args[1] else None,
                             url=args[2] if len(args) > 2 and args[2] else None)
            has_embed = True
        elif key == "field" and len(args) >= 2:
            inline = len(args) < 3 or args[2].lower() not in ("false", "no", "0")
            embed.add_field(name=args[0][:256], value=args[1][:1024], inline=inline); has_embed = True
        elif key == "button" and len(args) >= 2 and args[1].startswith("http"):
            view = view or discord.ui.View()
            view.add_item(discord.ui.Button(label=args[0][:80], url=args[1]))
    out: dict = {"content": content}
    if has_embed:
        out["embed"] = embed
    if view:
        out["view"] = view
    if not content and not has_embed:
        out["content"] = "\u200b"
    return out


async def send_script(dest: discord.abc.Messageable, script: str, variables: dict | None = None, **kw):
    payload = build_message(script, variables)
    payload.update(kw)
    payload.setdefault("allowed_mentions", discord.AllowedMentions(users=True, roles=False, everyone=False))
    return await dest.send(**payload)


# ---------------------------------------------------------------- checks
def expand_permission_aliases(granted: typing.Iterable[str]) -> set[str]:
    """Treat Discord names sharing a bit (e.g. view_channel/read_messages) as equivalent."""
    names = set(granted)
    flags = discord.Permissions.VALID_FLAGS
    bits = {flags[name] for name in names if name in flags}
    names.update(name for name, bit in flags.items() if bit in bits)
    return names


def native_permission_names(ctx: Context) -> set[str]:
    """Use the member's effective channel permissions; fail closed if Discord cannot resolve them."""
    if getattr(ctx, "guild", None) is None:
        return set()
    author = getattr(ctx, "author", None)
    if author is None:
        return set()
    channel = getattr(ctx, "channel", None)
    resolver = getattr(channel, "permissions_for", None)
    try:
        native = resolver(author) if callable(resolver) else getattr(author, "guild_permissions", None)
    except Exception:
        return set()
    if not isinstance(native, discord.Permissions):
        return set()
    names = {name for name in discord.Permissions.VALID_FLAGS if getattr(native, name, False)}
    if native.administrator or native.moderate_members:
        from core.perms import MODERATION_ACTIONS
        names.update(MODERATION_ACTIONS)
    return names


NATIVE_STAFF_PERMISSIONS = {
    "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_messages",
    "manage_webhooks", "manage_nicknames", "manage_expressions", "manage_events", "manage_threads",
    "ban_members", "kick_members", "moderate_members", "mute_members", "deafen_members", "move_members",
}


def has_discord_administrator(member) -> bool:
    """Only a human member's actual guild Administrator bit, never Veil/fake permissions."""
    try:
        permissions = member.guild_permissions
        return (getattr(member, "bot", True) is False and isinstance(permissions, discord.Permissions)
                and permissions.administrator)
    except (AttributeError, TypeError):
        return False


def has_native_staff_permission(ctx: Context) -> bool:
    return bool(native_permission_names(ctx) & NATIVE_STAFF_PERMISSIONS)


def command_permission_requirements(command) -> set[str]:
    """Explicit permission checks on this command; a parent's check cannot replace its own rank gate."""
    if command is None:
        return set()
    return {p for p in getattr(getattr(command, "callback", None), "__veil_perms__", [])
            if isinstance(p, str) and not p.startswith("uperm:")}


RANK_REQUIRED_COMMANDS = {"userperm add", "userperm remove", "userperm remove deleted"}


def requires_explicit_rank(command) -> bool:
    return getattr(command, "qualified_name", "") in RANK_REQUIRED_COMMANDS


def permissions_cover(granted: set[str], needed: typing.Iterable[str]) -> bool:
    needed = set(needed)
    return bool(needed) and ("administrator" in granted or needed <= granted)


async def direct_command_permissions(ctx: Context) -> set[str]:
    """Permissions given directly by Discord or fake-role grants, excluding Veil rank presets."""
    from core import perms as _perms
    granted = native_permission_names(ctx)
    bot, guild = getattr(ctx, "bot", None), getattr(ctx, "guild", None)
    if bot and guild and getattr(bot, "db", None):
        fake = await bot.db.get_config(guild.id, "fakeperms")
        fake_grants = {p for role in getattr(ctx.author, "roles", []) for p in fake.get(str(role.id), [])}
        granted.update(expand_permission_aliases(fake_grants))
        if "moderate_members" in fake_grants:
            granted.update(_perms.MODERATION_ACTIONS)
    return granted


async def direct_access_covers(ctx: Context, needed: typing.Iterable[str]) -> bool:
    """A direct grant must contribute, but other required permissions may come from a Veil level."""
    from core import perms as _perms
    needed = set(needed)
    if not needed:
        return False
    direct = await direct_command_permissions(ctx)
    if "administrator" not in direct and not needed.intersection(direct):
        return False
    cfg = await ctx.bot.db.get_config(ctx.guild.id, "permlevels")
    return permissions_cover(direct | expand_permission_aliases(_perms.level_perms(cfg, ctx.author)), needed)


async def missing_perms(ctx: Context, **perms: bool) -> list[str]:
    """Resolve ordinary command permissions from Discord, fake grants and Veil levels.

    Separate owner/developer/Antinuke checks, the bot's Discord permissions and hierarchy still apply.
    """
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    if _perms.is_bot_developer(ctx.author, bot):
        return []
    if ctx.guild and ctx.author.id == ctx.guild.owner_id:
        return []
    pl_cfg = await ctx.bot.db.get_config(ctx.guild.id, "permlevels") if (ctx.guild and bot) else {}
    granted = expand_permission_aliases(_perms.level_perms(pl_cfg, ctx.author))
    granted.update(await direct_command_permissions(ctx))
    if "administrator" in granted:
        return []
    return [k for k, v in perms.items() if v and k not in granted]


async def level_gate(ctx: Context, needed: typing.Iterable[str] = ()) -> None:
    """Keep category ranks for level-based access, but accept sufficient direct Discord/fake permissions."""
    from core import perms as _perms
    from core.help import command_category_gate, rank_name
    bot, guild, command = getattr(ctx, "bot", None), getattr(ctx, "guild", None), getattr(ctx, "command", None)
    if guild is None or command is None or bot is None or getattr(bot, "db", None) is None:
        return
    gate = command_category_gate(command, bot)
    if gate <= 0 or _perms.is_bot_developer(ctx.author, bot) or ctx.author.id == getattr(guild, "owner_id", None):
        return
    pl_cfg = await bot.db.get_config(guild.id, "permlevels")
    rank = _perms.rank_of(pl_cfg, ctx.author)
    if rank == 0 or rank >= gate:
        return
    if not requires_explicit_rank(command) and await direct_access_covers(ctx, needed):
        return
    raise MissingRank(rank_name(gate))



def has_perms(**perms: bool):
    """Require the specified ordinary command permissions from Discord, fake grants or Veil levels."""

    async def predicate(ctx: Context) -> bool:
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        still = await missing_perms(ctx, **perms)
        if still:
            needed_ranks = []
            for p in still:
                if p == "administrator":
                    needed_ranks.append(("Co-Owner", 7))
                elif p in ("manage_guild", "manage_webhooks", "manage_expressions", "mention_everyone"):
                    needed_ranks.append(("Head Admin", 4))
                elif p in ("manage_roles", "ban_members", "manage_channels"):
                    needed_ranks.append(("Admin", 3))
                elif p in ("kick_members", "moderate_members", "manage_nicknames", "manage_messages"):
                    needed_ranks.append(("Moderator", 2))
                elif p in ("veil_warn", "veil_timeout", "veil_cases"):
                    needed_ranks.append(("Helper", 1))

            if needed_ranks:
                needed_ranks.sort(key=lambda x: x[1], reverse=True)
                top_rank_name = needed_ranks[0][0]
                raise MissingRank(top_rank_name)

            perm_names = ", ".join(f"`{p.replace('_', ' ')}`" for p in still)
            raise UserError(f"🔒 Access Denied: You are missing required bot permissions: {perm_names}")
        await level_gate(ctx, (k for k, v in perms.items() if v))
        return True

    pred = commands.check(predicate)

    def deco(func):
        func = pred(func)
        # stash for the help command
        extras = getattr(func, "__veil_perms__", [])
        func.__veil_perms__ = extras + list(perms)
        return func

    return deco


def is_developer():
    async def predicate(ctx: Context):
        from core import perms as _perms
        bot = getattr(ctx, "bot", None)
        if _perms.is_bot_developer(ctx.author, bot):
            return True
        if bot:
            try:
                if await bot.is_owner(ctx.author):
                    return True
            except Exception:
                pass
        raise UserError("This command is restricted to the bot's developers")
    return commands.check(predicate)


def owner_or_developer(user, guild, bot) -> bool:
    """Only the actual server owner or a configured/discovered bot developer."""
    from core import perms as _perms
    if guild is None or user is None:
        return False
    uid = getattr(user, "id", None)
    owner_id = getattr(guild, "owner_id", None)
    return _perms.is_bot_developer(user, bot) or (uid is not None and owner_id is not None and uid == owner_id)


def is_server_owner():
    async def predicate(ctx: Context):
        bot = getattr(ctx, "bot", None)
        if owner_or_developer(ctx.author, ctx.guild, bot):
            return True
        raise UserError("Only the **server owner** or a **bot developer** can use this command in a server")
    predicate.__veil_owner_only__ = True  # ,help shows these to the owner only
    return commands.check(predicate)


def requires_uperm(min_level_or_func="helper"):
    """Check that the author has at least the specified user permission (uperm) rank,
    or is the server owner or a bot developer.

    Usage:
      @requires_uperm
      @requires_uperm()
      @requires_uperm("moderator")
    """
    min_level = "helper"
    func_to_decorate = None
    if callable(min_level_or_func):
        func_to_decorate = min_level_or_func
    elif isinstance(min_level_or_func, str):
        min_level = min_level_or_func

    def decorator(func):
        async def predicate(ctx: Context) -> bool:
            if ctx.guild is None:
                raise commands.NoPrivateMessage()
            from core import perms as _perms
            bot = getattr(ctx, "bot", None)
            if _perms.is_bot_developer(ctx.author, bot):
                return True
            if getattr(ctx.guild, "owner_id", None) == getattr(ctx.author, "id", None):
                return True
            db = getattr(getattr(ctx, "bot", None), "db", None)
            cfg = await db.get_config(ctx.guild.id, "permlevels") if db else {}
            author_rank = _perms.rank_of(
                cfg,
                ctx.author,
                is_owner=(getattr(ctx.guild, "owner_id", None) == getattr(ctx.author, "id", None)),
                is_dev=_perms.is_bot_developer(ctx.author, bot),
                has_admin=False,
            )
            levels = _perms.all_levels(cfg)
            target_info = levels.get(_perms.canonical(min_level.lower()))
            min_rank = target_info["rank"] if target_info else 1
            needed = command_permission_requirements(getattr(ctx, "command", None))
            has_direct_access = (not requires_explicit_rank(getattr(ctx, "command", None))
                                 and await direct_access_covers(ctx, needed))
            if author_rank < min_rank and not has_direct_access:
                raise MissingRank(target_info["name"] if target_info else min_level.title())
            await level_gate(ctx, needed if has_direct_access else ())
            return True

        pred = commands.check(predicate)
        func = pred(func)
        extras = getattr(func, "__veil_perms__", [])
        func.__veil_perms__ = extras + [f"uperm: {min_level}"]
        return func

    if func_to_decorate is not None:
        return decorator(func_to_decorate)
    return decorator


requires_level = requires_uperm
requires_perm = requires_uperm
has_uperm = requires_uperm


async def antinuke_admin(ctx: Context) -> bool:
    """Antinuke is owner-and-developer only: no rank, permission grant or appointment unlocks it."""
    if ctx.guild is None:  # subcommands don't inherit the group's guild_only() when invoke_without_command=True
        raise commands.NoPrivateMessage()
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    if _perms.is_app_operator(ctx.author, bot) or ctx.author.id == ctx.guild.owner_id:
        return True
    if bot:
        try:
            if await bot.is_owner(ctx.author) and _perms.is_app_operator(ctx.author, bot):
                return True
        except Exception:
            pass
    raise UserError("Only the **server owner** or a **bot developer** can change antinuke settings")


async def antinuke_guard(ctx: Context, module: str, amount: int = 1) -> None:
    """Call right before a destructive action done through the bot (see Antinuke.guard). Raises UserError to block."""
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    if _perms.is_bot_developer(ctx.author, bot):
        return  # Developers are immune to antinuke guard triggers
    cog = bot.get_cog("Antinuke") if bot else None
    if cog is not None and ctx.guild is not None:
        await cog.guard(ctx, module, amount)


def uses_compact_replies(ctx: Context) -> bool:
    """True for commands marked extras={"compact": True}, or any subcommand of one."""
    cmd = getattr(ctx, "command", None)
    if cmd is None:
        return False
    root = getattr(cmd, "root_parent", None) or cmd
    return bool(cmd.extras.get("compact") or root.extras.get("compact"))


# Discord's own names where they differ from the API's
_PERM_LABELS = {
    "manage_guild": "Manage Server", "moderate_members": "Timeout Members", "manage_emojis": "Manage Expressions",
    "manage_emojis_and_stickers": "Manage Expressions", "manage_expressions": "Manage Expressions",
    "use_application_commands": "Use Commands", "view_audit_log": "View Audit Log", "external_emojis": "Use External Emojis",
    "manage_roles": "Manage Roles", "manage_webhooks": "Manage Webhooks", "send_tts_messages": "Send TTS Messages",
}


def perm_label(name: str) -> str:
    """A permission as Discord shows it: `manage_guild` -> Manage Server."""
    return _PERM_LABELS.get(name.lower(), name.replace("_", " ").title())


_plain_permission = perm_label


def _soften(text: str) -> str:
    """'🔒 Access Denied: You can't ...' -> "you can't ..." (keeps mentions, bold and code as they are)."""
    text = text.strip()
    while text and not text[0].isalnum() and text[0] not in "<*`@#":
        text = text[1:].lstrip()
    if text.lower().startswith("access denied:"):
        text = text[len("access denied:"):].lstrip()
    if text[:1].isupper() and not text.startswith("I "):
        text = text[0].lower() + text[1:]
    return text.rstrip(".")


def compact_failure(ctx: Context, error: Exception) -> str | None:
    """The red one-line message for a failed compact command, or None to use the normal error handling."""
    reason: str | None = None
    if isinstance(error, MissingRank):
        reason = f"you need the **{error.rank}** rank or higher (`uperm`)"
    elif isinstance(error, commands.BotMissingPermissions):
        reason = "I'm missing " + ", ".join(f"**{_plain_permission(p)}**" for p in error.missing_permissions)
    elif isinstance(error, commands.MissingPermissions):
        reason = "you need " + ", ".join(f"**{_plain_permission(p)}**" for p in error.missing_permissions)
    elif isinstance(error, discord.Forbidden):
        role = getattr(ctx, "compact_role", None)
        reason = (f"I'm not allowed to. Move my role above {role.mention} in Server Settings → Roles" if role
                  else "I'm not allowed to. Check my role position and permissions")
    elif isinstance(error, commands.RoleNotFound):
        reason = f"couldn't find a role matching `{error.argument}`"
    elif isinstance(error, (commands.MemberNotFound, commands.UserNotFound)):
        reason = f"couldn't find a member matching `{error.argument}`"
    elif isinstance(error, commands.MaxConcurrencyReached):
        reason = "this is already running"
    elif isinstance(error, (UserError, commands.BadArgument)):
        reason = _soften(str(error)) or None
    if reason is None:
        return None
    action = getattr(ctx, "compact_action", None)
    return f"failed to {action}: {reason}" if action else f"failed: {reason}"


def check_target(ctx: Context, target: discord.abc.Snowflake, action: str = "moderate") -> None:
    """Who nobody can moderate, whatever their own rank: themselves, a bot developer, the server owner and the bot.

    Works on anyone, member of the server or not (a ban by user ID, a network ban), so commands that accept a plain
    user ID can't get around it."""
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    tid = getattr(target, "id", target)
    if _perms.is_whitelisted_person(tid):
        raise UserError(_perms.PROTECTED_MODERATION_MESSAGE)
    if tid == ctx.author.id:
        raise UserError(f"You can't {action} yourself")
    guild = getattr(ctx, "guild", None)
    mine = {getattr(getattr(bot, "user", None), "id", None), getattr(getattr(guild, "me", None), "id", None)} - {None}
    if tid in mine:
        raise UserError(f"I can't {action} myself")
    if _perms.is_bot_developer(tid, bot):
        raise UserError(f"You can't {action} a bot developer")
    if guild is not None and tid == getattr(guild, "owner_id", None):
        raise UserError(f"You can't {action} the server owner")


def check_hierarchy(ctx: Context, target: discord.Member, action: str = "moderate") -> None:
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    check_target(ctx, target, action)
    if target == ctx.guild.me:
        raise UserError(f"I can't {action} myself")
    is_dev = _perms.is_bot_developer(ctx.author, bot)
    is_owner = ctx.guild and ctx.author.id == ctx.guild.owner_id
    if not is_dev and not is_owner and target.top_role >= ctx.author.top_role:
        raise UserError(f"You can't {action} {target.mention}, their top role is equal or higher than yours", code="target_hierarchy")
    if target.top_role >= ctx.guild.me.top_role:
        raise UserError(f"I can't {action} {target.mention}, their top role is above mine", code="bot_target_hierarchy")


async def check_hierarchy_async(ctx: Context, target: discord.Member, action: str = "moderate") -> None:
    """Validate hierarchy considering both Discord role hierarchy and bot custom ranks (uperm)."""
    check_hierarchy(ctx, target, action)
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    is_dev = _perms.is_bot_developer(ctx.author, bot)
    is_owner = ctx.guild and ctx.author.id == ctx.guild.owner_id
    if is_dev or is_owner:
        return
    db = getattr(bot, "db", None)
    if db and ctx.guild:
        pl_cfg = await db.get_config(ctx.guild.id, "permlevels")
        author_rank = _perms.rank_of(pl_cfg, ctx.author, is_owner=False, is_dev=False, has_admin=False)
        target_is_owner = target.id == ctx.guild.owner_id
        target_is_dev = _perms.is_bot_developer(target, bot)
        target_rank = _perms.rank_of(pl_cfg, target, is_owner=target_is_owner, is_dev=target_is_dev, has_admin=False)
        if target_rank >= author_rank and target_rank > 0:
            target_level_name, _, _ = _perms.member_level_info(pl_cfg, target)
            raise UserError(f"You can't {action} {target.mention}, their bot permission rank (**{target_level_name}**) is equal to or higher than yours.")


def check_role(ctx: Context, role: discord.Role) -> None:
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    is_dev = _perms.is_bot_developer(ctx.author, bot)
    if role.is_default() or role.managed:
        raise UserError(f"{role.mention} can't be assigned", code="managed_or_default_role")
    if role >= ctx.guild.me.top_role:
        raise UserError(f"{role.mention} is above my top role", code="bot_role_hierarchy")
    if (ctx.author.id != ctx.guild.owner_id and not is_dev
            and role >= ctx.author.top_role):
        raise UserError(f"{role.mention} is above or equal to your top role", code="actor_role_hierarchy")


async def is_role_blacklisted(guild_id: int, role_id: int, db) -> bool:
    """Check if a role is blacklisted (bled) in the guild configuration."""
    cfg = await db.get_config(guild_id, "roleblacklist")
    return role_id in cfg.get("roles", [])


def role_protection_ids(cfg: dict) -> set[int]:
    """Role IDs that automated role grants must not hand out."""
    return set(cfg.get("roles", [])) | set(cfg.get("hard_roles", []))


def user_role_blacklist_entry(cfg: dict, user_id: int | str) -> dict | None:
    """Return normalized userrolebl entry {'all': bool, 'roles': set[int], 'kept_roles': set[int]} or None."""
    if not isinstance(cfg, dict):
        return None
    entries = cfg.get("entries")
    if not isinstance(entries, dict):
        return None
    raw = entries.get(str(user_id))
    if raw is None and isinstance(user_id, int):
        raw = entries.get(user_id)
    if raw is None:
        return None
    if raw is True:
        return {"all": True, "roles": set(), "kept_roles": set()}
    if isinstance(raw, list):
        roles = {int(r) for r in raw if isinstance(r, int) or (isinstance(r, str) and r.isdigit())}
        return {"all": False, "roles": roles, "kept_roles": set()} if roles else None
    if isinstance(raw, dict):
        block_all = bool(raw.get("all", False))
        roles = {int(r) for r in raw.get("roles", []) if isinstance(r, int) or (isinstance(r, str) and r.isdigit())}
        kept = {int(r) for r in raw.get("kept_roles", []) if isinstance(r, int) or (isinstance(r, str) and r.isdigit())}
        if not block_all and not roles:
            return None
        return {"all": block_all, "roles": roles, "kept_roles": kept}
    return None


def is_user_role_blacklisted_in_cfg(cfg: dict, user_id: int, role_id: int | None = None,
                                    *, allow_kept: bool = False) -> bool:
    """Check whether user_id is blocked from receiving role_id (or any role when role_id is None)."""
    entry = user_role_blacklist_entry(cfg, user_id)
    if entry is None:
        return False
    if role_id is None:
        return entry["all"] or bool(entry["roles"])
    rid = int(role_id)
    if rid in entry["roles"]:
        return True
    if entry["all"]:
        if allow_kept and rid in entry["kept_roles"]:
            return False
        return True
    return False


async def get_user_role_blacklist_config(guild_id: int, db) -> dict:
    """Safely fetch the per-guild userrolebl config dict."""
    if db is None or not hasattr(db, "get_config"):
        return {}
    try:
        cfg = await db.get_config(guild_id, "userrolebl")
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


async def block_all_user_roles(db, guild_id: int, user_id: int, mod_id: int | None) -> None:
    """Blacklist a member from getting any role in this server: the same all-roles entry `,userrolebl <user>` writes.

    Existing per-role entries are kept and the kept-role list is cleared. Enforcement reads this entry.
    """
    from copy import deepcopy
    cfg = deepcopy(await get_user_role_blacklist_config(guild_id, db))
    entries = cfg.setdefault("entries", {})
    raw = entries.get(str(user_id))
    raw_roles = raw.get("roles", []) if isinstance(raw, dict) else raw if isinstance(raw, list) else []
    roles = [int(r) for r in raw_roles if isinstance(r, int) or (isinstance(r, str) and r.isdigit())]
    entries[str(user_id)] = {"all": True, "roles": list(dict.fromkeys(roles)), "kept_roles": [],
                             "mod_id": mod_id, "at": now()}
    await db.set_config_committed(guild_id, "userrolebl", cfg)


async def is_user_role_blacklisted(guild_id: int, user_id: int, db, role_id: int | None = None,
                                   *, allow_kept: bool = False) -> bool:
    """Check if a user is blacklisted from getting roles in guild_id."""
    cfg = await get_user_role_blacklist_config(guild_id, db)
    return is_user_role_blacklisted_in_cfg(cfg, user_id, role_id, allow_kept=allow_kept)


def has_soft_role_bypass(member, cfg: dict) -> bool:
    """Separate role-blacklist bypass; never an antinuke or general trust grant."""
    bypass = cfg.get("soft_bypass", {})
    member_id = getattr(member, "id", None)
    if not isinstance(bypass, dict) or member_id is None:
        return False
    return (member_id in bypass.get("users", [])
            or any(getattr(role, "id", None) is not None and role.id in bypass.get("roles", [])
                   for role in getattr(member, "roles", [])))


def has_legacy_role_assignment_auth(member, guild, bot, cfg: dict) -> bool:
    """Legacy command assignment grants (not broader event/antinuke trust)."""
    from core import perms as _perms
    authorized = cfg.get("authorized", [])
    member_id = getattr(member, "id", None)
    if member_id is None:
        return False
    return (_perms.is_bot_developer(member, bot) or member_id == getattr(guild, "owner_id", None)
            or member_id in authorized
            or any(getattr(role, "id", None) in authorized for role in getattr(member, "roles", [])))


async def check_role_assignable(ctx: Context, role: discord.Role, *, scoped_admin_grant: bool = False) -> None:
    """Validate that a role can be assigned: checks roleblacklist (BLED), hierarchy, and manageability.

    Devs, server owner, and authorized staff can give out blacklisted roles.
    """
    from core import perms as _perms
    bot = getattr(ctx, "bot", None)
    is_dev = _perms.is_bot_developer(ctx.author, bot)
    is_owner = ctx.guild and ctx.author.id == ctx.guild.owner_id
    cfg = await ctx.bot.db.get_config(ctx.guild.id, "roleblacklist") if (ctx.guild and ctx.bot) else {}
    if role.id in cfg.get("hard_roles", []) and not is_dev:
        raise UserError(f"{role.mention} is hard-blacklisted; only a bot developer can assign it.", code="hard_blacklist")
    native_admin = has_discord_administrator(ctx.author)
    is_auth = (has_legacy_role_assignment_auth(ctx.author, ctx.guild, bot, cfg)
               or has_soft_role_bypass(ctx.author, cfg))
    scoped_admin_grant = scoped_admin_grant and bool(getattr(role.permissions, "administrator", False))
    if not is_auth and not scoped_admin_grant:
        if await is_role_blacklisted(ctx.guild.id, role.id, ctx.bot.db):
            raise UserError(f"{role.mention} is blacklisted (bled) and cannot be assigned via bot commands.", code="role_blacklist")
    if not (is_dev or is_owner or native_admin):
        # These roles can grant bot access or a security exemption even when their native
        # Discord bits look harmless. Scoped Administrator grants do not bypass this.
        from core.role_safety import unsafe_automatic_roles
        try:
            sensitive = await unsafe_automatic_roles(ctx.bot.db, ctx.guild, [role], bot_privileges_only=True)
        except Exception as exc:
            raise UserError("Cannot verify role privilege policy; no role was assigned.") from exc
        if role.id in sensitive:
            raise UserError("Only the server owner or a bot developer can assign a role that grants Veil "
                            "permissions, Administrator-role authorization or a security bypass.")
    if is_dangerous(role.permissions) and not native_admin:
        db = getattr(bot, "db", None)
        pl_cfg = await db.get_config(ctx.guild.id, "permlevels") if (ctx.guild and db) else {}
        author_rank = _perms.rank_of(pl_cfg, ctx.author, is_owner=is_owner, is_dev=is_dev, has_admin=False)
        if getattr(role.permissions, "administrator", False) and not (is_dev or is_owner or scoped_admin_grant or author_rank >= _perms.COOWNER_RANK):
            raise AdminRoleGrantRequired("🔒 Only the server owner, the bot's developers or someone with the **Co-Owner** level can give out roles with Administrator.")
        if getattr(role.permissions, "manage_guild", False) and not (is_dev or is_owner or author_rank >= 4):
            raise UserError("🔒 Assigning roles with Server Management permissions requires the **Head Admin** level or higher.")
        if (getattr(role.permissions, "manage_roles", False) or getattr(role.permissions, "ban_members", False)) and not (is_dev or is_owner or author_rank >= 3):
            raise UserError("🔒 Assigning roles with Moderation or Role management permissions requires bot permission rank Admin+ (uperm).")
    check_role(ctx, role)


DANGEROUS_PERMS = (
    "administrator", "ban_members", "kick_members", "manage_guild", "manage_roles",
    "manage_channels", "manage_webhooks", "mention_everyone", "manage_expressions",
)


def is_dangerous(perms: discord.Permissions) -> bool:
    return any(getattr(perms, p, False) for p in DANGEROUS_PERMS)


async def respond_or_edit(it: discord.Interaction, embed: discord.Embed, view: discord.ui.View | None = None):
    """Update the message a menu interaction came from (one round trip when it hasn't been acknowledged yet)."""
    resp = getattr(it, "response", None)
    is_done = resp.is_done() if resp and hasattr(resp, "is_done") else False
    kwargs = {"embed": embed}
    if view is not None:
        kwargs["view"] = view
    if is_done and hasattr(it, "edit_original_response"):
        await it.edit_original_response(**kwargs)
    elif resp and hasattr(resp, "edit_message"):
        await resp.edit_message(**kwargs)
    elif hasattr(it, "edit_original_response"):
        await it.edit_original_response(**kwargs)


def audit_reason(author, reason: str | None = None, action: str | None = None) -> str:
    """What Discord's audit log records when the bot acts for someone: `name (id): reason`, or
    `softban by name (id): reason`. The logs read the ID back to credit that person instead of the bot."""
    who = f"{author} ({author.id})"
    head = f"{action} by {who}" if action else who
    return shorten(f"{head}: {reason}" if reason else head, 512)


def shorten(text: str, n: int = 1024) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


_RUNS = re.compile(r"\*+|_+|~+|\|+")


def _markers(text: str, char: str) -> list[int]:
    """Start offsets of the run of `char` that opens/closes emphasis (two or more, e.g. `**` and not the `**`
    inside a longer `***`). Counting *runs* keeps `` `x `` `` from looking like stray emphasis characters."""
    return [m.start() for m in _RUNS.finditer(text) if m.group()[0] == char and len(m.group()) >= 2]


def _drop_unclosed(cut: str, char: str) -> str:
    """Cut back past an odd run of `char` emphasis, so a cut can't leave bold or spoilers open."""
    while True:
        marks = _markers(cut, char)
        if len(marks) % 2 == 0:
            return cut
        cut = cut[: marks[-1]]


def shorten_md(text: str, n: int = 1024) -> str:
    """Like shorten, but never leaves Markdown half-open. Cutting inside `code`, **bold** or a (bracket) would
    make Discord format everything after it on the same message as code or bold."""
    if len(text) <= n:
        return text
    cut = text[: n - 1]
    space = cut.rfind(" ")
    if space > n // 3:  # end on a whole word
        cut = cut[:space]
    # longest first: ` ``` ` hides its inner backticks, so a fenced block has to be balanced before a code span
    for mark in ("```", "`"):
        while cut.count(mark) % 2:
            cut = cut[: cut.rfind(mark)]
    for char in ("*", "_", "~", "|"):
        cut = _drop_unclosed(cut, char)
    while cut.count("(") > cut.count(")"):
        cut = cut[: cut.rfind("(")]
    while cut.count("[") > cut.count("]"):
        cut = cut[: cut.rfind("[")]
    return cut.rstrip(" ,;:/-—–(") + "…"


def human_join(items: Iterable[str], conj: str = "and") -> str:
    items = list(items)
    if len(items) <= 2:
        return f" {conj} ".join(items)
    return ", ".join(items[:-1]) + f", {conj} {items[-1]}"


_KIND_NAMES = {"member": "member", "user": "user", "role": "role", "textchannel": "channel",
               "voicechannel": "voice channel", "guildchannel": "channel", "int": "number", "float": "number",
               "bool": "yes/no", "emoji": "emoji", "partialemoji": "emoji", "str": "text"}


def input_error_text(error: commands.CommandError) -> str:
    """A bad argument in plain words, naming what was typed instead of the parameter's internal name."""
    if isinstance(error, commands.BadUnionArgument):
        kinds = []
        for conv in error.converters:
            name = _KIND_NAMES.get(getattr(conv, "__name__", str(conv)).lower(), getattr(conv, "__name__", "value").lower())
            if name not in kinds:
                kinds.append(name)
        typed = next((getattr(e, "argument", None) for e in error.errors if getattr(e, "argument", None)), None)
        what = human_join(kinds, "or") or "value"
        if typed is not None:
            return f"couldn't find a {what} matching `{typed}`"
        return f"`{error.param.name}` has to be a {what}"
    if isinstance(error, (commands.MemberNotFound, commands.UserNotFound)):
        return f"couldn't find a member matching `{error.argument}`"
    if isinstance(error, commands.RoleNotFound):
        return f"couldn't find a role matching `{error.argument}`"
    if isinstance(error, commands.ChannelNotFound):
        return f"couldn't find a channel matching `{error.argument}`"
    if isinstance(error, commands.MissingRequiredArgument):
        return f"`{error.param.name}` is missing"
    text = str(error).strip()
    return (text[:1].lower() + text[1:]) if text else "that input isn't valid"
