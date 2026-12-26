"""Roblox: profiles, groups, games, catalog items and verified account links.

Everything here is read-only public Roblox data through `core/roblox.py`. Linking proves ownership with a
one-time code the user pastes into their own Roblox profile description; Veil never asks for a password,
cookie or API key, and never changes anything on Roblox.
"""
from __future__ import annotations

import asyncio
import secrets
import time

import discord
from discord.ext import commands

from cogs.integrations import iso_time
from core import roblox_verify as verify_profile
from core.roblox import RobloxAPI, parse_id, profile_url
from core.utils import Colors, Context, UserError, chunk_embeds, has_perms, requires_uperm, shorten, ts

LINK_TTL = 15 * 60      # a pending verification code expires; a completed link does not
CODE_PREFIX = "veil-"
MAX_LIST = 100          # rows shown from any single Roblox list, so one embed set stays bounded


def link_code() -> str:
    return CODE_PREFIX + secrets.token_hex(4)


def verified_badge(user: dict) -> str:
    return " ☑️" if user.get("hasVerifiedBadge") else ""


def num(value, default: int = 0) -> int:
    """Roblox returns `null` for hidden/unavailable counts, so `.get(k, 0)` alone is not enough."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else default


class Roblox(commands.Cog):
    """Roblox profiles, groups, games, items and account links"""
    emoji = "🟥"

    def __init__(self, bot):
        self.bot = bot
        self.api = RobloxAPI(bot)

    # ------------------------------------------------------------ helpers
    async def _link(self, user_id: int) -> dict | None:
        return await self.bot.db.fetchone("SELECT * FROM roblox_links WHERE user_id=?", user_id)

    async def _linked_target(self, ctx: Context) -> tuple[int, str]:
        row = await self._link(ctx.author.id)
        if not row:
            raise UserError(f"You haven't linked a Roblox account — `{ctx.clean_prefix}roblox link <username>`")
        return int(row["roblox_id"]), row["username"]

    async def _resolve(self, ctx: Context, username: str | None) -> tuple[int, str]:
        """(user ID, username) from a name, an ID, a profile link, or the caller's own link."""
        if username is None:
            return await self._linked_target(ctx)
        text = username.strip()
        if text.isdigit() or "roblox.com/" in text.lower():
            user = await self.api.user(parse_id(text, "users", label="user ID"))
            return int(user["id"]), user["name"]
        found = await self.api.user_by_name(text)
        return int(found["id"]), found["name"]

    async def _default_group(self, ctx: Context) -> int | None:
        """The server's group: this cog's own setting, else the dashboard's read-only group ID."""
        cfg = await self.bot.db.get_config(ctx.guild.id, "roblox") if ctx.guild else {}
        group_id = (cfg or {}).get("group_id")
        if not group_id and ctx.guild:
            group_id = (await self.bot.db.get_config(ctx.guild.id, "roblox_group") or {}).get("group_id")
        try:
            return parse_id(str(group_id), label="group ID") if group_id else None
        except UserError:
            return None

    async def _counts(self, user_id: int) -> dict:
        results = await asyncio.gather(*(self.api.count(user_id, kind)
                                         for kind in ("friends", "followers", "followings")),
                                       return_exceptions=True)
        return {kind: (value if isinstance(value, int) else 0)
                for kind, value in zip(("friends", "followers", "followings"), results)}

    async def _profile_embed(self, user: dict) -> discord.Embed:
        user_id = int(user["id"])
        counts, avatar = await asyncio.gather(self._counts(user_id), self.api.avatar(user_id))
        e = discord.Embed(color=Colors.main, title=f"{user.get('displayName') or user['name']} (@{user['name']})"
                          + verified_badge(user), url=profile_url(user_id),
                          description=shorten(user.get("description") or "", 400) or None)
        e.add_field(name="User ID", value=f"`{user_id}`")
        e.add_field(name="Friends", value=f"{counts['friends']:,}")
        e.add_field(name="Followers", value=f"{counts['followers']:,}")
        e.add_field(name="Following", value=f"{counts['followings']:,}")
        if user.get("created"):
            e.add_field(name="Created", value=ts(iso_time(user["created"])))
        if user.get("isBanned"):
            e.add_field(name="Status", value="🚫 Banned")
        if avatar:
            e.set_thumbnail(url=avatar)
        e.set_footer(text="Public Roblox data")
        return e

    # ------------------------------------------------------------ profile
    @commands.group(aliases=["rblx", "rbx"], invoke_without_command=True)
    @requires_uperm()
    async def roblox(self, ctx: Context, username: str = None):
        """Roblox profile lookup (omit the name to use your linked account)

        Example: `.roblox builderman`
        """
        user_id, _ = await self._resolve(ctx, username)
        await ctx.send(embed=await self._profile_embed(await self.api.user(user_id)))

    @roblox.command(name="id")
    @requires_uperm()
    async def roblox_id(self, ctx: Context, user_id: str):
        """Look up a Roblox profile by user ID or profile link"""
        number = parse_id(user_id, "users", label="user ID")
        await ctx.send(embed=await self._profile_embed(await self.api.user(number)))

    @roblox.command(name="search", aliases=["find"])
    @requires_uperm()
    async def roblox_search(self, ctx: Context, *, query: str):
        """Search Roblox users by name"""
        users = await self.api.search_users(query)
        if not users:
            raise UserError(f"No Roblox users matched **{shorten(query, 100)}**")
        lines = [f"[{shorten(u.get('displayName') or u['name'], 40)}]({profile_url(u['id'])}) "
                 f"(@{u.get('name', '?')}) · `{u['id']}`" + verified_badge(u) for u in users[:MAX_LIST]]
        await ctx.paginate(chunk_embeds(f"Roblox users matching {shorten(query, 60)}", lines))

    @roblox.command(name="avatar", aliases=["av"])
    @requires_uperm()
    async def roblox_avatar(self, ctx: Context, username: str = None):
        """Show someone's full Roblox avatar"""
        user_id, name = await self._resolve(ctx, username)
        image = await self.api.avatar(user_id, size="720x720", full_body=True)
        if not image:
            raise UserError(f"Roblox hasn't rendered an avatar for **{name}** yet")
        e = discord.Embed(color=Colors.main, title=f"{name}'s avatar", url=profile_url(user_id))
        e.set_image(url=image)
        await ctx.send(embed=e)

    @roblox.command(name="history", aliases=["names"])
    @requires_uperm()
    async def roblox_history(self, ctx: Context, username: str = None):
        """Show a Roblox account's previous usernames"""
        user_id, name = await self._resolve(ctx, username)
        names = await self.api.username_history(user_id)
        if not names:
            raise UserError(f"**{name}** has never changed username")
        lines = [f"`{shorten(n, 40)}`" for n in names[:MAX_LIST]]
        await ctx.paginate(chunk_embeds(f"{name}'s previous usernames", lines))

    @roblox.command(name="friends")
    @requires_uperm()
    async def roblox_friends(self, ctx: Context, username: str = None):
        """List a Roblox account's friends"""
        user_id, name = await self._resolve(ctx, username)
        friends = await self.api.friends(user_id)
        if not friends:
            raise UserError(f"**{name}** has no friends listed, or hides them")
        lines = [f"[{shorten(f.get('displayName') or f['name'], 40)}]({profile_url(f['id'])}) (@{f.get('name', '?')})"
                 for f in friends[:MAX_LIST]]
        await ctx.paginate(chunk_embeds(f"{name}'s friends ({len(friends)})", lines))

    @roblox.command(name="groups")
    @requires_uperm()
    async def roblox_groups(self, ctx: Context, username: str = None):
        """List the Roblox groups someone is in, with their rank"""
        user_id, name = await self._resolve(ctx, username)
        rows = await self.api.user_groups(user_id)
        if not rows:
            raise UserError(f"**{name}** isn't in any Roblox group")
        rows.sort(key=lambda r: (r.get("role") or {}).get("rank") or 0, reverse=True)
        lines = []
        for row in rows[:MAX_LIST]:
            group, role = row.get("group") or {}, row.get("role") or {}
            lines.append(f"**{shorten(group.get('name', '?'), 50)}** — {shorten(role.get('name', '?'), 40)} "
                         f"(rank {role.get('rank', '?')}) · `{group.get('id', '?')}`")
        await ctx.paginate(chunk_embeds(f"{name}'s Roblox groups ({len(rows)})", lines))

    @roblox.command(name="creations", aliases=["games"])
    @requires_uperm()
    async def roblox_creations(self, ctx: Context, username: str = None):
        """List the Roblox games someone made"""
        user_id, name = await self._resolve(ctx, username)
        games = await self.api.user_games(user_id)
        if not games:
            raise UserError(f"**{name}** has no public Roblox games")
        lines = [f"[{shorten(g.get('name', '?'), 60)}](https://www.roblox.com/games/{(g.get('rootPlace') or {}).get('id', g['id'])}) "
                 f"— {num(g.get('playing')):,} playing · {num(g.get('visits')):,} visits" for g in games[:MAX_LIST]]
        await ctx.paginate(chunk_embeds(f"{name}'s Roblox games", lines))

    @roblox.command(name="badges")
    @requires_uperm()
    async def roblox_badges(self, ctx: Context, username: str = None):
        """Show the Roblox badges someone earned most recently"""
        user_id, name = await self._resolve(ctx, username)
        badges = await self.api.user_badges(user_id)
        if not badges:
            raise UserError(f"**{name}** has no badges, or hides them")
        lines = [f"**{shorten(b.get('name', '?'), 60)}** — "
                 f"{shorten((b.get('awardingUniverse') or {}).get('name', 'Unknown game'), 60)}"
                 for b in badges[:MAX_LIST]]
        await ctx.paginate(chunk_embeds(f"{name}'s recent Roblox badges", lines))

    # ------------------------------------------------------------ groups
    @roblox.command(name="group", aliases=["g"])
    @requires_uperm()
    async def roblox_group(self, ctx: Context, group_id: str = None):
        """Show a Roblox group (omit the ID to use this server's group)"""
        number = parse_id(group_id, "groups", "communities", label="group ID") if group_id else await self._default_group(ctx)
        if not number:
            raise UserError(f"Give a group ID, or set one with `{ctx.clean_prefix}roblox setgroup <id>`")
        group = await self.api.group(number)
        # The role count is extra detail: a failed roles call must not sink the group card.
        icon, roles = await asyncio.gather(self.api.group_icon(number), self.api.group_roles(number),
                                           return_exceptions=True)
        icon = icon if isinstance(icon, str) else None
        roles = roles if isinstance(roles, list) else []
        owner = group.get("owner") or {}
        e = discord.Embed(color=Colors.main, title=shorten(group.get("name", "Roblox group"), 200),
                          url=f"https://www.roblox.com/communities/{number}",
                          description=shorten(group.get("description") or "", 500) or None)
        e.add_field(name="Group ID", value=f"`{number}`")
        e.add_field(name="Members", value=f"{num(group.get('memberCount')):,}")
        e.add_field(name="Roles", value=str(len(roles)) if roles else "Unavailable")
        e.add_field(name="Owner", value=(f"[{shorten(owner.get('username', '?'), 40)}]({profile_url(owner['id'])})"
                                        if owner.get("id") else "None"))
        e.add_field(name="Joinable", value="Yes" if group.get("publicEntryAllowed") else "Approval only")
        if group.get("isLocked"):
            e.add_field(name="Status", value="🔒 Locked")
        shout = (group.get("shout") or {}).get("body")
        if shout:
            e.add_field(name="Shout", value=shorten(shout, 300), inline=False)
        if icon:
            e.set_thumbnail(url=icon)
        e.set_footer(text="Public Roblox data • saving an ID does not verify group ownership")
        await ctx.send(embed=e)

    @roblox.command(name="roles", aliases=["ranks"])
    @requires_uperm()
    async def roblox_roles(self, ctx: Context, group_id: str = None):
        """List a Roblox group's roles in rank order"""
        number = parse_id(group_id, "groups", "communities", label="group ID") if group_id else await self._default_group(ctx)
        if not number:
            raise UserError(f"Give a group ID, or set one with `{ctx.clean_prefix}roblox setgroup <id>`")
        roles = await self.api.group_roles(number)
        if not roles:
            raise UserError("Roblox returned no roles for that group")
        lines = [f"**{shorten(r.get('name', '?'), 60)}** — rank {r.get('rank', '?')} · "
                 f"{num(r.get('memberCount')):,} members · `{r.get('id', '?')}`" for r in roles[:MAX_LIST]]
        await ctx.paginate(chunk_embeds(f"Roblox group {number} roles", lines))

    @roblox.command(name="rank")
    @requires_uperm()
    async def roblox_rank(self, ctx: Context, username: str, group_id: str = None):
        """Show someone's rank in a Roblox group

        Example: `.roblox rank builderman 1234567`
        """
        number = parse_id(group_id, "groups", "communities", label="group ID") if group_id else await self._default_group(ctx)
        if not number:
            raise UserError(f"Give a group ID, or set one with `{ctx.clean_prefix}roblox setgroup <id>`")
        user_id, name = await self._resolve(ctx, username)
        row = await self.api.rank_in_group(user_id, number)
        if not row:
            raise UserError(f"**{name}** isn't in Roblox group `{number}`")
        group, role = row["group"], row["role"]
        e = discord.Embed(color=Colors.main, title=f"{name} in {shorten(group.get('name', 'group'), 150)}",
                          url=profile_url(user_id))
        e.add_field(name="Role", value=shorten(role.get("name", "?"), 100))
        e.add_field(name="Rank", value=str(role.get("rank", "?")))
        e.add_field(name="Role ID", value=f"`{role.get('id', '?')}`")
        e.add_field(name="Group members", value=f"{num(group.get('memberCount')):,}")
        await ctx.send(embed=e)

    @roblox.command(name="setgroup", aliases=["groupset"])
    @commands.guild_only()
    @has_perms(manage_guild=True)
    async def roblox_setgroup(self, ctx: Context, group_id: str = None):
        """Set this server's default Roblox group (omit the ID to clear it)"""
        cfg = await self.bot.db.get_config(ctx.guild.id, "roblox") or {}
        if group_id is None:
            cfg.pop("group_id", None)
            await self.bot.db.set_config(ctx.guild.id, "roblox", cfg)
            return await ctx.approve("cleared this server's default Roblox group")
        number = parse_id(group_id, "groups", "communities", label="group ID")
        await self.api.group(number)  # confirm the group exists before saving it
        cfg["group_id"] = number
        await self.bot.db.set_config(ctx.guild.id, "roblox", cfg)
        await ctx.approve(f"default Roblox group set to `{number}` — this does not verify group ownership")

    # ------------------------------------------------------------ games and catalog
    @roblox.command(name="game", aliases=["experience"])
    @requires_uperm()
    async def roblox_game(self, ctx: Context, game_id: str):
        """Look up a Roblox game by place ID, universe ID or game link"""
        number = parse_id(game_id, "games", label="game ID")
        game = await self.api.resolve_game(number)
        universe_id = int(game["id"])
        votes, favorites, icon = await asyncio.gather(self.api.game_votes(universe_id),
                                                      self.api.game_favorites(universe_id),
                                                      self.api.game_icon(universe_id))
        place = game.get("rootPlaceId") or number
        creator = game.get("creator") or {}
        e = discord.Embed(color=Colors.main, title=shorten(game.get("name", "Roblox game"), 200),
                          url=f"https://www.roblox.com/games/{place}",
                          description=shorten(game.get("description") or "", 400) or None)
        e.add_field(name="Playing", value=f"{num(game.get('playing')):,}")
        e.add_field(name="Visits", value=f"{num(game.get('visits')):,}")
        e.add_field(name="Favorites", value=f"{favorites:,}")
        up, down = num(votes.get("upVotes")), num(votes.get("downVotes"))
        total = up + down
        e.add_field(name="Votes", value=f"👍 {up:,} · 👎 {down:,}" + (f" ({up / total:.0%})" if total else ""))
        e.add_field(name="Max players", value=str(game.get("maxPlayers", "?")))
        e.add_field(name="Creator", value=shorten(creator.get("name", "?"), 60))
        e.add_field(name="Genre", value=shorten(str(game.get("genre", "?")), 40))
        e.add_field(name="Universe ID", value=f"`{universe_id}`")
        if game.get("created"):
            e.add_field(name="Created", value=ts(iso_time(game["created"])))
        if game.get("updated"):
            e.add_field(name="Updated", value=ts(iso_time(game["updated"])))
        if icon:
            e.set_thumbnail(url=icon)
        e.set_footer(text="Public Roblox data")
        await ctx.send(embed=e)

    @roblox.command(name="item", aliases=["asset", "catalog"])
    @requires_uperm()
    async def roblox_item(self, ctx: Context, asset_id: str):
        """Look up a Roblox catalog item by asset ID or catalog link"""
        number = parse_id(asset_id, "catalog", label="item ID")
        item = await self.api.asset(number)
        image = await self.api.asset_thumbnail(number)
        creator = item.get("Creator") or {}
        price = item.get("PriceInRobux")
        e = discord.Embed(color=Colors.main, title=shorten(item.get("Name", "Roblox item"), 200),
                          url=f"https://www.roblox.com/catalog/{number}",
                          description=shorten(item.get("Description") or "", 400) or None)
        e.add_field(name="Asset ID", value=f"`{number}`")
        e.add_field(name="Creator", value=shorten(str(creator.get("Name", "?")), 60))
        e.add_field(name="Price", value=(f"{price:,} Robux" if isinstance(price, int) else
                                         ("Free" if item.get("IsPublicDomain") else "Off sale")))
        e.add_field(name="Sales", value=f"{num(item.get('Sales')):,}")
        limited = "Limited Unique" if item.get("IsLimitedUnique") else ("Limited" if item.get("IsLimited") else "No")
        e.add_field(name="Limited", value=limited)
        e.add_field(name="For sale", value="Yes" if item.get("IsForSale") else "No")
        if item.get("Created"):
            e.add_field(name="Created", value=ts(iso_time(item["Created"])))
        if image:
            e.set_thumbnail(url=image)
        e.set_footer(text="Public Roblox data")
        await ctx.send(embed=e)

    # ------------------------------------------------------------ account linking
    @roblox.command(name="link", aliases=["set", "connect"])
    async def roblox_link(self, ctx: Context, username: str):
        """Start linking your Roblox account

        Veil gives you a code to paste into your own Roblox profile description, then `roblox verify`
        checks it. No password, cookie or API key is ever requested.
        """
        found = await self.api.user_by_name(username)
        user_id, name = int(found["id"]), found["name"]
        code = link_code()
        await self.bot.db.execute("INSERT OR REPLACE INTO roblox_links VALUES(?,?,?,?,?,?)",
                                  ctx.author.id, user_id, name, 0, code, time.time())
        instructions = (
            f"linking **{name}** — put `{code}` anywhere in your Roblox profile description "
            f"(<{profile_url(user_id)}>, About section), then run `{ctx.clean_prefix}roblox verify` "
            f"within {LINK_TTL // 60} minutes. You can remove the code afterwards.")
        # The code is a secret until it's verified, so it goes to the member's DMs and never to the channel.
        try:
            await ctx.author.send(f"✅ {instructions}")
        except discord.Forbidden:
            await ctx.warn(f"I couldn't DM you the link code — open your DMs to this server, then run "
                           f"`{ctx.clean_prefix}roblox link {username}` again")
            return
        await ctx.approve(f"sent your link code to your DMs — run `{ctx.clean_prefix}roblox verify` "
                          f"within {LINK_TTL // 60} minutes after you add it to your profile")

    @roblox.command(name="verify", aliases=["confirm"])
    async def roblox_verify(self, ctx: Context):
        """Finish linking by checking the code in your Roblox profile description"""
        row = await self._link(ctx.author.id)
        if not row:
            raise UserError(f"Nothing to verify — start with `{ctx.clean_prefix}roblox link <username>`")
        if row["verified"]:
            return await ctx.approve(f"**{row['username']}** is already linked and verified")
        if not row["code"] or time.time() - float(row["created_at"] or 0) > LINK_TTL:
            raise UserError(f"That code expired — run `{ctx.clean_prefix}roblox link <username>` again")
        # Read the profile text fresh from Open Cloud (never cached), so a code saved a moment ago is seen.
        name, about = await verify_profile.profile_text(getattr(self.bot, "session", None), int(row["roblox_id"]))
        name = name or row["username"]
        if str(row["code"]).lower() not in about.lower():
            raise UserError(f"I couldn't find `{row['code']}` in **{row['username']}**'s Roblox profile "
                            "description. Save it there, then run this again")
        await self.bot.db.execute("INSERT OR REPLACE INTO roblox_links VALUES(?,?,?,?,?,?)",
                                  ctx.author.id, int(row["roblox_id"]), name,
                                  1, None, float(row["created_at"] or time.time()))
        await ctx.approve(f"linked and verified **{name}** — you can remove the code from your profile now")

    @roblox.command(name="unlink", aliases=["remove", "disconnect"])
    async def roblox_unlink(self, ctx: Context):
        """Unlink your Roblox account"""
        result = await self.bot.db.execute("DELETE FROM roblox_links WHERE user_id=?", ctx.author.id)
        if not getattr(result, "rowcount", 0):
            return await ctx.warn("you don't have a Roblox account linked")
        await ctx.approve("unlinked your Roblox account")

    @roblox.command(name="whois", aliases=["linked"])
    @commands.guild_only()
    async def roblox_whois(self, ctx: Context, member: discord.Member = None):
        """Show the Roblox account a member linked"""
        member = member or ctx.author
        row = await self._link(member.id)
        if not row:
            raise UserError(f"{member.mention} hasn't linked a Roblox account")
        state = "✅ verified" if row["verified"] else "⚠️ not verified yet"
        e = discord.Embed(color=Colors.main, title=f"{row['username']}", url=profile_url(int(row["roblox_id"])),
                          description=f"{member.mention}'s linked Roblox account · {state}")
        e.add_field(name="User ID", value=f"`{row['roblox_id']}`")
        e.add_field(name="Linked", value=ts(float(row["created_at"] or 0)))
        await ctx.send(embed=e)


async def setup(bot):
    await bot.add_cog(Roblox(bot))
