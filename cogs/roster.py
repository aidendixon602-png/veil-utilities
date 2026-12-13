"""A configurable, live chain-of-command roster for each server."""
from __future__ import annotations

import discord
from discord.ext import commands

from core.utils import Colors, Context, UserError, has_perms


MAX_DESCRIPTION = 3900


def _clean_config(config) -> dict:
    """Return only the small, supported shape used by the roster commands."""
    if not isinstance(config, dict):
        config = {}
    title = str(config.get("title", "Chain of Command"))[:100]
    entries = []
    raw_entries = config.get("entries", [])
    if isinstance(raw_entries, list):
        for item in raw_entries:
            if not isinstance(item, dict):
                continue
            kind = item.get("type")
            if kind == "section":
                label = str(item.get("label", "")).strip()[:100]
                if label:
                    entries.append({"type": "section", "label": label})
            elif kind == "role":
                try:
                    role_id = int(item.get("role_id"))
                except (TypeError, ValueError):
                    continue
                label = str(item.get("label", "")).strip()[:100]
                entries.append({"type": "role", "role_id": role_id, "label": label})
    return {"title": title, "entries": entries}


def build_roster_pages(guild, config, prefix=",") -> list[discord.Embed]:
    """Render ordered role assignments, live from current membership, into Discord-safe embeds."""
    config = _clean_config(config)
    entries = config["entries"]
    if not entries:
        embed = discord.Embed(title=config["title"], color=Colors.blurple,
                              description="This server has not configured its chain of command yet.")
        embed.set_footer(text=f"Managers can configure it with {prefix}roster addrole")
        return [embed]

    pages: list[discord.Embed] = []
    body = ""
    found_role = False

    def flush():
        nonlocal body
        if body:
            embed = discord.Embed(title=config["title"], description=body, color=Colors.blurple,
                                  timestamp=discord.utils.utcnow())
            embed.set_footer(text=f"{guild.name} · Live role membership")
            pages.append(embed)
            body = ""

    def append_line(line: str):
        nonlocal body
        addition = ("\n" if body else "") + line
        if body and len(body) + len(addition) > MAX_DESCRIPTION:
            flush()
            addition = line
        body += addition

    for entry in entries:
        if entry["type"] == "section":
            append_line(f"**━━ ◆ {discord.utils.escape_markdown(entry['label'])} ◆ ━━**")
            continue
        role = guild.get_role(entry["role_id"])
        if role is None:
            continue
        found_role = True
        label = entry["label"] or role.name
        safe_label = discord.utils.escape_markdown(label)
        members = sorted(getattr(role, "members", []), key=lambda member: (member.display_name.casefold(), member.id))
        names = [f"› {member.mention}" for member in members] or ["`VACANT`"]
        append_line(f"**{safe_label}**")
        for name in names:
            # The label repeats if a very large role spans multiple pages.
            if body and len(body) + len(name) + 1 > MAX_DESCRIPTION:
                flush()
                append_line(f"**{safe_label} (continued)**")
            append_line(name)
    flush()
    if not found_role:
        pages = [discord.Embed(title=config["title"], color=Colors.blurple,
                               description="Configured roles were not found. A manager can update this roster.")]
    for index, embed in enumerate(pages):
        if len(pages) > 1:
            embed.set_footer(text=f"{guild.name} · Live role membership · Page {index + 1}/{len(pages)}")
    return pages


class Roster(commands.Cog):
    """Server chain-of-command roster, populated from actual Discord role membership."""
    emoji = "🏛️"

    def __init__(self, bot):
        self.bot = bot

    async def _get_config(self, guild_id: int) -> dict:
        return _clean_config(await self.bot.db.get_config(guild_id, "roster"))

    async def _save(self, guild_id: int, config: dict) -> None:
        await self.bot.db.set_config_committed(guild_id, "roster", _clean_config(config))

    @commands.group(name="roster", aliases=["chain"], invoke_without_command=True)
    @commands.guild_only()
    async def roster(self, ctx: Context):
        """Show this server's live chain of command

        Managers can build it with `roster title`, `roster section`, and `roster addrole`.
        """
        config = await self._get_config(ctx.guild.id)
        pages = build_roster_pages(ctx.guild, config, ctx.clean_prefix)
        await ctx.paginate(pages)

    @roster.command(name="title")
    @commands.guild_only()
    @has_perms(manage_guild=True)
    async def roster_title(self, ctx: Context, *, title: str):
        """Set the heading shown on the roster"""
        title = title.strip()
        if not title or len(title) > 100:
            raise UserError("Choose a title between 1 and 100 characters")
        config = await self._get_config(ctx.guild.id)
        config["title"] = title
        await self._save(ctx.guild.id, config)
        await ctx.approve(f"set the roster heading to **{discord.utils.escape_markdown(title)}**")

    @roster.command(name="section", aliases=["divider"])
    @commands.guild_only()
    @has_perms(manage_guild=True)
    async def roster_section(self, ctx: Context, *, label: str):
        """Add a section divider to the roster"""
        label = label.strip()
        if not label or len(label) > 100:
            raise UserError("Section names must be between 1 and 100 characters")
        config = await self._get_config(ctx.guild.id)
        if len(config["entries"]) >= 60:
            raise UserError("This roster has reached its 60-entry limit")
        config["entries"].append({"type": "section", "label": label})
        await self._save(ctx.guild.id, config)
        await ctx.approve(f"added the **{discord.utils.escape_markdown(label)}** section")

    @roster.command(name="addrole", aliases=["add"])
    @commands.guild_only()
    @has_perms(manage_guild=True)
    async def roster_add_role(self, ctx: Context, role: discord.Role, *, label: str = ""):
        """Add a role to the chain of command with an optional label"""
        config = await self._get_config(ctx.guild.id)
        if any(item.get("type") == "role" and item.get("role_id") == role.id for item in config["entries"]):
            raise UserError(f"{role.mention} is already in the roster")
        if len(config["entries"]) >= 60:
            raise UserError("This roster has reached its 60-entry limit")
        label = label.strip()
        if len(label) > 100:
            raise UserError("Role labels must be 100 characters or fewer")
        config["entries"].append({"type": "role", "role_id": role.id, "label": label})
        await self._save(ctx.guild.id, config)
        await ctx.approve(f"added {role.mention} to the roster" + (f" as **{discord.utils.escape_markdown(label)}**" if label else ""))

    @roster.command(name="remove", aliases=["del", "delete"])
    @commands.guild_only()
    @has_perms(manage_guild=True)
    async def roster_remove(self, ctx: Context, role: discord.Role):
        """Remove a role from the roster"""
        config = await self._get_config(ctx.guild.id)
        new_entries = [item for item in config["entries"]
                       if not (item.get("type") == "role" and item.get("role_id") == role.id)]
        if len(new_entries) == len(config["entries"]):
            raise UserError(f"{role.mention} is not in the roster")
        config["entries"] = new_entries
        await self._save(ctx.guild.id, config)
        await ctx.approve(f"removed {role.mention} from the roster")

    @roster.command(name="clear")
    @commands.guild_only()
    @has_perms(manage_guild=True)
    async def roster_clear(self, ctx: Context):
        """Clear all roles and sections from the roster"""
        config = await self._get_config(ctx.guild.id)
        if not config["entries"]:
            raise UserError("The roster is already empty")
        config["entries"] = []
        await self._save(ctx.guild.id, config)
        await ctx.approve("cleared the roster")


async def setup(bot):
    await bot.add_cog(Roster(bot))
